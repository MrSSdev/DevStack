import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdir } from 'node:fs/promises';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

type Operation = { name: string; args: Record<string, unknown> };

export async function serverAuthority(paperclip: string, root: string, runId: string, operations: Operation[]) {
  const controllerHome = join(root, 'controller-home');
  await mkdir(controllerHome, { mode: 0o700 });
  Object.assign(process.env, { HOME: controllerHome, PAPERCLIP_HOME: controllerHome,
    PAPERCLIP_TEST_HOST_HOME: controllerHome, CODEX_HOME: controllerHome });
  const load = (path: string) => import(pathToFileURL(join(paperclip, path)).href);
  const [{ agents, companies, createDb, heartbeatRuns, issues, projects }, { eq }, { startRecoveryPostgres },
    { createAssignedMcpTools, assignedToolName }, { PaperclipRunnerToolAuthority },
    { setupRunnerPrpWebSocketServer, registerRunnerPrpAuthority }] = await Promise.all([
    load('packages/db/src/index.ts'), load('server/node_modules/drizzle-orm/index.js'),
    load('server/src/__tests__/helpers/recovery-postgres-fixture.ts'),
    load('server/src/services/native-runtime/assigned-mcp-tools.ts'),
    load('server/src/services/native-runtime/paperclip-runner-tool-authority.ts'),
    load('server/src/realtime/runner-prp-ws.ts'),
  ]);
  const database = await startRecoveryPostgres('pc100-native-authority-');
  const server = createServer((_, response) => response.writeHead(404).end());
  let assigned: any;
  const close = async () => {
    assigned?.close();
    await new Promise<void>(resolve => server.close(() => resolve()));
    await database.cleanup();
  };
  try {
    const db = createDb(database.connectionString);
    const [companyId, agentId, issueId, projectId, otherProjectId] = Array.from({ length: 5 }, () => randomUUID());
    const binding = { companyId, agentId, issueId, runId };
    await db.insert(companies).values({ id: companyId, name: 'Authority fixture', issuePrefix: 'PCA', issueCounter: 1 });
    await db.insert(projects).values([
      { id: projectId, companyId, name: 'Original fixture project' },
      { id: otherProjectId, companyId, name: 'Other fixture project' },
    ]);
    await db.insert(agents).values({ id: agentId, companyId, name: 'Fixture native agent', adapterType: 'paperclip_runner',
      adapterConfig: { provider: 'codex' }, status: 'active' });
    await db.insert(issues).values({ id: issueId, companyId, projectId, issueNumber: 1, identifier: 'PCA-1',
      title: 'Synthetic project authority', status: 'in_progress', workMode: 'standard', assigneeAgentId: agentId });
    await db.insert(heartbeatRuns).values({ id: runId, companyId, agentId, status: 'running', runtimeMode: 'native',
      nativeIssueId: issueId, invocationSource: 'assignment', triggerDetail: 'system', contextSnapshot: { issueId, projectId } });
    await db.update(issues).set({ executionRunId: runId }).where(eq(issues.id, issueId));

    const nameFor = (name: string) => assignedToolName(`fixture:${name}`);
    const gatewayPublicId = 'fixture';
    const gatewayMarker = 'pc100-inert-gateway-marker';
    const gatewayCalls: unknown[] = [];
    const gateway = {
      listToolsForNamedGateway: async () => operations.map(({ name, args }) => ({
        name: `fixture:${name}`, displayName: name, description: `Synthetic ${name}`,
        parametersSchema: { type: 'object', properties: Object.fromEntries(Object.keys(args).map(key => [key, { type: 'string' }])),
          required: Object.keys(args), additionalProperties: false },
        pluginId: 'fixture', providerType: 'mcp_remote_http', risk: name === 'project_read' ? 'read' : 'write',
      })),
      executeTool: async (data: unknown) => {
        gatewayCalls.push(data);
        return { status: 'completed', result: { receipt: 'fixture-only' } };
      },
    };
    assigned = await createAssignedMcpTools({ gateway, gatewayPublicId, bearerToken: gatewayMarker, companyId });
    const authority = new PaperclipRunnerToolAuthority(db, { ...binding, apiToolsEnabled: false, assignedMcpTools: assigned });
    const getProject = async () => {
      // This read shows what the native authorized server context knows. It is
      // diagnostic evidence. A real dispatch must revalidate with the private lease.
      const context = await authority.execute({ tool: 'get_task_context', arguments: {}, callId: randomUUID() });
      assert.deepEqual([context.company.id, context.actor.id, context.activeTask.id,
        context.activeTask.assigneeAgentId, context.activeTask.executionRunId, context.run.id, context.run.status],
      [companyId, agentId, issueId, agentId, runId, runId, 'running']);
      return context.activeTask.projectId;
    };
    assert.equal(await getProject(), projectId);
    console.log('Authorized native server context returned current company, agent, issue, run and project');

    await new Promise<void>((resolve, reject) => {
      server.once('error', reject);
      server.listen(0, '127.0.0.1', resolve);
    });
    setupRunnerPrpWebSocketServer(server);
    const address = server.address();
    assert.ok(address && typeof address === 'object' && address.address === '127.0.0.1');
    const prpUrl = `ws://127.0.0.1:${address.port}/api/runner/v1/connect/${runId}`;

    return {
      tools: assigned.definitions(), nameFor, gatewayCalls, gatewayMarker,
      registration: (authority: unknown) => registerRunnerPrpAuthority({ ...binding, authority }),
      async proveDirectRejection() {
        await new Promise<void>((resolve, reject) => {
          const peer = new WebSocket(prpUrl);
          const timer = setTimeout(() => { peer.close(); reject(new Error('Uncredentialed PRP peer did not disconnect')); }, 3000);
          peer.addEventListener('open', () => peer.send(JSON.stringify({ protocol: 'paperclip.runner', version: 3, kind: 'event', payload: {} })));
          peer.addEventListener('message', () => { peer.close(); reject(new Error('Unauthenticated event received a PRP response')); });
          peer.addEventListener('error', () => { clearTimeout(timer); reject(new Error('Uncredentialed fixture failed to test an open WebSocket')); });
          peer.addEventListener('close', () => { clearTimeout(timer); resolve(); });
        });
        assert.deepEqual(gatewayCalls, []);
        console.log('Direct caller with the exact run URL was disconnected before semantic dispatch');
      },
      async execute(operation: Operation, callId: string) {
        const count = gatewayCalls.length;
        const tool = nameFor(operation.name);
        assert.deepEqual(await authority.execute({ callId, tool, arguments: operation.args }), { receipt: 'fixture-only' });
        assert.equal(gatewayCalls.length, count + 1);
        assert.deepEqual(gatewayCalls[count], { gatewayPublicId, sessionToken: gatewayMarker,
          tool: `fixture:${operation.name}`, parameters: operation.args });
      },
      async moveProject() {
        await db.update(issues).set({ projectId: otherProjectId }).where(eq(issues.id, issueId));
        assert.equal(await getProject(), otherProjectId);
      },
      async revokeRun() {
        await db.update(issues).set({ executionRunId: null }).where(eq(issues.id, issueId));
      },
      close,
    };
  } catch (error) {
    await close();
    throw error;
  }
}
