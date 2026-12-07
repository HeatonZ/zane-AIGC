import assert from "node:assert/strict";
import { test } from "node:test";
import { runTelaCommand } from "./telaProcess.js";

test("the Tela subprocess receives the model root and returns bounded diagnostics", async () => {
  const result = await runTelaCommand(process.execPath, ["-e", 'process.stdout.write(process.env.TELA_MODELS); process.stderr.write("x".repeat(16000)); process.exitCode = 7'], { modelsPath: "fixture models", timeoutMs: 5000 });
  assert.equal(result.code, 7);
  assert.equal(result.stdout, "fixture models");
  assert.equal(result.stderr.length, 8192);
});

test("aborting a running CLI rejects only after the child has stopped", async () => {
  const controller = new AbortController();
  let childPid: number | undefined;
  await assert.rejects(runTelaCommand(process.execPath, ["-e", "setInterval(() => {}, 500)"], {
    modelsPath: "fixture models", timeoutMs: 5000, signal: controller.signal,
    onSpawn: async pid => { childPid = pid; controller.abort(); },
  }), { name: "AbortError" });
  assert.ok(childPid);
  assert.throws(() => process.kill(childPid!, 0), { code: "ESRCH" });
});
