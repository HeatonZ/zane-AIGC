import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import createPackage from "../index.mjs";
import { createEmptyEpisode, episodeStoreKey } from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

const SERIES = "编辑计划导入";
const BASE_INPUTS = { series: SERIES, episode_no: "1", auto_j_cut_sec: 0, audio_limiter: false };

function makeSegment(segment, filename) {
  return {
    segment,
    status: "completed",
    sceneRunId: `run-${segment}`,
    files: [`/api/v1/self/runs/run-${segment}/media/${filename}`],
    qc: { probe: { durationSec: 6 } },
  };
}

function defaultSegments() {
  return {
    s01: makeSegment("s01", "scene-a.mp4"),
    s02: makeSegment("s02", "scene-b.mp4"),
  };
}

async function setup(segments = defaultSegments()) {
  const mock = createMockFramework();
  const episode = createEmptyEpisode(SERIES, "1");
  episode.segments = segments;
  await mock.framework.store.set(episodeStoreKey(SERIES, "1"), episode);
  return { mock, pkg: createPackage(mock.framework) };
}

function media(id, filename, kind = "video") {
  return { id, kind, path: `C:\\exports\\${filename}` };
}

function clip(mediaId, sourceIn, sourceOut, speed = 1) {
  return { media: mediaId, start: 0, sourceIn, sourceOut, speed, audio: "mute", allowSpeedWithAudio: false };
}

function editingPlan({ schema = "zane.editing_plan/v1", media: mediaList, clips, captions, audio = [], title }) {
  return {
    schema,
    planId: "editing-plan-test",
    origin: { package: "drama_studio", runId: "plan-run" },
    project: {
      name: "编辑计划测试",
      dir: "C:\\exports",
      canvas: { width: 720, height: 1280, rateNum: 24, rateDen: 1 },
    },
    media: mediaList,
    clips,
    audio,
    export: { output: "final.mp4" },
    ...(captions ? { captions } : {}),
    ...(title ? { title } : {}),
  };
}

function runImport(pkg, plan, extra = {}) {
  return pkg.run({
    action: "assemble_episode",
    inputs: { ...BASE_INPUTS, editing_plan: plan, ...extra },
  });
}

