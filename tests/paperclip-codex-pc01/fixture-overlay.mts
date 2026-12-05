import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const checkout = process.argv[2];
assert.ok(checkout);
const gateway = 'server/src/services/tool-gateway.ts';
const transport = 'packages/paperclip-runner/src/live/runnerd-codex-transport.ts';
async function replace(file: string, before: string, after: string) {
  const path = join(checkout, file);
  const source = await readFile(path, 'utf8');
  assert.equal(source.split(before).length, 2, `${file} no longer matches the pin`);
  await writeFile(path, source.replace(before, after));
}

// Keep authentication, current issuer, catalog, schema, policy, approval and
// connection grant in the real execution path. Intercept only this fixture app.
await replace(gateway, '    let result: Awaited<ReturnType<typeof executePluginConnectionWorkerTool>>;', `    if (identity.pluginKey === 'devstack.pc100-fixture') {
      const fixture = Reflect.get(globalThis, Symbol.for('devstack.pc100.fixture.gateway'));
      if (typeof fixture !== 'function' || credential) throw new Error('Fixture callback unavailable');
      return await fixture({ companyId: session.companyId, agentId: session.agentId,
        issueId: session.issueId, runId: session.runId, projectId: session.projectId,
        connectionId: connection.id, grantId: grant.id, toolName, parameters });
    }
    let result: Awaited<ReturnType<typeof executePluginConnectionWorkerTool>>;`);

// Capture only the controller's already accepted semantic identity, outside
// model args. The callback is process-local and is never sent to the provider.
await replace(transport, '    const outcome = unwrapToolResponse(\n      await this.#handler({', `    const fixture = Reflect.get(globalThis, Symbol.for('devstack.pc100.fixture.semantic'));
    const invoke = (request: Parameters<typeof this.#handler>[0]) => typeof fixture === 'function'
      ? fixture(call, () => this.#handler(request)) : this.#handler(request);
    const outcome = unwrapToolResponse(
      await invoke({`);

await replace(transport, '    if (method === "turn/interrupt") {\n      await this.#command("turn.interrupt", params);', `    if (method === "turn/interrupt") {
      const fixtureFence = Reflect.get(globalThis, Symbol.for('devstack.pc100.fixture.beforeInterrupt'));
      if (typeof fixtureFence === 'function') {
        if (params.threadId !== this.#threadId || params.turnId !== this.#turnId) throw new Error('Fixture interrupt ownership mismatch');
        await fixtureFence(this.#core?.store.state.identity);
      }
      await this.#command("turn.interrupt", params);`);
