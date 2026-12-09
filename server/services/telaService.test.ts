import assert from "node:assert/strict";
import { mkdtemp, mkdir, realpath, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { SqliteStore } from "../storage/sqliteStore.js";
import { TelaService } from "./telaService.js";

test("Tela settings, inventory and readiness use one revisioned system configuration", async t => {
  const root = await realpath(await mkdtemp(path.join(os.tmpdir(), "zane-tela-")));
  const store = new SqliteStore(path.join(root, "tela.sqlite"));
  t.after(async () => { store.close(); await rm(root, { recursive: true, force: true }); });
  const commands: string[][] = [];
  const service = new TelaService(store, async (_file, args) => {
    commands.push(args);
    return { code: 0, stdout: args[0] === "doctor" ? '{"ok":true,"gpu":{"ok":true,"support":"supported"}}' : "sfumato tela 0.4.2 (abi v1)", stderr: "" };
  });
  const exe = path.join(root, "tela.exe");
  await writeFile(exe, "fixture");
  const models = path.join(root, "models");
  for (const [folder, names] of Object.entries({ diffusion_models: ["a.safetensors", "b.safetensors", "other.txt"], text_encoders: ["text.safetensors"], vae: ["video.safetensors", "audio.safetensors"], "loras/h3": ["a.safetensors", "b.safetensors", "partial.safetensors.part"] })) {
    await mkdir(path.join(models, folder), { recursive: true });
    for (const name of names) await writeFile(path.join(models, folder, name), "fixture");
  }
  assert.equal(service.read().revision, 0);
  assert.equal(service.read().serveEnabled, false);
  assert.equal(service.read().serveIdleFreeSeconds, 180);
  assert.equal(service.read().timeoutMinutes, 120);
  const update = { revision: 0, enabled: true, executablePath: exe, modelsPath: models, checkpoints: { fl2va: "a.safetensors" }, textEncoder: "text.safetensors", videoVae: "video.safetensors", audioVae: "audio.safetensors", loras: { fl2va: { file: "h3/a.safetensors" } } };
  assert.throws(() => service.update({ ...update, textEncoder: "../text.safetensors" }), { code: "TELA_INVALID_SETTINGS" });
  assert.throws(() => service.update({ ...update, loras: { fl2va: { file: "h3/../a.safetensors" } } }), { code: "TELA_INVALID_SETTINGS" });
  assert.throws(() => service.update({ ...update, checkpoints: {} }), { code: "TELA_INVALID_SETTINGS" });
  assert.equal(service.update(update).revision, 1);
  assert.throws(() => service.update(update), { code: "RESOURCE_REVISION_CONFLICT" });
  const saved = service.update({ ...update, revision: service.read().revision, serveEnabled: true, serveIdleFreeSeconds: 0 });
  assert.equal(saved.revision, 2);
  assert.equal(saved.serveEnabled, true);
  assert.equal(saved.serveIdleFreeSeconds, 0);
  assert.throws(
    () => service.update({ ...update, revision: saved.revision, serveIdleFreeSeconds: 3601 }),
    { code: "TELA_INVALID_SETTINGS" },
  );
  assert.equal(service.read().checkpoints.fl2va, "a.safetensors");
  const modelArguments = await service.modelArguments(service.read(), "fl2va");
  assert.equal(modelArguments.at(-1), `${path.join(models, "loras", "h3", "a.safetensors")}:1`);
  assert.deepEqual(commands, []);
  const first = await service.inventory({ directory: "diffusion_models", limit: 1 });
  assert.equal(first.items[0]?.name, "a.safetensors");
  assert.equal(first.nextOffset, 1);
  assert.equal((await service.inventory({ directory: "diffusion_models", offset: 1 })).nextOffset, null);
  const loraPage = await service.inventory({ directory: "loras", limit: 1 });
  assert.equal(loraPage.items[0]?.name, "h3/a.safetensors");
  assert.equal(loraPage.nextOffset, 1);
  const nextLoraPage = await service.inventory({ directory: "loras", offset: 1, limit: 1 });
  assert.equal(nextLoraPage.items[0]?.name, "h3/b.safetensors");
  assert.equal(nextLoraPage.nextOffset, null);
  assert.equal((await service.check()).ready, true);
  assert.deepEqual(commands.map(args => args[0]), ["--version", "doctor"]);
  await rm(path.join(models, "loras", "h3", "a.safetensors"));
  assert.equal((await service.check()).checks.some(check => check.code === "TELA_MODEL_FILE_MISSING"), true);
});

test("Tela 设置更新后通知 serve 生命周期", async t => {
  const root = await mkdtemp(path.join(os.tmpdir(), "zane-tela-callback-"));
  const store = new SqliteStore(path.join(root, "tela.sqlite"));
  t.after(async () => { store.close(); await rm(root, { recursive: true, force: true }); });
  const updates: boolean[] = [];
  const service = new TelaService(store, async () => ({ code: 0, stdout: "", stderr: "" }), settings => updates.push(settings.serveEnabled));
  const exe = path.join(root, "tela.exe");
  await writeFile(exe, "fixture");
  const base = { revision: 0, enabled: true, executablePath: exe, modelsPath: root, checkpoints: { ref2va: "a.safetensors" }, textEncoder: "a.safetensors", videoVae: "a.safetensors", audioVae: "a.safetensors" };
  assert.throws(() => service.update({ ...base, textEncoder: "../a.safetensors" }), { code: "TELA_INVALID_SETTINGS" });
  assert.deepEqual(updates, []);
  service.update({ ...base, serveEnabled: true });
  assert.deepEqual(updates, [true]);
});