describe("assemble_episode editing_plan import", () => {
  test("manifest 暴露可选的 editing_plan JSON 字段", () => {
    const manifest = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8")).zaneScenePackage;
    const field = manifest.inputs.find(item => item.key === "editing_plan");
    expect(field).toMatchObject({ type: "json", required: false });
    expect(field.label).toContain("zane.editing_plan/v1");
    expect(field.label).toContain("audio/title 非空暂不支持");
    const stage = manifest.presentation.workspace.multiTurn.stageActions.find(item => item.action === "assemble_episode");
    expect(stage.inputFields).toContain("editing_plan");
    const tool = manifest.mcp.actions.find(item => item.action === "assemble_episode");
    expect(tool.inputFields).toContain("editing_plan");
    expect(tool.requiredFields).not.toContain("editing_plan");
  });

  test("JSON 字符串导入 2 个 clip：按 media basename 映射并应用 trim", async () => {
    const { mock, pkg } = await setup();
    const plan = editingPlan({
      media: [
        media("media-01", "media-01-scene-a-1a2b3c4d.mp4"),
        media("media-02", "media-02-scene-b-5e6f7a8b.mp4"),
      ],
      clips: [clip("media-01", 1.25, 3.75), clip("media-02", 0.5, 2)],
    });

    const result = await runImport(pkg, JSON.stringify(plan));
    expect(mock.exportPlans).toHaveLength(1);
    expect(mock.exportPlans[0].kind).toBe("episode-video");
    expect(mock.exportPlans[0].segments.map(item => item.runId)).toEqual(["run-s01", "run-s02"]);
    expect(mock.exportPlans[0].segments[0]).toMatchObject({ trimStart: 1.25, trimEnd: 3.75, durationSec: 2.5 });
    expect(mock.exportPlans[0].segments[1]).toMatchObject({ trimStart: 0.5, trimEnd: 2, durationSec: 1.5 });
    expect(result.outputs.segments).toEqual(["s01", "s02"]);
    expect(result.outputs.editingPlanImport).toEqual({
      clips: [
        { segment: "s01", trim_start: 1.25, trim_end: 3.75, duration_sec: 2.5 },
        { segment: "s02", trim_start: 0.5, trim_end: 2, duration_sec: 1.5 },
      ],
      captionsMapped: 0,
      usedOrderFallback: false,
    });
    expect(Object.hasOwn(result.outputs, "warnings")).toBe(false);
  });

  test("保持 plan clips 顺序，media 映射到重排后的 segment", async () => {
    const { mock, pkg } = await setup();
    const plan = editingPlan({
      media: [
        media("media-01", "media-01-scene-b-aaaabbbb.mp4"),
        media("media-02", "media-02-scene-a-ccccdddd.mp4"),
      ],
      clips: [clip("media-01", 0.2, 1.7), clip("media-02", 0.4, 2.4)],
    });

    const result = await runImport(pkg, plan);
    expect(mock.exportPlans[0].segments.map(item => item.runId)).toEqual(["run-s02", "run-s01"]);
    expect(result.outputs.segments).toEqual(["s02", "s01"]);
    expect(result.outputs.editingPlanImport).toMatchObject({
      usedOrderFallback: false,
      clips: [
        { segment: "s02", trim_start: 0.2, trim_end: 1.7, duration_sec: 1.5 },
        { segment: "s01", trim_start: 0.4, trim_end: 2.4, duration_sec: 2 },
      ],
    });
  });

  test("captions 转为 text overlays 并关闭自动字幕避免重复", async () => {
    const segments = defaultSegments();
    segments.s01.dialogue_lines = ["不应自动叠加的对白字幕"];
    const { mock, pkg } = await setup(segments);
    const plan = editingPlan({
      media: [
        media("media-01", "media-01-scene-a-0a1b2c3d.mp4"),
        media("media-02", "media-02-scene-b-4e5f6a7b.mp4"),
      ],
      clips: [clip("media-01", 0, 2), clip("media-02", 0, 2)],
      captions: {
        burn: true,
        style: { fontSize: 0.04 },
        cues: [
          { start: 0.25, end: 1.25, text: "第一句" },
          { start: 2.5, end: 3.5, text: "第二句" },
        ],
      },
    });

    const result = await runImport(pkg, plan);
    expect(mock.exportPlans[0].overlays).toEqual([
      { type: "text", text: "第一句", startSec: 0.25, endSec: 1.25, position: "bottom", fontSize: 77 },
      { type: "text", text: "第二句", startSec: 2.5, endSec: 3.5, position: "bottom", fontSize: 77 },
    ]);
    expect(mock.exportPlans[0].overlays.some(item => item.text.includes("不应自动叠加"))).toBe(false);
    expect(result.outputs.editingPlanImport.captionsMapped).toBe(2);
    expect(result.outputs.overlayCount).toBeUndefined();
  });

  test("plan.audio 非空明确报 EDITING_PLAN_UNSUPPORTED", async () => {
    const { pkg } = await setup();
    const plan = editingPlan({
      media: [media("media-01", "media-01-scene-a-1a2b3c4d.mp4")],
      clips: [clip("media-01", 0, 2)],
      audio: [{ id: "narration-01", media: "media-01", start: 0, role: "narration" }],
    });
    await expect(runImport(pkg, plan)).rejects.toThrow("EDITING_PLAN_UNSUPPORTED");
  });

  test("plan.title 存在明确报 EDITING_PLAN_UNSUPPORTED", async () => {
    const { pkg } = await setup();
    const plan = editingPlan({
      media: [media("media-01", "media-01-scene-a-1a2b3c4d.mp4")],
      clips: [clip("media-01", 0, 2)],
      title: { text: "片头", start: 0, end: 1, style: {} },
    });
    await expect(runImport(pkg, plan)).rejects.toThrow("EDITING_PLAN_UNSUPPORTED");
  });

  test("clips 与 editing_plan 同时传入报 EDITING_PLAN_CONFLICT", async () => {
    const { pkg } = await setup();
    const plan = editingPlan({
      media: [media("media-01", "media-01-scene-a-1a2b3c4d.mp4")],
      clips: [clip("media-01", 0, 2)],
    });
    await expect(runImport(pkg, plan, { clips: [{ segment: "s01" }] }))
      .rejects.toThrow("EDITING_PLAN_CONFLICT");
  });

  test("媒体无法映射且无顺序兜底条件时报 EDITING_PLAN_UNMAPPED", async () => {
    const { pkg } = await setup();
    const plan = editingPlan({
      media: [media("media-01", "media-01-unknown-99999999.mp4")],
      clips: [clip("media-01", 0, 2)],
    });
    await expect(runImport(pkg, plan)).rejects.toThrow("EDITING_PLAN_UNMAPPED");
  });

  test("媒体名非唯一且 clips 数与已完成分段数一致时按顺序兜底并写 warnings", async () => {
    const { mock, pkg } = await setup();
    const plan = editingPlan({
      media: [
        media("media-01", "media-01-unknown-one-11111111.mp4"),
        media("media-02", "media-02-unknown-two-22222222.mp4"),
      ],
      clips: [clip("media-01", 0.1, 1.1), clip("media-02", 0.2, 1.7)],
    });

    const result = await runImport(pkg, plan);
    expect(mock.exportPlans[0].segments.map(item => item.runId)).toEqual(["run-s01", "run-s02"]);
    expect(result.outputs.editingPlanImport).toMatchObject({
      usedOrderFallback: true,
      clips: [
        { segment: "s01", trim_start: 0.1, trim_end: 1.1, duration_sec: 1 },
        { segment: "s02", trim_start: 0.2, trim_end: 1.7, duration_sec: 1.5 },
      ],
    });
    expect(result.outputs.warnings).toHaveLength(1);
    expect(result.outputs.warnings[0]).toContain("used_order_fallback");
  });

  test("schema/clips/media 校验失败报 EDITING_PLAN_INVALID", async () => {
    const { pkg } = await setup();
    const baseMedia = [media("media-01", "media-01-scene-a-1a2b3c4d.mp4")];
    const baseClips = [clip("media-01", 0, 2)];
    const invalidPlans = [
      "not-json",
      editingPlan({ media: baseMedia, clips: baseClips, schema: "zane.editing_plan/v2" }),
      editingPlan({ media: baseMedia, clips: [] }),
      editingPlan({ media: [media("media-01", "audio-only.wav", "audio")], clips: baseClips }),
    ];
    for (const plan of invalidPlans) {
      await expect(runImport(pkg, plan)).rejects.toThrow("EDITING_PLAN_INVALID");
    }
  });
});

