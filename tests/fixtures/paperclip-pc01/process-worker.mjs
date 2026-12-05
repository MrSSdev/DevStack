import { readFileSync, unlinkSync } from "node:fs";

const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const [expectedIssue, expectedProject] = process.argv.slice(2);
const {
  PAPERCLIP_API_URL: api,
  PAPERCLIP_API_KEY: token,
  PAPERCLIP_RUN_ID: runId,
  PAPERCLIP_COMPANY_ID: companyId,
  PAPERCLIP_AGENT_ID: agentId,
} = process.env;

function requireCheck(condition, label) {
  if (!condition) throw new Error(label);
}

async function request(path, method = "GET", body) {
  const response = await fetch(api + path, {
    method,
    headers: {
      authorization: "Bearer " + token,
      "x-paperclip-run-id": runId,
      "content-type": "application/json",
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    redirect: "error",
    signal: AbortSignal.timeout(5000),
  });
  requireCheck(response.ok, method + " " + path.split("/")[1] + " rejected with HTTP " + response.status);
  return response.json();
}

async function main() {
  const processStatus = readFileSync("/proc/self/status", "utf8");
  requireCheck(process.getuid() > 0 && !process.getgroups().includes(0), "worker needs an unprivileged UID and GIDs");
  requireCheck(/^NoNewPrivs:\s+1$/m.test(processStatus) && /^CapEff:\s+0+$/m.test(processStatus), "worker needs no-new-privileges and zero effective capabilities");
  requireCheck([expectedIssue, expectedProject, runId, companyId, agentId].every((value) => uuid.test(value)), "fixture needs canonical identifiers");
  requireCheck(Boolean(token) && !process.env.PAPERCLIP_AGENT_JWT_SECRET && !process.env.BETTER_AUTH_SECRET, "worker needs only its minted run credential");
  requireCheck(/^http:\/\/127\.0\.0\.1:[0-9]+$/.test(api), "worker endpoint must be loopback");
  requireCheck(readFileSync("pc01-marker.txt", "utf8") === "devstack-pc01:project-a\n", "worker did not read the synthetic workspace marker");

  const run = await request("/api/heartbeat-runs/" + runId);
  requireCheck(run.id === runId && run.companyId === companyId && run.agentId === agentId && run.issueId === expectedIssue, "run does not bind the configured synthetic task");
  const issue = await request("/api/issues/" + expectedIssue);
  requireCheck(issue.id === expectedIssue && issue.companyId === companyId && issue.projectId === expectedProject && issue.assigneeAgentId === agentId, "synthetic task binding mismatch");

  const marker = "devstack-paperclip-process:" + runId;
  const comment = await request("/api/issues/" + expectedIssue + "/comments", "POST", { body: marker });
  requireCheck(uuid.test(comment.id) && comment.authorAgentId === agentId, "receipt was not attributed to the fixture process");
  console.log(JSON.stringify({ marker, uid: process.getuid() }));
  try {
    unlinkSync("pc01-fail-first");
    process.exitCode = 1;
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
}

try {
  await main();
} catch (error) {
  // The fixed labels above are safe to preserve in the run result.
  console.error(error instanceof Error && error.constructor === Error ? error.message : "fixture worker failed");
  process.exitCode = 1;
}
