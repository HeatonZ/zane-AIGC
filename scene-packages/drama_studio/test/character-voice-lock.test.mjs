import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { assetRefIdentity, episodeStoreKey, mergeAssetRefsWithOverride, seriesStoreKey } from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

test("voice executor binds voice_audiocpp_tts", async () => {
  const fs = await import("node:fs");
  const path = await import("node:path");
  const pkgJson = JSON.parse(fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"));
  expect(pkgJson.zaneScenePackage.executors.find((e) => e.key === "voice")).toEqual({ key: "voice", sceneId: "voice_audiocpp_tts", versionId: "latest" });
});

test("generate_assets locks character voices and run_segment sends timbre only to audio.cpp, never H3", async () => {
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

  // 2. 完整台词与绑定音色传给 voice 子 run；H3 只接收无声画面与口型指令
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
  expect(videoCall.inputValues.audio_references).toBeUndefined();
  expect(videoCall.inputValues.audio).toBe("none");
  expect(videoCall.inputValues.prompt).not.toMatch(/<Audio\s+\d+>/i);
  const dialogueVoice = mock.sceneCalls.filter(c => c.scene === "voice").at(-1);
  expect(dialogueVoice.inputValues.text).toBe("抢？名额我还不用抢。");
  expect(dialogueVoice.inputValues.reference_audio).toEqual([seriesDoc.character_assets[0].voiceRef]);
  expect(segRes.outputs.receipt.audioRefCount).toBe(0);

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
  expect(voiceCalls[0].inputValues.text).toContain("长老，我要是过了怎么算？");
  expect(voiceCalls[0].inputValues.text.length).toBeGreaterThanOrEqual(24);
  expect(voiceCalls[0].inputValues.text).not.toContain("「");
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

test("save_scope='series' voice regeneration syncs overridden episode & preserves full cast when override=false", async () => {
  const mock = createMockFramework({
    voice: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [{ key: "audio", type: "audio_list", value: [`/fixture/synced-${runId}.wav`] }],
    }),
  });
  const pkg = createPackage(mock.framework);
  const series = "全剧音色同步测试";
  const oldTxyVoice = "/api/v1/self/runs/old-adult/media/v.wav";
  const elderVoice = "/api/v1/self/runs/elder/media/v.wav";

  await pkg.run({
    action: "create_series",
    inputs: {
      series,
      series_bible: "唐欣妍：5岁小女孩。\n玄冥宗为首长老：50岁威严长老。",
      character_assets: [
        {
          assetId: "18750c5dfa74498e",
          assetVersion: 1,
          assetName: `${series}-唐欣妍（5岁）·定妆四视图设定页`,
          previewUrl: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
          voiceRef: oldTxyVoice,
        },
        {
          url: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
          assetName: `${series}-唐欣妍（5岁）·定妆四视图设定页`,
          voiceRef: oldTxyVoice,
        },
        {
          assetId: "decaa8bcad01475c",
          assetVersion: 1,
          assetName: `${series}-玄冥宗为首长老`,
          previewUrl: "/api/v1/assets/decaa8bcad01475c/versions/1/media",
          voiceRef: elderVoice,
        },
      ],
    },
  });
  await pkg.run({
    action: "create_episode",
    inputs: { series, episode_no: "1", script: "唐欣妍：「急什么，石头醒了呢。」" },
  });
  await pkg.run({
    action: "create_episode",
    inputs: { series, episode_no: "2", script: "唐欣妍：「走着瞧。」" },
  });

  // Episode 1 has character_assets_override=true with stale old voice
  const ep1Key = episodeStoreKey(series, "1");
  const ep1Entry = await mock.framework.store.get(ep1Key);
  ep1Entry.value.character_assets_override = true;
  ep1Entry.value.character_assets = [
    {
      assetId: "18750c5dfa74498e",
      assetVersion: 1,
      assetName: `${series}-唐欣妍（5岁）·定妆四视图设定页`,
      previewUrl: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
      voiceRef: oldTxyVoice,
      voiceNote: "旧成年误配音色",
    },
    {
      assetId: "92c59b5522c84969",
      assetVersion: 1,
      assetName: `${series}-萧毅墨`,
      voiceRef: "/api/v1/self/runs/xym/media/v.wav",
    },
  ];
  await mock.framework.store.set(ep1Key, ep1Entry.value, { expectedRevision: ep1Entry.revision });

  await pkg.run({
    action: "generate_assets",
    inputs: {
      series,
      episode_no: "1",
      asset_scope: "仅角色音色",
      save_scope: "series",
      target_characters: ["唐欣妍"],
      regenerate_voices: true,
    },
  });

  // Series doc deduped the duplicate URL-only唐欣妍 and updated voiceRef
  const seriesDoc = (await mock.framework.store.get(seriesStoreKey(series))).value;
  expect(seriesDoc.character_assets).toHaveLength(2);
  const sTxy = seriesDoc.character_assets.find((c) => c.assetId === "18750c5dfa74498e");
  expect(sTxy?.voiceRef).not.toBe(oldTxyVoice);

  // Overridden episode 1 synced 唐欣妍's new voice while keeping override=true and 萧毅墨
  const ep1After = (await mock.framework.store.get(ep1Key)).value;
  expect(ep1After.character_assets_override).toBe(true);
  expect(ep1After.character_assets).toHaveLength(2);
  expect(ep1After.character_assets.find((c) => c.assetId === "18750c5dfa74498e").voiceRef).toEqual(sTxy.voiceRef);
  expect(ep1After.character_assets.find((c) => c.assetId === "18750c5dfa74498e").voiceNote).toBe(sTxy.voiceNote);
  expect(ep1After.character_assets.find((c) => c.assetId === "92c59b5522c84969").voiceRef).toBe("/api/v1/self/runs/xym/media/v.wav");

  // Non-overridden episode 2 retains full series cast rather than being narrowed to target_characters
  await pkg.run({
    action: "generate_assets",
    inputs: {
      series,
      episode_no: "2",
      asset_scope: "仅角色音色",
      save_scope: "series",
      target_characters: ["唐欣妍"],
      regenerate_voices: true,
    },
  });
  const ep2After = (await mock.framework.store.get(episodeStoreKey(series, "2"))).value;
  expect(ep2After.character_assets_override).toBe(false);
  expect(ep2After.character_assets).toHaveLength(2);
  expect(ep2After.character_assets.some((c) => c.assetId === "decaa8bcad01475c")).toBe(true);
});

test("assetRefIdentity & mergeAssetRefsWithOverride collapse URL-only asset duplicates in favor of assetId objects", () => {
  const withId = {
    assetId: "18750c5dfa74498e",
    assetVersion: 1,
    assetName: "测试剧-唐欣妍",
    previewUrl: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
  };
  const urlOnly = {
    url: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
    assetName: "测试剧-唐欣妍",
  };
  expect(assetRefIdentity(withId)).toBe("18750c5dfa74498e");
  expect(assetRefIdentity(urlOnly)).toBe("18750c5dfa74498e");
  expect(assetRefIdentity("/api/v1/assets/18750c5dfa74498e/versions/1/media")).toBe("18750c5dfa74498e");

  const merged = mergeAssetRefsWithOverride([urlOnly, withId], [], "测试剧");
  expect(merged).toHaveLength(1);
  expect(merged[0].assetId).toBe("18750c5dfa74498e");
});

test("manage_assets bind_voice at series scope syncs overridden episode & dedupes duplicate URL-only entries", async () => {
  const mock = createMockFramework();
  const pkg = createPackage(mock.framework);
  const series = "绑定音色同步测试";
  const newVoice = "/api/v1/self/runs/new-5yo/media/voice.wav";

  await pkg.run({
    action: "create_series",
    inputs: {
      series,
      series_bible: "唐欣妍：5岁女童。",
      character_assets: [
        {
          url: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
          assetName: `${series}-唐欣妍（5岁）`,
          voiceRef: "/api/v1/self/runs/old/media/v.wav",
        },
        {
          assetId: "18750c5dfa74498e",
          assetVersion: 1,
          assetName: `${series}-唐欣妍（5岁）`,
          previewUrl: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
          voiceRef: "/api/v1/self/runs/old/media/v.wav",
        },
      ],
    },
  });
  await pkg.run({
    action: "create_episode",
    inputs: { series, episode_no: "1", script: "唐欣妍登场。" },
  });
  const epKey = episodeStoreKey(series, "1");
  const epEntry = await mock.framework.store.get(epKey);
  epEntry.value.character_assets_override = true;
  epEntry.value.character_assets = [
    {
      assetId: "18750c5dfa74498e",
      assetVersion: 1,
      assetName: `${series}-唐欣妍（5岁）`,
      previewUrl: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
      voiceRef: "/api/v1/self/runs/old/media/v.wav",
    },
  ];
  await mock.framework.store.set(epKey, epEntry.value, { expectedRevision: epEntry.revision });

  const res = await pkg.run({
    action: "manage_assets",
    inputs: {
      series,
      episode_no: "1",
      asset_op: "bind_voice",
      asset_type: "character",
      save_scope: "series",
      asset_id: "18750c5dfa74498e",
      voice_ref: newVoice,
      voice_note: "5岁小女孩奶音",
    },
  });
  expect(res.outputs.result.episodeVoiceSynced).toBe(true);

  const sDoc = (await mock.framework.store.get(seriesStoreKey(series))).value;
  expect(sDoc.character_assets).toHaveLength(1);
  expect(sDoc.character_assets[0].assetId).toBe("18750c5dfa74498e");
  expect(sDoc.character_assets[0].voiceRef).toBe(newVoice);

  const eDoc = (await mock.framework.store.get(epKey)).value;
  expect(eDoc.character_assets[0].voiceRef).toBe(newVoice);
  expect(eDoc.character_assets[0].voiceNote).toBe("5岁小女孩奶音");
});

test("male child whose gender is only in series_bible definition line selects male child voice template", async () => {
  const mock = createMockFramework({
    voice: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [{ key: "audio", type: "audio_list", value: [`/fixture/boy-${runId}.wav`] }],
    }),
  });
  const pkg = createPackage(mock.framework);
  const series = "男童定义行回退测试";
  await pkg.run({
    action: "create_series",
    inputs: {
      series,
      series_bible: "小明（5岁）：男童，玄冥宗外门机灵弟子。",
      character_assets: [
        { assetId: "c-ming", assetVersion: 1, assetName: `${series}-小明（5岁）` },
      ],
    },
  });
  await pkg.run({
    action: "create_episode",
    inputs: { series, episode_no: "1", script: "小明：「师姐等我！」" },
  });
  await pkg.run({
    action: "generate_assets",
    inputs: { series, episode_no: "1", asset_scope: "仅角色音色", regenerate_voices: true },
  });
  const voiceCall = mock.sceneCalls.find((c) => c.scene === "voice");
  expect(voiceCall.inputValues.voice_description).toContain("男童");
  expect(voiceCall.inputValues.voice_description).not.toContain("女童");
});

