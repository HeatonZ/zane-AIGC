import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { episodeStoreKey, seriesStoreKey } from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

test("generate_assets auto-generates & locks character voices via voice_qwen3_tts and run_segment passes audio_references in Ref2VA", async () => {
  const mock = createMockFramework({
    visual_assets: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "visual_bible", type: "text", value: "唐欣妍：5岁女童，圆脸双丫髻，声音清脆稚嫩又冷静。" },
        {
          key: "assets",
          type: "json",
          value: [
            { asset_type: "character", name: "唐欣妍", description: "5岁女童，声音清脆冷静" },
            { asset_type: "scene", name: "玄冥宗测灵广场", description: "晨雾石砖广场" },
          ],
        },
        { key: "images", type: "image_list", value: ["/fixture/tang.png", "/fixture/plaza.png"] },
      ],
    }),
    voice: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "audio", type: "audio_list", value: ["/fixture/tang-voice.wav"] },
      ],
    }),
    video: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "result", type: "video_list", value: ["/fixture/seg01.mp4"] },
      ],
    }),
  });

  const pkg = createPackage(mock.framework);
  const series = "音色自动锁定测试";
  await pkg.run({
    action: "create_episode",
    inputs: {
      series,
      episode_no: "1",
      idea: "唐欣妍：「抢？名额我还不用抢。」",
      series_bible: "唐欣妍：5岁女童，清脆冷静童声。",
    },
  });

  // 1. generate_assets automatically calls voice (voice_design) and binds voiceRef to 唐欣妍
  const assetRes = await pkg.run({
    action: "generate_assets",
    inputs: { series, episode_no: "1" },
  });
  const voiceCalls = mock.sceneCalls.filter((c) => c.scene === "voice");
  expect(voiceCalls).toHaveLength(1);
  expect(voiceCalls[0].inputValues.mode).toBe("voice_design");
  expect(voiceCalls[0].inputValues.text).toContain("抢？名额我还不用抢。");
  expect(voiceCalls[0].inputValues.voice_description).toContain("唐欣妍");
  expect(assetRes.outputs.characterVoices).toHaveLength(1);
  expect(assetRes.outputs.characterVoices[0].reused).toBe(false);

  const seriesDoc = (await mock.framework.store.get(seriesStoreKey(series))).value;
  expect(seriesDoc.character_assets).toHaveLength(1);
  expect(seriesDoc.character_assets[0].voiceRef).toBeTruthy();

  // 2. run_segment (Ref2VA) passes audio_references (NOT legacy audios) to AI视频生成
  const segRes = await pkg.run({
    action: "run_segment",
    inputs: {
      series,
      episode_no: "1",
      segment: "s01",
      brief: "唐欣妍抬头冷静回望。",
      dialogue: [{ speaker: "唐欣妍", line: "抢？名额我还不用抢。" }],
      target_seconds: 6,
    },
  });
  const videoCall = mock.sceneCalls.filter((c) => c.scene === "video").at(-1);
  expect(videoCall.inputValues.audios).toBeUndefined();
  expect(videoCall.inputValues.audio_references).toHaveLength(1);
  expect(videoCall.inputValues.audio_references[0]).toEqual(seriesDoc.character_assets[0].voiceRef);
  expect(videoCall.inputValues.prompt).toContain("<Audio 1>：角色绑定音色（唐欣妍");
  expect(segRes.outputs.receipt.audioRefCount).toBe(1);

  // 3. I2VA keyframe mode must NOT attach audio_references alongside first_frame (Tela mutual exclusion)
  await pkg.run({
    action: "run_segment",
    inputs: {
      series,
      episode_no: "1",
      segment: "s02",
      brief: "唐欣妍迈步入队。",
      prev_frame_mode: "keyframe",
      keyframe_image: { assetId: "kf-1", assetVersion: 1, url: "/fixture/kf.png" },
      target_seconds: 5,
    },
  });
  const kfVideoCall = mock.sceneCalls.filter((c) => c.scene === "video").at(-1);
  expect(kfVideoCall.inputValues.first_frame).toHaveLength(1);
  expect(kfVideoCall.inputValues.audio_references).toBeUndefined();
});

