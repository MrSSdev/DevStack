import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { createRequire, syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { isAbsolute, join } from "node:path";
import type { PluginEnvironmentTaskOperation } from "@paperclipai/plugin-sdk";
import type { RunnerProviderLaunchRequirements } from "@paperclipai/paperclip-runner";

const pluginRoot = "/opt/devstack/paperclip-native";
const selectedAccount = "devstack-offline-fixture-account";
const credential = {type: "auth-file", provider: "codex", content: JSON.stringify({
  auth_mode: "chatgpt", OPENAI_API_KEY: null, last_refresh: "2026-12-09T00:00:00Z",
  tokens: { id_token: "fixture-id", access_token: "fixture-access", refresh_token: "fixture-refresh",
    account_id: selectedAccount },
})} as const;

function loadFixtureManifest() {
  return import("../../../packages/plugins/sandbox-providers/devstack-native/src/manifest.js");
}

async function reportOwnerGuard() {
  // Mirror the exact SDK fixture's guard for observation only. This check
  // never opens the socket, starts the worker or changes any permissions.
  const worker = "/opt/devstack/paperclip-native/dist/worker.js";
  const socket = "/run/devstack-paperclip-native.sock";
  const manifest = await loadFixtureManifest().then(module => module.default).catch(() => undefined);
  const entrypoint = manifest ? join(pluginRoot, manifest.entrypoints.worker) : "";
  const resolveEntrypoint = () => {
    try { return entrypoint ? realpathSync(entrypoint) : undefined; } catch { return undefined; }
  };
  const resolved = resolveEntrypoint();
  const stat = (path: string) => {
    try { return lstatSync(path); } catch { return undefined; }
  };
  const checks: Record<string, boolean> = {
    owner_enabled: process.env.PAPERCLIP_DEVSTACK_NATIVE_OWNER === "1",
    manifest_loaded: manifest !== undefined,
    manifest_id_exact: manifest?.id === "devstack.native-environment",
    entrypoint_absolute: isAbsolute(entrypoint),
    entrypoint_realpath_ok: resolved !== undefined,
    entrypoint_realpath_exact: resolved === worker,
  };
  for (const [name, path] of [
    ["worker_dist", "/opt/devstack/paperclip-native/dist"],
    ["worker_bundle", "/opt/devstack/paperclip-native"],
    ["worker_devstack", "/opt/devstack"],
    ["opt", "/opt"],
    ["run", "/run"],
    ["root", "/"],
  ]) {
    const entry = stat(path);
    checks[`${name}_lstat_ok`] = entry !== undefined;
    checks[`${name}_directory`] = entry?.isDirectory() === true;
    checks[`${name}_root_owned`] = entry?.uid === 0;
    checks[`${name}_write_protected`] = !!entry && (entry.mode & 0o022) === 0;
  }
  const workerStat = stat(worker);
  const socketStat = stat(socket);
  checks.worker_lstat_ok = workerStat !== undefined;
  checks.worker_regular = workerStat?.isFile() === true;
  checks.worker_root_owned = workerStat?.uid === 0;
  checks.worker_write_protected = !!workerStat && (workerStat.mode & 0o022) === 0;
  checks.socket_lstat_ok = socketStat !== undefined;
  checks.socket_unix = socketStat?.isSocket() === true;
  checks.socket_root_owned = socketStat?.uid === 0;
  checks.socket_other_denied = !!socketStat && (socketStat.mode & 0o007) === 0;
  // Supplementary-group access is a connect prerequisite, outside Core's guard.
  const uid = process.getuid?.();
  checks.core_nonroot = uid !== undefined && uid !== 0;
  checks.socket_group_writable = !!socketStat && (socketStat.mode & 0o020) !== 0;
  checks.core_in_socket_group = !!socketStat && (process.getgroups?.().includes(socketStat.gid) ?? false);
  console.log("SDK_OWNER_GUARD " + JSON.stringify(checks));
}

function installedInputs() {
  assert.equal(process.env.DEVSTACK_INSTALLED_SDK_OWNER_CI, "1", "explicit disposable installation required");
  assert.equal(process.env.PAPERCLIP_DEVSTACK_NATIVE_OWNER, "1", "private owner must be enabled");
  assert.notEqual(process.getuid?.(), 0, "Core must have its own unprivileged account");
  assert.equal(readFileSync("/proc/1/comm", "utf8").trim(), "systemd", "requires installed systemd");
  assert.ok(lstatSync("/run/devstack-paperclip-native.sock").isSocket(), "private owner socket unavailable");
  const postgres = new URL(process.env.PAPERCLIP_TEST_DATABASE_URL ?? "");
  assert.ok(["postgres:", "postgresql:"].includes(postgres.protocol) && postgres.hostname === "127.0.0.1",
    "requires a disposable loopback PostgreSQL server");
  const ids = { companyId: process.env.DEVSTACK_FIXTURE_COMPANY_ID!, agentId: process.env.DEVSTACK_FIXTURE_AGENT_ID!,
    projectId: process.env.DEVSTACK_FIXTURE_PROJECT_ID! };
  for (const id of Object.values(ids)) assert.ok(/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id),
    "requires the enrolled synthetic Core company, agent and project IDs");
  return ids;
}

