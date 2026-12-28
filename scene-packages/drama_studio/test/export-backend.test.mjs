import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import createPackage from "../index.mjs";
import { createEmptyEpisode, episodeStoreKey } from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

async function setup() {
  const mock = createMockFramework();
  const episode = createEmptyEpisode("导出后端测试", "1");
  episode.segments = {
    s01: { segment: "s01", status: "completed", sceneRunId: "source-run", files: ["/source.mp4"] },
  };
  await mock.framework.store.set(episodeStoreKey("导出后端测试", "1"), episode);
  return {
    ...mock,
    pkg: createPackage(mock.framework),
    inputs: { series: "导出后端测试", episode_no: "1", auto_subtitles: false, auto_j_cut_sec: 0, audio_limiter: false },
  };
}

describe("assemble_episode export_backend contract", () => {
  test("missing, empty and null default to concat with fallback enabled", async () => {
    for (const export_backend of [undefined, "", null]) {
      const mock = await setup();
      await mock.pkg.run({ action: "assemble_episode", inputs: { ...mock.inputs, export_backend } });
      expect(mock.exportPlans).toEqual([{
        kind: "episode-video", title: "导出后端测试 第1集",
        segments: [{
          runId: "source-run", files: ["/source.mp4"], audioMode: "raw",
          keepOriginalAudio: false, requiresDialogue: false,
        }], audioLimiter: false, exportBackend: "concat", exportBackendFallback: true,
      }]);
    }
  });

  test("explicit ffmpeg keeps the ffmpeg plan without concat-only keys", async () => {
    const mock = await setup();
    await mock.pkg.run({ action: "assemble_episode", inputs: { ...mock.inputs, export_backend: "ffmpeg" } });
    expect(mock.exportPlans).toEqual([{
      kind: "episode-video", title: "导出后端测试 第1集",
      segments: [{
        runId: "source-run", files: ["/source.mp4"], audioMode: "raw",
        keepOriginalAudio: false, requiresDialogue: false,
      }], audioLimiter: false, exportBackend: "ffmpeg",
    }]);
    expect(Object.hasOwn(mock.exportPlans[0], "exportBackendFallback")).toBe(false);
  });

  test("three segments with both defaults omitted produce a concat plan with zero J-cut", async () => {
    const mock = await setup();
    const key = episodeStoreKey(mock.inputs.series, "1");
    const episode = (await mock.framework.store.get(key)).value;
    episode.segments = {
      s01: { segment: "s01", status: "completed", sceneRunId: "source-a", files: ["/a.mp4"] },
      s02: { segment: "s02", status: "completed", sceneRunId: "source-b", files: ["/b.mp4"] },
      s03: { segment: "s03", status: "completed", sceneRunId: "source-c", files: ["/c.mp4"] },
    };
    await mock.framework.store.set(key, episode);
    await mock.pkg.run({ action: "assemble_episode", inputs: {
      series: mock.inputs.series, episode_no: mock.inputs.episode_no,
      auto_subtitles: false, audio_limiter: false,
    } });
    const plan = mock.exportPlans[0];
    expect(plan.segments.map(entry => entry.runId)).toEqual(["source-a", "source-b", "source-c"]);
    expect(plan.segments.every(entry => !Object.hasOwn(entry, "jCutSec"))).toBe(true);
    expect(plan).toMatchObject({ exportBackend: "concat", exportBackendFallback: true });
    expect(Object.hasOwn(plan, "fallbackReason")).toBe(false);
  });

  test("with the default concat backend, explicit positive J-cut is still sent for host fallback", async () => {
    const mock = await setup();
    const key = episodeStoreKey(mock.inputs.series, "1");
    const episode = (await mock.framework.store.get(key)).value;
    episode.segments = {
      s01: { segment: "s01", status: "completed", sceneRunId: "source-a", files: ["/a.mp4"] },
      s02: { segment: "s02", status: "completed", sceneRunId: "source-b", files: ["/b.mp4"] },
    };
    await mock.framework.store.set(key, episode);
    await mock.pkg.run({ action: "assemble_episode", inputs: {
      series: mock.inputs.series, episode_no: mock.inputs.episode_no,
      auto_subtitles: false, audio_limiter: false, auto_j_cut_sec: 0.2,
    } });
    expect(mock.exportPlans[0].exportBackend).toBe("concat");
    expect(mock.exportPlans[0].segments.map(entry => entry.jCutSec ?? 0)).toEqual([0, 0.2]);
  });

  test("concat opts in with a default true fallback, only exact false disables it", async () => {
    for (const export_backend_fallback of [undefined, true, false, null, 0, "false"]) {
      const mock = await setup();
      await mock.pkg.run({ action: "assemble_episode", inputs: { ...mock.inputs, export_backend: "concat", export_backend_fallback } });
      expect(mock.exportPlans[0]).toMatchObject({
        exportBackend: "concat", exportBackendFallback: export_backend_fallback !== false,
      });
      expect(Object.hasOwn(mock.exportPlans[0], "emitEditingPlan")).toBe(false);
      expect(Object.hasOwn(mock.exportPlans[0], "overlays")).toBe(false);
    }
  });

  test("concat retains auto-subtitle overrides for the host's shared-style eligibility", async () => {
    const mock = await setup();
    const key = episodeStoreKey(mock.inputs.series, "1");
    const episode = (await mock.framework.store.get(key)).value;
    episode.segments.s01.dialogue_lines = ["first subtitle", "second subtitle"];
    await mock.framework.store.set(key, episode);
    await mock.pkg.run({ action: "assemble_episode", inputs: {
      ...mock.inputs, export_backend: "concat", auto_subtitles: true,
      subtitle_style: { position: "center", fontSize: 50, color: "#FF3366", speakerPrefix: false },
    } });
    expect(mock.exportPlans[0].overlays).toHaveLength(2);
    for (const overlay of mock.exportPlans[0].overlays) {
      expect(overlay).toMatchObject({ type: "text", position: "center", fontSize: 50, color: "#FF3366" });
    }
    expect(mock.exportPlans[0]).toMatchObject({ exportBackend: "concat", exportBackendFallback: true });
  });

  test("canonical and legacy alias actions forward backend, edit receipt and fallback reason", async () => {
    for (const action of ["assemble_episode", "rebuild_episode"]) {
      const mock = await setup();
      const receipt = { url: "/export?file=edit_result.json", sha256: "a".repeat(64) };
      const writePlan = mock.framework.localExport.writePlan.bind(mock.framework.localExport);
      mock.framework.localExport.writePlan = async plan => ({
        ...await writePlan(plan), exportBackend: "ffmpeg", editResult: receipt,
        fallbackReason: "unsupported_feature:audioLimiter",
      });
      const result = await mock.pkg.run({ action, inputs: { ...mock.inputs, export_backend: "concat" } });
      expect(result.outputs.exportBackend).toBe("ffmpeg");
      expect(result.outputs.editResult).toEqual(receipt);
      expect(result.outputs.fallbackReason).toBe("unsupported_feature:audioLimiter");
      expect(result.outputs.file).toContain("/export");
    }
  });

  test("successful concat forwards the receipt without inventing a fallback reason", async () => {
    const mock = await setup();
    const receipt = { url: "/export?file=edit_result.json", sha256: "b".repeat(64) };
    mock.framework.localExport.writePlan = async () => ({ url: "/export", exportBackend: "concat", editResult: receipt });
    const result = await mock.pkg.run({ action: "assemble_episode", inputs: { ...mock.inputs, export_backend: "concat" } });
    expect(result.outputs.exportBackend).toBe("concat");
    expect(result.outputs.editResult).toEqual(receipt);
    expect(Object.hasOwn(result.outputs, "fallbackReason")).toBe(false);
  });

  test("effective J/L seconds and limiter pass through canonical and alias results without inventing values", async () => {
    for (const action of ["assemble_episode", "rebuild_episode"]) {
      const mock = await setup();
      mock.framework.localExport.writePlan = async () => ({
        url: "/export", exportBackend: "ffmpeg", effectiveJCutSec: [0, 0.2],
        effectiveLCutSec: [0.3, 0], audioLimiter: false, fallbackReason: "unsupported_feature:jCutSec",
      });
      const result = await mock.pkg.run({ action, inputs: { ...mock.inputs, export_backend: "concat" } });
      expect(result.outputs.effectiveJCutSec).toEqual([0, 0.2]);
      expect(result.outputs.effectiveLCutSec).toEqual([0.3, 0]);
      expect(result.outputs.audioLimiter).toBe(false);
      expect(result.outputs.fallbackReason).toBe("unsupported_feature:jCutSec");
    }
  });

  test("default auto J-cut is zero; explicit positive values stay on the second business segment only", async () => {
    for (const export_backend of [undefined, "concat"]) {
      for (const [auto_j_cut_sec, expectedJ] of [[undefined, 0], [null, 0], [0, 0], [0.2, 0.2],
        ["", 0], [" ", 0], ["0", 0], ["0.2", 0.2], [" 0.2 ", 0.2], ["1e-1", 0.1], ["bogus", 0], ["0x1", 1]]) {
        const mock = await setup();
        const key = episodeStoreKey(mock.inputs.series, "1");
        const episode = (await mock.framework.store.get(key)).value;
        episode.segments = {
          s01: { segment: "s01", status: "completed", sceneRunId: "first", files: ["/first.mp4"], subClips: [
            { runId: "first-a", files: ["/first-a.mp4"] }, { runId: "first-b", files: ["/first-b.mp4"] },
          ] },
          s02: { segment: "s02", status: "completed", sceneRunId: "second", files: ["/second.mp4"], subClips: [
            { runId: "second-a", files: ["/second-a.mp4"] }, { runId: "second-b", files: ["/second-b.mp4"] },
          ] },
        };
        await mock.framework.store.set(key, episode);
        await mock.pkg.run({ action: "assemble_episode", inputs: { ...mock.inputs, auto_j_cut_sec, export_backend } });
        const entries = mock.exportPlans[0].segments;
        expect(entries.map(entry => entry.runId)).toEqual(["first-a", "first-b", "second-a", "second-b"]);
        expect(entries.map(entry => entry.jCutSec ?? 0)).toEqual([0, 0, expectedJ, 0]);
        expect(entries.some(entry => Object.hasOwn(entry, "lCutSec"))).toBe(false);
      }
    }
  });

  test("invalid nonempty backend rejects before exporting or updating the ledger", async () => {
    for (const export_backend of [" ", "CONCAT", "ffmpeg ", "bogus", true, 1, {}, []]) {
      const mock = await setup();
      const before = await mock.framework.store.get(episodeStoreKey(mock.inputs.series, "1"));
      await expect(mock.pkg.run({ action: "assemble_episode", inputs: { ...mock.inputs, export_backend } }))
        .rejects.toThrow("export_backend");
      expect(mock.exportPlans).toHaveLength(0);
      expect(await mock.framework.store.get(episodeStoreKey(mock.inputs.series, "1"))).toEqual(before);
    }
  });

  test("manifest exposes optional select and boolean through stage and MCP inputFields", () => {
    const manifest = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8")).zaneScenePackage;
    expect(manifest.inputs.find(field => field.key === "export_backend")).toMatchObject({
      type: "select", options: ["ffmpeg", "concat"], defaultValue: "concat", required: false,
    });
    expect(manifest.inputs.find(field => field.key === "export_backend_fallback")).toMatchObject({
      type: "boolean", defaultValue: true, required: false,
    });
    expect(manifest.inputs.find(field => field.key === "auto_j_cut_sec")).toMatchObject({
      type: "number", defaultValue: 0, required: false,
    });
    const stage = manifest.presentation.workspace.multiTurn.stageActions.find(item => item.action === "assemble_episode");
    const action = manifest.mcp.actions.find(item => item.action === "assemble_episode");
    for (const field of ["export_backend", "export_backend_fallback", "auto_j_cut_sec"]) {
      expect(stage.inputFields).toContain(field);
      expect(action.inputFields).toContain(field);
      expect(action.requiredFields).not.toContain(field);
    }
    expect(stage.showInputFields).toBe(true);
  });
});
