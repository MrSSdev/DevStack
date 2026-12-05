import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdir } from 'node:fs/promises';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { callbackFixture } from './callback-fixture.mts';
import type { InstalledChannel } from './installed-channel.mts';

type Operation = { name: string; args: Record<string, unknown> };

export async function serverAuthority(paperclip: string, root: string, runId: string, operations: Operation[],
  withCallback = false, installed?: InstalledChannel) {
  const controllerHome = join(root, 'controller-home');
  await mkdir(controllerHome, { mode: 0o700 });
  Object.assign(process.env, { HOME: controllerHome, PAPERCLIP_HOME: controllerHome,
    PAPERCLIP_TEST_HOST_HOME: controllerHome, CODEX_HOME: controllerHome,
    PAPERCLIP_SECRETS_MASTER_KEY_FILE: join(controllerHome, 'secrets-key') });
  const load = (path: string) => import(pathToFileURL(join(paperclip, path)).href);
  const [{ agents, companies, createDb, heartbeatRuns, issues, projects, toolProfiles }, { eq }, { startRecoveryPostgres },
    { createAssignedMcpTools, assignedToolName }, { PaperclipRunnerToolAuthority },
    { setupRunnerPrpWebSocketServer, registerRunnerPrpAuthority }, { createToolGatewayService }] = await Promise.all([
    load('packages/db/src/index.ts'), load('server/node_modules/drizzle-orm/index.js'),
    load('server/src/__tests__/helpers/recovery-postgres-fixture.ts'),
    load('server/src/services/native-runtime/assigned-mcp-tools.ts'),
    load('server/src/services/native-runtime/paperclip-runner-tool-authority.ts'),
    load('server/src/realtime/runner-prp-ws.ts'),
    load('server/src/services/tool-gateway.ts'),
  ]);
  const database = await startRecoveryPostgres('pc100-native-authority-');
  const server = createServer((_, response) => response.writeHead(404).end());
  let assigned: any;
  let callback: Awaited<ReturnType<typeof callbackFixture>> | undefined;
  const close = async () => {
    callback?.close();
    assigned?.close();
    await new Promise<void>(resolve => server.close(() => resolve()));
    await database.cleanup();
  };
  try {
    const db = createDb(database.connectionString);
    const fixed = await installed?.binding;
    const { companyId, agentId, issueId, projectId } = fixed ?? {
      companyId: randomUUID(), agentId: randomUUID(), issueId: randomUUID(), projectId: randomUUID(),
    };
    if (fixed) assert.equal(runId, fixed.runId);
    const otherProjectId = randomUUID();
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

    const tokenGateway = createToolGatewayService(db, { toolActionSigningSecret: 'pc100-fixture-signing' });
    const assignmentDigest = 'f'.repeat(64);
    const [profile] = await db.insert(toolProfiles).values({ companyId, name: 'Authority fixture',
      profileKey: `native:${agentId}:${assignmentDigest}`, metadata: { source: 'paperclip_runner', agentId, assignmentDigest } }).returning();
    const named = await tokenGateway.createNamedGateway({ companyId, body: { name: 'Authority fixture', profileId: profile.id,
      defaultProfileMode: 'gateway_only', agentId, contextScopeType: 'agent', contextScopeId: agentId,
      metadata: { nativeRuntimeAssignmentDigest: assignmentDigest, agentId } } });
    const bearer = await tokenGateway.createNamedGatewayToken({ companyId, gatewayId: named.id,
      body: { name: 'Fixture run', subjectType: 'heartbeat_run', subjectId: runId, clientLabel: 'Fixture',
        ownerNote: 'Disposable synthetic CI credential', allowedActions: ['tools/list', 'tools/call'],
        expiresAt: new Date(Date.now() + 120_000) } });
    const initializeGateway = (bearerToken: string) => tokenGateway.initializeNamedGatewayProtocol({ gatewayId: named.id, bearerToken });
    const authenticated = await initializeGateway(bearer.token);
    assert.deepEqual([authenticated.companyId, authenticated.agentId, authenticated.issueId, authenticated.runId, authenticated.projectId],
      [companyId, agentId, issueId, runId, projectId]);
    await assert.rejects(initializeGateway(''), error => (error as { reasonCode?: string }).reasonCode === 'gateway_token_invalid');
    console.log('Real named gateway required its bearer and independently recovered the trusted run and project from stored state');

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
    await new Promise<void>((resolve, reject) => {
      server.once('error', reject);
      server.listen(0, '127.0.0.1', resolve);
    });
    setupRunnerPrpWebSocketServer(server);
    const address = server.address();
    assert.ok(address && typeof address === 'object' && address.address === '127.0.0.1');
    let checkInstalledOwner: (() => Promise<void>) | undefined;
    if (withCallback) {
      process.env.PAPERCLIP_API_URL = `http://127.0.0.1:${address.port}`;
      callback = await callbackFixture(load, db, { ...binding, projectId }, root, tokenGateway, createAssignedMcpTools,
        installed, () => checkInstalledOwner!());
    }
    assigned = callback?.assigned ?? await createAssignedMcpTools({ gateway, gatewayPublicId, bearerToken: gatewayMarker, companyId });
    const authority = new PaperclipRunnerToolAuthority(db, { ...binding, apiToolsEnabled: false, assignedMcpTools: assigned });
    const getContext = async () => {
      // This read shows what the native authorized server context knows. It is
      // diagnostic evidence. A real dispatch must revalidate with the private lease.
      const context = await authority.execute({ tool: 'get_task_context', arguments: {}, callId: randomUUID() });
      assert.deepEqual([context.company.id, context.actor.id, context.activeTask.id,
        context.activeTask.assigneeAgentId, context.activeTask.executionRunId, context.run.id, context.run.status],
      [companyId, agentId, issueId, agentId, runId, runId, 'running']);
      return { ...binding, projectId: context.activeTask.projectId as string };
    };
    assert.equal((await getContext()).projectId, projectId);
    console.log('Authorized native server context returned current company, agent, issue, run and project');

    const prpUrl = `ws://127.0.0.1:${address.port}/api/runner/v1/connect/${runId}`;

    let core: any;
    checkInstalledOwner = async () => {
      assert.equal(core.activeRunnerConnectionCount(), 1, 'Native lease disconnected before delivery');
      assert.equal((await getContext()).projectId, projectId);
      const active = await initializeGateway(bearer.token);
      assert.deepEqual([active.runId, active.projectId, active.issueId, active.agentId], [runId, projectId, issueId, agentId]);
      const [row] = await db.select({ config: agents.adapterConfig, type: agents.adapterType })
        .from(agents).where(eq(agents.id, agentId));
      assert.equal(row.type, 'paperclip_runner');
      assert.equal(row.config.provider, 'codex');
      assert.equal(core.activeRunnerConnectionCount(), 1, 'Native lease disconnected during revalidation');
    };
    return {
      tools: assigned.definitions(), nameFor, gatewayCalls, privateMarkers: [gatewayMarker, bearer.token, ...(callback ? [callback.privateMarker] : [])],
      registration: (authority: unknown) => {
        core = authority;
        return registerRunnerPrpAuthority({ ...binding, authority });
      },
      callback,
      disconnectLease() {
        assert.equal(core.activeRunnerConnectionCount(), 1);
        core.disconnectActiveRunner();
        assert.equal(core.activeRunnerConnectionCount(), 0);
      },
      async executeCallback(params: Record<string, unknown>) {
        assert.ok(callback);
        const result = await authority.execute({ callId: String(params.callId), tool: String(params.tool), arguments: params.arguments });
        return { success: true, contentItems: [{ type: 'inputText', text: JSON.stringify(result) }] };
      },
      async proveDirectRejection() {
        await new Promise<void>((resolve, reject) => {
          const peer = new WebSocket(prpUrl);
          let upgraded = false;
          const timer = setTimeout(() => { peer.close(); reject(new Error('Uncredentialed PRP peer did not disconnect')); }, 3000);
          peer.addEventListener('open', () => {
            upgraded = true;
            peer.send(JSON.stringify({ protocol: 'paperclip.runner', version: 3, kind: 'event', payload: {} }));
          });
          peer.addEventListener('message', () => { peer.close(); reject(new Error('Unauthenticated event received a PRP response')); });
          // Undici also emits an error when the authenticated-frame gate closes
          // an already upgraded peer without a WebSocket close handshake.
          peer.addEventListener('close', () => {
            clearTimeout(timer);
            if (upgraded) resolve();
            else reject(new Error('Uncredentialed fixture did not reach the PRP frame gate'));
          });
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
        assert.equal((await getContext()).projectId, otherProjectId);
        await assert.rejects(initializeGateway(bearer.token), error => (error as { reasonCode?: string }).reasonCode === 'gateway_token_run_context_invalid');
        console.log('Real named gateway refused a moved issue against the original project in its run snapshot');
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