test("bind_voice review regressions: nonexistent episode_no creates no ghost doc, entity_id preserves assetId, unbind_voice clears synced episode", async () => {
  const mock = createMockFramework();
  const pkg = createPackage(mock.framework);
  const series = "绑定音色边界回归";

  await pkg.run({
    action: "create_series",
    inputs: {
      series,
      series_bible: "唐欣妍：5岁女童。",
      character_assets: [
        {
          url: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
          assetName: `${series}-唐欣妍（5岁）`,
          entityId: "char_txy_01",
          voiceRef: "/api/v1/self/runs/old/media/v.wav",
          voiceNote: "旧备注",
        },
        {
          assetId: "18750c5dfa74498e",
          assetVersion: 1,
          assetName: `${series}-唐欣妍（5岁）`,
          entityId: "char_txy_01",
          previewUrl: "/api/v1/assets/18750c5dfa74498e/versions/1/media",
          voiceRef: "/api/v1/self/runs/old/media/v.wav",
          voiceNote: "旧备注",
        },
      ],
    },
  });

  // 1. Passing nonexistent episode_no must NOT create a ghost episode doc
  const ghostRes = await pkg.run({
    action: "manage_assets",
    inputs: {
      series,
      episode_no: "99",
      asset_op: "bind_voice",
      asset_type: "character",
      save_scope: "series",
      entity_id: "char_txy_01",
      voice_ref: "/api/v1/self/runs/new-5yo/media/voice.wav",
      voice_note: "5岁奶音",
    },
  });
  expect(ghostRes.outputs.result.episodeVoiceSynced).toBe(false);
  expect(await mock.framework.store.get(episodeStoreKey(series, "99"))).toBeNull();

  // 2. Binding by entity_id must keep the assetId object instead of downgrading to URL-only
  const sDocAfterBind = (await mock.framework.store.get(seriesStoreKey(series))).value;
  expect(sDocAfterBind.character_assets).toHaveLength(1);
  expect(sDocAfterBind.character_assets[0].assetId).toBe("18750c5dfa74498e");
  expect(sDocAfterBind.character_assets[0].voiceRef).toBe("/api/v1/self/runs/new-5yo/media/voice.wav");
  expect(sDocAfterBind.character_assets[0].voiceNote).toBe("5岁奶音");

  // 3. unbind_voice at series scope syncs removal to overridden episode 1
  await pkg.run({ action: "create_episode", inputs: { series, episode_no: "1", script: "唐欣妍登场。" } });
  const ep1Key = episodeStoreKey(series, "1");
  const ep1Entry = await mock.framework.store.get(ep1Key);
  ep1Entry.value.character_assets_override = true;
  ep1Entry.value.character_assets = [sDocAfterBind.character_assets[0]];
  await mock.framework.store.set(ep1Key, ep1Entry.value, { expectedRevision: ep1Entry.revision });

  const unbindRes = await pkg.run({
    action: "manage_assets",
    inputs: {
      series,
      episode_no: "1",
      asset_op: "bind_voice",
      asset_type: "character",
      save_scope: "series",
      asset_id: "18750c5dfa74498e",
      unbind_voice: true,
      voice_note: "",
    },
  });
  expect(unbindRes.outputs.result.episodeVoiceSynced).toBe(true);
  expect(unbindRes.outputs.result.voiceBound).toBe(false);
  const ep1AfterUnbind = (await mock.framework.store.get(ep1Key)).value;
  expect(ep1AfterUnbind.character_assets[0].voiceRef).toBeUndefined();
  expect(ep1AfterUnbind.character_assets[0].voiceNote).toBeUndefined();
});

