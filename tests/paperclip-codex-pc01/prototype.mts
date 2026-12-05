import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { mkdir, mkdtemp, readFile, readdir, readlink, realpath, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { serverAuthority } from './server-authority.mts';
import { installedChannel } from './installed-channel.mts';

const [paperclipPath, devstackPath, runnerDigest, mode, installedFd] = process.argv.slice(2);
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
let authority: Awaited<ReturnType<typeof serverAuthority>> | undefined;
const installed = mode?.startsWith('--installed-') ? installedChannel(Number(installedFd), mode) : undefined;
const shortInstalled = mode === '--installed-ro' || mode === '--installed-revoke';
try {
  await main();
} finally {
  try {
    installed?.close();
    await authority?.close();
  } finally {
    await rm(root, { recursive: true, force: true });
  }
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
  const callbackMode = !!installed || mode === '--callback-stop' || mode === '--callback-disconnect';
  await writeFile(projectFile, callbackMode ? 'before\n' : 'before', { mode: 0o600 });
  const credentialsCanary = 'pc100-inert-private-canary';
  await writeFile(join(environment.CODEX_HOME, 'fixture-private.txt'), credentialsCanary, { mode: 0o600 });
  assert.deepEqual(await readdir(workspace), []);

  const runId = (await installed?.binding)?.runId ?? randomUUID();
  const runAdmission = (input?: string) => execFileSync(python, ['-B', '-I', admission, devstack, runId, ...(input ? ['call'] : [])], {
    encoding: 'utf8', env: { LANG: 'C.UTF-8' }, input, timeout: 5000,
  }).trim();
  console.log(runAdmission());
  const sequence: { name: string; args: Record<string, unknown>; outcome: string }[] = [
    { name: 'project_read', args: { path: 'fixture.txt' }, outcome: 'pc01-no-native-tool-admission' },
    { name: 'project_write', args: { path: 'fixture.txt', content: 'after' }, outcome: 'pc01-no-native-tool-admission' },
    { name: 'project_test', args: { filter: 'Smoke' }, outcome: 'pc01-no-native-tool-admission' },
    { name: 'project_read', args: { path: '../outside.txt' }, outcome: 'pc01-outside-path-denied' },
  ];
  const operations = sequence.slice(0, 3);
  if (mode === '--authority' || callbackMode) authority = await serverAuthority(paperclip, root, runId, operations, callbackMode, installed);
  if (shortInstalled) sequence.splice(0, sequence.length,
    { ...operations[0], outcome: 'read-drained' },
    { ...operations[1], outcome: mode === '--installed-ro' ? 'edit-denied-drained' : 'revoked-drained' });
  else if (installed) sequence.splice(0, sequence.length,
    { ...operations[0], outcome: 'read-drained' }, { ...operations[1], outcome: 'written-drained' },
    { ...operations[2], args: { filter: 'Pc100NativeSmokeTest' }, outcome: 'tested-drained' },
    // The stock gateway replays an identical side-effecting tool request.
    // The held test uses a different fixed argument to get its own call.
    { ...operations[2], args: { filter: 'HeldSmoke' }, outcome: 'cancelled-drained' });
  else if (callbackMode) sequence.splice(0, sequence.length,
    { ...operations[1], outcome: 'written-drained' }, { ...operations[2], outcome: 'cancelled-drained' });
  else if (authority) sequence.push(
    { name: 'project_read', args: { path: 'fixture.txt', projectId: 'model-proposed-project', runId: 'model-proposed-run' },
      outcome: 'Invalid tool arguments' },
    { name: 'project_read', args: { path: 'fixture.txt' }, outcome: 'pc01-stock-gateway-lacks-project-binding' },
    { name: 'project_read', args: { path: 'fixture.txt' }, outcome: 'paperclip_runner_tool_binding_not_authorized' },
  );
  const tools = authority?.tools ?? operations.map(step => ({
    name: step.name, description: `Fixture operation ${step.name}`, inputSchema: {
      type: 'object', properties: Object.fromEntries(Object.keys(step.args).map(key => [key, { type: 'string' }])),
      required: Object.keys(step.args), additionalProperties: false,
    },
  }));
  let requests = 0;
  let providerFailure: unknown;
  const callbackFailure = Promise.withResolvers<never>();
  void callbackFailure.promise.catch(() => undefined);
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
      for (const privateValue of [checkout, environment.CODEX_HOME, credentialsCanary, ...(authority?.privateMarkers ?? [])]) {
        assert.ok(!raw.includes(privateValue));
      }
      const body = JSON.parse(raw);
      const index = requests++;
      assert.ok(index <= sequence.length);
      if (index === 0) {
        for (const tool of tools) assert.ok(body.tools.some((entry: { name: string }) => entry.name === tool.name));
      } else {
        const output = body.input.find((entry: { type: string; call_id: string }) =>
          entry.type === 'function_call_output' && entry.call_id === `fixture-${index - 1}`);
        assert.ok(output && JSON.stringify(output.output).includes(sequence[index - 1].outcome),
          `Missing expected result for fixture request ${index}`);
      }
      const id = `fixture-response-${index}`;
      const step = sequence[index];
      if (authority && index === 5) await authority.moveProject();
      if (authority && index === 6) await authority.revokeRun();
      const item = step ? { type: 'function_call', call_id: `fixture-${index}`,
        name: authority?.callback?.nameFor(step.name) ?? authority?.nameFor(step.name) ?? step.name, arguments: JSON.stringify(step.args) }
        : { type: 'message', role: 'assistant', id: 'fixture-done', content: [{ type: 'output_text', text: 'Deferred at PC-01 admission.' }] };
      const events = [
        { type: 'response.created', response: { id } },
        { type: 'response.output_item.done', item },
        { type: 'response.completed', response: { id, usage: { input_tokens: 0, output_tokens: 0, total_tokens: 0 } } },
      ];
      const sse = (event: typeof events[number]) => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`;
      response.writeHead(200, { 'Content-Type': 'text/event-stream' });
      if (callbackMode && !shortInstalled && !step) response.write(sse(events[0]));
      else response.end(events.map(sse).join(''));
    } catch (error) {
      providerFailure = error;
      response.writeHead(400).end('Unexpected deterministic provider request');
      if (callbackMode) callbackFailure.reject(error);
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
      ...(authority ? { controlPlaneRegistration: authority.registration } : {}),
      prpIdentity: { runnerInstanceId: 'pc100-pc01', environmentLeaseId: 'synthetic', runId,
        normalizedSessionId: 'pc100-session', turnId: 'pc100-turn', itemId: 'pc100-item' },
    });
    let calls = 0;
    let providerTurnId = '';
    bundle.transport.setServerRequestHandler(async ({ params }) => {
      if (callbackMode) {
        assert.ok(authority?.callback);
        providerTurnId = String(params.turnId);
        try {
          return await authority.executeCallback(params);
        } catch (error) {
          callbackFailure.reject(error);
          throw error;
        }
      }
      const index = authority && calls >= 4 ? calls + 1 : calls;
      calls += 1;
      const step = sequence[index];
      assert.ok(step);
      assert.deepEqual([params.tool, params.arguments], [authority?.nameFor(step.name) ?? step.name, step.args]);
      let text: string;
      if (authority && index === 6) {
        await assert.rejects(authority.execute(step, String(params.callId)), /paperclip_runner_tool_binding_not_authorized/);
        text = step.outcome;
      } else if (authority && index === 5) {
        await authority.execute(step, String(params.callId));
        text = step.outcome;
      } else {
        await authority?.execute(step, String(params.callId));
        text = runAdmission(JSON.stringify([step.name, step.args]));
      }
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
      await authority?.proveDirectRejection();
      await transport.request('turn/start', { threadId: (started.thread as { id: string }).id,
        input: [{ type: 'text', text: 'Run the synthetic PC-01 admission test.' }] });
      if (callbackMode) {
        assert.ok(authority?.callback);
        if (shortInstalled) {
          for await (const notification of transport.notifications()) {
            if (notification.method === 'turn/completed') break;
          }
          assert.equal(requests, sequence.length + 1);
          await authority.callback.verifyReplay();
          return;
        }
        const pending = await authority.callback.waiting;
        assert.ok(pending.turnId && providerTurnId);
        if (mode === '--installed-lifecycle') {
          const key = Symbol.for('devstack.pc100.fixture.beforeInterrupt');
          let fenced = false;
          Reflect.set(globalThis, key, async (identity: { runId: string; turnId: string } | undefined) => {
            assert.deepEqual([identity?.runId, identity?.turnId], [runId, pending.turnId]);
            await pending.stop();
            fenced = true;
          });
          try {
            await transport.request('turn/interrupt', { threadId: (started.thread as { id: string }).id, turnId: providerTurnId });
            assert.ok(fenced, 'Real Paperclip interrupt did not run the fixture fence');
            console.log('Paperclip turn/interrupt entered the exact installed fence before Runner Stop acknowledgement');
          } finally {
            Reflect.deleteProperty(globalThis, key);
          }
          await authority.callback.verifyReplay();
          return;
        }
        if (mode === '--callback-disconnect' || mode === '--installed-disconnect') authority.disconnectLease();
        await pending.stop();
        if (mode === '--callback-stop' || mode === '--installed-stop') {
          await transport.request('turn/interrupt', { threadId: (started.thread as { id: string }).id, turnId: providerTurnId });
          console.log('Real Runner stop acknowledgement followed fixture worker drain');
        } else {
          console.log('Authenticated PRP connection loss fenced and drained the exact fixture worker');
        }
        await authority.callback.verifyReplay();
        return;
      }
      for await (const notification of transport.notifications()) {
        if (notification.method === 'turn/completed') return;
      }
      throw new Error('No completed Codex turn');
    })(), callbackFailure.promise, new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error('Native Codex fixture deadline elapsed')), installed ? 100_000 : 45_000);
    })]);
    if (providerFailure) throw providerFailure;
    if (callbackMode) {
      await transport.close();
      assert.ok(bundle.evidence().runnerExited);
      bundle = undefined;
      return;
    }
    assert.equal(requests, sequence.length + 1);
    assert.equal(calls, sequence.length - (authority ? 1 : 0));
    assert.equal(await readFile(projectFile, 'utf8'), 'before');
    if (authority) {
      assert.equal(authority.gatewayCalls.length, 5);
      console.log('Stock assigned-tool projection carried no run/project tuple to the recording gateway after the issue moved.');
      console.log('Model-supplied identity fields and stale run reached no synthetic gateway handler.');
    }
    console.log('All real Codex fixture calls settled before project dispatch.');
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
