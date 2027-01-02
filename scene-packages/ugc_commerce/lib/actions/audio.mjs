/**
 * 音色与配乐动作（synthesize_voice / generate_bgm）。
 *
 * - synthesize_voice 支持两种模式：
 *   1) 传 creator_id（不传 video_no/clip_id）：为包内全局人物生成/刷新固定参考音色；
 *   2) 传 product_id + video_no + clip_id：为单镜生成外轨口播/画外音（跟随所选人物音色）。
 * - generate_bgm：为 30 秒内带货视频生成轻快生活化 UGC 背景音乐。
 */
import { makeTakeId, mediaUrlOf, runBoundScene } from "../sdk.mjs";
import {
  creatorStoreKey,
  listBgmTakes,
  loadDoc,
  normalizeId,
  normalizeVideoNo,
  productStoreKey,
  resolveActiveBgmTake,
  saveDocCas,
  summarizeCreator,
  summarizeVideo,
  updateSummary,
  videoStoreKey,
} from "../state.mjs";

export const ZH_VOICE_SAMPLE_TEXT = "哈喽大家好，今天来跟你们真实分享一款我最近天天在用的宝藏好物，真的太省心了。";
export const EN_VOICE_SAMPLE_TEXT =
  "Hey everyone, I just had to share this with you. I have been using it every day lately and it honestly makes life so much easier.";

/**
 * 组装 audio.cpp 配音场景入参。
 *
 * 场景 `voice_audiocpp_tts` 真实支持的键是 `mode` / `voice_description` / `reference_audio`，
 * 不存在 `voice_design`；旧代码直接塞 `voice_design` 会被静默丢弃，音色描述整条失效
 * （于是永远落回 voxcpm2 内置默认音色）。另外 `mode:"voice_design"` 是切到 qwen3_tts 的必需条件：
 * `_resolve_family_for_mode()` 只在 mode === "voice_design" 时才走 qwen3。
 */
export function buildSceneVoiceInputs({ text, voiceDesign, referenceAudio } = {}) {
  const refs = (Array.isArray(referenceAudio) ? referenceAudio : [referenceAudio]).filter(Boolean);
  if (refs.length) {
    return { text, mode: "voice_clone", reference_audio: refs };
  }
  const design = String(voiceDesign || "").trim();
  if (design) {
    return { text, mode: "voice_design", voice_description: design };
  }
  return { text, mode: "auto" };
}

/**
 * 参考音色样句须与人物音色描述语言一致：英文 voice_design 用英文样句，避免中文韵律污染英文口播。
 */
export function resolveVoiceSampleText({ explicitText, voiceDesign } = {}) {
  const explicit = String(explicitText || "").trim();
  if (explicit) {
    return { text: explicit, language: /[一-鿿]/.test(explicit) ? "zh" : "en" };
  }
  const design = String(voiceDesign || "").trim();
  if (design && !/[一-鿿]/.test(design)) {
    return { text: EN_VOICE_SAMPLE_TEXT, language: "en" };
  }
  return { text: ZH_VOICE_SAMPLE_TEXT, language: "zh" };
}

const BGM_STYLE_PRESETS = {
  upbeat_acoustic:
    "light upbeat acoustic guitar and soft lo-fi percussion, warm casual lifestyle UGC product review background music, instrumental only, no vocals, gentle non-intrusive rhythm",
  energetic_pop:
    "bright modern upbeat pop synth and crisp clap beat, energetic short-form TikTok UGC commercial background music, instrumental only, no vocals, catchy clean groove",
  warm_lofi:
    "cozy warm lo-fi chillhop beats with soft Rhodes electric piano and gentle vinyl warmth, relaxed aesthetic daily vlog UGC background music, instrumental only, no vocals",
  minimal_piano:
    "clean minimal soft piano and subtle warm strings, calm trustworthy skincare and lifestyle UGC background music, instrumental only, no vocals",
  tech_modern:
    "sleek modern minimal electronic plucks and subtle rhythmic pulse, clean gadget and EDC product showcase background music, instrumental only, no vocals",
};

function ensureBgmTakesArray(video) {
  if (!Array.isArray(video.bgmTakes)) {
    video.bgmTakes = listBgmTakes(video).map((t) => ({ ...t }));
  }
  return video.bgmTakes;
}

