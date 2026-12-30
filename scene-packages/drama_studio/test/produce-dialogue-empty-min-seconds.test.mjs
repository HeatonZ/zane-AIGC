import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { episodeStoreKey } from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

const SERIES = "空台词与最短时长测试剧";

function makeMock() {
  const videoPrompts = [];
  const mock = createMockFramework({
    video: async ({ inputValues, runId }) => {
      videoPrompts.push(String(inputValues.prompt || ""));
      return {
        runId,
        status: "completed",
        outputs: [{ key: "result", type: "video_list", value: [`/api/v1/assets/video-${videoPrompts.length}.mp4`] }],
      };
    },
  });
  return { mock, videoPrompts };
}

async function seedStoredSegment(mock, segmentSeed) {
  const pkg = createPackage(mock.framework);
  await pkg.run({
    action: "create_series",
    inputs: { series: SERIES, series_bible: "世界观" },
  });
  await pkg.run({
    action: "create_episode",
    inputs: { series: SERIES, episode_no: "1", script: "剧本" },
  });
  const eKey = episodeStoreKey(SERIES, "1");
  const stored = await mock.framework.store.get(eKey);
  stored.value.segments = { s01: segmentSeed };
  await mock.framework.store.set(eKey, stored.value, { expectedRevision: stored.revision });
  return { pkg, eKey };
}

function storedDialogueSegment() {
  return {
    segment: "s01",
    status: "draft",
    brief: "旧 brief：魏逆生正面近景，冷声质问。",
    panel_count: 1,
    storyboard_image: { assetId: "sb-s01", assetVersion: 1, mediaKind: "image" },
    dialogue_lines: ["魏逆生：归我，还是归族里？"],
    dialogue_entries: [
      { speaker: "魏逆生", line: "归我，还是归族里？", emotion: "", mode: "dialogue", voice_desc: "" },
    ],
    speakers: ["魏逆生"],
  };
}

const explicitEmptyInputs = {
  series: SERIES,
  episode_no: "1",
  segment: "s01",
  brief: "祠堂供桌近景插入镜：一只宽袖成年男子手按住空白旧纸，整段只有一个镜头，没有人说话。",
  beats: [
    {
      action: "桌上摊着空白旧纸与朱砂印泥瓷盒，一只手按住纸沿朝画面前方推过去；镜头固定不动，烛光晃动",
      camera: "近景略俯拍，固定机位",
      emotion: "压迫、递出",
      sound: "祠堂环境声、纸面摩擦声",
      duration_sec: 3,
      transition: "cut",
    },
  ],
  dialogue: [],
};