function watchOwnerHandoff(workerPath: string) {
  // This observes only the disposable smoke's existing builtin calls. It
  // supplies no handle, data or readiness signal of its own.
  const require = createRequire(import.meta.url);
  const net: { createConnection: typeof import("node:net").createConnection } = require("node:net");
  const processes: { fork: typeof import("node:child_process").fork } = require("node:child_process");
  const connect = net.createConnection;
  const fork = processes.fork;
  const counts = { connectAttempt: 0, connected: 0, connectDenied: 0, connectMissing: 0,
    connectRefused: 0, connectTimeout: 0, otherSocketError: 0, ipcSend: 0, ipcWritten: 0, ipcWriteError: 0,
    ipcHandleAck: 0, ipcHandleNack: 0, probeTrue: 0, probeFalse: 0 };
  const restore: Array<() => void> = [];
  net.createConnection = ((...args: unknown[]) => {
    const socket = Reflect.apply(connect, net, args) as import("node:net").Socket;
    if (args[0] !== "/run/devstack-paperclip-native.sock") return socket;
    counts.connectAttempt++;
    socket.once("connect", () => { counts.connected++; });
    socket.once("timeout", () => { counts.connectTimeout++; });
    socket.once("error", (err: NodeJS.ErrnoException) => {
      if (err.code === "EACCES" || err.code === "EPERM") counts.connectDenied++;
      else if (err.code === "ENOENT") counts.connectMissing++;
      else if (err.code === "ECONNREFUSED") counts.connectRefused++;
      else counts.otherSocketError++;
    });
    return socket;
  }) as typeof connect;
  processes.fork = ((...args: unknown[]) => {
    const child = Reflect.apply(fork, processes, args) as import("node:child_process").ChildProcess;
    if (args[0] !== workerPath) return child;
    const send = child.send;
    const onInternal = (message: { cmd?: string }) => {
      if (message?.cmd === "NODE_HANDLE_ACK") counts.ipcHandleAck++;
      else if (message?.cmd === "NODE_HANDLE_NACK") counts.ipcHandleNack++;
    };
    child.on("internalMessage", onInternal);
    child.send = ((...sendArgs: unknown[]) => {
      const [message, , , callback] = sendArgs;
      if (!message || typeof message !== "object" || !("type" in message)
          || message.type !== "devstack-native-owner-v1" || typeof callback !== "function") {
        return Reflect.apply(send, child, sendArgs);
      }
      counts.ipcSend++;
      sendArgs[3] = (error: Error | null) => {
        if (error) counts.ipcWriteError++;
        else counts.ipcWritten++;
        callback(error);
      };
      try {
        return Reflect.apply(send, child, sendArgs);
      } catch (error) {
        counts.ipcWriteError++;
        throw error;
      }
    }) as typeof send;
    restore.push(() => {
      child.send = send;
      child.off("internalMessage", onInternal);
    });
    return child;
  }) as typeof fork;
  syncBuiltinESMExports();
  return {
    counts,
    close() {
      net.createConnection = connect;
      processes.fork = fork;
      syncBuiltinESMExports();
      for (const close of restore) close();
    },
  };
}

