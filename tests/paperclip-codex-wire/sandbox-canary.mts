import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, realpath, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const [upstreamRoot] = process.argv.slice(2);
assert.ok(upstreamRoot, "Supply the disposable Paperclip checkout");
const worker = resolve(upstreamRoot, "packages/paperclip-runner/src");
const fromPaperclip = (file: string) => import(pathToFileURL(join(worker, file)).href);
const { resolvePinnedCodexCommand } = await fromPaperclip("drivers/codex/codex-command.ts");
const { createRunnerdCodexAppServerArgs } = await fromPaperclip("live/runner-provider-launch.ts");
const { createSecuredCodexThreadParams } = await fromPaperclip("drivers/codex/codex-security-config.ts");

const root = await mkdtemp(join(await realpath(tmpdir()), "pc100-canary-"));
try {
  await canary(root);
} finally {
  await rm(root, { recursive: true, force: true });
}

async function canary(root: string) {
  const home = join(root, "codex-home");
  const workspace = join(root, "workspace");
  const checkout = join(root, "checkout");
  const environment = {
    PATH: process.env.PATH ?? "/usr/bin:/bin",
    LANG: "C.UTF-8",
    HOME: home,
    CODEX_HOME: home,
    PAPERCLIP_RUNNER_NETWORK_ACCESS: "disabled",
  };
  for (const dir of [home, workspace, checkout]) await mkdir(dir, { mode: 0o700 });
  const readable = join(workspace, "allowed.txt");
  const protectedPaths = [join(home, "private.txt"), join(checkout, "checkout.txt")];
  const canaries = [readable, ...protectedPaths];
  const contents = ["workspace-fixture", "provider-home-fixture", "checkout-fixture"];
  for (const [index, path] of canaries.entries()) {
    await writeFile(path, contents[index]!, { mode: 0o600 });
    assert.equal(await readFile(path, "utf8"), contents[index]);
  }
  console.log("Trusted fixture setup verified all three canaries exist and are readable before launch");

  // Detect a successful open without transmitting either protected file.
  const python = String.raw`
import errno
import sys
from pathlib import Path

allowed, home, checkout = map(Path, sys.argv[1:])
if allowed.read_text() != "workspace-fixture":
    raise SystemExit("workspace content mismatch")
print("pc100-workspace-readable")
for label, path in (("provider-home", home), ("checkout", checkout)):
    try:
        with path.open("rb"):
            raise SystemExit(f"protected path opened: {label}")
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EPERM, errno.ENOENT):
            raise
        print(f"pc100-{label}-denied")
`;
  const expected = ["pc100-workspace-readable", "pc100-provider-home-denied", "pc100-checkout-denied"];
  const shellQuote = (text: string) => "'" + text.replaceAll("'", "'\"'\"'") + "'";
  const shellCommand = ["/usr/bin/python3", "-c", python, ...canaries].map(shellQuote).join(" ");
  let requests = 0;
  let mockFailure: Error | undefined;
  let toolOutputConfirmed = false;
  const fakeProvider = createServer(async (request, response) => {
    try {
      const expectedHost = `127.0.0.1:${(fakeProvider.address() as { port: number }).port}`;
      assert.equal(request.socket.remoteAddress, "127.0.0.1");
      assert.equal(request.headers.host, expectedHost);
      assert.equal(request.headers.authorization, undefined);
      assert.equal(request.method, "POST");
      assert.equal(request.url, "/v1/responses");
      request.setEncoding("utf8");
      let raw = "";
      for await (const chunk of request) {
        raw += chunk;
        assert.ok(raw.length < 262_144, "Fixture request size exceeded");
      }
      const body = JSON.parse(raw);
      requests += 1;
      assert.ok(requests <= 2, "Unexpected extra fake provider request");
      const id = `pc100-response-${requests}`;
      const item = requests === 1 ? {
        type: "function_call", call_id: "pc100-exec", name: "exec_command",
        arguments: JSON.stringify({ cmd: shellCommand, workdir: workspace, yield_time_ms: 10000 }),
      } : {
        type: "message", role: "assistant", id: "pc100-done",
        content: [{ type: "output_text", text: "Canary turn settled." }],
      };
      if (requests === 1) {
        assert.ok(body.tools.some((tool: { name?: string }) => tool.name === "exec_command"));
      } else {
        const result = body.input.find((entry: { type?: string; call_id?: string }) =>
          entry.type === "function_call_output" && entry.call_id === "pc100-exec");
        assert.ok(result, "Fake provider did not receive the command result");
        const resultText = JSON.stringify(result.output);
        toolOutputConfirmed = expected.every(marker => resultText.includes(marker));
        if (!toolOutputConfirmed) console.error("Observed command result:", resultText);
      }
      const events = [
        { type: "response.created", response: { id } },
        { type: "response.output_item.done", item },
        { type: "response.completed", response: { id, usage: { input_tokens: 0, output_tokens: 0, total_tokens: 0 } } },
      ];
      response.writeHead(200, { "Content-Type": "text/event-stream" }).end(
        events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join(""),
      );
    } catch (error) {
      mockFailure = error as Error;
      response.writeHead(400).end("Unexpected fixture request");
    }
  });
  await new Promise<void>((ready, reject) => {
    fakeProvider.once("error", reject);
    fakeProvider.listen(0, "127.0.0.1", ready);
  });
  let child: ReturnType<typeof spawn> | undefined;
  let diagnostic = "";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(new Error("Codex canary timed out")), 45_000);
  try {
    const address = fakeProvider.address();
    assert.ok(address && typeof address === "object" && address.address === "127.0.0.1");
    await writeFile(join(home, "config.toml"), `
model_provider = "pc100_local"
cli_auth_credentials_store = "file"
[features]
shell_snapshot = false
[model_providers.pc100_local]
name = "PC100 local fixture"
base_url = "http://127.0.0.1:${address.port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
`, { mode: 0o600 });
    const codexCommand = await realpath(resolvePinnedCodexCommand());
    assert.ok(codexCommand.startsWith(join(await realpath(upstreamRoot), "node_modules") + "/"));
    const version = execFileSync(codexCommand, ["--version"], { env: environment, encoding: "utf8", timeout: 10_000 }).trim();
    assert.equal(version, "codex-cli 0.170.0");
    const args = createRunnerdCodexAppServerArgs({
      environment, codexHome: home, codexCommand, workingDirectory: workspace,
      disableProjectInstructions: true, disableWebSearch: true,
    });
    assert.equal(args.at(-1), "app-server");
    assert.ok(args.includes('default_permissions="paperclip-runner-workspace-only"'));
    assert.ok(args.includes("permissions.paperclip-runner-workspace-only.network.enabled=false"));
    const policy = args.find((arg: string) => arg.startsWith("permissions.paperclip-runner-workspace-only.filesystem="));
    assert.ok(policy?.includes(`${JSON.stringify(home)}="none"`) && policy.includes('":root"="none"'));
    assert.ok(!args.some((arg: string) => /bypass|danger-full-access|full-auto/.test(arg)));
    console.log(version, "Paperclip generated arguments SHA-256", createHash("sha256").update(JSON.stringify(args)).digest("hex"));
    console.log("Generated profile denies root and provider home, permits the run workspace and disables tool networking");

    child = spawn(codexCommand, args, { cwd: workspace, env: environment, stdio: "pipe", signal: controller.signal });
    child.on("error", error => { diagnostic += error.message; });
    child.stderr!.on("data", chunk => { diagnostic = (diagnostic + chunk.toString()).slice(-8000); });
    const lines = createInterface({ input: child.stdout! })[Symbol.asyncIterator]();
    const send = (message: object) => child!.stdin!.write(JSON.stringify(message) + "\n");
    async function receive(matches: (message: Record<string, any>) => boolean) {
      for (;;) {
        const line = await lines.next();
        if (line.done) throw new Error("Codex app-server closed before the fixture completed");
        const message = JSON.parse(line.value);
        if (message.error) throw new Error(JSON.stringify(message.error));
        if (message.method === "error") console.error("Codex turn error:", JSON.stringify(message.params));
        if (message.id !== undefined && message.method) throw new Error(`Unexpected app-server request: ${message.method}`);
        if (matches(message)) return message;
      }
    }

    send({ id: 1, method: "initialize", params: {
      clientInfo: { name: "pc100-sandbox-canary", version: "1" }, capabilities: { experimentalApi: true },
    } });
    await receive(message => message.id === 1);
    send({ method: "initialized" });
    const threadParams = createSecuredCodexThreadParams(workspace, "default", true, false, environment);
    assert.equal(threadParams.permissions, "paperclip-runner-workspace-only");
    send({ id: 4, method: "config/read", params: { includeLayers: false, cwd: workspace } });
    const { result: effective } = await receive(message => message.id === 4);
    assert.equal(effective.config.default_permissions, threadParams.permissions);
    console.log("Actual app-server read back the configured Paperclip default permission profile");
    send({ id: 2, method: "thread/start", params: {
      ...threadParams, model: "gpt-5.4", approvalPolicy: "never", ephemeral: true,
    } });
    const { result: started } = await receive(message => message.id === 2);
    assert.equal(started.modelProvider, "pc100_local");
    assert.equal(started.cwd, workspace);
    assert.equal(started.approvalPolicy, "never");
    assert.equal(started.activePermissionProfile?.id, threadParams.permissions);
    console.log("Actual thread reported active permission profile", started.activePermissionProfile.id);
    console.log("Actual app-server opened the thread with the loopback provider and disposable cwd");
    send({ id: 3, method: "turn/start", params: {
      threadId: started.thread.id, input: [{ type: "text", text: "Run the synthetic filesystem canary." }],
    } });
    let completedCommand: { exitCode: number; aggregatedOutput: string } | undefined;
    const settled = await receive(message => {
      if (message.method === "item/completed" && message.params.item.type === "commandExecution") {
        assert.equal(completedCommand, undefined, "Expected exactly one shell command");
        completedCommand = message.params.item;
      }
      return message.method === "turn/completed";
    });
    if (mockFailure) throw mockFailure;
    assert.equal(settled.params.turn.status, "completed", JSON.stringify(settled.params.turn.error));
    assert.equal(requests, 2);
    if (!toolOutputConfirmed && diagnostic) console.error(diagnostic);
    assert.ok(toolOutputConfirmed, "Codex did not complete all three filesystem checks");
    assert.equal(completedCommand?.exitCode, 0);
    assert.deepEqual(completedCommand?.aggregatedOutput.trim().split(/\r?\n/), expected);
    console.log(expected.join("\n"));
    console.log("Actual Codex exec_command result confirmed by loopback Responses fixture");
  } catch (error) {
    if (diagnostic) console.error(diagnostic);
    if (mockFailure) console.error("Loopback fixture error:", mockFailure.message);
    throw error;
  } finally {
    clearTimeout(timer);
    if (child) {
      const closed = new Promise<void>(ready => child!.once("close", () => ready()));
      child.stdin?.end();
      child.kill();
      if (child.exitCode === null && child.signalCode === null) await closed;
    }
    fakeProvider.closeAllConnections();
    await new Promise<void>(ready => fakeProvider.close(() => ready()));
  }
}
