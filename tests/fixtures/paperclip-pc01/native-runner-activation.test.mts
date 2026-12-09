import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { fixtureActivation } from "./native-runner-activation.mts";

const generation = "a".repeat(64);
const moduleUrl = new URL("./native-runner-activation.mts", import.meta.url).href;
function fixture(t: TestContext) {
  const directory = mkdtempSync(join(tmpdir(), "pc01-activation-"));
  t.after(() => rmSync(directory, { force: true, recursive: true }));
  return { directory, marker: join(directory, "synthetic-project-access") };
}

function launch(marker: string) {
  const child = spawnSync(process.execPath, ["-e",
    "require('node:fs').writeFileSync(process.argv[1], 'access\\n', { flag: 'a' });", marker]);
  assert.equal(child.status, 0, child.stderr.toString());
  return "launched";
}

function assertRecoveredRefuses(directory: string, marker: string) {
  const recovered = spawnSync(process.execPath, ["--input-type=module", "-e", `
    import assert from "node:assert/strict";
    import { writeFileSync } from "node:fs";
    import { fixtureActivation } from ${JSON.stringify(moduleUrl)};
    const [directory, generation, marker] = process.argv.slice(1);
    const gate = fixtureActivation(directory, generation, "recovered");
    assert.equal(gate.stopped(), false);
    const launch = () => writeFileSync(marker, "unexpected access");
    assert.equal(gate.start(generation, launch), null);
    assert.equal(gate.start(generation, launch), null);
  `, directory, generation, marker]);
  assert.equal(recovered.status, 0, recovered.stderr.toString());
  assert.equal(existsSync(marker), false);
}

test("start wins once; Stop fences further admission", t => {
  const { directory, marker } = fixture(t);
  const gate = fixtureActivation(directory, generation, "fresh");
  assert.equal(gate.start("b".repeat(64), () => launch(marker)), null);
  assert.equal(gate.start(generation, () => launch(marker)), "launched");
  assert.equal(gate.start(generation, () => launch(marker)), null);
  gate.stop();
  assert.equal(gate.start(generation, () => launch(marker)), null);
  assert.equal(readFileSync(marker, "utf8"), "access\n");
});

test("Stop acknowledges durable denial before delayed approval and after recovery", async t => {
  const { directory, marker } = fixture(t);
  const gate = fixtureActivation(directory, generation, "fresh");
  const response = Promise.withResolvers<string>();
  const pending = response.promise.then(approval => gate.start(approval, () => launch(marker)));
  gate.stop();
  assert.equal(gate.stopped(), true);
  assert.equal(readFileSync(join(directory, generation), "utf8"), "stopped\n");
  response.resolve(generation);
  assert.equal(await pending, null);
  assert.equal(gate.start(generation, () => launch(marker)), null);
  assertRecoveredRefuses(directory, marker);
});

test("failed Stop retains its fence when storage returns before delayed approval", async t => {
  const { directory, marker } = fixture(t);
  const state = join(directory, "state");
  const offline = join(directory, "offline");
  mkdirSync(state);
  const gate = fixtureActivation(state, generation, "fresh");
  const response = Promise.withResolvers<string>();
  const pending = response.promise.then(approval => gate.start(approval, () => launch(marker)));
  renameSync(state, offline);
  assert.throws(() => gate.stop(), { code: "ENOENT" });
  assert.throws(() => gate.stop(), { code: "ENOENT" });
  assert.equal(gate.stopped(), false);
  renameSync(offline, state);
  assert.equal(existsSync(join(state, generation)), false);
  response.resolve(generation);
  assert.equal(await pending, null);
  assert.equal(gate.start(generation, () => launch(marker)), null);
  assert.equal(gate.stopped(), false);
  gate.stop();
  assert.equal(gate.stopped(), true);
  assert.equal(readFileSync(join(state, generation), "utf8"), "stopped\n");
  assert.equal(gate.start(generation, () => launch(marker)), null);
  assert.equal(existsSync(marker), false);
});

test("a restarted provider cannot resume an existing generation with missing or old state", t => {
  const { directory, marker } = fixture(t);
  const state = join(directory, generation);
  assertRecoveredRefuses(directory, marker);
  assert.equal(existsSync(state), false);
  writeFileSync(state, "started\n");
  assertRecoveredRefuses(directory, marker);
  assert.equal(readFileSync(state, "utf8"), "started\n");
});

test("unreadable state prevents both admission and a Stop acknowledgment", t => {
  const { directory, marker } = fixture(t);
  const gate = fixtureActivation(join(directory, "missing"), generation, "fresh");
  assert.throws(() => gate.start(generation, () => launch(marker)));
  assert.throws(() => gate.stop());
  assert.equal(gate.stopped(), false);
  const corrupted = fixtureActivation(directory, generation, "fresh");
  writeFileSync(join(directory, generation), "unknown");
  assert.throws(() => corrupted.start(generation, () => launch(marker)));
  assert.equal(existsSync(marker), false);
});
