import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";
import {
  createEmptyEpisode,
  createEmptySeries,
  episodeStoreKey,
  seriesStoreKey,
} from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

function completedVoice({ runId }) {
  return {
    runId,
    status: "completed",
    outputs: [{ key: "audio", type: "audio_list", value: [`/voice/${runId}.wav`] }],
  };
}

async function seedEpisode({ series, characters = [], segments = {}, voice }) {
  const mock = createMockFramework({ voice: voice || completedVoice });
  const seriesDoc = { ...createEmptySeries(series), character_assets: characters };
  await mock.framework.store.set(seriesStoreKey(series), seriesDoc);
  const episodeDoc = { ...createEmptyEpisode(series, "1"), segments };
  await mock.framework.store.set(episodeStoreKey(series, "1"), episodeDoc);
  return {
    mock,
    pkg: createPackage(mock.framework),
    episodeDoc,
  };
}

function voiceCallsFor(mock, speaker) {
  return mock.sceneCalls.filter(
    (call) => call.scene === "voice" && String(call.title || "").includes(speaker),
  );
}

describe("render_voice_tracks", () => {
  test("aggregates both dialogue formats into one voice call per speaker", async () => {
    const series = "整轨汇总测试";
    const voiceRef = { assetId: "voice-txy", assetVersion: 1, url: "/voice/txy-ref.wav" };
    const { mock, pkg } = await seedEpisode({
      series,
      characters: [
        {
          assetId: "char-txy",
          assetVersion: 1,
          assetName: `${series}-唐欣妍·定妆四视图设定页`,
          voiceRef,
        },
        {
          assetId: "char-ls",
          assetVersion: 1,
          assetName: `${series}-林深`,
          voiceNote: "低沉青年男声",
        },
      ],
      segments: {
        s01: {
          dialogue_entries: [
            { speaker: "唐欣妍", line: "你给我站住。" },
            { speaker: "林深", line: "我为什么要听你的？" },
          ],
        },
        s02: {
          dialogue_lines: ["唐欣妍：名额我还不用抢。", "林深：那就各凭本事。"],
          speakers: ["唐欣妍", "林深"],
        },
      },
    });

    const result = await pkg.run({
      action: "render_voice_tracks",
      inputs: { series, episode_no: "1" },
    });

    const voiceCalls = mock.sceneCalls.filter((call) => call.scene === "voice");
    expect(voiceCalls).toHaveLength(2);
    expect(result.outputs.tracks).toHaveLength(2);
    expect(result.outputs.failed).toEqual([]);

    const tangCall = voiceCallsFor(mock, "唐欣妍")[0];
    expect(tangCall.inputValues.text).toBe("你给我站住。\n名额我还不用抢。");
    expect(tangCall.inputValues.mode).toBe("voice_clone");
    expect(tangCall.inputValues.reference_audio).toEqual([voiceRef]);

    const linCall = voiceCallsFor(mock, "林深")[0];
    expect(linCall.inputValues.text).toBe("我为什么要听你的？\n那就各凭本事。");
    expect(linCall.inputValues.mode).toBe("voice_design");
    expect(linCall.inputValues.voice_description).toBe("低沉青年男声");

    const tangTrack = result.outputs.tracks.find((track) => track.speaker === "唐欣妍");
    const linTrack = result.outputs.tracks.find((track) => track.speaker === "林深");
    expect(tangTrack.lineCount).toBe(2);
    expect(tangTrack.characters).toEqual(["唐欣妍"]);
    expect(tangTrack.assetRef.assetId).toBeTruthy();
    expect(linTrack.lineCount).toBe(2);
    expect(linTrack.characters).toEqual(["林深"]);

    expect(mock.savedAssets.map((item) => item.nameOrInput.name)).toEqual([
      `${series}-1-唐欣妍-voice`,
      `${series}-1-林深-voice`,
    ]);
    const stored = (await mock.framework.store.get(episodeStoreKey(series, "1"))).value;
    expect(stored.voice_tracks["唐欣妍"].audio).toBe(tangTrack.audio);
    expect(stored.voice_tracks["唐欣妍"].assetRef.assetId).toBeTruthy();
    expect(stored.voice_tracks["林深"].mode).toBe("voice_design");
  });

  test("a single speaker failure is reported without blocking the other speaker", async () => {
    const series = "整轨单角失败测试";
    const { mock, pkg } = await seedEpisode({
      series,
      characters: [
        { assetId: "char-txy", assetVersion: 1, assetName: `${series}-唐欣妍` },
        { assetId: "char-ls", assetVersion: 1, assetName: `${series}-林深` },
      ],
      segments: {
        s01: {
          dialogue_entries: [
            { speaker: "唐欣妍", line: "触发失败。" },
            { speaker: "林深", line: "正常台词。" },
          ],
        },
      },
      voice: ({ runId, inputValues }) => {
        if (String(inputValues.text).includes("触发失败")) {
          throw new Error("mock audio.cpp down");
        }
        return completedVoice({ runId });
      },
    });

    const result = await pkg.run({
      action: "render_voice_tracks",
      inputs: { series, episode_no: "1" },
    });

    expect(mock.sceneCalls.filter((call) => call.scene === "voice")).toHaveLength(2);
    expect(result.outputs.tracks).toHaveLength(1);
    expect(result.outputs.tracks[0].speaker).toBe("林深");
    expect(result.outputs.failed).toHaveLength(1);
    expect(result.outputs.failed[0].speaker).toBe("唐欣妍");
    expect(result.outputs.failed[0].error).toContain("mock audio.cpp down");
    expect(result.outputs.nextActionHint).toContain("voice_tracks");

    const stored = (await mock.framework.store.get(episodeStoreKey(series, "1"))).value;
    expect(stored.voice_tracks["唐欣妍"]).toBeUndefined();
    expect(stored.voice_tracks["林深"]).toBeTruthy();
  });

  test("force=false reuses cached same-text tracks and force=true reruns them", async () => {
    const series = "整轨缓存测试";
    const { mock, pkg } = await seedEpisode({
      series,
      characters: [
        { assetId: "char-txy", assetVersion: 1, assetName: `${series}-唐欣妍` },
        { assetId: "char-ls", assetVersion: 1, assetName: `${series}-林深` },
      ],
      segments: {
        s01: {
          dialogue_entries: [
            { speaker: "唐欣妍", line: "第一句。" },
            { speaker: "林深", line: "第二句。" },
          ],
        },
      },
    });

    const first = await pkg.run({
      action: "render_voice_tracks",
      inputs: { series, episode_no: "1" },
    });
    expect(mock.sceneCalls.filter((call) => call.scene === "voice")).toHaveLength(2);

    const second = await pkg.run({
      action: "render_voice_tracks",
      inputs: { series, episode_no: "1", force: false },
    });
    expect(mock.sceneCalls.filter((call) => call.scene === "voice")).toHaveLength(2);
    expect(second.outputs.tracks.every((track) => track.reused === true)).toBe(true);
    expect(second.outputs.tracks.map((track) => track.runId)).toEqual(
      first.outputs.tracks.map((track) => track.runId),
    );

    const forced = await pkg.run({
      action: "render_voice_tracks",
      inputs: { series, episode_no: "1", force: true },
    });
    expect(mock.sceneCalls.filter((call) => call.scene === "voice")).toHaveLength(4);
    expect(forced.outputs.tracks.every((track) => !track.reused)).toBe(true);
    expect(forced.outputs.tracks.map((track) => track.runId)).not.toEqual(
      first.outputs.tracks.map((track) => track.runId),
    );
  });

  test("voice_tracks can override text/mode and leave omitted text to episode aggregation", async () => {
    const series = "整轨显式清单测试";
    const { mock, pkg } = await seedEpisode({
      series,
      characters: [
        {
          assetId: "char-txy",
          assetVersion: 1,
          assetName: `${series}-唐欣妍`,
          voiceRef: { assetId: "voice-txy", assetVersion: 1, url: "/voice/txy-ref.wav" },
        },
      ],
      segments: {
        s01: {
          dialogue_entries: [
            { speaker: "唐欣妍", line: "原台词。" },
            { speaker: "林深", line: "自动汇总台词。" },
          ],
        },
      },
    });

    await pkg.run({
      action: "render_voice_tracks",
      inputs: {
        series,
        episode_no: "1",
        voice_tracks: JSON.stringify([
          {
            speaker: "唐欣妍",
            text: "覆盖台词。",
            mode: "voice_design",
            voice_description: "冷冽女声",
          },
          { speaker: "林深" },
        ]),
      },
    });

    const tangCall = voiceCallsFor(mock, "唐欣妍")[0];
    expect(tangCall.inputValues.text).toBe("覆盖台词。");
    expect(tangCall.inputValues.mode).toBe("voice_design");
    expect(tangCall.inputValues.voice_description).toBe("冷冽女声");
    expect(tangCall.inputValues.reference_audio).toBeUndefined();

    const linCall = voiceCallsFor(mock, "林深")[0];
    expect(linCall.inputValues.text).toBe("自动汇总台词。");
    expect(linCall.inputValues.mode).toBe("voice_design");
    expect(linCall.inputValues.voice_description).toBe("林深，清晰自然，情绪克制");
  });

  test("throws when every speaker fails", async () => {
    const series = "整轨全失败测试";
    const { pkg } = await seedEpisode({
      series,
      segments: {
        s01: {
          dialogue_entries: [{ speaker: "唐欣妍", line: "一定会失败。" }],
        },
      },
      voice: () => {
        throw new Error("mock voice unavailable");
      },
    });

    let caught = null;
    try {
      await pkg.run({
        action: "render_voice_tracks",
        inputs: { series, episode_no: "1" },
      });
    } catch (error) {
      caught = error;
    }
    expect(caught?.code).toBe("VOICE_TRACKS_ALL_FAILED");
    expect(caught?.message).toContain("全部 1 个角色整轨 TTS 均失败");
    expect(caught?.results?.[0]?.error).toContain("mock voice unavailable");
  });
});
