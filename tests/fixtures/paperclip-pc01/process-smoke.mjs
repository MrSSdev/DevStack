import { execFileSync, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { once } from "node:events";
import { closeSync, existsSync, openSync, readFileSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { dirname, join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const expectedCommit = "1ffe1fecb0d2dab06987d89069fe502842f75d9b";
const expectedVersion = "2026.1202.0";
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const [packageRoot, stateDir] = process.argv.slice(2);
const worker = fileURLToPath(new URL("./process-worker.mjs", import.meta.url));
let stage = "preflight";

class SmokeFailure extends Error {}

function requireCheck(condition, label) {
  if (!condition) throw new SmokeFailure(label);
}

async function openPort() {
  const listener = createServer().listen(0, "127.0.0.1");
  await once(listener, "listening");
  const { port } = listener.address();
  await new Promise((resolve, reject) => listener.close((error) => error ? reject(error) : resolve()));
  return port;
}

async function poll(probe, timeLimitMs) {
  const deadline = performance.now() + timeLimitMs;
  while (performance.now() < deadline) {
    const value = await probe();
    if (value) return value;
    await delay(250);
  }
  throw new SmokeFailure("deadline exceeded");
}

function requireUuid(value) {
  requireCheck(uuid.test(value), "Paperclip returned an invalid fixture ID");
  return value;
}

async function smoke() {
  requireCheck(process.getuid() > 0 && !process.getgroups().includes(0), "smoke requires an unprivileged UID and GIDs");
  const status = readFileSync("/proc/self/status", "utf8");
  requireCheck(/^NoNewPrivs:\s+1$/m.test(status) && /^CapEff:\s+0+$/m.test(status), "smoke requires no-new-privileges and zero effective capabilities");
  const installed = join(packageRoot, "node_modules", "@paperclipai", "server");
  const metadata = JSON.parse(readFileSync(join(installed, "package.json"), "utf8"));
  const build = JSON.parse(readFileSync(join(installed, "dist", "build-info.json"), "utf8"));
  requireCheck(metadata.version === expectedVersion && build.commit === expectedCommit, "installed Paperclip provenance mismatch");

  const checkout = join(stateDir, "synthetic-project");
  const gitOptions = { env: { PATH: "/usr/bin:/bin", HOME: stateDir, GIT_CONFIG_NOSYSTEM: "1", GIT_CONFIG_GLOBAL: "/dev/null" }, stdio: "ignore" };
  execFileSync("git", ["init", "--quiet", "--initial-branch=main", checkout], gitOptions);
  writeFileSync(join(checkout, "pc01-marker.txt"), "devstack-pc01:project-a\n", { flag: "wx" });
  execFileSync("git", ["-C", checkout, "add", "pc01-marker.txt"], gitOptions);
  execFileSync("git", ["-C", checkout, "-c", "user.name=Paperclip CI", "-c", "user.email=pc01@example.invalid", "commit", "--quiet", "-m", "Synthetic workspace"], gitOptions);

  const port = await openPort();
  const origin = "http://127.0.0.1:" + port;
  const serverReady = join(stateDir, "server-ready");
  const serverLog = openSync(join(stateDir, "server-private.log"), "wx", 0o600);
  const server = spawn(process.execPath, ["--input-type=module", "--eval", `
    import { writeFileSync } from "node:fs";
    import { startServer } from "@paperclipai/server";
    const instance = await startServer();
    const address = instance.server.address();
    if (address.address !== "127.0.0.1" || address.port !== Number(process.env.PORT)) {
      await instance.shutdown();
      throw new Error("unexpected Paperclip listener");
    }
    writeFileSync(process.env.PC01_SERVER_READY, "127.0.0.1", { flag: "wx", mode: 0o600 });
  `], {
    cwd: packageRoot,
    env: {
      PATH: dirname(process.execPath) + ":/usr/bin:/bin",
      HOME: stateDir,
      NODE_ENV: "production",
      PORT: String(port),
      PC01_SERVER_READY: serverReady,
      PAPERCLIP_HOME: join(stateDir, "paperclip"),
      PAPERCLIP_BIND: "loopback",
      PAPERCLIP_DEPLOYMENT_MODE: "authenticated",
      PAPERCLIP_DEPLOYMENT_EXPOSURE: "private",
      PAPERCLIP_AUTH_PUBLIC_BASE_URL: origin,
      PAPERCLIP_AGENT_JWT_SECRET: randomBytes(32).toString("hex"),
      PAPERCLIP_MIGRATION_AUTO_APPLY: "true",
      PAPERCLIP_DB_BACKUP_ENABLED: "false",
      PAPERCLIP_TELEMETRY_DISABLED: "1",
      SERVE_UI: "false",
    },
    stdio: ["ignore", serverLog, serverLog],
  });
  closeSync(serverLog);
  const serverExit = once(server, "exit");
  let evidence;
  let cookie;
  let requestLabel = "boot";

  async function response(path, method = "GET", data, session = cookie) {
    const headers = { origin, "content-type": "application/json" };
    if (session) headers.cookie = session;
    return fetch(origin + path, {
      method,
      headers,
      body: data === undefined ? undefined : JSON.stringify(data),
      redirect: "error",
      signal: AbortSignal.timeout(5000),
    });
  }

  async function api(label, path, method, data) {
    requestLabel = label;
    const result = await response(path, method, data);
    requireCheck(result.ok, label + " returned HTTP " + result.status);
    return result.json();
  }

  try {
    stage = "boot authenticated loopback server";
    await poll(async () => {
      requireCheck(server.exitCode === null && server.signalCode === null, "Paperclip exited before its listener was ready");
      return existsSync(serverReady);
    }, 120_000);
    requireCheck(readFileSync(serverReady, "utf8") === "127.0.0.1", "real listener was not IPv4 loopback");
    const health = await api("unauthenticated health", "/api/health");
    requireCheck(health.status === "ok" && health.commit === expectedCommit && health.deploymentMode === "authenticated" && health.deploymentExposure === "private", "unexpected health or deployment metadata");

    stage = "create and authenticate synthetic task reader";
    const signup = await response("/api/auth/sign-up/email", "POST", {
      name: "Synthetic Paperclip task reader",
      email: "pc01-" + randomBytes(8).toString("hex") + "@example.invalid",
      password: randomBytes(32).toString("base64url"),
    });
    requireCheck(signup.ok, "synthetic signup returned HTTP " + signup.status);
    const readerId = (await signup.json()).user?.id;
    requireCheck(typeof readerId === "string" && readerId.length > 0, "authenticated reader ID missing");
    cookie = signup.headers.getSetCookie().map((value) => value.split(";", 1)[0]).join("; ");
    requireCheck(Boolean(cookie), "authenticated reader session missing");
    const claim = await api("claim disposable first admin", "/api/bootstrap/claim", "POST");
    requireCheck(claim.claimed && claim.userId === readerId, "reader did not claim disposable instance");
    const privateHealth = await api("authenticated health", "/api/health");
    requireCheck(privateHealth.authReady === true && privateHealth.serverVersion === expectedVersion && privateHealth.commit === expectedCommit, "authenticated release metadata mismatch");

    stage = "create synthetic company, project, and issue";
    const company = await api("create company", "/api/companies", "POST", { name: "PC-01 standalone smoke" });
    const companyPath = "/api/companies/" + requireUuid(company.id);
    const project = await api("create project", companyPath + "/projects", "POST", {
      name: "Disposable project A",
      workspace: { sourceType: "local_path", cwd: checkout, isPrimary: true },
    });
    const projectId = requireUuid(project.id);
    const issue = await api("create issue", companyPath + "/issues", "POST", {
      projectId,
      title: "Fixed Process adapter receipt",
      status: "backlog",
    });
    const issueId = requireUuid(issue.id);
    const issuePath = "/api/issues/" + issueId;
    const commentsPath = issuePath + "/comments";
    const guest = await response(commentsPath, "GET", undefined, null);
    requireCheck([401, 403, 404].includes(guest.status), "anonymous reader was not denied");

    stage = "configure and dispatch the real Process adapter";
    const agent = await api("create Process agent", companyPath + "/agents", "POST", {
      name: "Fixed synthetic Process worker",
      role: "ceo",
      adapterType: "process",
      runner: "legacy",
      adapterConfig: { command: process.execPath, args: [worker, issueId, projectId], cwd: checkout, timeoutSec: 25 },
      runtimeConfig: { heartbeat: { enabled: false } },
    });
    const agentId = requireUuid(agent.id);
    requireCheck(agent.adapterType === "process" && agent.companyId === company.id, "Paperclip did not create the requested Process agent");
    writeFileSync(join(checkout, "pc01-fail-first"), "synthetic first failure\n", { flag: "wx" });
    await api("assign issue", issuePath, "PATCH", { assigneeAgentId: agentId });
    const wake = await api("wake exact assigned issue", "/api/agents/" + agentId + "/wakeup", "POST", { payload: { issueId } });
    const firstRunId = requireUuid(wake.id);
    await poll(async () => {
      const current = await api("read original Process run", "/api/heartbeat-runs/" + firstRunId);
      if (["queued", "running"].includes(current.status)) return null;
      requireCheck(current.status === "failed" && current.errorCode === "adapter_failed" && current.issueId === issueId &&
        current.agentId === agentId && current.runtimeMode === "legacy", "first Process run did not produce the planned failure");
      return current;
    }, 45_000);
    const firstComments = await api("read original Process receipt", commentsPath);
    const firstReceipt = firstComments.filter(({ body }) => body === "devstack-paperclip-process:" + firstRunId);
    requireCheck(firstReceipt.length === 1 && firstReceipt[0].authorAgentId === agentId, "planned failure never reached the assigned Process worker");

    stage = "resume the same failed backlog task through the board API";
    const beforeResume = await api("read failed task", issuePath);
    requireCheck(beforeResume.status === "backlog" && Number.isInteger(beforeResume.statusVersion),
      "failed synthetic task is not in the expected backlog state");
    console.log(JSON.stringify({ case: "process-task-resume-start", issueId, observedRunId: firstRunId, issueStatus: beforeResume.status }));
    const runsBeforeResume = await api("list original task runs", issuePath + "/runs");
    requireCheck(runsBeforeResume.length === 1 && runsBeforeResume[0].runId === firstRunId, "task has an unexpected run before resume");
    const promoted = await api("resume backlog task to Todo", issuePath, "PATCH", {
      status: "todo", expectedStatusVersion: beforeResume.statusVersion,
    });
    requireCheck(promoted.id === issueId && promoted.status === "todo" && promoted.assigneeAgentId === agentId,
      "board did not resume the same task with its original assignee");
    const resumed = await poll(async () => {
      const runs = await api("list task runs after resume", issuePath + "/runs");
      const successors = runs.filter(({ runId }) => runId !== firstRunId);
      requireCheck(successors.length <= 1, "resuming the task produced multiple successor runs");
      if (successors.length === 0) return null;
      const [successor] = successors;
      const detail = await api("read resumed run provenance", "/api/heartbeat-runs/" + requireUuid(successor.runId));
      requireCheck(successor.wakeupRequestId === detail.wakeupRequestId && detail.agentId === agentId &&
        detail.issueId === issueId && detail.invocationSource === "automation" &&
        detail.contextSnapshot?.source === "issue.status_change" &&
        detail.contextSnapshot?.wakeReason === "issue_status_changed", "successor did not come from board task resume");
      return successor;
    }, 35_000);
    const runId = requireUuid(resumed.runId);
    const resumeRequestId = requireUuid(resumed.wakeupRequestId);
    const marker = "devstack-paperclip-process:" + runId;

    stage = "verify Process run and independently read task receipt";
    const run = await poll(async () => {
      const current = await api("read Process run", "/api/heartbeat-runs/" + runId);
      if (["queued", "running"].includes(current.status)) return null;
      requireCheck(current.status === "succeeded", "Process run did not succeed");
      return current;
    }, 45_000);
    requireCheck(run.id === runId && run.issueId === issueId && run.agentId === agentId && run.companyId === company.id, "settled run binding mismatch");
    const fixtureResult = JSON.parse(run.resultJson.stdout);
    requireCheck(fixtureResult.marker === marker && fixtureResult.uid === process.getuid(), "Process stdout did not confirm the unprivileged worker");
    const comments = await api("read task comments as authenticated reader", commentsPath);
    const receipts = comments.filter(({ body }) => body === marker);
    requireCheck(receipts.length === 1 && receipts[0].authorAgentId === agentId, "authenticated reader did not find one worker-authored receipt");
    evidence = {
      proof: "standalone-paperclip-process",
      paperclipTag: "v" + expectedVersion,
      paperclipCommit: expectedCommit,
      listener: "127.0.0.1",
      deploymentMode: "authenticated",
      guestCommentReadStatus: guest.status,
      workerUid: process.getuid(),
      companyId: company.id,
      projectId,
      issueId,
      runId,
      firstRunId,
      firstRunStatus: "failed",
      resumeRequestId,
      issueStatusBeforeResume: beforeResume.status,
      agentId,
      commentId: requireUuid(receipts[0].id),
      marker,
      runStatus: "succeeded",
    };
  } catch (error) {
    if (error instanceof SmokeFailure) throw error;
    throw new SmokeFailure("request or response failed during " + requestLabel);
  } finally {
    if (server.exitCode === null && server.signalCode === null) {
      server.kill("SIGTERM");
      const closed = await Promise.race([serverExit.then(() => true), delay(15_000, false, { ref: false })]);
      if (!closed) {
        server.kill("SIGKILL");
        await serverExit;
        if (evidence) throw new SmokeFailure("Paperclip did not shut down within its deadline");
      }
    }
  }

  stage = "write sanitized evidence";
  writeFileSync(join(stateDir, "evidence.json"), JSON.stringify(evidence, null, 2) + "\n", { mode: 0o600, flag: "wx" });
}

try {
  await smoke();
} catch (error) {
  const reason = error instanceof SmokeFailure ? error.message : "unexpected local harness failure";
  console.error("Standalone Paperclip Process smoke failed at " + stage + ". " + reason);
  process.exitCode = 1;
}
