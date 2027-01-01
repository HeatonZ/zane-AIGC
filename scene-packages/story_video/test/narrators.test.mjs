import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";
import packageManifest from "../package.json";
import { versionAtLeast } from "./version-floor.mjs";

function createMockFramework() {
  const kv = new Map();
  const calls = [];
  let seq = 0;

  return {
    calls,
    kv,
    framework: {
      log: () => {},
      store: {
        async get(key) {
          const hit = kv.get(key);
          return hit ? { key, value: structuredClone(hit.value), revision: hit.revision } : null;
        },
        async set(key, value, opts = {}) {
          const prev = kv.get(key);
          const expected = opts.expectedRevision ?? 0;
          const actual = prev ? prev.revision : 0;
          if (expected !== actual) {
            const err = new Error("PACKAGE_KV_CONFLICT");
            err.code = "PACKAGE_KV_CONFLICT";
            throw err;
          }
          const next = { value: structuredClone(value), revision: actual + 1 };
          kv.set(key, next);
          return { key, revision: next.revision };
        },
      },
      scenes: {
        async run(req) {
          seq += 1;
          const runId = `run-${seq}`;
          calls.push(structuredClone(req));
          if (req.scene === "tts") {
            return {
              runId,
              status: "completed",
              outputs: [
                { key: "audio", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/voice-${seq}.wav`] },
              ],
            };
          }
          if (req.scene === "image") {
            return {
              runId,
              status: "completed",
              outputs: [
                { key: "result", type: "image_list", value: [`/api/v1/self/runs/${runId}/media/img-${seq}.png`] },
              ],
            };
          }
          return { runId, status: "completed", outputs: [] };
        },
      },
      localExport: {
        async writePlan(plan) {
          calls.push({ kind: "localExport", plan: structuredClone(plan) });
          return {
            url: "/api/v1/self/packages/story_video/runs/test-export/export",
            duration: 12.5,
            width: 1080,
            height: 1920,
            imageCount: plan.images?.length || 1,
            subtitleCount: plan.cues?.length || 1,
            hasBgm: Boolean(plan.bgmAudio),
            cues: plan.cues || [],
          };
        },
      },
    },
  };
}

describe("story_video narrator (说书人) management", () => {
  test("manifest registers narrator actions and version floor >= 3.13.0", () => {
    expect(versionAtLeast(packageManifest.zaneScenePackage.version, "3.13.0")).toBe(true);
    const actionNames = packageManifest.zaneScenePackage.mcp.actions.map((a) => a.action);
    expect(actionNames).toContain("upsert_narrator");
    expect(actionNames).toContain("list_narrators");
    expect(actionNames).toContain("delete_narrator");
  });

  test("upsert_narrator, list_narrators, search/tag filter, and delete_narrator", async () => {
    const { framework } = createMockFramework();
    const pkg = createPackage(framework);

    const created = await pkg.run({
      action: "upsert_narrator",
      inputs: {
        narrator_id: "laozhang",
        narrator_name: "老张说书",
        narrator_description: "45岁沉稳低音男声，适合悬疑与年代纪实",
        narrator_tags: "男声, 悬疑, 沉稳",
        voice_reference: ["/api/v1/assets/aud-laozhang/versions/1/media"],
        voice_reference_text: "老巷口那盏路灯，三年前就已经坏了。",
        voice_instruct: "第三人称说书人沉稳讲述，句尾压低留悬念",
      },
    });
    expect(created.outputs.narratorId).toBe("laozhang");
    expect(created.outputs.narrator.hasVoiceReference).toBe(true);
    expect(created.outputs.narrator.tags).toEqual(["男声", "悬疑", "沉稳"]);

    await pkg.run({
      action: "upsert_narrator",
      inputs: {
        narrator_id: "xiaomei",
        narrator_name: "温柔女声小美",
        narrator_tags: "女声, 温情",
        voice_reference: ["/api/v1/assets/aud-xiaomei/versions/1/media"],
        voice_reference_text: "午后的阳光洒在旧木桌上。",
      },
    });

    const all = await pkg.run({ action: "list_narrators", inputs: {} });
    expect(all.outputs.count).toBe(2);

    const filtered = await pkg.run({ action: "list_narrators", inputs: { narrator_tags: "悬疑" } });
    expect(filtered.outputs.count).toBe(1);
    expect(filtered.outputs.narrators[0].narratorId).toBe("laozhang");

    const searched = await pkg.run({ action: "list_narrators", inputs: { search: "温情" } });
    expect(searched.outputs.count).toBe(1);
    expect(searched.outputs.narrators[0].narratorId).toBe("xiaomei");

    const single = await pkg.run({ action: "list_narrators", inputs: { narrator_id: "laozhang" } });
    expect(single.outputs.exists).toBe(true);
    expect(single.outputs.narratorDoc.voice_reference_text).toBe("老巷口那盏路灯，三年前就已经坏了。");

    await pkg.run({ action: "delete_narrator", inputs: { narrator_id: "xiaomei" } });
    const afterDel = await pkg.run({ action: "list_narrators", inputs: {} });
    expect(afterDel.outputs.count).toBe(1);
    expect(afterDel.outputs.narrators[0].narratorId).toBe("laozhang");
  });

  test("upsert_narrator can generate a locked voice sample via TTS voice_design", async () => {
    const { framework, calls } = createMockFramework();
    const pkg = createPackage(framework);

    const res = await pkg.run({
      action: "upsert_narrator",
      inputs: {
        narrator_id: "gen_voice",
        narrator_name: "定制评书人",
        voice: "普通话男声，成熟低沉，语速舒缓，叙述沉稳",
        generate_voice_sample: true,
        narrator_sample_text: "话说天下大势，分久必合，合久必分。",
      },
    });

    expect(res.outputs.generatedSample).toBe(true);
    expect(res.outputs.narrator.hasVoiceReference).toBe(true);
    expect(res.outputs.narratorDoc.voice_reference_text).toBe("话说天下大势，分久必合，合久必分。");
    const ttsCall = calls.find((c) => c.scene === "tts");
    expect(ttsCall.inputValues.mode).toBe("voice_design");
    expect(ttsCall.inputValues.text).toBe("话说天下大势，分久必合，合久必分。");
  });

  test("series -> story inheritance, story override, stale marking, and voice_clone synthesis", async () => {
    const { framework, calls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_narrator",
      inputs: {
        narrator_id: "laozhang",
        narrator_name: "老张说书",
        voice_reference: ["/api/v1/assets/aud-laozhang/versions/1/media"],
        voice_reference_text: "老张参考句。",
        voice_instruct: "沉稳低沉，节奏利落",
      },
    });
    await pkg.run({
      action: "upsert_narrator",
      inputs: {
        narrator_id: "xiaomei",
        narrator_name: "小美",
        voice_reference: ["/api/v1/assets/aud-xiaomei/versions/1/media"],
        voice_reference_text: "小美参考句。",
      },
    });

    await pkg.run({
      action: "create_series",
      inputs: { series: "深夜茶馆", narrator_id: "laozhang" },
    });

    await pkg.run({
      action: "create_story",
      inputs: {
        series: "深夜茶馆",
        episode_no: "1",
        story: "凌晨三点，茶馆的木门突然响了三声。掌柜没有抬头，只是轻轻倒了一杯冷茶。",
      },
    });

    // Inherit laozhang from series
    const synth1 = await pkg.run({
      action: "synthesize_voice",
      inputs: { series: "深夜茶馆", episode_no: "1" },
    });
    expect(synth1.outputs.mode).toBe("voice_clone");
    expect(synth1.outputs.narratorId).toBe("laozhang");
    expect(synth1.outputs.narratorName).toBe("老张说书");

    const tts1 = calls.filter((c) => c.scene === "tts")[0];
    expect(tts1.inputValues.mode).toBe("voice_clone");
    expect(tts1.inputValues.reference_audio).toEqual([{ assetId: "aud-laozhang", assetVersion: 1 }]);
    expect(tts1.inputValues.reference_text).toBe("老张参考句。");

    // Inspect surfaces narrator binding
    const inspected = await pkg.run({
      action: "inspect_story",
      inputs: { series: "深夜茶馆", episode_no: "1" },
    });
    expect(inspected.outputs.effectiveSettings.narratorId).toBe("laozhang");
    expect(inspected.outputs.effectiveSettings.narratorName).toBe("老张说书");
    expect(inspected.outputs.narration.narratorId).toBe("laozhang");

    // Switching narrator on story marks cached narration stale
    const updated = await pkg.run({
      action: "update_story",
      inputs: { series: "深夜茶馆", episode_no: "1", narrator_id: "xiaomei" },
    });
    expect(updated.outputs.narrationStale).toBe(true);

    // Next synthesize_voice clones xiaomei
    const synth2 = await pkg.run({
      action: "synthesize_voice",
      inputs: { series: "深夜茶馆", episode_no: "1" },
    });
    expect(synth2.outputs.narratorId).toBe("xiaomei");
    const tts2 = calls.filter((c) => c.scene === "tts")[1];
    expect(tts2.inputValues.reference_audio).toEqual([{ assetId: "aud-xiaomei", assetVersion: 1 }]);
    expect(tts2.inputValues.reference_text).toBe("小美参考句。");
  });

  test("create_story_video clones narrator voice when narrator_id is provided and rejects missing narrator", async () => {
    const { framework, calls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_narrator",
      inputs: {
        narrator_id: "laozhang",
        narrator_name: "老张说书",
        voice_reference: ["/api/v1/assets/aud-laozhang/versions/1/media"],
        voice_reference_text: "老张参考句。",
      },
    });

    const videoRes = await pkg.run({
      action: "create_story_video",
      inputs: {
        story: "风雪夜归人，推开老门时灯还亮着。",
        images: ["/api/v1/assets/img-1/versions/1/media"],
        narrator_id: "laozhang",
      },
    });
    expect(videoRes.outputs.narratorId).toBe("laozhang");
    const ttsCall = calls.find((c) => c.scene === "tts");
    expect(ttsCall.inputValues.mode).toBe("voice_clone");
    expect(ttsCall.inputValues.reference_audio).toEqual([{ assetId: "aud-laozhang", assetVersion: 1 }]);

    await expect(
      pkg.run({
        action: "create_series",
        inputs: { series: "坏系列", narrator_id: "nonexistent_voice" },
      }),
    ).rejects.toThrow("未找到说书人");
  });

  test("adminRuns presents narrator actions cleanly", () => {
    const { framework } = createMockFramework();
    const pkg = createPackage(framework);
    const view = pkg.adminRuns.presentRun({
      run: {
        snapshot: {
          inputs: { action: "upsert_narrator", narrator_id: "laozhang" },
          result: { outputs: { action: "upsert_narrator", narratorId: "laozhang", narrator: { name: "老张说书" } } },
        },
      },
    });
    expect(view.badges.some((b) => b.label === "保存说书人")).toBe(true);
    expect(view.summaryFields.some((f) => f.label === "说书人" && f.value === "老张说书")).toBe(true);
  });
});