test("voice plan skips visual art specs, detects child inside series_bible paragraph, and avoids non-speech sample lines", async () => {
  const mock = createMockFramework({
    voice: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [{ key: "audio", type: "audio_list", value: [`/fixture/voice-${runId}.wav`] }],
    }),
  });
  const pkg = createPackage(mock.framework);
  const series = "魏家回归测试";
  await pkg.run({
    action: "create_series",
    inputs: {
      series,
      series_bible: "时代地点：架空大周朝。核心角色固定外观：魏逆生（十岁男童，瘦小，圆脸但眼神极冷）、族老（年迈白发长老）。",
      visual_bible: "【全局美术规范】国漫3D高精电影级渲染（虚幻5级PBR：SSS通透肌肤、发丝根根分明带微动态）。角色：魏逆生、族老。",
      character_assets: [
        { assetId: "c-wei", assetVersion: 1, assetName: `${series}-魏逆生` },
        { assetId: "c-elder", assetVersion: 1, assetName: `${series}-族老` },
      ],
    },
  });
  await pkg.run({
    action: "create_episode",
    inputs: {
      series,
      episode_no: "1",
      script: "【出场：族老、魏逆生】\n魏逆生：十岁男童，瘦小，头身比约1:4，灰蓝旧袍洗得发白\n族老：族老、魏逆生】",
    },
  });
  await pkg.run({
    action: "generate_assets",
    inputs: { series, episode_no: "1", asset_scope: "仅角色音色", regenerate_voices: true },
  });
  const voiceCalls = mock.sceneCalls.filter((c) => c.scene === "voice");
  expect(voiceCalls).toHaveLength(2);
  const weiCall = voiceCalls.find((c) => c.title.includes("魏逆生"));
  const elderCall = voiceCalls.find((c) => c.title.includes("族老"));
  expect(weiCall.inputValues.voice_description).toContain("男童");
  expect(weiCall.inputValues.voice_description).not.toContain("全局美术规范");
  expect(weiCall.inputValues.voice_description).not.toContain("PBR");
  expect(weiCall.inputValues.text).not.toContain("头身比");
  expect(weiCall.inputValues.instruct).toContain("幼童童声");

  expect(elderCall.inputValues.voice_description).not.toContain("全局美术规范");
  expect(elderCall.inputValues.text).not.toContain("】");
});

