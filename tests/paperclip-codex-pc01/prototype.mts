import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { mkdir, mkdtemp, readFile, readdir, readlink, realpath, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';

const [paperclipPath, devstackPath, runnerDigest] = process.argv.slice(2);
assert.ok(paperclipPath && devstackPath && /^[a-f0-9]{64}$/.test(runnerDigest));
const paperclip = await realpath(paperclipPath);
const devstack = await realpath(devstackPath);
const python = '/usr/bin/python3';
const admission = fileURLToPath(new URL('./admission.py', import.meta.url));
const runtime = join(paperclip, 'packages/paperclip-runner');
const load = (path: string) => import(pathToFileURL(join(runtime, 'src', path)).href);
const { createRunnerdCodexTransport } = await load('live/runnerd-codex-transport.ts');
const { resolvePinnedCodexCommand } = await load('drivers/codex/codex-command.ts');
const root = await mkdtemp(join(await realpath(tmpdir()), 'pc100-pc01-'));
try {
  await main();
} finally {
  await rm(root, { recursive: true, force: true });
}

async function main() {
  const environment = {
    PATH: process.env.PATH ?? '/usr/bin:/bin', LANG: 'C.UTF-8', HOME: join(root, 'home'),
    CODEX_HOME: join(root, 'home', '.codex'), PAPERCLIP_RUNNER_HOME_MODE: 'preconfigured',
    PAPERCLIP_RUNNER_NETWORK_ACCESS: 'disabled', PYTHONDONTWRITEBYTECODE: '1',
  };
  const workspace = join(root, 'empty');
  const checkout = join(root, 'checkout');
  const projectFile = join(checkout, 'fixture.txt');
  for (const dir of [workspace, checkout, environment.CODEX_HOME]) await mkdir(dir, { recursive: true, mode: 0o700 });
  await writeFile(projectFile, 'before', { mode: 0o600 });
  const credentialsCanary = 'pc100-inert-private-canary';
  await writeFile(join(environment.CODEX_HOME, 'fixture-private.txt'), credentialsCanary, { mode: 0o600 });
  assert.deepEqual(await readdir(workspace), []);

  const runId = randomUUID();
  const runAdmission = (input?: string) => execFileSync(python, ['-B', '-I', admission, devstack, runId, ...(input ? ['call'] : [])], {
    encoding: 'utf8', env: { LANG: 'C.UTF-8' }, input, timeout: 5000,
  }).trim();
  console.log(runAdmission());
  const sequence = [
    { name: 'project_read', args: { path: 'fixture.txt' }, outcome: 'pc01-no-native-tool-admission' },
    { name: 'project_write', args: { path: 'fixture.txt', content: 'after' }, outcome: 'pc01-no-native-tool-admission' },
    { name: 'project_test', args: { filter: 'Smoke' }, outcome: 'pc01-no-native-tool-admission' },
    { name: 'project_read', args: { path: '../outside.txt' }, outcome: 'pc01-outside-path-denied' },
  ];
  const tools = sequence.slice(0, 3).map(step => ({
    name: step.name, description: `Fixture operation ${step.name}`, inputSchema: {
      type: 'object', properties: Object.fromEntries(Object.keys(step.args).map(key => [key, { type: 'string' }])),
      required: Object.keys(step.args), additionalProperties: false,
    },
  }));
  let requests = 0;
  let providerFailure: unknown;
  const provider = createServer(async (request, response) => {
    try {
      assert.equal(request.socket.remoteAddress, '127.0.0.1');
      assert.equal(request.headers.host, `127.0.0.1:${port}`);
      assert.ok(request.headers.authorization === undefined, 'The loopback provider received unexpected authentication');
      assert.equal(request.method, 'POST');
      assert.equal(request.url, '/v1/responses');
      request.setEncoding('utf8');
      let raw = '';
      for await (const chunk of request) {
        raw += chunk;
        assert.ok(raw.length < 262_144);
      }
      for (const privateValue of [checkout, environment.CODEX_HOME, credentialsCanary]) assert.ok(!raw.includes(privateValue));
      const body = JSON.parse(raw);
      const index = requests++;
      assert.ok(index <= sequence.length);
      if (index === 0) {
        for (const tool of tools) assert.ok(body.tools.some((entry: { name: string }) => entry.name === tool.name));
      } else {
        const output = body.input.find((entry: { type: string; call_id: string }) =>
          entry.type === 'function_call_output' && entry.call_id === `fixture-${index - 1}`);
        assert.ok(output && JSON.stringify(output.output).includes(sequence[index - 1].outcome));
      }
      const id = `fixture-response-${index}`;
      const step = sequence[index];
      const item = step ? { type: 'function_call', call_id: `fixture-${index}`, name: step.name, arguments: JSON.stringify(step.args) }
        : { type: 'message', role: 'assistant', id: 'fixture-done', content: [{ type: 'output_text', text: 'Deferred at PC-01 admission.' }] };
      const events = [
        { type: 'response.created', response: { id } },
        { type: 'response.output_item.done', item },
        { type: 'response.completed', response: { id, usage: { input_tokens: 0, output_tokens: 0, total_tokens: 0 } } },
      ];
      response.writeHead(200, { 'Content-Type': 'text/event-stream' }).end(events.map(event =>
        `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join(''));
    } catch (error) {
      providerFailure = error;
      response.writeHead(400).end('Unexpected deterministic provider request');
    }
  });
  await new Promise<void>((resolve, reject) => {
    provider.once('error', reject);
    provider.listen(0, '127.0.0.1', resolve);
  });
  const address = provider.address();
  assert.ok(address && typeof address === 'object' && address.address === '127.0.0.1');
  const { port } = address;
  let bundle: ReturnType<typeof createRunnerdCodexTransport> | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    await writeFile(join(environment.CODEX_HOME, 'config.toml'), `
model_provider = "pc100_local"
cli_auth_credentials_store = "file"
[features]
shell_snapshot = false
[model_providers.pc100_local]
name = "PC100 local fixture"
base_url = "http://127.0.0.1:${port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
`, { mode: 0o600 });
    const codexCommand = await realpath(resolvePinnedCodexCommand());
    assert.ok(codexCommand.startsWith(join(paperclip, 'node_modules') + '/'));
    const version = execFileSync(codexCommand, ['--version'], { encoding: 'utf8', env: environment, timeout: 10_000 }).trim();
    assert.equal(version, 'codex-cli 0.170.0');
    const runnerBinary = await realpath(join(runtime, 'runner/target/debug/paperclip-runnerd'));
    bundle = createRunnerdCodexTransport({ runnerBinary, codexCommand, stateDirectory: join(root, 'runner-state'),
      environment, homeMode: 'preconfigured', disableCodexProjectInstructions: true, disableCodexWebSearch: true,
      lifecyclePolicy: { mode: 'per_turn', idleTimeoutMs: null },
      prpIdentity: { runnerInstanceId: 'pc100-pc01', environmentLeaseId: 'synthetic', runId,
        normalizedSessionId: 'pc100-session', turnId: 'pc100-turn', itemId: 'pc100-item' },
    });
    let calls = 0;
    bundle.transport.setServerRequestHandler(async ({ params }) => {
      const step = sequence[calls++];
      assert.ok(step);
      assert.deepEqual([params.tool, params.arguments], [step.name, step.args]);
      const text = runAdmission(JSON.stringify([params.tool, params.arguments]));
      assert.equal(text, step.outcome);
      console.log(`${step.name} ${text}`);
      return { success: false, contentItems: [{ type: 'inputText', text }] };
    });
    const transport = bundle.transport;
    await Promise.race([(async () => {
      await transport.request('initialize', {});
      const started = await transport.request('thread/start', {
        cwd: workspace, model: 'gpt-5.4', approvalPolicy: 'never', dynamicTools: tools,
      });
      const runnerPid = bundle!.evidence().runnerPid;
      assert.ok(runnerPid);
      const executable = `/proc/${runnerPid}/exe`;
      assert.equal(await readlink(executable), runnerBinary);
      assert.equal(createHash('sha256').update(await readFile(executable)).digest('hex'), runnerDigest);
      console.log(`${version}, live Runner SHA-256 ${runnerDigest}`);
      await transport.request('turn/start', { threadId: (started.thread as { id: string }).id,
        input: [{ type: 'text', text: 'Run the synthetic PC-01 admission test.' }] });
      for await (const notification of transport.notifications()) {
        if (notification.method === 'turn/completed') return;
      }
      throw new Error('No completed Codex turn');
    })(), new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error('Native Codex fixture exceeded 45 seconds')), 45_000);
    })]);
    if (providerFailure) throw providerFailure;
    assert.equal(requests, sequence.length + 1);
    assert.equal(calls, sequence.length);
    assert.equal(await readFile(projectFile, 'utf8'), 'before');
    console.log('Four real Codex tool calls received refusals. No project tool ran.');
    const closeStarted = performance.now();
    await transport.close();
    const closeMs = Math.round(performance.now() - closeStarted);
    assert.ok(closeMs <= 15_000 && bundle.evidence().runnerExited, 'The Runner did not retire within 15 seconds');
    console.log(`Native Runner retirement confirmed after ${closeMs} ms`);
    bundle = undefined;
  } finally {
    clearTimeout(timer);
    try {
      await bundle?.transport.close();
    } finally {
      provider.closeAllConnections();
      await new Promise<void>(resolve => provider.close(() => resolve()));
    }
  }
}
