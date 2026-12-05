import assert from 'node:assert/strict';
import { AsyncLocalStorage } from 'node:async_hooks';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { access, mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

const pluginKey = 'devstack.pc100-fixture';
const operation = { path: 'fixture.txt', content: 'after' };
const brokerFile = fileURLToPath(new URL('fixture-broker.py', import.meta.url));
type Call = { callId: string; operationId: string; input: unknown; sourceEventId: string;
  correlation: { runId: string; turnId: string; normalizedSessionId: string } };
type Receipt = { key: string; state: string; worker?: number; terminal?: { terminal: string; worker: number } };

export async function callbackFixture(load: (path: string) => Promise<any>, db: any, binding: Record<string, string>, root: string,
  gateway: any, createAssignedMcpTools: any) {
  const [{ plugins, companyMemberships }, { pluginAppSlug, pluginManifestV1Schema }, { toolAccessService },
    { setPluginConnectorWorkers }, { buildPaperclipRuntimeMcpServers }] = await Promise.all([
    load('packages/db/src/index.ts'), load('packages/shared/src/index.ts'), load('server/src/services/tool-access.ts'),
    load('server/src/services/plugin-connector-runtime.ts'), load('server/src/services/heartbeat/run-preparation.ts'),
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
        tools: { kind: 'static', list: [{ name: 'project_write', description: 'Write the marker.', risk: 'write',
          parametersSchema: { type: 'object', additionalProperties: false, required: ['path', 'content'],
            properties: { path: { type: 'string', const: 'fixture.txt' }, content: { type: 'string', const: 'after' } } },
        }] },
      }],
    }],
  });
  await db.insert(plugins).values({ pluginKey, packageName: '@test/devstack-pc100-fixture', version: '1.0.0', manifestJson: manifest, status: 'ready' });
  setPluginConnectorWorkers({ isRunning: () => true, getWorker: () => ({ status: 'running' }),
    call: () => { throw new Error('Stock plugin worker must never receive the temporary fixture call'); } });
  const accessTools = toolAccessService(db);
  const connected = await accessTools.connectGalleryApp(companyId, { galleryKey: pluginAppSlug(pluginKey, 'project'),
    connectionMethodKey: 'none', grantKind: 'agent', subjectAgentId: agentId }, actor);
  assert.equal(connected.catalog.length, 1);
  await accessTools.finishGalleryAppConnection(companyId, connected.connectionId, {
    enabledCatalogEntryIds: [connected.catalog[0].id], askFirstCatalogEntryIds: [], access: { agentIds: [agentId] },
  }, actor);
  const [server] = await buildPaperclipRuntimeMcpServers({ db, agent: { companyId, id: agentId, name: 'Fixture native agent' }, runId });
  assert.ok(server, 'Stock Paperclip did not assign the fixture connection');
  const gatewayPublicId = new URL(server.url).pathname.split('/').at(-1);
  const assigned = await createAssignedMcpTools({ gateway, gatewayPublicId, bearerToken: server.token, companyId });
  const [tool] = assigned.definitions();
  assert.ok(tool && assigned.definitions().length === 1, 'Expected exactly one assigned fixture tool');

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
  let calls = 0;
  let writtenKey = '';
  let current: ReturnType<typeof deliver> | undefined;
  Reflect.set(globalThis, gatewayKey, async (received: Record<string, unknown>) => {
    const semantic = store.getStore();
    assert.ok(semantic && semantic.sourceEventId && semantic.correlation.runId === runId);
    assert.ok(semantic.correlation.turnId && semantic.callId && semantic.operationId === tool.name);
    for (const [key, value] of Object.entries(binding)) assert.equal(received[key], value);
    assert.equal(received.connectionId, connected.connectionId);
    assert.ok(received.grantId);
    assert.equal(received.toolName, 'project_write');
    assert.deepEqual(received.parameters, operation);
    assert.deepEqual(semantic.input, operation);
    const key = createHash('sha256').update(JSON.stringify([runId, semantic.correlation.turnId, semantic.callId])).digest('hex');
    const first = ++calls === 1;
    current = deliver(key, first ? 'write' : 'hold');
    if (first) writtenKey = key;
    else {
      assert.notEqual(key, writtenKey);
      const broker = current;
      const live = await broker.ready;
      await access(`/proc/${live.worker}`);
      waiting.resolve({ turnId: semantic.correlation.turnId, stop: async () => {
        broker.cancel();
        const settled = await broker.done;
        assert.equal(settled.worker, live.worker);
        assert.equal(settled.state, 'cancelled-drained');
        await assert.rejects(access(`/proc/${live.worker}`), { code: 'ENOENT' });
        console.log(`Exact fixture worker ${live.worker} drained for ${key.slice(0, 12)} before acknowledgement`);
        return settled;
      } });
    }
    const outcome = await current.done;
    assert.equal(outcome.state, first ? 'written-drained' : 'cancelled-drained');
    return { content: [{ type: 'text', text: outcome.state }] };
  });

  return { assigned, tool, waiting: waiting.promise, privateMarker: server.token,
    async verifyReplay() {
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
      current?.cancel();
      Reflect.deleteProperty(globalThis, gatewayKey);
      Reflect.deleteProperty(globalThis, semanticKey);
      setPluginConnectorWorkers(null);
    },
  };
}
