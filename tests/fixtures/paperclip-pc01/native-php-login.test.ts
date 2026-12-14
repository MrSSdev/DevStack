import { spawn, type ChildProcessByStdio } from "node:child_process";
import type { Readable, Writable } from "node:stream";
import { createHash, randomUUID } from "node:crypto";
import { readFileSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { createConnection, createServer as createUnixServer } from "node:net";
import { createInterface } from "node:readline";
import { once } from "node:events";
import { setTimeout as delay } from "node:timers/promises";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, it, vi } from "vitest";
import { OwnerChannel } from "../../../plugins/sandbox-providers/devstack-native/src/owner-channel.js";
import { connectRunnerPrpIngress } from "../../../../server/src/realtime/runner-prp-outbound.js";
import { NativeSessionCloseUnrecoverableError } from "../contracts/native-session-backend.js";
import { waitForProcess, type RunnerProcessHandle } from "../control-plane/durable-prp-control-plane.js";
import { createCapabilityRunnerdCodexTransport } from "./runnerd-codex-transport.js";

const root = "/run/devstack-native-php-ci";
const executable = join(root, "paperclip-runnerd");
const code = 'if (getenv("PATH") !== "/usr/bin:/bin" '
  + '|| getenv("PHP_INI_SCAN_DIR") !== "/etc/php/devstack-cli" || PHP_BINARY === "" '
  + '|| !is_executable(PHP_BINARY) || realpath(PHP_BINARY) !== realpath("/usr/bin/php") '
  + '|| !str_contains(php_ini_scanned_files() ?: "", "/etc/php/devstack-cli/") || !function_exists("iconv") '
  + '|| getenv("DEVSTACK_TEST_UNRELATED") !== false || getenv("OPENAI_API_KEY") !== false '
  + '|| getenv("CODEX_API_KEY") !== false) { exit(17); } '
  + '$limits = posix_getrlimit(); if (($limits["soft filesize"] ?? null) !== 1073741824 '
  + '|| ($limits["hard filesize"] ?? null) !== 1073741824) { exit(18); } echo "php-runtime-ok\n";';
const probe = "shopt -q login_shell && php -r '" + code + "'";
const setting = "config/devstack_native_fixture.php";
const phpSteps = [
  probe + ' && git_status=$(git status --porcelain --untracked-files=no) && test -z "$git_status"'
    + " && printf '%s%s\\n' 'native-command-' 'stderr-ok' >&2",
  probe + ` && printf '%s\\n' "<?php return ['label' => 'native-edited'];" > ${setting}`
    + ` && git_status=$(git status --porcelain --untracked-files=no) && test "$git_status" = ' M ${setting}'`
    + ` && git diff --no-ext-diff -- ${setting}`
    + " && php artisan test --filter=test_exec_server_php_runtime --no-ansi",
];

function wedgeProcessOwner(
  completion: RunnerProcessHandle["completion"], canStop: () => boolean,
  signalOwner: () => void, isExitConfirmed: () => boolean,
) {
  let dispatched = false;
  const stop = () => {
    if (dispatched) return true;
    if (!canStop()) return false;
    dispatched = true;
    signalOwner();
    return true;
  };
  const handle: RunnerProcessHandle = {
    // The local systemd-run client reports the owner receipt. Like the stock
    // plugin launcher, route kill to the owner, never to the local client PID.
    child: { get exitCode() { return isExitConfirmed() ? 0 : null; }, kill: stop },
    completion, isExitConfirmed, restart: null,
  };
  return { handle, stop, get dispatched() { return dispatched; } };
}

