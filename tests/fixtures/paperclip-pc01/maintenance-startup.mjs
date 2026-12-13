// Disposable, network-isolated source checkout only. Run from its server directory.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash, randomBytes, randomUUID } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { networkInterfaces, tmpdir } from "node:os";
import { setTimeout as sleep } from "node:timers/promises";
import { sql } from "drizzle-orm";
import {
  agents, agentWakeupRequests, authUsers, companies, companyMemberships, createDb,
  heartbeatRuns, issues, startEmbeddedPostgresTestDatabase,
} from "@paperclipai/db";

const mode = process.argv[2];
const held = mode === "held";
assert.ok(held || mode === "control");
assert.deepEqual(Object.keys(networkInterfaces()), ["lo"]);
assert.ok(process.getuid() !== 0 && !Object.keys(process.env).some(k => /DATABASE|POSTGRES|^PG|PAPERCLIP/.test(k)));
const candidate = process.cwd();
const previous = resolve(candidate, "../../prior/server");
function blob(path) {
  const data = readFileSync(path);
  return createHash("sha1").update("blob " + data.length + "\0").update(data).digest("hex");
}
for (const dir of held ? [candidate, previous] : [candidate]) {
  assert.equal(blob(dir + "/src/index.ts"), "b45c739e1b90f9a338e2635ac67f404046b53cac");
  assert.equal(blob(dir + "/src/services/native-runtime/plugin-runner-task.ts"),
    dir === candidate ? "d5f085dc62d6c6d8c9b99eb16a6e6e9b74005c97" : "a578b9bd246a33f70ab55e710daeb7b59524a65c");
}

const root = mkdtempSync(tmpdir() + "/idle-proof-");
const witness = root + "/spawn";
const port = 31732;
const config = root + "/config.json";
const key = () => randomBytes(32).toString("hex");
const companyId = randomUUID(), agentId = randomUUID(), issueId = randomUUID();
const runId = randomUUID(), wakeupRequestId = randomUUID();
const pending = { status: "queued", began: false, total: 1, wakes: 1, changes: 0 };
let phase = "database";

async function seed(db) {
  // Same process adapter as heartbeat-startup-fresh-dispatch.test.ts, with a durable spawn receipt.
  await db.insert(authUsers).values({
    id: "fixture", name: "Fixture", email: "fixture@example.test", createdAt: new Date(), updatedAt: new Date(),
  });
  await db.insert(companies).values({ id: companyId, name: "Fixture", issuePrefix: "SYN", requireBoardApprovalForNewAgents: false });
  await db.insert(companyMemberships).values({
    companyId, principalType: "user", principalId: "fixture", membershipRole: "operator", status: "active",
  });
  await db.insert(agents).values({
    id: agentId, companyId, name: "Local fixture", role: "engineer", status: "idle",
    adapterType: "process", adapterConfig: {
      command: process.execPath,
      args: ["-e", 'require("node:fs").appendFileSync(process.argv[1],"started\\n",{flush:true})', witness],
    },
    lastHeartbeatAt: new Date(Date.now() - 60000),
    runtimeConfig: { heartbeat: { enabled: held, intervalSec: 1, wakeOnDemand: true } }, permissions: {},
  });
  // Held boots have a pending assignment and an overdue timer. The stock control
  // uses an independent manual run without the assignment's comment obligation.
  if (held) await db.insert(issues).values({
    id: issueId, companyId, title: "Synthetic assignment", status: "todo",
    priority: "high", assigneeAgentId: agentId, responsibleUserId: "fixture",
  });
  const source = held ? "assignment" : "on_demand";
  const triggerDetail = held ? "system" : "manual";
  await db.insert(agentWakeupRequests).values({
    id: wakeupRequestId, companyId, agentId, source, triggerDetail, runId, status: "queued",
  });
  await db.insert(heartbeatRuns).values({
    id: runId, companyId, agentId, invocationSource: source, triggerDetail, status: "queued",
    wakeupRequestId, contextSnapshot: held ? { issueId, wakeReason: "issue_assigned" } : {},
  });
  // Keep the history even if a run returns to queued before the next observation.
  await db.execute(sql`CREATE TABLE fixture_transitions (status text, began boolean)`);
  await db.execute(sql`CREATE FUNCTION fixture_record() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN INSERT INTO fixture_transitions VALUES
      (NEW.status, NEW.started_at IS NOT NULL OR NEW.process_started_at IS NOT NULL);
    RETURN NEW; END $$`);
  await db.execute(sql`CREATE TRIGGER fixture_run AFTER INSERT OR UPDATE ON heartbeat_runs
    FOR EACH ROW EXECUTE FUNCTION fixture_record()`);
  return async () => (await db.execute(sql`SELECT status, started_at IS NOT NULL AS began,
    (SELECT count(*)::int FROM heartbeat_runs) AS total,
    (SELECT count(*)::int FROM agent_wakeup_requests) AS wakes,
    (SELECT count(*)::int FROM fixture_transitions WHERE status <> 'queued' OR began) AS changes
    FROM heartbeat_runs WHERE id = ${runId}`))[0];
}