test("assemble_episode uses qc.probe.durationSec for timeline anchoring", async () => {
  const mock = createMockFramework();
  const pkg = createPackage(mock.framework);
  const series = "合片时长与穿帮门禁测试";
  await pkg.run({ action: "create_series", inputs: { series, series_bible: "测试设定", style: "国漫3D" } });
  await pkg.run({ action: "create_episode", inputs: { series, episode_no: "1", script: "测试剧本" } });
  const epKey = episodeStoreKey(series, "1");
  const entry = await mock.framework.store.get(epKey);
  entry.value.segments = {
    s01: {
      segment: "s01",
      status: "completed",
      sceneRunId: "run-s01",
      files: ["/fixture/s01.mp4"],
      target_seconds: 10,
      qc: { probe: { durationSec: 12.25 }, passed: true },
      activeTakeId: "t1",
      takes: [{ takeId: "t1", status: "completed" }],
    },
    s02: {
      segment: "s02",
      status: "completed",
      sceneRunId: "run-s02",
      files: ["/fixture/s02.mp4"],
      target_seconds: 15,
      qc: { probe: { durationSec: 15.08 }, passed: true },
      activeTakeId: "t2",
      takes: [{ takeId: "t2", status: "completed" }],
    },
  };
  await mock.framework.store.set(epKey, entry.value, { expectedRevision: entry.revision });

  const res = await pkg.run({
    action: "assemble_episode",
    inputs: {
      series,
      episode_no: "1",
      sfx_tracks: [{ audio: "/fixture/sfx.wav", segment: "s02", at_sec: 1 }],
    },
  });
  expect(res.outputs.sfxTimeline[0].startSec).toBe(13.25);
});