it("routes a wedge close deadline through one scoped owner stop without killing the receipt client", async () => {
  const exit = Promise.withResolvers<Awaited<RunnerProcessHandle["completion"]>>();
  const rawClient = { exitCode: null, kill: vi.fn(() => true) };
  await expect(waitForProcess({ child: rawClient, completion: exit.promise }, 0))
    .rejects.toThrow("Durable recovery runner timed out");
  expect(rawClient.kill).toHaveBeenCalledExactlyOnceWith("SIGKILL");
  rawClient.kill.mockClear();
  let prpFailed = false;
  let confirmed = false;
  const request = vi.fn();
  const owner = wedgeProcessOwner(exit.promise, () => prpFailed, request, () => confirmed);
  expect(owner.handle.child.kill("SIGKILL")).toBe(false);
  expect(request).not.toHaveBeenCalled();
  prpFailed = true;
  // Stock close can run this timeout before its checkpoint callback.
  await expect(waitForProcess(owner.handle, 0)).rejects.toThrow("Durable recovery runner timed out");
  expect(rawClient.kill).not.toHaveBeenCalled();
  expect(owner.handle.child.exitCode).toBeNull();
  expect(owner.stop()).toBe(true); // The checkpoint must not send a second Stop.
  expect(request).toHaveBeenCalledOnce();
  confirmed = true;
  exit.resolve({ code: 0, signal: null, stdout: "", stderr: "" });
  await expect(waitForProcess(owner.handle)).resolves.toMatchObject({ code: 0, signal: null });
});

type Scenario = "fixture" | "mariadb" | "runner-kill" | "runner-wedge" | "mapped" | "mapped-next";
const newAssignment = () => ({ companyId: randomUUID(), environmentId: randomUUID(),
  agentId: randomUUID(), projectId: randomUUID() });

// The synthetic model sees fixed stage results only. Keep the actual exit
// status even when a package manager writes paths or URLs on stderr.
const checkCommand = (command: string, marker: string) =>
  "set -o pipefail; ( " + command + " ) 2>&1 | sed -nE 's/.*(" +
  "EACCES|EPERM|ENOENT|ENOTFOUND|EAI_AGAIN|ERR_INVALID_ARG_TYPE|EINTEGRITY|ENOSPC|EUSAGE|EAGAIN|ECONNRESET|" +
  "ETIMEDOUT|ERR_MODULE_NOT_FOUND|Cannot find native binding|Cannot find module|Invalid comparator|Unsupported engine|" +
  "Permission denied|certificate verify failed|unable to get local issuer certificate|self[- ]signed certificate|" +
  "Invalid URL|command not found|Could not resolve host|Failed to download|Failed to extract|curl error [0-9]{1,3}|" +
  "HTTP\\/[0-9.]+ [45][0-9]{2}|SQLSTATE\\[[A-Z0-9]{5}\\]).*/\\1/p' | sort -u && echo " + marker;