async function syncVideoSummary(framework, video) {
  const pLoaded = await loadDoc(framework, productStoreKey(video.productId));
  const cLoaded = video.creatorId
    ? await loadDoc(framework, creatorStoreKey(video.creatorId))
    : { exists: false, value: null };
  const videoSummary = summarizeVideo(video, {
    productName: pLoaded.value?.name || video.productId,
    creatorName: cLoaded.value?.name || video.creatorId,
  });
  await updateSummary(framework, (summary) => {
    summary.videos[videoStoreKey(video.productId, video.videoNo)] = videoSummary;
  });
  return videoSummary;
}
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
    const ttsInputs = buildSceneVoiceInputs({
      text,
      voiceDesign: creator?.voice?.voiceDesign,
      referenceAudio: creator?.voice?.referenceAudio,
    });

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
  const { text: sampleText, language: sampleLanguage } = resolveVoiceSampleText({
    explicitText: inputs.voice_sample_text || inputs.spoken_line,
    voiceDesign,
  });

  if (!voiceDesign && !creator.voice?.referenceAudio) {
    throw new Error("为人物生成参考音色需提供 voice_design 音色描述（或先上传 voice_audio）");
  }

  const ttsInputs = buildSceneVoiceInputs({
    text: sampleText,
    voiceDesign,
    referenceAudio: creator.voice?.referenceAudio,
  });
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
    sampleLanguage,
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
  const rawStyle = String(inputs.bgm_style || "upbeat_acoustic").trim().toLowerCase();
  const stylePreset = BGM_STYLE_PRESETS[rawStyle] ? rawStyle : "upbeat_acoustic";
  const customPrompt = String(inputs.bgm_prompt || "").trim();
  const caption = customPrompt || BGM_STYLE_PRESETS[stylePreset];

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
  const takes = ensureBgmTakesArray(video);
  const takeId = makeTakeId("bgm");
  const take = {
    takeId,
    audio,
    prompt: caption,
    stylePreset: customPrompt ? "custom" : stylePreset,
    durationSeconds,
    source: "generated",
    sceneRunId: res.runId,
    createdAt: new Date().toISOString(),
  };
  takes.push(take);
  video.activeBgmId = takeId;
  video.bgmEnabled = true;
  video.bgm = take;
  await saveDocCas(framework, vKey, video, vLoaded.revision);
  const videoSummary = await syncVideoSummary(framework, video);

  return {
    outputs: {
      action: "generate_bgm",
      productId,
      videoNo,
      takeId,
      audio,
      audios: [audio],
      previewUrl: mediaUrlOf(audio),
      bgmTakes: takes,
      bgmEnabled: true,
      videoSummary,
    },
  };
}

export async function manageBgm({ framework, inputs }) {
  const productId = normalizeId(inputs.product_id || inputs.product, "product_id");
  const videoNo = normalizeVideoNo(inputs.video_no || "v01");
  const vKey = videoStoreKey(productId, videoNo);
  const vLoaded = await loadDoc(framework, vKey);
  if (!vLoaded.exists || !vLoaded.value) {
    throw new Error(`未找到带货视频：${productId} / ${videoNo}`);
  }
  const video = vLoaded.value;
  const takes = ensureBgmTakesArray(video);
  const mode = String(inputs.bgm_mode || "toggle").trim().toLowerCase();

  if (mode === "select") {
    const takeId = String(inputs.take_id || "").trim();
    const hit = takes.find((t) => t.takeId === takeId);
    if (!hit) {
      throw new Error(`未找到 BGM 版本：${takeId || "(空)"}`);
    }
    video.activeBgmId = hit.takeId;
    video.bgmEnabled = true;
    video.bgm = hit;
  } else if (mode === "upload") {
    const rawAudio = Array.isArray(inputs.bgm_audio) ? inputs.bgm_audio[0] : inputs.bgm_audio;
    const audio = typeof rawAudio === "string" ? rawAudio.trim() : rawAudio;
    if (!audio) {
      throw new Error("绑定自有 BGM 需要提供 bgm_audio（音频文件或直链 URL）");
    }
    const takeId = makeTakeId("bgm_up");
    const take = {
      takeId,
      audio,
      prompt: String(inputs.bgm_prompt || "自有/客户指定 BGM").trim(),
      stylePreset: "uploaded",
      durationSeconds: Number(inputs.target_seconds || video.targetSeconds || 24),
      source: "uploaded",
      sceneRunId: null,
      createdAt: new Date().toISOString(),
    };
    takes.push(take);
    video.activeBgmId = takeId;
    video.bgmEnabled = true;
    video.bgm = take;
  } else if (mode === "clear") {
    video.bgmEnabled = false;
    video.activeBgmId = null;
    video.bgm = null;
  } else if (mode === "toggle") {
    if (typeof inputs.bgm_enabled === "boolean") {
      video.bgmEnabled = inputs.bgm_enabled;
    } else if (typeof inputs.use_bgm === "boolean") {
      video.bgmEnabled = inputs.use_bgm;
    } else {
      video.bgmEnabled = video.bgmEnabled === false;
    }
    if (video.bgmEnabled && !video.activeBgmId && takes.length) {
      const latest = takes[takes.length - 1];
      video.activeBgmId = latest.takeId;
      video.bgm = latest;
    }
  } else {
    throw new Error(`不支持的 bgm_mode：${mode}（支持 select / upload / toggle / clear）`);
  }

  if (inputs.bgm_volume !== undefined && inputs.bgm_volume !== null && inputs.bgm_volume !== "") {
    const vol = Number(inputs.bgm_volume);
    if (Number.isFinite(vol) && vol >= 0.05 && vol <= 0.6) {
      video.bgmVolume = Math.round(vol * 100) / 100;
    }
  }

  await saveDocCas(framework, vKey, video, vLoaded.revision);
  const videoSummary = await syncVideoSummary(framework, video);
  const activeBgm = resolveActiveBgmTake(video);

  return {
    outputs: {
      action: "manage_bgm",
      productId,
      videoNo,
      bgmMode: mode,
      bgmEnabled: video.bgmEnabled !== false,
      bgmVolume: Number(video.bgmVolume ?? 0.2),
      activeBgm,
      bgmTakes: takes,
      videoSummary,
    },
  };
}