test("produce_segment sanitizes bare <Audio>/<Picture> tags in director_notes and preserves completed take when a retake fails", async () => {
  let videoCallCount = 0;
  const videoPrompts = [];
  const mock = createMockFramework({
    video: ({ runId, inputValues }) => {
      videoCallCount += 1;
      videoPrompts.push(String(inputValues.prompt || ""));
      if (videoCallCount === 2) {
        throw new Error("模拟第二次重拍失败");
      }
      return {
        runId,
        status: "completed",
        outputs: [{ key: "video", type: "video_list", value: [`/fixture/vid-${runId}.mp4`] }],
      };
    },
  });
  const pkg = createPackage(mock.framework);
  const series = "裸标签与失败保底测试";
  await pkg.run({
    action: "create_series",
    inputs: {
      series,
      series_bible: "测试设定",
      character_assets: [
        { assetId: "c-hero", assetVersion: 1, assetName: `${series}-主角`, voiceRef: "/fixture/hero.wav", voiceNote: "男童童声" },
      ],
    },
  });
  await pkg.run({ action: "create_episode", inputs: { series, episode_no: "1", script: "主角：「开场！」" } });

  const first = await pkg.run({
    action: "run_segment",
    inputs: {
      series,
      episode_no: "1",
      segment: "s01",
      brief: "主角开口说话",
      director_notes: "严格以 <Audio> 参考音为基准，参考 <Picture> 构图，保留 <Audio 1> 声线",
      cast: ["主角"],
      dialogue: [{ speaker: "主角", line: "开场！" }],
    },
    runId: "r-bare-1",
  });
  expect(videoPrompts[0]).not.toMatch(/<Audio\s*>/i);
  expect(videoPrompts[0]).not.toMatch(/<Picture\s*>/i);
  expect(videoPrompts[0]).not.toMatch(/<Audio\s+\d+>/i);
  expect(videoPrompts[0]).toContain("对应音频参考");
  expect(mock.sceneCalls.find(c => c.scene === "voice").inputValues.reference_audio).toEqual(["/fixture/hero.wav"]);

  await expect(
    pkg.run({
      action: "run_segment",
      inputs: {
        series,
        episode_no: "1",
        segment: "s01",
        brief: "主角重拍",
        cast: ["主角"],
      },
      runId: "r-bare-2",
    }),
  ).rejects.toThrow("模拟第二次重拍失败");

  const ep = (await mock.framework.store.get(episodeStoreKey(series, "1"))).value;
  expect(ep.segments.s01.status).toBe("completed");
  expect(ep.segments.s01.activeTakeId).toBe(first.outputs.takeId);
  expect(ep.segments.s01.takes).toHaveLength(2);
  expect(ep.segments.s01.takes[1].status).toBe("failed");
});