const runNative = async (kind: Scenario, assignment = newAssignment()) => {
    const home = join(root, kind, "private");
    const steps = kind === "fixture" ? phpSteps : kind === "mariadb" ? [
      'test "$DEVSTACK_PROJECT_DOMAIN" = native-db-workspace.test && test -r "$COMPOSER_CAFILE"'
        + ' && test -r "$npm_config_cafile" && test -d /opt/devstack-tools/bin'
        + ' && test "$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 -X POST https://registry.npmjs.org/)" = 403'
        + ' && echo package-policy-ok',
      checkCommand('mkdir package-check && cd package-check && composer require psr/log:3.0.2 --prefer-dist'
        + ' --no-interaction --no-plugins --no-scripts', 'downloaded')
        + ' && test -f package-check/vendor/psr/log/src/LoggerInterface.php && echo composer-ok',
      // A clean install removes Laravel's downloaded Bunny cache. Keep the
      // same font and weights, resolving them through the public npm grant.
      checkCommand('npm install --save-dev --save-exact --no-audit --no-fund @fontsource/instrument-sans@5.3.1',
        'font-package-ok'),
      checkCommand('npm ci --no-audit --no-fund', 'npm-ci-ok'),
      checkCommand(`test -f node_modules/@fontsource/instrument-sans/400.css &&
        grep -Fq "bunny('Instrument Sans'" vite.config.js &&
        ! getent hosts fonts.bunny.net &&
        sed -i "s/{ bunny }/{ fontsource }/;s/bunny('Instrument Sans'/fontsource('Instrument Sans'/" vite.config.js &&
        npm run build`, 'built')
        + ' && test -s public/build/manifest.json && test -n "$(find public/build -name \'*.woff2\' -size +0c -print -quit)"'
        + ' && echo vite-build-ok',
      checkCommand('php artisan migrate --no-interaction --force', 'migration-ok'),
      checkCommand('php native-db-test.php', 'native-db-ok'),
      "if bash native-ui/check.sh >/dev/null 2>&1; then echo native-browser-mail-ok; else "
        + "grep -Ex 'browser|inbox|form|styles|websocket|hmr|css|responsive|submit|delivery|message|verification' /tmp/native-ui-stage 2>/dev/null; exit 1; fi",
    ] : ["cat native-mapping-proof.txt"];
    if (kind === "mariadb") {
      // Sample only the private tmpfs inside the existing command, never the host's /tmp.
      steps.forEach((command, index) => {
        steps[index] = command + " && stat -f -c 'tmp-blocks %S %b %f' /tmp";
      });
    }
    const workspace = await mkdtemp(join(tmpdir(), "native-runner-controller-"));
    const identity = {
      runnerInstanceId: randomUUID(), environmentLeaseId: randomUUID(), runId: randomUUID(),
      normalizedSessionId: randomUUID(), turnId: randomUUID(), itemId: randomUUID(),
    };
    // A real image tool call on the same executor, with a local synthetic model endpoint.
    const expectedCalls = steps.length + Number(kind === "mariadb");
    let step = 0;
    const observed = new Set<number>();
    let finished!: () => void;
    let fail!: (error: unknown) => void;
    const toolsExecuted = new Promise<void>((resolve, reject) => { finished = resolve; fail = reject; });
    void toolsExecuted.catch(() => undefined);
    const model = createServer(async (req, res) => {
      try {
        if (req.method === "GET" && req.url === "/v1/models") {
          res.setHeader("Content-Type", "application/json");
          res.end('{"models":[]}');
          return;
        }
        expect(req.method).toBe("POST");
        expect(req.url?.split("?")[0]).toBe("/v1/responses");
        expect(req.headers.authorization).toBeUndefined();
        let body = "";
        for await (const chunk of req) {
          body += chunk;
          if (body.length > 256_000) throw new Error("Unexpected local model request size");
        }
        const message = JSON.parse(body);
        if (step > steps.length) {
          const output = message.input.find((item: Record<string, unknown>) =>
            item.type === "function_call_output" && item.call_id === "installed-native-image")?.output;
          if (!Array.isArray(output) || output.length !== 1 || output[0]?.type !== "input_image"
              || !output[0].image_url?.startsWith("data:image/png;base64,")) {
            throw new Error("Missing native viewport image");
          }
          const image = Buffer.from(output[0].image_url.split(",")[1], "base64");
          expect(image.readUInt32BE(16)).toBe(360);
          expect(image.readUInt32BE(20)).toBe(640);
          observed.add(step - 1);
        } else if (step > 0) {
          const previous = message.input.find((item: Record<string, unknown>) =>
            item.type === "function_call_output" && item.call_id === `installed-native-${step - 1}`);
          const stage = kind === "mariadb" ? ["package-policy-ok", "composer-ok", "font-package-ok", "npm-ci-ok",
            "vite-build-ok", "migration-ok", "native-db-ok", "native-browser-mail-ok"][step - 1] : undefined;
          expect(previous?.output, stage).toContain("Process exited with code 0");
          expect(typeof previous?.output).toBe("string");
          const output = String(previous?.output).replace(/\x1b\[[0-9;]*m/g, "");
          if (kind === "mariadb") {
            expect(output.split(/\r?\n/)).toContain(stage);
            const tmp = /^tmp-blocks (\d+) (\d+) (\d+)$/m.exec(output);
            if (!tmp) throw new Error("Missing session tmpfs sample");
            const total = Number(tmp[1]) * Number(tmp[2]);
            const used = total - Number(tmp[1]) * Number(tmp[3]);
            expect(total).toBe(1024 ** 3);
            expect(used).toBeGreaterThanOrEqual(0);
            expect(used).toBeLessThanOrEqual(total);
            console.info(`Native ${stage} tmp_used_bytes=${used} tmp_bytes=${total}`);
          } else if (kind !== "fixture") {
            expect(output.split(/\r?\n/)).toContain("native-mapped-workspace-only");
          } else {
            expect(output).toContain("php-runtime-ok");
          }
          if (kind === "fixture" && step === 1) expect(output.split(/\r?\n/)).toContain("native-command-stderr-ok");
          if (kind === "fixture" && step === 2) {
            expect(output.split(/\r?\n/)).toContain("+<?php return ['label' => 'native-edited'];");
            // Artisan runs Pest non-interactively in this fixture. Require
            // exactly one real machine report, not prose echoed by a tool.
            const reports = output.split(/\r?\n/).map(line => line.trim()).filter(line => line.startsWith("{"));
            expect(reports).toHaveLength(1);
            const summary: unknown = JSON.parse(reports[0]!);
            expect(summary).toEqual({ tool: "pest", result: "passed", tests: 1, passed: 1, assertions: 12,
              duration_ms: expect.any(Number) });
          }
          expect(observed.has(step - 1)).toBe(false);
          observed.add(step - 1);
        }
        if (step === expectedCalls) {
          // Keep the real turn active until its exact reservation is stopped.
          finished();
          return;
        }
        const command = steps[step]!;
        const response = { id: `installed-native-response-${step}` };
        const item = step === steps.length ? {
          type: "function_call", name: "view_image", call_id: "installed-native-image",
          arguments: JSON.stringify({ path: "/tmp/native-mobile.png" }),
        } : {
          type: "function_call", name: "exec_command", call_id: `installed-native-${step}`,
          arguments: JSON.stringify({ cmd: command, workdir: "/workspace", login: true,
            ...(kind === "mariadb" ? { yield_time_ms: 30000 } : {}) }),
        };
        step += 1;
        const events = [
          { type: "response.created", response },
          { type: "response.output_item.done", item },
          { type: "response.completed", response: { ...response, usage: {
            input_tokens: 0, input_tokens_details: null, output_tokens: 0,
            output_tokens_details: null, total_tokens: 0,
          } } },
        ];
        res.setHeader("Content-Type", "text/event-stream");
        res.end(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(""));
      } catch (error) {
        fail(error);
        res.destroy();
      }
    });
    model.listen(0, "127.0.0.1");
    await once(model, "listening");
    const origin = model.address();
    if (!origin || typeof origin === "string") throw new Error("No local model socket");

    let owner: ChildProcessByStdio<Writable, Readable, null> | undefined;
    let ownerDone: Promise<{ code: number | null; signal: NodeJS.Signals | null; stdout: string; stderr: string }> | undefined;
    let settled = false;
    let mappingFenced = false;
    let markStaleStop!: () => void;
    const staleStopObserved = new Promise<void>(resolve => { markStaleStop = resolve; });
    let runnerFault: string | undefined;
    const wedge = kind === "runner-wedge";
    const listenPath = `/api/runner/v1/connect/${identity.runId}`;
    let markListenerReady!: () => void;
    const listenerReady = new Promise<void>(resolve => { markListenerReady = resolve; });
    let prpFailure = false;
    let wedgeOwner: ReturnType<typeof wedgeProcessOwner> | undefined;
    let checkpointUnsettled = false;
    let ownerExitedCleanly = false;
    let expectedCloseFailureConfirmed = false;
    const ownerUnit = `devstack-paperclip-native@ci-${identity.runId}.service`;
    const digest = "sha256:" + createHash("sha256").update(readFileSync(executable)).digest("hex");
    const { projectId, ...binding } = assignment;
    const scope = { ...binding, issueId: randomUUID(), runId: identity.runId };
    const placement = { configurationId: "native-login-fixture", home, codexHome: join(home, "codex"),
      state: join(home, "runner"), cwd: "/workspace", command: "/opt/devstack-pc01-codex/codex" };
    const { bound, prepared } = await (async () => {
      // Supply only synthetic placement metadata over an actual private Unix
      // socket. OwnerChannel and BoundTask still execute the production RPC
      // and provider-argument paths without bypassing the channel fence.
      const channel = new OwnerChannel();
      const listener = createUnixServer();
      const path = join(workspace, "placement.sock");
      listener.listen(path);
      let peer: ReturnType<typeof createConnection> | undefined;
      try {
        await once(listener, "listening");
        const accepted = once(listener, "connection");
        const client = createConnection(path);
        try {
          const [[socket]] = await Promise.all([
            accepted as Promise<[ReturnType<typeof createConnection>]>, once(client, "connect"),
          ]);
          peer = socket;
          channel.attach(client);
        } catch (error) {
          client.destroy();
          throw error;
        }
        const metadata = createInterface({ input: peer });
        const calls: string[] = [];
        metadata.on("line", line => {
          const { id, op, params } = JSON.parse(line);
          try {
            calls.push(op);
            let result;
            if (op === "acquire") {
              expect(params).toEqual({ scope, creationId: identity.normalizedSessionId, expiresAt: null });
              result = { taskId: identity.normalizedSessionId, expiresAt: kind === "fixture" ? Date.now() + 240_000 : null,
                runner: { version: "0.0.0-devstack-ci", digest } };
            } else if (op === "prepare") {
              expect(params).toEqual({ taskId: identity.normalizedSessionId, projectId, identity,
                accountIdentity: "fixture-no-credential", readOnly: false });
              result = placement;
            } else {
              throw new Error("Unexpected test owner request");
            }
            peer?.write(JSON.stringify({ id, result }) + "\n");
          } catch (error) {
            fail(error);
            peer?.write(JSON.stringify({ id, error: "Unexpected fixture metadata request" }) + "\n");
          }
        });
        const bound = await channel.acquire(scope, identity.normalizedSessionId, null);
        const prepared = await bound.prepare(projectId, {
          schema: "paperclip.runner.launch-requirements.v1", identity, provider: "codex",
          model: "gpt-5.4", instructions: "", runtimeContext: null, settings: { disableCodexWebSearch: true },
          approvalPolicy: "never", readOnly: false, preparedConversation: false,
          includeCollaborationModeInstructions: false,
        }, "fixture-no-credential");
        expect(calls).toEqual(["acquire", "prepare"]);
        return { bound, prepared };
      } finally {
        channel.close();
        peer?.destroy();
        if (listener.listening) await new Promise<void>((resolve, reject) =>
          listener.close(error => error ? reject(error) : resolve()));
      }
    })().catch(async error => {
      model.closeAllConnections();
      model.close();
      await rm(workspace, { recursive: true, force: true });
      throw error;
    });
    const providerArgs = prepared.provider.args;
    if (!Array.isArray(providerArgs) || providerArgs.some(arg => typeof arg !== "string")) {
      throw new Error("No prepared Codex arguments");
    }
    const bundle = createCapabilityRunnerdCodexTransport({
      provider: "codex",
      runnerBinary: executable,
      runnerArtifact: { version: "0.0.0-devstack-ci", digest },
      prpIdentity: identity,
      codexCommand: placement.command,
      codexArgs: providerArgs,
      stateDirectory: workspace,
      runnerFilesystemRoot: home,
      runnerStateDirectory: join(home, "runner"),
      lifecyclePolicy: { mode: "per_turn", idleTimeoutMs: null },
      homeMode: "preconfigured",
      environment: { HOME: home, CODEX_HOME: placement.codexHome, PAPERCLIP_RUNNER_HOME_MODE: "preconfigured" },
      externallySandboxed: true,
      ...(wedge ? { controlPlaneRegistration: async authority => {
        const endpoint: Parameters<typeof connectRunnerPrpIngress>[0]["endpoint"] = { kind: "authenticated_websocket",
          websocketUrl: `wss://devstack.test${listenPath}`, generation: randomUUID(), secretHeaders: [],
          refresh: async () => endpoint, close: async () => {} };
        let ingress: ReturnType<typeof connectRunnerPrpIngress> | undefined;
        return {
          connection: { mode: "listen" as const, listenAddress: "127.0.0.1", listenPort: 43127, listenPath },
          startupFailureCode: "runner_ingress_unavailable" as const,
          activate: async () => {
            await listenerReady;
            ingress = connectRunnerPrpIngress({ authority, endpoint,
              livenessIntervalMs: 2_000, livenessTimeoutMs: 8_000, recoveryGraceMs: 5_000 });
          },
          ready: async () => { await ingress!.ready; },
          get failure() { return ingress?.failure; },
          checkpoint: async (settlement: "settled" | "unsettled") => {
            // Fixture adapter for the controller's existing cleanup checkpoint.
            // Nothing sends Stop on the fault-injection command or on silence.
            expect(settlement).toBe("unsettled");
            expect(prpFailure && runnerFault === kind && !checkpointUnsettled).toBe(true);
            checkpointUnsettled = true;
            expect(wedgeOwner!.stop()).toBe(true);
            expect(await ownerDone, "protected owner receipt client termination")
              .toMatchObject({ code: 0, signal: null });
            expect(settled).toBe(true);
          },
          release: async () => { await ingress?.close(); },
        };
      } } : {}),
      runnerProcessLauncher: spec => {
        const connection = spec.nativeRunner?.connection;
        if (owner || spec.command !== executable || !spec.nativeRunner ||
            (wedge ? connection?.mode !== "listen" || connection.listenPath !== listenPath : connection?.mode !== "connect")) {
          throw new Error("Expected a single local native Runner launch");
        }
        const launcher = ["/usr/bin/python3", "-I", "-S", join(root, "owner.py"), kind];
        const managedUnit = kind !== "fixture" ? [
          "/usr/bin/systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--service-type=exec",
          `--unit=${ownerUnit}`,
          String.raw`--slice=system-devstack\x2dpaperclip\x2dnative.slice`,
          "--property=KillMode=control-group", "--property=SendSIGKILL=yes", "--property=Restart=no",
          "--property=LimitCORE=0", "--property=NotifyAccess=main", "--property=WatchdogSec=60s",
          "--property=WatchdogSignal=SIGKILL", "--property=TimeoutStopSec=15s",
          "--property=BindsTo=devstackd.service", "--property=After=devstackd.service",
        ] : [];
        const child = spawn("sudo", ["-n", ...managedUnit, ...launcher], { stdio: ["pipe", "pipe", "inherit"] });
        owner = child;
        const receipt = createInterface({ input: child.stdout });
        receipt.on("line", line => {
          const event = JSON.parse(line);
          if (event.kind === "settled" && event.runId === identity.runId) settled = true;
          if (event.kind === "stale-stop-observed" && event.runId === identity.runId) markStaleStop();
          if (event.kind === "mapping-fenced") mappingFenced = true;
          if (event.kind === "runner-fault-observed") runnerFault = event.fault;
          if (event.kind === "ingress-ready") markListenerReady();
        });
        ownerDone = new Promise((resolve, reject) => {
          child.once("error", reject);
          child.once("close", (code, signal) => {
            ownerExitedCleanly = code === 0 && signal === null;
            resolve({ code, signal, stdout: "", stderr: "" });
            if (code !== 0) fail(new Error("Installed Runner owner failed"));
          });
        });
        child.stdin.write(JSON.stringify({
          identity: spec.nativeRunner.identity, ticket: spec.nativeRunner.ticket,
          connectUrl: connection?.mode === "connect" ? connection.connectUrl : null,
          runnerVersion: spec.nativeRunner.runnerVersion,
          originPort: origin.port, leaseExpiresAt: bound.expiresAt, scope: { ...scope, projectId },
        }) + "\n");
        if (wedge) {
          wedgeOwner = wedgeProcessOwner(ownerDone, () => prpFailure && runnerFault === kind,
            () => child.stdin.end("ingress-failed\n"), () => ownerExitedCleanly && settled);
          return wedgeOwner.handle;
        }
        return { child, completion: ownerDone, restart: null };
      },
    });

    try {
      await bundle.transport.request("thread/start", { cwd: "/workspace", dynamicTools: [], model: "gpt-5.4" });
      const turn = bundle.transport.request("turn/start", {
        input: [{ type: "text", text: kind === "fixture" || kind === "mariadb" ? "Run the local PHP and Laravel checks." : "Read the mapped workspace marker." }],
      });
      await Promise.race([toolsExecuted, turn.then(() => toolsExecuted)]);
      expect(step).toBe(expectedCalls);
      expect([...observed]).toEqual(Array.from({ length: expectedCalls }, (_, index) => index));
      if (wedge) {
        // A quiet real Runner survives more than one silence window without
        // tool output. Its stock pong/PRP activity keeps the ingress alive.
        const failedAndRetired = (async () => {
          try {
            for await (const _notification of bundle.transport.notifications()) { /* drain the controller queue */ }
            throw new Error("PRP notifications ended without native ingress failure");
          } catch (error) {
            expect(error).toMatchObject({ code: "runner_ingress_unavailable" });
            expect(runnerFault).toBe(kind);
            prpFailure = true;
            // Physical drain cannot invent a suspension ACK or a successful turn.
            await expect(bundle.transport.close()).rejects.toBeInstanceOf(NativeSessionCloseUnrecoverableError);
            expectedCloseFailureConfirmed = true;
          }
        })();
        void failedAndRetired.catch(() => undefined);
        await Promise.race([delay(10_000), failedAndRetired]);
        expect(owner?.exitCode).toBe(null);
        expect(prpFailure || wedgeOwner?.dispatched || settled).toBe(false);
        owner!.stdin.write(kind + "\n");
        await failedAndRetired;
        expect(prpFailure && wedgeOwner?.dispatched && checkpointUnsettled).toBe(true);
        // The helper already proved exact Runner exit and executor cgroup
        // cleanup. The returned systemd-run and kernel group witness the owner.
        const ownerGroup = join(String.raw`/sys/fs/cgroup/system.slice/system-devstack\x2dpaperclip\x2dnative.slice`, ownerUnit);
        try {
          expect(readFileSync(join(ownerGroup, "cgroup.events"), "utf8").split("\n")).toContain("populated 0");
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code !== "ENOENT" || statSync(ownerGroup, { throwIfNoEntry: false })) throw error;
        }
      } else {
        if (kind === "mapped-next") {
          owner!.stdin.write("check-stale\n");
          await Promise.race([
            staleStopObserved,
            ownerDone!.then(() => { throw new Error("Owner exited without the exact stale Stop receipt"); }),
            delay(10_000).then(() => { throw new Error("No exact stale Stop receipt"); }),
          ]);
        }
        owner?.stdin?.end(kind === "runner-kill" ? kind + "\n" :
          kind === "mariadb" ? "withdraw-mail\n" : "stop\n");
      }
      expect(await ownerDone, "protected owner receipt client termination").toMatchObject({ code: 0, signal: null });
      expect(settled).toBe(true);
      if (kind === "fixture") {
        console.info("PASS two native login-shell calls, command stderr, Git status/diff, PHP runtime, real Artisan child, SQLite and >64 KiB Blade compile (1 test / 12 assertions), exact settlement");
        console.info("PASS stock Runner budget above 120 s and exact early Stop with drained executor");
      } else if (kind === "mariadb") {
        console.info("PASS three viewports, full page and element, stock view_image delivered the 360x640 PNG to the synthetic model");
        console.info("PASS stock Runner, public Composer/npm, Vite build/HMR, sandboxed browser and private Mailpit link, Laravel migration and MariaDB socket write/read, exact Stop and service withdrawal");
        console.info("PASS active private Mailpit withdrawal, exact revoked receipt and drained executor and browser");
      } else if (wedge) {
        console.info("PASS quiet stock Runner survived; native PRP detected SIGSTOP, the checkpoint stayed unsettled, and the owner confirmed physical drain");
      } else if (kind === "runner-kill") {
        expect(runnerFault).toBe(kind);
        console.info(`PASS ${kind} after authenticated PRP: exact Stop drained and settled the original execution`);
      } else if (kind === "mapped-next") {
        expect(mappingFenced).toBe(true);
        console.info("PASS uncapped stock Runner read in the exact mapped ordinary checkout; exact early Stop, settlement, cgroup drain and remap deny confirmed");
      }
      return { runId: identity.runId, taskId: identity.normalizedSessionId,
        leaseId: identity.environmentLeaseId, runnerId: identity.runnerInstanceId, issueId: scope.issueId, home };
    } finally {
      owner?.stdin?.end();
      model.closeAllConnections();
      model.close();
      await ownerDone?.catch(() => undefined);
      if (!expectedCloseFailureConfirmed) await bundle.transport.close().catch(() => undefined);
      await rm(workspace, { recursive: true, force: true });
    }
};

it.runIf(process.env.DEVSTACK_INSTALLED_NATIVE_CI === "1").each(["fixture", "mariadb", "runner-kill", "runner-wedge"] as const)(
  "runs the installed native Codex path and settles (%s)", async kind => { await runNative(kind); }, 90_000);

it.runIf(process.env.DEVSTACK_INSTALLED_NATIVE_CI === "1")(
  "reuses the established mapped project grant across two distinct agents and installed Runner tasks", async () => {
    const assignment = newAssignment();
    const first = await runNative("mapped", assignment);
    const second = await runNative("mapped-next", { ...assignment, agentId: randomUUID() });
    for (const key of ["runId", "taskId", "leaseId", "runnerId", "issueId", "home"] as const) {
      expect(first[key]).not.toBe(second[key]);
    }
    console.info("PASS two mapped stock Runner tasks on one unchanged grant; historical Stop left the live successor and its lease intact; both exact settlements");
  }, 160_000);