test("generate_assets(asset_scope='仅角色音色') backfills locked voice onto existing character without re-running visual_assets", async () => {
  const mock = createMockFramework({
    voice: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [{ key: "audio", type: "audio_list", value: ["/fixture/backfill-voice.wav"] }],
    }),
  });
  const pkg = createPackage(mock.framework);
  const series = "已有角色补锁音色测试";
  await pkg.run({
    action: "create_episode",
    inputs: {
      series,
      episode_no: "1",
      series_bible: "唐欣妍：5岁女童，清脆冷静童声。",
      idea: "主角出场。",
      character_assets: [{ assetId: "char-1", assetVersion: 1, assetName: `${series}-唐欣妍` }],
    },
  });

  const res = await pkg.run({
    action: "generate_assets",
    inputs: {
      series,
      episode_no: "1",
      asset_scope: "仅角色音色",
      voice_descriptions: { 唐欣妍: { description: "5岁女孩清脆冷静童声", text: "名额我还不用抢。" } },
    },
  });
  expect(mock.sceneCalls.filter((c) => c.scene === "visual_assets")).toHaveLength(0);
  expect(mock.sceneCalls.filter((c) => c.scene === "voice")).toHaveLength(1);
  expect(res.outputs.characterVoices).toHaveLength(1);
  const epDoc = (await mock.framework.store.get(episodeStoreKey(series, "1"))).value;
  expect(epDoc.character_assets[0].voiceRef).toBeTruthy();
});

test("strip asset suffixes & enforce child voice age without wiping other cast members on targeted voice regeneration", async () => {
  const mock = createMockFramework({
    voice: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [{ key: "audio", type: "audio_list", value: [`/fixture/child-${runId}.wav`] }],
    }),
  });
  const pkg = createPackage(mock.framework);
  const series = "童声后缀剥离测试";
  const elderVoice = { assetId: "voice-elder", assetVersion: 1, url: "/fixture/elder-old.wav" };
  const txyOldVoice = { assetId: "voice-txy-old", assetVersion: 1, url: "/fixture/txy-adult-old.wav" };

  await pkg.run({
    action: "create_series",
    inputs: {
      series,
      series_bible: "唐欣妍：5岁红衣小奶团，古灵精怪恶毒女配。玄冥宗为首长老：50岁冷峻长老。",
      character_assets: [
        { assetId: "c-txy", assetVersion: 1, assetName: `${series}-唐欣妍（5岁）·定妆四视图设定页`, voiceRef: txyOldVoice, voiceNote: "旧成年误配音色" },
        { assetId: "c-elder", assetVersion: 1, assetName: `${series}-玄冥宗为首长老`, voiceRef: elderVoice, voiceNote: "威严男声" },
      ],
    },
  });
  await pkg.run({
    action: "create_episode",
    inputs: {
      series,
      episode_no: "1",
      script: "玄冥宗为首长老：「滚下山去！」\n唐欣妍：「长老，我要是过了怎么算？」",
    },
  });

  // 1. Auto-plan strips suffix, extracts real line & enforces child voice description + instruct
  const res = await pkg.run({
    action: "generate_assets",
    inputs: {
      series,
      episode_no: "1",
      asset_scope: "仅角色音色",
      target_characters: ["唐欣妍"],
      regenerate_voices: true,
    },
  });
  const voiceCalls = mock.sceneCalls.filter((c) => c.scene === "voice");
  expect(voiceCalls).toHaveLength(1);
  expect(voiceCalls[0].inputValues.text).toBe("长老，我要是过了怎么算？");
  expect(voiceCalls[0].inputValues.text).not.toContain("定妆四视图设定页");
  expect(voiceCalls[0].inputValues.voice_description).toContain("童声");
  expect(voiceCalls[0].inputValues.voice_description).toContain("5岁");
  expect(voiceCalls[0].inputValues.voice_description).not.toContain("情绪自然克制");
  expect(voiceCalls[0].inputValues.instruct).toContain("幼童童声");

  // 2. Targeted episode-level save must preserve the elder's character ref & locked voice!
  expect(res.outputs.characterVoices).toHaveLength(1);
  const epDoc = (await mock.framework.store.get(episodeStoreKey(series, "1"))).value;
  expect(epDoc.character_assets).toHaveLength(2);
  const savedTxy = epDoc.character_assets.find((c) => c.assetId === "c-txy");
  const savedElder = epDoc.character_assets.find((c) => c.assetId === "c-elder");
  expect(savedTxy.voiceRef).not.toEqual(txyOldVoice);
  expect(savedElder.voiceRef).toEqual(elderVoice);
});

