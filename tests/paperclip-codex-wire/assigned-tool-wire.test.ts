import { createHash, randomUUID } from "node:crypto";
import { createReadStream } from "node:fs";
import { mkdir, mkdtemp, readFile, readlink, realpath, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { agents, companies, createDb, heartbeatRuns, issues } from "@paperclipai/db";
import { eq } from "drizzle-orm";
import { expect, it } from "vitest";
import { startRecoveryPostgres } from "../../__tests__/helpers/recovery-postgres.js";
import { createRunnerdCodexTransport } from "../../vendor/paperclip-runner/index.js";
import type { ToolGatewayService } from "../tool-gateway.js";
import { createAssignedMcpTools } from "./assigned-mcp-tools.js";
import { PaperclipRunnerToolAuthority } from "./paperclip-runner-tool-authority.js";

it("dispatches an assigned read over native Codex PRP without checkout delivery", async () => {
  const runnerPath = process.env.PC100_RUNNER_PATH;
  const expectedDigest = process.env.PC100_RUNNER_SHA256;
  if (!runnerPath || !expectedDigest) throw new Error("Runner build identity is required");
  expect(await realpath(runnerPath)).toBe(runnerPath);
  const database = await startRecoveryPostgres("pc100-assigned-tool-db-");
  const root = await mkdtemp(join(tmpdir(), "pc100-assigned-tool-"));
  try {
    const db = createDb(database.connectionString);
    const [companyId, agentId, issueId, runId] = Array.from({ length: 4 }, () => randomUUID());
    await db.insert(companies).values({ id: companyId, name: "Wire fixture", issuePrefix: "PCT", issueCounter: 1 });
    await db.insert(agents).values({ id: agentId, companyId, name: "Wire agent", adapterType: "paperclip_runner", adapterConfig: { provider: "codex" }, status: "active" });
    await db.insert(issues).values({ id: issueId, companyId, issueNumber: 1, identifier: "PCT-1", title: "Read one synthetic project file", status: "in_progress", workMode: "standard", assigneeAgentId: agentId });
    await db.insert(heartbeatRuns).values({ id: runId, companyId, agentId, status: "running", runtimeMode: "native", nativeIssueId: issueId, invocationSource: "assignment", triggerDetail: "system", contextSnapshot: { issueId } });
    await db.update(issues).set({ executionRunId: runId }).where(eq(issues.id, issueId));

    const workspace = join(root, "neutral-workspace");
    const fixtureProject = join(root, "fixture-project");
    const providerHome = join(root, "source-provider-home");
    const stateDirectory = join(root, "runner-state");
    const syntheticMarker = "pc100-private-home-marker";
    const fixtureBinding = "pc100-static-gateway-fixture";
    const resultText = "content from the fixture gateway";
    const gatewayCalls: unknown[] = [];
    const authorityCalls: string[] = [];
    await mkdir(workspace, { mode: 0o700 });
    await mkdir(fixtureProject, { mode: 0o700 });
    await mkdir(providerHome, { mode: 0o700 });
    await writeFile(join(fixtureProject, "fixture.txt"), resultText, { mode: 0o600 });
    // Deliberately unusable as authentication. This tests file placement only.
    await writeFile(join(providerHome, "auth.json"), JSON.stringify({ inert: syntheticMarker }), { mode: 0o600 });
    const gateway = {
      listToolsForNamedGateway: async () => [{
        name: "fixture:project_read", displayName: "Read fixture", description: "Read a synthetic file.",
        parametersSchema: { type: "object", properties: { path: { type: "string" } }, required: ["path"], additionalProperties: false },
        pluginId: "fixture", providerType: "mcp_remote_http", risk: "read",
      }],
      executeTool: async (call: { parameters: { path: string } }) => {
        gatewayCalls.push(call);
        if (call.parameters.path !== "fixture.txt") throw new Error("Fixture path unavailable");
        return { status: "completed", result: { content: await readFile(join(fixtureProject, "fixture.txt"), "utf8") } };
      },
    } as unknown as ToolGatewayService;
    const assigned = await createAssignedMcpTools({ gateway, gatewayPublicId: "fixture", bearerToken: fixtureBinding, companyId });
    const authority = new PaperclipRunnerToolAuthority(db, { companyId, agentId, issueId, runId, apiToolsEnabled: false, assignedMcpTools: assigned });
    const [read] = assigned.definitions();
    const provider = join(root, "mock-app-server.mjs");
    const evidence = join(root, "mock-receipts.json");
    await writeFile(provider, `#!${process.execPath}
import assert from 'node:assert/strict';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
const send = value => process.stdout.write(JSON.stringify(value) + '\\n');
const thread = 'pc100-thread', turn = 'pc100-turn', tool = ${JSON.stringify(read.name)};
const expectedWorkspace = ${JSON.stringify(workspace)};
const projectPath = ${JSON.stringify(fixtureProject)};
const marker = ${JSON.stringify(syntheticMarker)}, gatewayBinding = ${JSON.stringify(fixtureBinding)};
const receipts = [];
const call = (id, path) => send({id,method:'item/tool/call',params:{threadId:thread,turnId:turn,itemId:id,callId:id,tool,arguments:{path}}});
assert.ok(!JSON.stringify(process.env).includes(gatewayBinding));
assert.ok(!JSON.stringify(process.env).includes(projectPath));
assert.ok(!process.env.OPENAI_API_KEY && !process.env.CODEX_API_KEY);
for await (const raw of createInterface({input:process.stdin})) {
  assert.ok(!raw.includes(marker) && !raw.includes(gatewayBinding) && !raw.includes(projectPath));
  const message = JSON.parse(raw);
  if (!message.method) {
    if (message.id === 'valid') {
      assert.equal(message.result.success, true);
      const result = JSON.parse(message.result.contentItems[0].text);
      assert.equal((result.result ?? result).content, ${JSON.stringify(resultText)});
      receipts.push('assigned response');
      call('malformed', 17);
    } else if (message.id === 'malformed') {
      assert.equal(message.result.success, false);
      receipts.push('malformed rejected');
      call('stale', 'fixture.txt');
    } else if (message.id === 'stale') {
      assert.equal(message.result.success, false);
      assert.match(message.result.contentItems[0].text, /paperclip_runner_tool_binding_not_authorized/);
      receipts.push('stale binding rejected');
      writeFileSync(${JSON.stringify(evidence)}, JSON.stringify(receipts));
      send({method:'item/completed',params:{threadId:thread,turnId:turn,item:{id:'proof',type:'agentMessage',text:'wire verified'}}});
      send({method:'turn/completed',params:{turn:{id:turn,status:'completed'}}});
    }
    continue;
  }
  if (message.method === 'initialize') send({id:message.id,result:{userAgent:'pc100-fixture'}});
  else if (message.method === 'thread/start') {
    assert.equal(message.params.cwd, expectedWorkspace);
    assert.ok(!existsSync(join(expectedWorkspace, '.git')) && !existsSync(join(expectedWorkspace, 'fixture.txt')));
    assert.ok(message.params.dynamicTools.some(entry => entry.name === tool));
    assert.equal(JSON.parse(readFileSync(join(process.env.CODEX_HOME, 'auth.json'), 'utf8')).inert, marker);
    send({id:message.id,result:{thread:{id:thread,sessionId:'pc100-session'}}});
  } else if (message.method === 'turn/start') {
    send({id:message.id,result:{turn:{id:turn,status:'inProgress'}}});
    send({method:'turn/started',params:{turn:{id:turn}}});
    call('valid', 'fixture.txt');
  } else if (message.id !== undefined) send({id:message.id,result:{}});
}
`, { mode: 0o700 });

    const bundle = createRunnerdCodexTransport({
      runnerBinary: runnerPath, codexCommand: provider, codexArgs: [],
      stateDirectory, sourceCodexHome: providerHome, environment: {},
      lifecyclePolicy: { mode: "per_turn", idleTimeoutMs: null },
      prpIdentity: { runnerInstanceId: "pc100-runner", environmentLeaseId: "pc100-environment", runId,
        normalizedSessionId: "pc100-session", turnId: "pc100-turn", itemId: "pc100-item" },
    });
    const response = (success: boolean, text: string) => ({ success, contentItems: [{ type: "inputText", text }] });
    bundle.transport.setServerRequestHandler(async ({ params }) => {
      const callId = String(params.callId);
      authorityCalls.push(callId);
      try {
        const result = await authority.execute({ callId, tool: String(params.tool), arguments: params.arguments });
        if (callId === "valid") await db.update(issues).set({ executionRunId: null }).where(eq(issues.id, issueId));
        return response(true, JSON.stringify(result));
      } catch (error) {
        if (callId !== "stale" || !(error instanceof Error) || error.message !== "paperclip_runner_tool_binding_not_authorized") throw error;
        return response(false, error.message);
      }
    });
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      await bundle.transport.request("initialize", {});
      await bundle.transport.request("thread/start", { cwd: workspace, dynamicTools: authority.definitions() });
      const runnerPid = bundle.evidence().runnerPid;
      if (!runnerPid) throw new Error("Runner did not report a live PID after opening the thread");
      const executable = `/proc/${runnerPid}/exe`;
      expect(await readlink(executable)).toBe(runnerPath);
      const digest = createHash("sha256");
      for await (const chunk of createReadStream(executable)) digest.update(chunk);
      const launchedDigest = digest.digest("hex");
      expect(launchedDigest).toBe(expectedDigest);
      console.log(`Live Runner PID ${runnerPid} executable ${runnerPath} matched build SHA-256 ${launchedDigest}`);
      await bundle.transport.request("turn/start", { input: [{ type: "text", text: "Read the assigned synthetic fixture." }] });
      await Promise.race([
        (async () => {
          for await (const notification of bundle.transport.notifications()) {
            if (notification.method === "turn/completed") return;
          }
          throw new Error("No terminal provider notification");
        })(),
        new Promise<never>((_, reject) => {
          timer = setTimeout(() => reject(new Error("Mock did not finish the wire sequence")), 12_000);
        }),
      ]);
      expect(JSON.parse(await readFile(evidence, "utf8"))).toEqual(["assigned response", "malformed rejected", "stale binding rejected"]);
      expect(authorityCalls).toEqual(["valid", "stale"]);
      expect(gatewayCalls).toEqual([{ gatewayPublicId: "fixture", sessionToken: fixtureBinding, tool: "fixture:project_read", parameters: { path: "fixture.txt" } }]);
      expect(bundle.evidence().diagnostics).toContain("runnerd authenticated to the durable PRP control plane");
    } finally {
      clearTimeout(timer);
      await bundle.transport.close();
      assigned.close();
    }
  } finally {
    await database.cleanup();
    await rm(root, { recursive: true, force: true });
  }
}, 65_000);
