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
  const readOnly = process.env.DEVSTACK_INSTALLED_SDK_OWNER_MODE === "read-only";
  const [
    { eq }, { agents, companies, createDb, environmentLeases, environments, heartbeatRuns, issues, plugins, projects },
    { createHostClientHandlers, JsonRpcCallError, PLUGIN_RPC_ERROR_CODES }, { DurablePrpControlPlane }, { default: manifest },
    { environmentRuntimeService }, { environmentService }, { createPluginRunnerTaskOwner }, { createPluginEventBus },
    { buildHostServices }, { createPluginWorkerManager }, { startRecoveryPostgres }, { readPluginTaskError },
  ] = await Promise.all([
    import("drizzle-orm"), import("@paperclipai/db"), import("@paperclipai/plugin-sdk"), import("@paperclipai/paperclip-runner"),
    loadFixtureManifest(),
    import("../services/environment-runtime.js"), import("../services/environments.js"),
    import("../services/native-runtime/plugin-runner-task.js"),
    import("../services/plugin-event-bus.js"), import("../services/plugin-host-services.js"),
    import("../services/plugin-worker-manager.js"), import("./helpers/recovery-postgres-fixture.js"),
    import("../services/environment-task-runtime.js"),
  ]);
  const started = await startRecoveryPostgres("devstack-sdk-owner");
  const db = createDb(started.connectionString);
  const workers = createPluginWorkerManager();
  const pluginId = randomUUID(), environmentId = randomUUID(), runId = randomUUID(), issueId = randomUUID();
  let afterAcquire = false;
  // Read the closed worker failure vocabulary before Core deliberately strips
  // the raw response. Never print the response text or inputs.
  function submitRpcCategory(error: unknown) {
    if (!(error instanceof JsonRpcCallError)) return "rpc_unexpected";
    if (error.code === PLUGIN_RPC_ERROR_CODES.TIMEOUT) return "rpc_timeout";
    switch (error.message) {
      case "DevStack start authorization does not match the current Runner task": return "fresh_submit_gate";
      case "DevStack task does not match the protected allocation": return "task_scope";
      case "DevStack requires one registered project": return "project_scope";
      case "DevStack start authorization does not match the prepared task": return "prepared_binding";
      case "DevStack Core start authorization was not consumed": return "core_start_unconsumed";
      case "DevStack protected Runner handoff is unavailable": return "owner_handoff";
      default: return "worker_error_other";
    }
  }
  const fixtureWorkers: typeof workers = {
    ...workers,
    call(id, method, params, timeout, ...rest) {
      const bounded = afterAcquire && id === pluginId
        && (method === "environmentTask" || method === "environmentReleaseLease" || method === "environmentDestroyLease");
      const quickDescribe = method === "environmentTask"
        && (params as { operation?: { kind: string } }).operation?.kind === "describe";
      const budget = quickDescribe ? 5_000 : 14_000;
      const result = workers.call(id, method, params, bounded ? Math.min(timeout ?? budget, budget) : timeout, ...rest);
      const submit = readOnly && bounded && method === "environmentTask"
        && (params as { operation?: { kind: string } }).operation?.kind === "submit";
      if (!submit) return result;
      return result.catch(error => {
        console.log("SDK_OWNER_SUBMIT_RPC failed", submitRpcCategory(error));
        throw error;
      });
    },
  };
  const runtime = environmentRuntimeService(db, { pluginWorkerManager: fixtureWorkers });
  function failureCategory(error: unknown) {
    const taskError = readPluginTaskError(error);
    if (taskError?.errorCode || taskError?.rpcErrorCode) return taskError.errorCode ?? taskError.rpcErrorCode;
    if (error instanceof JsonRpcCallError && error.code === PLUGIN_RPC_ERROR_CODES.TIMEOUT) return "rpc_timeout";
    if (error instanceof assert.AssertionError) return "assertion";
    if (!(error instanceof Error)) return "unexpected";
    switch (error.message) {
      case "Plugin-provided Runner execution lease unavailable":
      case "Plugin-provided Runner execution lease is not active": return "lease_unavailable";
      case "Plugin-provided Runner execution provider unavailable": return "provider_unavailable";
      case "Plugin Runner physical task changed":
      case "DevStack task does not match the protected allocation": return "task_scope_changed";
      case "DevStack protected Runner handoff is unavailable": return "owner_handoff_unavailable";
      case "Plugin Runner status unavailable; reconcile the saved task": return "runner_status_unconfirmed";
      case "Plugin Runner termination is unconfirmed; retain the lease for cleanup": return "runner_stop_unconfirmed";
      case "SDK owner ingress watchdog expired": return "ingress_watchdog";
      default: return "unexpected";
    }
  }
  async function stage<T>(name: string, action: () => T | Promise<T>): Promise<T> {
    console.log("SDK_OWNER_STAGE", name, "begin");
    try {
      const result = await action();
      console.log("SDK_OWNER_STAGE", name, "ok");
      return result;
    } catch (error) {
      console.log("SDK_OWNER_STAGE", name, "failed", failureCategory(error));
      throw error;
    }
  }
  let cleanupFailed = false;
  async function cleanup(name: string, action: () => unknown | Promise<unknown>) {
    try { await stage(name, action); } catch { cleanupFailed = true; }
  }
  const host = buildHostServices(db, pluginId, manifest.id, createPluginEventBus());
  const authorizeStart = host.environmentTasks.authorizeStart;
  if (readOnly && authorizeStart) {
    host.environmentTasks.authorizeStart = async (...args) => {
      console.log("SDK_OWNER_CORE_AUTHORIZATION begin");
      try {
        const allowed = await authorizeStart(...args);
        console.log("SDK_OWNER_CORE_AUTHORIZATION", allowed === true ? "allowed" : "refused");
        return allowed;
      } catch (error) {
        console.log("SDK_OWNER_CORE_AUTHORIZATION failed");
        throw error;
      }
    };
  }
  const root = await mkdtemp(join(tmpdir(), "devstack-sdk-owner-"));
  let finish: (() => Promise<void>) | undefined;
  try {
    await db.insert(companies).values({ id: companyId, name: "Disposable SDK owner fixture", issuePrefix: "SDKCI" });
    await db.insert(agents).values({ id: agentId, companyId, name: "Synthetic Codex", adapterType: "paperclip_runner" });
    await db.insert(projects).values({ id: projectId, companyId, name: "Disposable local checkout" });
    await db.insert(heartbeatRuns).values({ id: runId, companyId, agentId, invocationSource: "manual", status: "running" });
    await db.insert(issues).values({ id: issueId, companyId, projectId, title: "Synthetic SDK assignment", ...(readOnly ? { workMode: "planning" as const } : {}),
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
    afterAcquire = true;
    const submitFailure = Promise.withResolvers<never>();
    void submitFailure.promise.catch(() => undefined);
    const reportedStatusFailures = new Set<string>();
    const task = async (operation: PluginEnvironmentTaskOperation, options?: { expectedTaskId?: string }) => {
      try {
        const result = await runtime.task({ companyId, leaseId: lease.id, operation, expectedTaskId: options?.expectedTaskId });
        if (result.kind === "admission_rejected") console.log("SDK_OWNER_TASK submit rejected", result.reason === "account_binding_mismatch" ? "account_binding_mismatch" : "other_admission_rejection");
        if (readOnly && operation.kind === "submit" && result.kind === "accepted") console.log("SDK_OWNER_TASK submit accepted");
        if (readOnly && operation.kind === "connection" && result.kind === "connection") console.log("SDK_OWNER_TASK private_endpoint received");
        return result;
      } catch (error) {
        const category = failureCategory(error) ?? "unexpected";
        const quietStatus = readOnly && operation.kind === "status";
        if (!quietStatus || !reportedStatusFailures.has(category)) {
          console.log("SDK_OWNER_TASK", operation.kind, "failed", category);
          if (quietStatus) reportedStatusFailures.add(category);
        }
        if (readOnly && operation.kind === "submit") submitFailure.reject(error);
        throw error;
      }
    };
    const noteReleaseError = () => console.log("SDK_OWNER_RELEASE refused");
    finish = async () => {
      await stage("fallback_stop", () => task({ kind: "stop" }));
      await stage("fallback_release", async () => {
        const released = await runtime.releaseRunLeases(runId, "released", noteReleaseError);
        if (readOnly) {
          assert.ok(released.some(result => result.lease.id === lease.id), "fallback release did not report the exact lease");
          const [saved] = await db.select({ status: environmentLeases.status }).from(environmentLeases)
            .where(eq(environmentLeases.id, lease.id));
          assert.equal(saved?.status, "released", "fallback release was not confirmed in PostgreSQL");
        }
      });
    };
    console.log("PASS official SDK acquisition");

    const description = await stage("describe", async () => {
      const result = await task({ kind: "describe" });
      assert.ok(result.kind === "description" && result.runner);
      return result;
    });
    const { version, digest } = description.runner;
    if (readOnly) {
      assert.equal(description.taskId, lease.providerLeaseId, "SDK acquisition changed the exact task");
      assert.equal(version, "2026.1207.0");
      const builtDigest = process.env.DEVSTACK_FIXTURE_RUNNER_DIGEST ?? "";
      assert.match(builtDigest, /^sha256:[a-f0-9]{64}$/, "missing digest from the pinned source build");
      assert.equal(digest, builtDigest, "SDK returned a different Runner than the installed build");
    }
    const identity = { runnerInstanceId: randomUUID(), environmentLeaseId: lease.id, runId,
      normalizedSessionId: randomUUID(), turnId: randomUUID(), itemId: randomUUID() };
    const requirements: RunnerProviderLaunchRequirements = {
      schema: "paperclip.runner.launch-requirements.v1", identity, provider: "codex", model: "fixture-only",
      instructions: "Transport-only smoke. No model request.", runtimeContext: null, settings: {},
      approvalPolicy: "never", readOnly, preparedConversation: false, includeCollaborationModeInstructions: false,
    };
    let observedCredentials = 0;
    const owner = createPluginRunnerTaskOwner({ taskId: description.taskId, task, projectIds: [projectId], harness: "codex",
      projectAuthCheckVersion: 1, accountIdentity: selectedAccount, credentialIdentity: "fixture-revision",
      credential, pollMs: 80, async onCredentials(received) {
        // Only report equality. Never print a credential body on failure.
        assert.ok(received.type === "auth-file" && received.provider === "codex" && received.content === credential.content,
          "the selected subscription snapshot did not round-trip");
        observedCredentials++;
      },
    });
    await stage("prepare", async () => {
      const prepared = await owner.driver.prepareLaunch!(requirements);
      if (readOnly) {
        assert.equal(prepared.configurationId, `${description.taskId}:protected-read-only`);
        assert.ok(prepared.provider.kind === "codex" && prepared.provider.externallySandboxed === true
          && prepared.provider.readOnly === true && prepared.provider.collaborationMode === "plan",
        "SDK did not bind the prepared read-only Codex launch");
      }
    });
    const authority = new DurablePrpControlPlane({ stateDirectory: root, identity, expectedRunnerVersion: version,
      expectedRunnerDigest: digest });
    const ingress = await stage("registration", () => owner.registration(authority, runId));
    try {
      await stage("launch", () => {
        owner.launcher({ command: "unused", args: [], cwd: "/", environment: {},
          nativeRunner: { identity, ticket: authority.issueBootstrapTicket(20_000), connection: ingress.connection,
            stateDirectory: root, runnerVersion: version, runnerDigest: digest, maxOutboxBytes: 262144,
            p0ReserveBytes: 65536, maxRuntimeMs: 20_000, lifecyclePolicy: { mode: "per_turn", idleTimeoutMs: null } } });
        ingress.activate();
      });
      await stage("ingress_ready", async () => {
        const ready = ingress.ready();
        if (readOnly) {
          let watchdog: ReturnType<typeof setTimeout> | undefined;
          const deadline = new Promise<never>((_, reject) => {
            // The synthetic bootstrap ticket is valid for 20 s. Leave a
            // short margin and reserve the outer unit budget for exact cleanup.
            watchdog = setTimeout(() => reject(new Error("SDK owner ingress watchdog expired")), 25_000);
          });
          try { await Promise.race([ready, submitFailure.promise, deadline]); }
          finally { clearTimeout(watchdog); }
        } else {
          await ready;
        }
        assert.equal(authority.activeRunnerConnectionCount(), 1);
        const [active] = await db.select().from(environmentLeases).where(eq(environmentLeases.id, lease.id));
        assert.equal(active?.metadata?.runnerTaskStartConsumed, true);
      });
      console.log(readOnly
        ? "PASS Core consumed read-only start and authenticated one pinned Runner over private PRP WSS"
        : "PASS Core consumed start once and authenticated the stock Runner over private PRP WSS");
      // No session.open, model request or external network. Exercise the
      // actual stop, observed drain, SDK credentials hook and complete.
      await stage("settlement", async () => {
        await ingress.checkpoint("settled");
        assert.ok(observedCredentials && owner.isRetired(), "exact Stop and credential settlement were not confirmed");
        if (readOnly) assert.equal(observedCredentials, 1, "expected one synthetic snapshot after confirmed Stop");
        const [stopped] = await db.select().from(environmentLeases).where(eq(environmentLeases.id, lease.id));
        assert.equal(stopped?.metadata?.runnerTaskExecutionStopped, true);
        if (readOnly) {
          assert.equal(stopped?.providerLeaseId, description.taskId, "Stop was recorded against a different task");
          assert.equal(stopped?.metadata?.runnerTaskPreparationStopped, true);
        }
      });
      await stage("release", async () => {
        const released = await runtime.releaseRunLeases(runId, "released", noteReleaseError);
        assert.ok(released.some(result => result.lease.id === lease.id), "release did not report the exact lease");
        if (readOnly) assert.equal(released.length, 1, "release changed more than one lease");
        const [saved] = await db.select({ status: environmentLeases.status }).from(environmentLeases)
          .where(eq(environmentLeases.id, lease.id));
        assert.equal(saved?.status, "released", "PostgreSQL did not record the exact lease as released");
      });
      finish = undefined;
      console.log("PASS exact Stop, synthetic subscription snapshot, complete and release");
    } finally {
      await cleanup("ingress_release", () => ingress.release());
      await cleanup("authority_stop", () => authority.stop());
    }
  } catch (error) {
    console.log("SDK_OWNER_STAGE main failed", failureCategory(error));
    throw error;
  } finally {
    if (finish) await cleanup("fallback", finish);
    await cleanup("fixture_teardown", async () => {
      await stage("worker_shutdown", () => workers.stopAll());
      await stage("host_dispose", () => host.dispose());
      await stage("database_close", () => db.$client.end());
      await stage("postgres_cleanup", () => started.cleanup());
      await stage("fixture_remove", () => rm(root, { recursive: true, force: true }));
    });
  }
  if (cleanupFailed) throw new Error("SDK owner smoke cleanup failed");
}

if (process.argv[2] === "--owner-guard-preflight") await reportOwnerGuard();
else {
  try { await runInstalled(); }
  catch {
    console.error("SDK_OWNER_SMOKE_FAILED");
    process.exitCode = 1;
  }
}
