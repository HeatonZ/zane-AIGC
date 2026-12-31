/**
 * 音色与配乐动作（synthesize_voice / generate_bgm）。
 *
 * - synthesize_voice 支持两种模式：
 *   1) 传 creator_id（不传 video_no/clip_id）：为包内全局人物生成/刷新固定参考音色；
 *   2) 传 product_id + video_no + clip_id：为单镜生成外轨口播/画外音（跟随所选人物音色）。
 * - generate_bgm：为 30 秒内带货视频生成轻快生活化 UGC 背景音乐。
 */
import { mediaUrlOf, runBoundScene } from "../sdk.mjs";
import {
  creatorStoreKey,
  loadDoc,
  normalizeId,
  normalizeVideoNo,
  saveDocCas,
  summarizeCreator,
  updateSummary,
  videoStoreKey,
} from "../state.mjs";

export async function synthesizeVoice({ framework, inputs, log }) {
  const hasClipTarget = Boolean((inputs.product_id || inputs.product) && inputs.clip_id);

  // 模式 1：为单镜生成外轨配音（如 B-roll 画外音或 forced 口播）
  if (hasClipTarget) {
    const productId = normalizeId(inputs.product_id || inputs.product, "product_id");
    const videoNo = normalizeVideoNo(inputs.video_no || "v01");
    const clipId = normalizeId(inputs.clip_id, "clip_id");
    const vKey = videoStoreKey(productId, videoNo);
    const vLoaded = await loadDoc(framework, vKey);
    if (!vLoaded.exists || !vLoaded.value) {
      throw new Error(`未找到带货视频：${productId} / ${videoNo}`);
    }
    const video = vLoaded.value;
    const clip = video.clips?.[clipId];
    if (!clip) {
      throw new Error(`视频 ${productId}/${videoNo} 不存在镜头：${clipId}`);
    }
    const text = String(inputs.spoken_line || clip.spokenLine || "").trim();
    if (!text) {
      throw new Error(`镜头 ${clipId} 缺少配音台词（spoken_line）`);
    }

    const creatorId = String(inputs.creator_id || video.creatorId || "").trim();
    const cLoaded = creatorId ? await loadDoc(framework, creatorStoreKey(creatorId)) : { exists: false, value: null };
    const creator = cLoaded.value || null;
    const ttsInputs = {
      text,
      ...(creator?.voice?.referenceAudio
        ? { reference_audio: [creator.voice.referenceAudio] }
        : (creator?.voice?.voiceDesign ? { voice_design: creator.voice.voiceDesign } : {})),
    };

    const res = await runBoundScene(framework, {
      scene: "voice",
      inputValues: ttsInputs,
      title: `UGC 镜头配音 · ${productId} ${videoNo} ${clipId}`,
      expectType: "audio_list",
      log,
    });
    const audio = res.media[0];
    clip.spokenLine = text;
    clip.voiceTrack = {
      audio,
      text,
      sceneRunId: res.runId,
      createdAt: new Date().toISOString(),
    };
    await saveDocCas(framework, vKey, video, vLoaded.revision);

    return {
      outputs: {
        action: "synthesize_voice",
        scope: "clip",
        productId,
        videoNo,
        clipId,
        audio,
        audios: [audio],
        previewUrl: mediaUrlOf(audio),
      },
    };
  }

  // 模式 2：为包内全局人物生成固定参考音色
  const creatorId = normalizeId(inputs.creator_id || inputs.creator, "creator_id");
  const cKey = creatorStoreKey(creatorId);
  const cLoaded = await loadDoc(framework, cKey);
  if (!cLoaded.exists || !cLoaded.value) {
    throw new Error(`未找到包内全局人物：${creatorId}`);
  }
  const creator = cLoaded.value;
  const voiceDesign = String(inputs.voice_design || creator.voice?.voiceDesign || "").trim();
  const sampleText =
    String(inputs.voice_sample_text || inputs.spoken_line || creator.voice?.sampleText || "").trim() ||
    "哈喽大家好，今天来跟你们真实分享一款我最近天天在用的宝藏好物，真的太省心了。";

  if (!voiceDesign && !creator.voice?.referenceAudio) {
    throw new Error("为人物生成参考音色需提供 voice_design 音色描述（或先上传 voice_audio）");
  }

  const ttsInputs = {
    text: sampleText,
    ...(voiceDesign ? { voice_design: voiceDesign } : { reference_audio: [creator.voice.referenceAudio] }),
  };
  const res = await runBoundScene(framework, {
    scene: "voice",
    inputValues: ttsInputs,
    title: `UGC 人物音色锁 · ${creator.name || creator.creatorId}`,
    expectType: "audio_list",
    log,
  });
  const audio = res.media[0];
  creator.voice = {
    ...(creator.voice || {}),
    referenceAudio: audio,
    voiceDesign,
    sampleText,
    generatedAt: new Date().toISOString(),
  };
  await saveDocCas(framework, cKey, creator, cLoaded.revision);
  await updateSummary(framework, (summary) => {
    summary.creators[cKey] = summarizeCreator(creator);
  });

  return {
    outputs: {
      action: "synthesize_voice",
      scope: "creator",
      creator: summarizeCreator(creator),
      audio,
      audios: [audio],
      previewUrl: mediaUrlOf(audio),
    },
  };
}

export async function generateBgm({ framework, inputs, log }) {
  const productId = normalizeId(inputs.product_id || inputs.product, "product_id");
  const videoNo = normalizeVideoNo(inputs.video_no || "v01");
  const vKey = videoStoreKey(productId, videoNo);
  const vLoaded = await loadDoc(framework, vKey);
  if (!vLoaded.exists || !vLoaded.value) {
    throw new Error(`未找到带货视频：${productId} / ${videoNo}`);
  }
  const video = vLoaded.value;
  const durationSeconds = Math.min(35, Math.max(10, Number(inputs.target_seconds || video.targetSeconds || 24)));
  const caption =
    String(inputs.bgm_prompt || "").trim() ||
    "light upbeat acoustic guitar and soft lo-fi percussion, warm casual lifestyle UGC product review background music, instrumental only, no vocals, gentle non-intrusive rhythm";

  const res = await runBoundScene(framework, {
    scene: "music",
    inputValues: {
      caption,
      lyrics: "[Instrumental]",
      duration_seconds: durationSeconds,
    },
    title: `UGC 配乐 · ${productId} ${videoNo}`,
    expectType: "audio_list",
    log,
  });
  const audio = res.media[0];
  video.bgm = {
    audio,
    prompt: caption,
    durationSeconds,
    sceneRunId: res.runId,
    createdAt: new Date().toISOString(),
  };
  await saveDocCas(framework, vKey, video, vLoaded.revision);

  return {
    outputs: {
      action: "generate_bgm",
      productId,
      videoNo,
      audio,
      audios: [audio],
      previewUrl: mediaUrlOf(audio),
    },
  };
}
