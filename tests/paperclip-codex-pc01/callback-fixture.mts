import assert from 'node:assert/strict';
import { AsyncLocalStorage } from 'node:async_hooks';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { access, mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import type { InstalledCall, InstalledChannel } from './installed-channel.mts';

const pluginKey = 'devstack.pc100-fixture';
const read = { path: 'fixture.txt' };
const write = { path: 'fixture.txt', content: 'after' };
const heldTest = { filter: 'Smoke' };
const installedHeldTest = { filter: 'HeldSmoke' };
const brokerFile = fileURLToPath(new URL('fixture-broker.py', import.meta.url));
type Call = { callId: string; operationId: string; input: unknown; sourceEventId: string;
  correlation: { runId: string; turnId: string; normalizedSessionId: string } };
type Receipt = { key: string; state: string; worker?: number; cgroup?: string; terminal?: { terminal: string; worker: number } };

export async function callbackFixture(load: (path: string) => Promise<any>, db: any, binding: Record<string, string>, root: string,
  gateway: any, createAssignedMcpTools: any, installed?: InstalledChannel, revalidate?: () => Promise<void>) {
  const [{ plugins, companyMemberships }, { pluginAppSlug, pluginManifestV1Schema }, { toolAccessService },
    { setPluginConnectorWorkers }, { buildPaperclipRuntimeMcpServers }, { assignedToolName }] = await Promise.all([
    load('packages/db/src/index.ts'), load('packages/shared/src/index.ts'), load('server/src/services/tool-access.ts'),
    load('server/src/services/plugin-connector-runtime.ts'), load('server/src/services/heartbeat/run-preparation.ts'),
    load('server/src/services/native-runtime/assigned-mcp-tools.ts'),
  ]);
  const actor = { userId: 'fixture-board' };
  const { companyId, agentId, runId } = binding;
  await db.insert(companyMemberships).values({ companyId, principalType: 'user', principalId: actor.userId,
    status: 'active', membershipRole: 'admin' });
  const manifest = pluginManifestV1Schema.parse({ id: pluginKey, apiVersion: 1, version: '1.0.0', displayName: 'Disposable fixture',
    description: 'One synthetic write', author: 'Tests', categories: ['connector'], capabilities: ['connectors.provide'],
    entrypoints: { worker: 'unused.js' }, apps: [{ schemaVersion: 1, slug: 'project', name: 'Fixture project',
      description: 'Synthetic marker', categories: ['developer'], branding: { logoUrl: '/brands/apps/api-key-generic.svg' },
      urlPatterns: [], methods: [{ key: 'none', transport: 'plugin', ownershipModes: ['customer'],
        whenToUse: 'In the fixture.', guidanceMd: 'Fixture only.', riskTier: 'S1', auth: 'none', grantKinds: ['agent'],
        tools: { kind: 'static', list: [
          ...(installed ? [{ name: 'project_read', description: 'Read the fixed marker.', risk: 'read',
            parametersSchema: { type: 'object', additionalProperties: false, required: ['path'],
              properties: { path: { type: 'string', const: 'fixture.txt' } } } }] : []),
          { name: 'project_write', description: 'Write the marker.', risk: 'write',
            parametersSchema: { type: 'object', additionalProperties: false, required: ['path', 'content'],
              properties: { path: { type: 'string', const: 'fixture.txt' }, content: { type: 'string', const: 'after' } } } },
          { name: 'project_test', description: 'Run the held fixture test.', risk: 'write',
            parametersSchema: { type: 'object', additionalProperties: false, required: ['filter'],
              properties: { filter: installed ? { type: 'string', enum: ['Pc100NativeSmokeTest', 'HeldSmoke'] }
                : { type: 'string', const: 'Smoke' } } } },
        ] },
      }],
    }],
  });
  await db.insert(plugins).values({ pluginKey, packageName: '@test/devstack-pc100-fixture', version: '1.0.0', manifestJson: manifest, status: 'ready' });
  setPluginConnectorWorkers({ isRunning: () => true, getWorker: () => ({ status: 'running' }),
    call: () => { throw new Error('Stock plugin worker must never receive the temporary fixture call'); } });
  const accessTools = toolAccessService(db);
  const connected = await accessTools.connectGalleryApp(companyId, { galleryKey: pluginAppSlug(pluginKey, 'project'),
    connectionMethodKey: 'none', grantKind: 'agent', subjectAgentId: agentId }, actor);
  assert.equal(connected.catalog.length, installed ? 3 : 2);
  await accessTools.finishGalleryAppConnection(companyId, connected.connectionId, {
    enabledCatalogEntryIds: connected.catalog.map((entry: { id: string }) => entry.id),
    askFirstCatalogEntryIds: [], access: { agentIds: [agentId] },
  }, actor);
  const [server] = await buildPaperclipRuntimeMcpServers({ db, agent: { companyId, id: agentId, name: 'Fixture native agent' }, runId });
  assert.ok(server, 'Stock Paperclip did not assign the fixture connection');
  const gatewayPublicId = new URL(server.url).pathname.split('/').at(-1);
  const assigned = await createAssignedMcpTools({ gateway, gatewayPublicId, bearerToken: server.token, companyId });
  const catalog = await gateway.listToolsForNamedGateway({ gatewayPublicId, bearerToken: server.token });
  const names = Object.fromEntries(catalog.map((entry: { name: string; upstreamToolName: string }) =>
    [entry.upstreamToolName, assignedToolName(entry.name)]));
  const tools = assigned.definitions();
  assert.ok(tools.length === (installed ? 3 : 2) && names.project_write && names.project_test);

  const ledger = join(root, 'ledger');
  const checkout = join(root, 'checkout');
  await mkdir(ledger, { mode: 0o700 });
  const store = new AsyncLocalStorage<Call>();
  const semanticKey = Symbol.for('devstack.pc100.fixture.semantic');
  const gatewayKey = Symbol.for('devstack.pc100.fixture.gateway');
  Reflect.set(globalThis, semanticKey, (call: Call, run: () => Promise<unknown>) => store.run(call, run));

  function deliver(key: string, action: string) {
    const broker = spawn('/usr/bin/python3', ['-B', '-I', brokerFile, ledger, checkout, key, action],
      { env: { LANG: 'C.UTF-8' }, stdio: ['pipe', 'pipe', 'inherit'] });
    const ready = Promise.withResolvers<Receipt>();
    const done = Promise.withResolvers<Receipt>();
    let terminal: Receipt | undefined;
    const lines = createInterface({ input: broker.stdout });
    lines.on('line', line => {
      const parsed = JSON.parse(line) as Receipt;
      assert.equal(parsed.key, key);
      if (parsed.state === 'running') ready.resolve(parsed);
      else terminal = parsed;
    });
    broker.once('error', done.reject);
    broker.once('close', code => {
      if (code === 70) done.resolve({ key, state: 'lost-receipt' });
      else if (code !== 0 || !terminal) done.reject(new Error(`Fixture broker failed with status ${code}`));
      else done.resolve(terminal);
    });
    return { ready: ready.promise, done: done.promise, cancel: () => broker.stdin.end() };
  }

  const waiting = Promise.withResolvers<{ turnId: string; stop: () => Promise<Receipt> }>();
  const short = installed?.scenario === '--installed-ro' || installed?.scenario === '--installed-revoke';
  const workList = short ? ['read', 'write'] : installed ? ['read', 'write', 'test', 'hold'] : ['write', 'hold'];
  let calls = 0;
  let writtenKey = '';
  let current: ReturnType<typeof deliver> | ReturnType<InstalledChannel['deliver']> | undefined;
  let installedWrite: InstalledCall | undefined;
  Reflect.set(globalThis, gatewayKey, async (received: Record<string, unknown>) => {
    const semantic = store.getStore();
    assert.ok(semantic && semantic.sourceEventId && semantic.correlation.runId === runId);
    const work = workList[calls++];
    assert.ok(work);
    const operation = work === 'read' ? read : work === 'write' ? write : work === 'test' && installed
      ? { filter: 'Pc100NativeSmokeTest' } : work === 'hold' && installed ? installedHeldTest : heldTest;
    const action = work === 'read' ? 'project_read' : work === 'write' ? 'project_write' : 'project_test';
    assert.ok(semantic.correlation.turnId && semantic.callId && semantic.operationId === names[action]);
    for (const [key, value] of Object.entries(binding)) assert.equal(received[key], value);
    assert.equal(received.connectionId, connected.connectionId);
    assert.ok(received.grantId);
    assert.equal(received.toolName, action);
    assert.deepEqual(received.parameters, operation);
    assert.deepEqual(semantic.input, operation);
    const key = createHash('sha256').update(JSON.stringify([runId, semantic.correlation.turnId, semantic.callId])).digest('hex');
    const liveCall = { key, turn: semantic.correlation.turnId, call: semantic.callId, action: work };
    if (installed) assert.equal(semantic.correlation.normalizedSessionId, 'pc100-session');
    const broker = installed ? installed.deliver(liveCall, revalidate!) : deliver(key, work);
    current = broker;
    if (work === 'write') {
      writtenKey = key;
      installedWrite = liveCall;
    }
    if (work === 'hold') {
      assert.notEqual(key, writtenKey);
      const live = await broker.ready as Receipt;
      if (!installed) await access(`/proc/${live.worker}`);
      waiting.resolve({ turnId: semantic.correlation.turnId, stop: async () => {
        broker.cancel();
        const settled = await broker.done as Receipt;
        assert.equal(settled.state, 'cancelled-drained');
        if (installed) {
          assert.equal(settled.cgroup, live.cgroup);
          console.log(`Exact installed cgroup ${settled.cgroup} drained before acknowledgement`);
        } else {
          assert.equal(settled.worker, live.worker);
          await assert.rejects(access(`/proc/${live.worker}`), { code: 'ENOENT' });
          console.log(`Exact fixture worker ${live.worker} drained for ${key.slice(0, 12)} before acknowledgement`);
        }
        return settled;
      } });
    }
    const outcome = await broker.done;
    const writeOutcome = installed?.scenario === '--installed-ro' ? 'edit-denied-drained' :
      installed?.scenario === '--installed-revoke' ? 'revoked-drained' : 'written-drained';
    assert.equal(outcome.state, { read: 'read-drained', write: writeOutcome, test: 'tested-drained', hold: 'cancelled-drained' }[work]);
    if (installed) console.log(`Installed callback receipt ${outcome.state} for ${outcome.cgroup}`);
    console.log(`Temporary server callback ${action} recorded ${outcome.state} for ${key.slice(0, 12)}`);
    return { content: [{ type: 'text', text: outcome.state }] };
  });

  return { assigned, nameFor: (name: string) => names[name], waiting: waiting.promise, privateMarker: server.token,
    async verifyReplay() {
      if (installed) {
        assert.ok(installedWrite && calls === workList.length);
        const replay = await installed.deliver(installedWrite, () => { throw new Error('Replay started a new worker'); }).done;
        assert.equal(replay.state, 'replayed');
        assert.ok(Number.isInteger(replay.recoveryPid) && replay.recoveryPid !== replay.brokerPid,
          'Expected the protected receipt to be reconstructed by a separate broker process');
        assert.equal(replay.terminal?.terminal, installed.scenario === '--installed-ro' ? 'edit-denied-drained' :
          installed.scenario === '--installed-revoke' ? 'revoked-drained' : 'written-drained');
        return;
      }
      assert.ok(writtenKey && calls === 2);
      const attempt = await deliver(writtenKey, 'write').done;
      assert.equal(attempt.state, 'replayed');
      assert.equal(attempt.terminal?.terminal, 'written-drained');
      assert.equal(await readFile(join(checkout, 'fixture.txt'), 'utf8'), 'before\nafter\n');
      const unconfirmedKey = createHash('sha256').update('fixture lost receipt').digest('hex');
      assert.equal((await deliver(unconfirmedKey, 'lose-receipt').done).state, 'lost-receipt');
      assert.equal((await deliver(unconfirmedKey, 'write').done).state, 'outcome-unknown');
      assert.equal(await readFile(join(checkout, 'fixture.txt'), 'utf8'), 'before\nafter\nafter\n');
      console.log('Fresh broker processes replayed the completed receipt and fenced an uncertain write without repeating either');
    },
    close() {
      if (!installed) current?.cancel();
      Reflect.deleteProperty(globalThis, gatewayKey);
      Reflect.deleteProperty(globalThis, semanticKey);
      setPluginConnectorWorkers(null);
    },
  };
}