test("manage_assets upsert at series scope syncs voiceNote to episode and emits voiceRegenerateHint when audio URL unchanged", async () => {
  const mock = createMockFramework();
  const pkg = createPackage(mock.framework);
  const series = "upsert同步测试剧";
  await pkg.run({
    action: "create_series",
    inputs: {
      series,
      series_bible: "测试设定",
      character_assets: [
        { assetId: "c-w1", assetVersion: 1, assetName: `${series}-魏逆生`, voiceRef: "/fixture/old.wav", voiceNote: "旧全局美术规范" },
      ],
    },
  });
  await pkg.run({ action: "create_episode", inputs: { series, episode_no: "1", script: "测试" } });

  const res = await pkg.run({
    action: "manage_assets",
    inputs: {
      series,
      episode_no: "1",
      asset_op: "upsert",
      asset_type: "character",
      save_scope: "series",
      asset_name: "魏逆生",
      asset_ref: { assetId: "c-w1", assetName: `${series}-魏逆生`, assetVersion: 1 },
      voice_ref: ["/fixture/old.wav"],
      voice_note: "十岁男童童声，干净清澈",
    },
  });
  expect(res.outputs.result.episodeVoiceSynced).toBe(true);
  expect(res.outputs.result.voiceRegenerateHint).toContain("generate_assets");
  const ep = (await mock.framework.store.get(episodeStoreKey(series, "1"))).value;
  expect(ep.character_assets[0].voiceNote).toBe("十岁男童童声，干净清澈");
});

test("manage_assets preserves assetVersion and previewUrl for asset_id and media URL refs, and deriveAutoOverlaysFromEpisode emits beat hints", async () => {
  const { deriveAutoOverlaysFromEpisode } = await import("../lib/format_standards.mjs");
  const mock = createMockFramework({});
  const pkg = createPackage(mock.framework);
  const series = "素材版本保真测试";
  await pkg.run({ action: "create_series", inputs: { series, series_bible: "测试" } });
  await pkg.run({ action: "create_episode", inputs: { series, episode_no: "1", script: "测试" } });

  await pkg.run({
    action: "manage_assets",
    inputs: {
      series,
      episode_no: "1",
      asset_op: "upsert",
      asset_type: "character",
      save_scope: "episode",
      asset_name: "陆承洲",
      asset_id: "60f5941ec9994e71",
      voice_ref: ["/api/v1/assets/dc8e76b1f71b4a9a/versions/1/media"],
    },
  });
  const ep = (await mock.framework.store.get(episodeStoreKey(series, "1"))).value;
  expect(ep.character_assets[0]).toMatchObject({
    assetId: "60f5941ec9994e71",
    assetVersion: 1,
    previewUrl: "/api/v1/assets/60f5941ec9994e71/versions/1/media",
    voiceRef: {
      assetId: "dc8e76b1f71b4a9a",
      assetVersion: 1,
      previewUrl: "/api/v1/assets/dc8e76b1f71b4a9a/versions/1/media",
    },
  });

  const overlays = deriveAutoOverlaysFromEpisode(
    {
      ratio: "9:16",
      segments: {
        s01: {
          segment: "s01",
          dialogue_entries: [
            { speaker: "陆承洲", line: "这印章的裂纹不对。", mode: "dialogue" },
            { speaker: "沈清砚", line: "这是昨晚失窃的母印。", mode: "dialogue" },
          ],
          panels: [
            { start_sec: 0.5, duration_sec: 3.3, dialogue: "这印章的裂纹不对。" },
            { start_sec: 3.8, duration_sec: 2.7, dialogue: "这是昨晚失窃的母印。" },
            { start_sec: 6.5, duration_sec: 2.9, dialogue: "" },
          ],
        },
      },
    },
    ["s01"],
    [{ trimStart: 0.5, durationSec: 8.92 }],
  );
  expect(overlays).toHaveLength(2);
  expect(overlays[0]).toMatchObject({ hintStartSec: 0, hintEndSec: 3.3 });
  expect(overlays[1]).toMatchObject({ hintStartSec: 3.3, hintEndSec: 6 });
});