describe("export_editing_plan and editing boundary", () => {
  test("export_editing_plan 零渲染导出 editing_plan 与 otio 且不覆盖 mergedFile", async () => {
    const { mock, pkg } = await setup();
    const storeKey = episodeStoreKey(SERIES, "1");
    const seeded = (await mock.framework.store.get(storeKey)).value;
    seeded.mergedFile = "/api/v1/self/packages/drama_studio/runs/old-run/export";
    seeded.mergedAt = "2026-01-01T00:00:00.000Z";
    seeded.mergedSegments = ["s01"];
    await mock.framework.store.set(storeKey, seeded);

    mock.framework.localExport.writePlan = async (plan) => {
      mock.exportPlans.push(plan);
      return {
        url: "/api/v1/self/packages/drama_studio/runs/plan-run/export?file=editing_plan_v1.json",
        mode: "editing_plan_only",
        segments: plan.segments.length,
        editingPlan: {
          url: "/api/v1/self/packages/drama_studio/runs/plan-run/export?file=editing_plan_v1.json",
          schema: "zane.editing_plan/v1",
          sha256: "a".repeat(64),
          warnings: [],
          otio: {
            url: "/api/v1/self/packages/drama_studio/runs/plan-run/export?file=episode.otio",
            schema: "OTIO.Timeline.1",
            sha256: "b".repeat(64),
          },
        },
        otio: {
          url: "/api/v1/self/packages/drama_studio/runs/plan-run/export?file=episode.otio",
          schema: "OTIO.Timeline.1",
          sha256: "b".repeat(64),
        },
      };
    };

    const result = await pkg.run({
      action: "export_editing_plan",
      inputs: { ...BASE_INPUTS },
    });
    expect(mock.exportPlans).toHaveLength(1);
    expect(mock.exportPlans[0]).toMatchObject({
      kind: "episode-video",
      planOnly: true,
      emitEditingPlan: true,
      emitOtio: true,
    });
    expect(result.outputs).toMatchObject({
      action: "export_editing_plan",
      mode: "editing_plan_only",
      segments: ["s01", "s02"],
    });
    expect(result.outputs.otio.schema).toBe("OTIO.Timeline.1");

    const after = (await mock.framework.store.get(storeKey)).value;
    expect(after.mergedFile).toBe("/api/v1/self/packages/drama_studio/runs/old-run/export");
    expect(after.mergedSegments).toEqual(["s01"]);
    expect(after.lastEditingPlan.otio.schema).toBe("OTIO.Timeline.1");
  });

  test("export_editing_plan 支持 emit_otio=false 关闭 OTIO 导出", async () => {
    const { mock, pkg } = await setup();
    await pkg.run({
      action: "export_editing_plan",
      inputs: { ...BASE_INPUTS, emit_otio: false },
    });
    expect(mock.exportPlans[0]).toMatchObject({
      planOnly: true,
      emitEditingPlan: true,
      emitOtio: false,
    });
  });

  test("assemble_episode 传 emit_otio=true 自动联动 emitEditingPlan=true", async () => {
    const { mock, pkg } = await setup();
    await pkg.run({
      action: "assemble_episode",
      inputs: { ...BASE_INPUTS, emit_otio: true },
    });
    expect(mock.exportPlans[0]).toMatchObject({
      emitEditingPlan: true,
      emitOtio: true,
    });
  });

  test("assemble_episode 传历史兼容参数 fx_events 保留透传并输出弃用告警", async () => {
    const { mock, pkg } = await setup();
    const result = await pkg.run({
      action: "assemble_episode",
      inputs: {
        ...BASE_INPUTS,
        fx_events: [{ type: "shake", start_sec: 1, duration_sec: 0.2 }],
      },
    });
    expect(mock.exportPlans[0].fxEvents).toEqual([
      { type: "shake", startSec: 1, durationSec: 0.2, intensity: 1 },
    ]);
    expect(result.outputs.warnings?.some(w => w.includes("fx_events") && w.includes("export_editing_plan"))).toBe(true);
  });
});