async function startAndStop(cwd, env, state) {
  phase = "startup";
  const child = spawn(process.execPath, ["--import", "tsx", "src/index.ts"], { cwd, env, stdio: ["ignore", "pipe", "ignore"] });
  const exit = new Promise(resolve => child.once("exit", resolve));
  let dispatched = false, passes = false, tail = "";
  child.stdout.on("data", chunk => {
    tail = (tail + chunk).slice(-65536);
    dispatched ||= tail.includes("startup queued-run dispatch pass complete");
    passes ||= tail.includes("startup recovery passes complete");
  });
  const until = performance.now() + 90000;
  const wait = async fn => {
    while (performance.now() < until && child.exitCode === null && !child.signalCode) {
      if (await fn()) return;
      await sleep(100);
    }
    throw Error("deadline or child exit");
  };
  const get = path => fetch("http://127.0.0.1:" + port + path, { signal: AbortSignal.timeout(2000), redirect: "error" });
  try {
    await wait(async () => {
      const res = await get(held ? "/api/companies" : "/api/health").catch(e => {
        if (e.cause?.code !== "ECONNREFUSED") throw e;
      });
      if (!res) return false;
      assert.equal(res.status, held ? 503 : 200);
      if (held) assert.equal((await res.json()).error, "instance_preparing_to_sleep");
      return true;
    });
    phase = "health";
    await wait(async () => {
      const res = await get("/api/health");
      assert.equal(res.status, 200);
      return (await res.json()).status === "ok";
    });
    // Health can go green before the first full queued-run pass.
    phase = "recovery";
    await wait(() => dispatched && passes);
    phase = "completion";
    if (held) {
      await sleep(11000); // Longer than one configured scheduler interval.
      assert.equal((await get("/api/companies")).status, 503);
      assert.deepEqual(await state(), pending);
    } else await wait(async () => (await state()).status === "succeeded");
  } finally {
    if (child.exitCode === null) child.kill("SIGTERM");
    assert.equal(await Promise.race([exit, sleep(25000, -1, { ref: false })]), 0);
  }
}

let cluster;
try {
  cluster = await startEmbeddedPostgresTestDatabase("startup-idle-");
  assert.ok(["localhost", "127.0.0.1"].includes(new URL(cluster.connectionString).hostname));
  phase = "seed";
  const state = await seed(createDb(cluster.connectionString));
  assert.deepEqual(await state(), pending);
  writeFileSync(config, JSON.stringify({
    $meta: { version: 1, source: "configure", updatedAt: new Date().toISOString() },
    database: { mode: "postgres", backup: { enabled: false } }, logging: { mode: "file" },
    server: { deploymentMode: "authenticated", exposure: "private", bind: "loopback", host: "127.0.0.1", port, serveUi: false },
    auth: { baseUrlMode: "explicit", publicBaseUrl: "https://paperclip.local", disableSignUp: true },
    telemetry: { enabled: false }, updates: { checkEnabled: false },
  }));
  const env = {
    PATH: process.env.PATH, HOME: root, LANG: "C.UTF-8", TSX_DISABLE_CACHE: "1",
    PAPERCLIP_CONFIG: config, PAPERCLIP_HOME: root + "/home", PAPERCLIP_INSTANCE_ID: "idle-fixture",
    DATABASE_URL: cluster.connectionString, HEARTBEAT_SCHEDULER_ENABLED: "true", HEARTBEAT_SCHEDULER_INTERVAL_MS: "10000",
    ...(held ? { DEVSTACK_PAPERCLIP_START_IDLE: "1" } : {}),
    BETTER_AUTH_SECRET: key(), PAPERCLIP_AGENT_JWT_SECRET: key(),
  };
  // Same cluster and queued row across process restarts, including the previous source tree.
  for (const dir of held ? [candidate, candidate, previous] : [candidate]) {
    await startAndStop(dir, env, state);
    phase = "receipts";
    const result = await state();
    if (held) {
      assert.deepEqual(result, pending);
      assert.ok(!existsSync(witness));
    } else {
      assert.equal(result.status, "succeeded");
      assert.ok(result.began && result.changes > 0 && result.total === 1 && result.wakes === 1);
      assert.equal(readFileSync(witness, "utf8"), "started\n");
    }
    console.log("PASS", mode, dir === previous ? "return" : "candidate", "health=ok queued-pass=complete", held ? "transitions=0 spawn=0" : "succeeded spawn=1");
  }
} catch {
  console.error("FAILED", mode, phase);
  process.exitCode = 1;
} finally {
  await cluster?.cleanup();
  rmSync(root, { recursive: true, force: true });
}
