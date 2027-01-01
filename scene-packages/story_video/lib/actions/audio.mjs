/**
 * 独立旁白配音与配套音乐动作：synthesize_voice / generate_bgm。
 * 产物缓存到故事账本中，后续调整静帧、字幕或动效时直接复用音轨，无需重复生成。
 */
import { buildDefaultBgmCaption, estimateBgmSeconds } from "../script.mjs";
import { normalizeMediaList, runBoundScene } from "../sdk.mjs";
import {
  createEmptySeries,
  createEmptyStory,
  loadDoc,
  resolveInheritedContext,
  resolveNarratorVoiceContext,
  safeId,
  seriesStoreKey,
  storyKey,
  storyStoreKey,
  syncStorySummary,
  toRuntimeMediaRef,
  updateDoc,
} from "../state.mjs";
import { resolveAudioCppCloneInstruct, resolveAudioCppVoiceInstruct } from "../style_presets.mjs";

export async function synthesizeVoice({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: storyDoc } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );
  const ctx = resolveInheritedContext(seriesDoc, storyDoc, inputs);
  const voiceCtx = await resolveNarratorVoiceContext(framework, { seriesDoc, storyDoc, inputs, log });
  const uploadedVoice = normalizeMediaList(inputs.voice_audio).map((r) => toRuntimeMediaRef(r)).filter(Boolean);

  let narration;
  if (uploadedVoice.length) {
    narration = {
      audio: uploadedVoice[0],
      source: "upload",
      mode: "upload",
      narratorId: voiceCtx.narratorId || null,
      narratorName: voiceCtx.narrator?.name || null,
      voice: "upload",
      voiceInstruct: "",
      ttsRunId: null,
      stale: false,
      updatedAt: new Date().toISOString(),
    };
  } else {
    const lines = Array.isArray(storyDoc.storyLines) ? storyDoc.storyLines : [];
    if (!lines.length) {
      throw new Error("当前故事尚未写入文案，请先调用 create_story 或上传 voice_audio");
    }
    const voiceRef = voiceCtx.voiceReference;
    const voiceRefText = voiceCtx.voiceReferenceText;
    const isClone = voiceRef.length > 0;
    const voiceInstruct = isClone
      ? resolveAudioCppCloneInstruct({
          stylePreset: ctx.style_preset,
          voiceInstruct: voiceCtx.voiceInstruct,
          hasReferenceText: Boolean(voiceRefText),
        })
      : resolveAudioCppVoiceInstruct({
          voice: voiceCtx.voice,
          stylePreset: ctx.style_preset,
          voiceInstruct: voiceCtx.voiceInstruct,
        });
    const res = await runBoundScene(framework, {
      scene: "tts",
      inputValues: {
        text: lines.join("\n"),
        mode: isClone ? "voice_clone" : "voice_design",
        ...(voiceInstruct ? { instruct: voiceInstruct } : {}),
        ...(isClone ? { reference_audio: [voiceRef[0]] } : {}),
        ...(isClone && voiceRefText ? { reference_text: voiceRefText } : {}),
      },
      title: `${series} #${episodeNo} 说书人旁白${voiceCtx.narrator?.name ? `（${voiceCtx.narrator.name}）` : ""}`,
      expectType: "audio_list",
      log,
    });
    narration = {
      audio: res.media[0],
      source: "tts",
      mode: isClone ? "voice_clone" : "voice_design",
      narratorId: voiceCtx.narratorId || null,
      narratorName: voiceCtx.narrator?.name || null,
      voice: voiceCtx.voice,
      voiceInstruct,
      ttsRunId: res.runId,
      stale: false,
      updatedAt: new Date().toISOString(),
    };
  }

  const { value: savedDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      doc.narration = narration;
      doc.updatedAt = new Date().toISOString();
    },
    log,
  );
  await syncStorySummary(framework, savedDoc, log);
  return {
    outputs: {
      action: "synthesize_voice",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      audio: narration.audio,
      mode: narration.mode || "voice_design",
      ...(narration.narratorId ? { narratorId: narration.narratorId, narratorName: narration.narratorName } : {}),
      voice: narration.voice,
      ttsRunId: narration.ttsRunId,
      message: `已完成「${series} 第${episodeNo}篇」旁白配音并缓存${narration.narratorName ? `（说书人：${narration.narratorName}）` : ""}，合片时可直接复用。`,
    },
  };
}

export async function generateBgm({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: storyDoc } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );
  const ctx = resolveInheritedContext(seriesDoc, storyDoc, inputs);
  const uploadedBgm = normalizeMediaList(inputs.bgm_audio).map((r) => toRuntimeMediaRef(r)).filter(Boolean);

  let bgm;
  if (uploadedBgm.length) {
    bgm = {
      mode: "upload",
      audio: uploadedBgm[0],
      prompt: "",
      volume: ctx.bgm_volume,
      bgmRunId: null,
      updatedAt: new Date().toISOString(),
    };
  } else {
    if (ctx.bgm_mode === "upload") {
      throw new Error("已选择使用自备配乐（upload），请上传「自备配乐」音频");
    }
    const lines = Array.isArray(storyDoc.storyLines) ? storyDoc.storyLines : [];
    const caption = buildDefaultBgmCaption(ctx.bgm_prompt, lines, ctx.style_preset);
    const durationSeconds = estimateBgmSeconds(lines);
    const res = await runBoundScene(framework, {
      scene: "music",
      inputValues: {
        caption,
        lyrics: "[Instrumental]",
        duration_seconds: durationSeconds,
        seed: 0,
      },
      title: `${series} #${episodeNo} 配套纯音乐`,
      expectType: "audio_list",
      log,
    });
    bgm = {
      mode: "auto",
      audio: res.media[0],
      prompt: caption,
      volume: ctx.bgm_volume,
      bgmRunId: res.runId,
      updatedAt: new Date().toISOString(),
    };
  }

  const { value: savedDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      doc.bgm = bgm;
      doc.updatedAt = new Date().toISOString();
    },
    log,
  );
  await syncStorySummary(framework, savedDoc, log);

  return {
    outputs: {
      action: "generate_bgm",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      audio: bgm.audio,
      bgmRunId: bgm.bgmRunId,
      volume: bgm.volume,
      message: `已生成并缓存「${series} 第${episodeNo}篇」配套纯音乐。`,
    },
  };
}