test("adult/teen ages (15/25/二十五/110岁) and '少年' context never falsely trigger child voice; override=false preserves latest series cast", async () => {
  const mock = createMockFramework({
    voice: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [{ key: "audio", type: "audio_list", value: [`/fixture/v-${runId}.wav`] }],
    }),
  });
  const pkg = createPackage(mock.framework);
  const series = "年龄边界与全剧成员保留测试";

  await pkg.run({
    action: "create_series",
    inputs: {
      series,
      series_bible: [
        "林清月：25岁冷艳师姐，与15岁师妹和110岁太上长老同门。",
        "苏小满（5岁）：小女孩望着台上的少年冷哼。",
        "周明（二十五岁）：沉稳青年。",
      ].join("\n"),
      character_assets: [
        { assetId: "c-lin", assetVersion: 1, assetName: `${series}-林清月（25岁）` },
        { assetId: "c-su", assetVersion: 1, assetName: `${series}-苏小满（5岁）·定妆四视图设定页` },
        { assetId: "c-zhou", assetVersion: 1, assetName: `${series}-周明（二十五岁）` },
        { assetId: "c-old", assetVersion: 1, assetName: `${series}-玄冥长老（110岁）` },
      ],
    },
  });
  await pkg.run({
    action: "create_episode",
    inputs: { series, episode_no: "1", script: "众人聚集测灵广场。" },
  });

  // Simulate series gaining a brand-new character while ep.character_assets is stale & override=false
  const sKey = seriesStoreKey(series);
  const sDocObj = await mock.framework.store.get(sKey);
  sDocObj.value.character_assets.push({
    assetId: "c-new",
    assetVersion: 1,
    assetName: `${series}-新登场执事`,
    voiceRef: { assetId: "v-new", assetVersion: 1, url: "/fixture/new.wav" },
  });
  await mock.framework.store.set(sKey, sDocObj.value, { expectedRevision: sDocObj.revision });

  await pkg.run({
    action: "generate_assets",
    inputs: {
      series,
      episode_no: "1",
      asset_scope: "仅角色音色",
      target_characters: ["林清月", "苏小满", "周明", "玄冥长老"],
      regenerate_voices: true,
      voice_descriptions: {
        玄冥长老: { description: "苍老浑厚的百岁老者男声", text: "且慢。" },
      },
    },
  });
  const calls = mock.sceneCalls.filter((c) => c.scene === "voice");
  expect(calls).toHaveLength(4);
  const byDesc = (kw) => calls.find((c) => c.inputValues.voice_description.includes(kw));

  const linCall = byDesc("林清月");
  expect(linCall.inputValues.voice_description).not.toContain("童声");
  expect(linCall.inputValues.instruct).not.toContain("幼童童声");

  const zhouCall = byDesc("周明");
  expect(zhouCall.inputValues.voice_description).not.toContain("童声");
  expect(zhouCall.inputValues.instruct).not.toContain("幼童童声");

  const oldCall = byDesc("百岁老者");
  expect(oldCall.inputValues.instruct).not.toContain("幼童童声");

  const suCall = byDesc("5岁小女孩");
  expect(suCall).toBeTruthy();
  expect(suCall.inputValues.voice_description).not.toContain("男童");
  expect(suCall.inputValues.instruct).toContain("幼童童声");

  const epDoc = (await mock.framework.store.get(episodeStoreKey(series, "1"))).value;
  expect(epDoc.character_assets.some((c) => c.assetId === "c-new")).toBe(true);
});