async function runInstalled() {
  const { companyId, agentId, projectId } = installedInputs();
  const [
    { eq }, { agents, companies, createDb, environmentLeases, environments, heartbeatRuns, issues, plugins, projects },
    { createHostClientHandlers }, { DurablePrpControlPlane }, { default: manifest },
    { environmentRuntimeService }, { environmentService }, { createPluginRunnerTaskOwner }, { createPluginEventBus },
    { buildHostServices }, { createPluginWorkerManager }, { startRecoveryPostgres },
  ] = await Promise.all([
    import("drizzle-orm"), import("@paperclipai/db"), import("@paperclipai/plugin-sdk"), import("@paperclipai/paperclip-runner"),
    loadFixtureManifest(),
    import("../services/environment-runtime.js"), import("../services/environments.js"),
    import("../services/native-runtime/plugin-runner-task.js"),
    import("../services/plugin-event-bus.js"), import("../services/plugin-host-services.js"),
    import("../services/plugin-worker-manager.js"), import("./helpers/recovery-postgres-fixture.js"),
  ]);
  const started = await startRecoveryPostgres("devstack-sdk-owner");
  const db = createDb(started.connectionString);
  const workers = createPluginWorkerManager();
  const runtime = environmentRuntimeService(db, { pluginWorkerManager: workers });
  const pluginId = randomUUID(), environmentId = randomUUID(), runId = randomUUID(), issueId = randomUUID();
  const host = buildHostServices(db, pluginId, manifest.id, createPluginEventBus());
  const root = await mkdtemp(join(tmpdir(), "devstack-sdk-owner-"));
  let finish: (() => Promise<void>) | undefined;
  try {
    await db.insert(companies).values({ id: companyId, name: "Disposable SDK owner fixture", issuePrefix: "SDKCI" });
    await db.insert(agents).values({ id: agentId, companyId, name: "Synthetic Codex", adapterType: "paperclip_runner" });
    await db.insert(projects).values({ id: projectId, companyId, name: "Disposable local checkout" });
    await db.insert(heartbeatRuns).values({ id: runId, companyId, agentId, invocationSource: "manual", status: "running" });
    await db.insert(issues).values({ id: issueId, companyId, projectId, title: "Synthetic SDK assignment",
      assigneeAgentId: agentId, executionRunId: runId });
    await db.insert(environments).values({ id: environmentId, name: "DevStack installed",
      driver: "plugin", status: "active", config: { pluginKey: manifest.id, driverKey: "devstack-native", driverConfig: {} } });
    const environment = await environmentService(db).getById(environmentId);
    assert.ok(environment);
    await db.insert(plugins).values({ id: pluginId, pluginKey: manifest.id, packageName: "@paperclipai/plugin-devstack-native",
      version: manifest.version, manifestJson: manifest, status: "ready" });
    const readiness = watchOwnerHandoff(join(pluginRoot, manifest.entrypoints.worker));
    try {
      await workers.startWorker(pluginId, {
        entrypointPath: join(pluginRoot, manifest.entrypoints.worker), manifest, config: {},
        instanceInfo: { instanceId: "devstack-sdk-ci", hostVersion: "2026.1207.0" }, apiVersion: 1,
        hostHandlers: createHostClientHandlers({ pluginId, capabilities: manifest.capabilities, services: host }),
      });
      // startWorker and Unix handle delivery are asynchronous and converge on the
      // official probe. Allow one bounded readiness wait without acquiring twice.
      const deadline = Date.now() + 3_000;
      for (;;) {
        const probe = await workers.call(pluginId, "environmentProbe", {
          companyId, environmentId, driverKey: "devstack-native", config: {},
        });
        if (probe.ok) {
          readiness.counts.probeTrue++;
          break;
        }
        readiness.counts.probeFalse++;
        assert.ok(Date.now() < deadline, "protected SDK owner did not become ready");
        await new Promise(resolve => setTimeout(resolve, 50));
      }
    } finally {
      readiness.close();
      console.log("SDK_OWNER_HANDOFF " + JSON.stringify(readiness.counts));
    }
    const { lease } = await runtime.acquireRunLease({ companyId, environment, agentId, issueId,
      heartbeatRunId: runId, adapterType: "paperclip_runner", persistedExecutionWorkspace: null, runnerTaskProjectIds: [projectId] });
    const task = (operation: unknown, options?: { expectedTaskId?: string }) => runtime.task({
      companyId, leaseId: lease.id, operation: operation as PluginEnvironmentTaskOperation,
      expectedTaskId: options?.expectedTaskId,
    });
    finish = async () => {
      await task({ kind: "stop" });
      await runtime.releaseRunLeases(runId, "released");
    };
    console.log("PASS official SDK acquisition");

    const description = await task({ kind: "describe" });
    assert.ok(description.kind === "description" && description.runner);
    const { version, digest } = description.runner;
    const identity = { runnerInstanceId: randomUUID(), environmentLeaseId: lease.id, runId,
      normalizedSessionId: randomUUID(), turnId: randomUUID(), itemId: randomUUID() };
    const requirements: RunnerProviderLaunchRequirements = {
      schema: "paperclip.runner.launch-requirements.v1", identity, provider: "codex", model: "fixture-only",
      instructions: "Transport-only smoke. No model request.", runtimeContext: null, settings: {},
      approvalPolicy: "never", readOnly: false, preparedConversation: false, includeCollaborationModeInstructions: false,
    };
    let observedCredential = false;
    const owner = createPluginRunnerTaskOwner({ taskId: description.taskId, task, projectIds: [projectId], harness: "codex",
      projectAuthCheckVersion: 1, accountIdentity: selectedAccount, credentialIdentity: "fixture-revision",
      credential, pollMs: 80, async onCredentials(received) {
        // Only report equality. Never print a credential body on failure.
        assert.ok(received.type === "auth-file" && received.provider === "codex" && received.content === credential.content,
          "the selected subscription snapshot did not round-trip");
        observedCredential = true;
      },
    });
    await owner.driver.prepareLaunch!(requirements);
    const authority = new DurablePrpControlPlane({ stateDirectory: root, identity, expectedRunnerVersion: version,
      expectedRunnerDigest: digest });
    const ingress = await owner.registration(authority, runId);
    try {
      owner.launcher({ command: "unused", args: [], cwd: "/", environment: {},
        nativeRunner: { identity, ticket: authority.issueBootstrapTicket(20_000), connection: ingress.connection,
          stateDirectory: root, runnerVersion: version, runnerDigest: digest, maxOutboxBytes: 262144,
          p0ReserveBytes: 65536, maxRuntimeMs: 20_000, lifecyclePolicy: { mode: "per_turn", idleTimeoutMs: null } } });
      ingress.activate();
      await ingress.ready();
      assert.equal(authority.activeRunnerConnectionCount(), 1);
      const [active] = await db.select().from(environmentLeases).where(eq(environmentLeases.id, lease.id));
      assert.equal(active?.metadata?.runnerTaskStartConsumed, true);
      console.log("PASS Core consumed start once and authenticated the stock Runner over private PRP WSS");
      // No session.open, model request or external network. Exercise the
      // actual stop, observed drain, SDK credentials hook and complete.
      await ingress.checkpoint("settled");
      assert.ok(observedCredential && owner.isRetired(), "exact Stop and credential settlement were not confirmed");
      const [stopped] = await db.select().from(environmentLeases).where(eq(environmentLeases.id, lease.id));
      assert.equal(stopped?.metadata?.runnerTaskExecutionStopped, true);
      const released = await runtime.releaseRunLeases(runId, "released");
      assert.ok(released.some(result => result.lease.id === lease.id), "release did not report the exact lease");
      const [saved] = await db.select({ status: environmentLeases.status }).from(environmentLeases)
        .where(eq(environmentLeases.id, lease.id));
      assert.equal(saved?.status, "released", "PostgreSQL did not record the exact lease as released");
      finish = undefined;
      console.log("PASS exact Stop, synthetic subscription snapshot, complete and release");
    } finally {
      try { await ingress.release(); } finally { await authority.stop(); }
    }
  } finally {
    try { await finish?.(); }
    finally {
      await workers.stopAll();
      host.dispose();
      await db.$client.end();
      await started.cleanup();
      await rm(root, { recursive: true, force: true });
    }
  }
}

if (process.argv[2] === "--owner-guard-preflight") await reportOwnerGuard();
else await runInstalled();