describe("produce_segment 显式空 dialogue 与最短时长", () => {
  test("显式 dialogue: [] 视为本段无台词，不回落该段存档旧台词", async () => {
    const { mock, videoPrompts } = makeMock();
    const { pkg, eKey } = await seedStoredSegment(mock, storedDialogueSegment());

    // 1) dry_run：显式空数组不得从 dialogue_entries / dialogue_lines 回落出旧台词
    const dry = await pkg.run({
      action: "produce_segment",
      inputs: { ...explicitEmptyInputs, dry_run: true },
    });
    const dryPrompt = dry.outputs.sceneInputsPreview.prompt;
    expect(dryPrompt).not.toContain("归我，还是归族里");
    expect(dryPrompt).not.toContain("says: <d>");
    expect(dryPrompt).not.toContain("【本段角色原声对白与表演纪律");

    // 2) 正式出片：提示词同样不带旧台词，并清掉存档 dialogue_lines / dialogue_entries，避免下次再被回落
    await pkg.run({
      action: "produce_segment",
      inputs: { ...explicitEmptyInputs, target_seconds: 3 },
    });
    expect(videoPrompts).toHaveLength(1);
    expect(videoPrompts[0]).not.toContain("归我，还是归族里");
    const after = (await mock.framework.store.get(eKey)).value;
    expect(after.segments.s01.dialogue_lines).toEqual([]);
    expect(after.segments.s01.dialogue_entries).toEqual([]);
    expect(after.segments.s01.speakers).toEqual([]);
    const retakeDry = await pkg.run({
      action: "produce_segment",
      inputs: { series: SERIES, episode_no: "1", segment: "s01", dry_run: true },
    });
    expect(retakeDry.outputs.sceneInputsPreview.prompt).not.toContain("归我，还是归族里");
  });

  test("正式 dialogue: [] 出片后，下次省略 dialogue/brief 的重拍不再出现 brief 台词列里的旧台词", async () => {
    const { mock } = makeMock();
    const seg = {
      ...storedDialogueSegment(),
      brief: "1｜近景｜手按桌沿｜台词：魏逆生：归我，还是归族里？",
    };
    const { pkg, eKey } = await seedStoredSegment(mock, seg);

    await pkg.run({
      action: "produce_segment",
      inputs: {
        series: SERIES,
        episode_no: "1",
        segment: "s01",
        dialogue: [],
        target_seconds: 3,
      },
    });

    const after = (await mock.framework.store.get(eKey)).value;
    expect(after.segments.s01.dialogue_lines).toEqual([]);
    expect(after.segments.s01.dialogue_entries).toEqual([]);

    const retake = await pkg.run({
      action: "produce_segment",
      inputs: { series: SERIES, episode_no: "1", segment: "s01", dry_run: true },
    });
    const prompt = retake.outputs.sceneInputsPreview.prompt;
    expect(prompt).not.toContain("归我，还是归族里");
    expect(prompt).not.toContain("says: <d>");
  });

  test("正式 dialogue: [] 出片（另传新 brief）后，省略参数重拍不再从存档 panels 派生旧台词", async () => {
    const { mock } = makeMock();
    const seg = {
      ...storedDialogueSegment(),
      panels: [
        { panel_index: 1, shot_type: "近景", visual: "手按桌沿", speaker: "魏逆生", dialogue: "归我，还是归族里？" },
      ],
    };
    const { pkg } = await seedStoredSegment(mock, seg);

    await pkg.run({
      action: "produce_segment",
      inputs: { ...explicitEmptyInputs, dialogue: [], target_seconds: 3 },
    });

    const retake = await pkg.run({
      action: "produce_segment",
      inputs: { series: SERIES, episode_no: "1", segment: "s01", dry_run: true },
    });
    const prompt = retake.outputs.sceneInputsPreview.prompt;
    expect(prompt).not.toContain("归我，还是归族里");
    expect(prompt).not.toContain("says: <d>");
  });

  test("省略 dialogue 时仍沿用存档台词，不被空数组规则误伤", async () => {
    const { mock } = makeMock();
    const { pkg } = await seedStoredSegment(mock, storedDialogueSegment());
    const dryExternal = await pkg.run({
      action: "produce_segment",
      inputs: { ...explicitEmptyInputs, dialogue: undefined, dry_run: true },
    });
    expect(dryExternal.outputs.voiceBindings[0].line).toBe("归我，还是归族里？");
    expect(dryExternal.outputs.sceneInputsPreview.prompt).toMatch(/<d\b/i);
    expect(dryExternal.outputs.sceneInputsPreview.audio).toBe("forced");
    const dryScript = await pkg.run({
      action: "produce_segment",
      inputs: { ...explicitEmptyInputs, dialogue: undefined, audio_mode: "script", dry_run: true },
    });
    expect(dryScript.outputs.sceneInputsPreview.prompt).toContain("归我，还是归族里？");
  });

  test("不传 beats 时，显式 dialogue: [] 也不使用存档 panels 里派生的旧台词", async () => {
    const { mock } = makeMock();
    const seg = {
      ...storedDialogueSegment(),
      brief: "旧 brief 多镜",
      panel_count: 2,
      panels: [
        { panel_index: 1, shot_type: "近景", visual: "手按桌沿", speaker: "魏逆生", dialogue: "归我，还是归族里？" },
        { panel_index: 2, shot_type: "特写", visual: "推近", speaker: "魏逆生", dialogue: "这笔账迟早要算" },
      ],
      dialogue_lines: ["魏逆生：归我，还是归族里？", "魏逆生：这笔账迟早要算"],
    };
    const { pkg } = await seedStoredSegment(mock, seg);
    const dry = await pkg.run({
      action: "produce_segment",
      inputs: {
        ...explicitEmptyInputs,
        brief: "祠堂供桌近景多镜插入：手把纸推过去，旁人屏息看着，没有人说话。",
        target_seconds: 8,
        beats: undefined,
        dry_run: true,
      },
    });
    const prompt = dry.outputs.sceneInputsPreview.prompt;
    expect(prompt).not.toContain("归我，还是归族里");
    expect(prompt).not.toContain("这笔账迟早要算");
  });

  test("显式 dialogue: [] 优先于 beats 里的冲突台词", async () => {
    const { mock } = makeMock();
    const { pkg } = await seedStoredSegment(mock, storedDialogueSegment());
    const dry = await pkg.run({
      action: "produce_segment",
      inputs: {
        ...explicitEmptyInputs,
        target_seconds: 8,
        beats: [
          { action: "手把纸推过去", duration_sec: 4, dialogue: "归我，还是归族里？", speaker: "魏逆生" },
          { action: "烛火轻晃", duration_sec: 4 },
        ],
        dry_run: true,
      },
    });
    const prompt = dry.outputs.sceneInputsPreview.prompt;
    expect(prompt).not.toContain("says:");
    expect(prompt).not.toContain("归我，还是归族里");
  });

  test("未另传 brief 时，显式 dialogue: [] 也从存档 brief 的分镜行里剥离「台词：」列", async () => {
    const { mock } = makeMock();
    const seg = {
      ...storedDialogueSegment(),
      brief: "1｜近景｜手按桌沿｜台词：魏逆生：归我，还是归族里？",
    };
    const { pkg } = await seedStoredSegment(mock, seg);
    const dry = await pkg.run({
      action: "produce_segment",
      inputs: {
        series: SERIES,
        episode_no: "1",
        segment: "s01",
        dialogue: [],
        dry_run: true,
      },
    });
    const prompt = dry.outputs.sceneInputsPreview.prompt;
    expect(prompt).not.toContain("归我，还是归族里");
    expect(prompt).toContain("手按桌沿");
  });

  test("显式 dialogue 全被过滤（如只传旁白被拦）时，也不把存档 brief/存档行里的旧台词拼进提示词", async () => {
    const { mock } = makeMock();
    const seg = {
      ...storedDialogueSegment(),
      brief: "1｜近景｜手按桌沿｜台词：魏逆生：归我，还是归族里？",
    };
    const { pkg } = await seedStoredSegment(mock, seg);
    const dry = await pkg.run({
      action: "produce_segment",
      inputs: {
        series: SERIES,
        episode_no: "1",
        segment: "s01",
        dialogue: [{ speaker: "旁白", text: "画外音独白测试" }],
        dry_run: true,
      },
    });
    const prompt = dry.outputs.sceneInputsPreview.prompt;
    expect(dry.outputs.narrationViolations.length).toBeGreaterThanOrEqual(1);
    expect(prompt).not.toContain("画外音独白测试");
    expect(prompt).not.toContain("归我，还是归族里");
    expect(prompt).toContain("手按桌沿");
  });

  test('JSON 字符串 "[]" 同样按显式无台词处理', async () => {
    const { mock } = makeMock();
    const { pkg } = await seedStoredSegment(mock, storedDialogueSegment());
    const dry = await pkg.run({
      action: "produce_segment",
      inputs: { ...explicitEmptyInputs, dialogue: "[]", dry_run: true },
    });
    expect(dry.outputs.sceneInputsPreview.prompt).not.toContain("归我，还是归族里");
  });

  test("target_seconds < 2 在 dry_run 预检即拒绝并点名 target_seconds；2 秒通过", async () => {
    const { mock } = makeMock();
    const { pkg } = await seedStoredSegment(mock, storedDialogueSegment());

    for (const bad of [1.9, 1, "abc"]) {
      await expect(
        pkg.run({
          action: "produce_segment",
          inputs: { ...explicitEmptyInputs, target_seconds: bad, dry_run: true },
        }),
      ).rejects.toThrow(new RegExp(`\\[PREFLIGHT:INVALID_TARGET_SECONDS\\].*target_seconds=${String(bad).replace(".", "\\.")}.*2–30`));
    }

    const ok = await pkg.run({
      action: "produce_segment",
      inputs: { ...explicitEmptyInputs, target_seconds: 2, dry_run: true },
    });
    expect(ok.outputs.sceneInputsPreview.time).toBe(2);
  });

  test("未传 target_seconds 而存档目标时长为 2 秒时，提交视频场景的下限保持 2 秒", async () => {
    const { mock } = makeMock();
    const seg = { ...storedDialogueSegment(), target_seconds: 2 };
    const { pkg } = await seedStoredSegment(mock, seg);
    const dry = await pkg.run({
      action: "produce_segment",
      inputs: {
        ...explicitEmptyInputs,
        beats: undefined,
        target_seconds: undefined,
        dry_run: true,
      },
    });
    expect(dry.outputs.sceneInputsPreview.time).toBe(2);
  });

  test("target_seconds=2 的 mock 出片时钟按 2 秒计帧（仅验证预检与时钟，不代表真实 H3 结果）", async () => {
    const { mock } = makeMock();
    const { pkg } = await seedStoredSegment(mock, storedDialogueSegment());
    await pkg.run({
      action: "produce_segment",
      inputs: { ...explicitEmptyInputs, target_seconds: 2 },
    });
    const video = mock.sceneCalls.find((call) => call.scene === "video");
    expect(video.inputValues.time).toBe(2);
    const prepared = mock.exportPlans.find((plan) => plan.kind === "segment-audio" && plan.phase === "prepare");
    expect(prepared.targetDurationSec).toBe(56 / 24);
  });
});
