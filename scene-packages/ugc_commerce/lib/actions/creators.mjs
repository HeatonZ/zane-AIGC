/**
 * 包内全局人物库动作（upsert_creator / generate_creator_anchor / select_creator_anchor / delete_creator / list_creators）。
 *
 * 人物在 ugc_commerce 场景包内全局通用，不归属单个商品或视频；
 * 支持携带固定参考音色（voice.referenceAudio），口播默认跟随人物音色，无音色则默认走 H3 原生声音。
 */
import { buildCreatorAnchorPrompt } from "../prompts.mjs";
import { buildSceneVoiceInputs, resolveVoiceSampleText } from "./audio.mjs";
import {
  makeTakeId,
  mediaUrlOf,
  normalizeMediaList,
  normalizeSingleMedia,
  ratioToDimensions,
  runBoundScene,
  runImageScene,
} from "../sdk.mjs";
import {
  createEmptyCreator,
  creatorStoreKey,
  loadDoc,
  normalizeId,
  resolveActiveCreatorAnchor,
  saveDocCas,
  summarizeCreator,
  SUMMARY_KEY,
  updateSummary,
} from "../state.mjs";

function resolveCreatorId(inputs) {
  return normalizeId(inputs.creator_id || inputs.creator || inputs.creator_name, "creator_id");
}

export async function upsertCreator({ framework, inputs, log }) {
  const creatorId = resolveCreatorId(inputs);
  const key = creatorStoreKey(creatorId);
  const loaded = await loadDoc(framework, key, () => createEmptyCreator(creatorId));
  const creator = loaded.value;

  if (inputs.creator_name) creator.name = String(inputs.creator_name).trim();
  if (inputs.appearance !== undefined) creator.appearance = String(inputs.appearance || "").trim();
  if (inputs.persona_note !== undefined) creator.personaNote = String(inputs.persona_note || "").trim();

  const uploadedAnchors = normalizeMediaList(inputs.anchor_images);
  if (uploadedAnchors.length) {
    const now = new Date().toISOString();
    for (const img of uploadedAnchors) {
      const takeId = makeTakeId("anc");
      creator.anchorTakes.push({
        takeId,
        image: img,
        source: "upload",
        prompt: "",
        createdAt: now,
      });
      creator.activeAnchorId = takeId;
    }
  }

  const uploadedVoice = normalizeSingleMedia(inputs.voice_audio);
  if (uploadedVoice) {
    creator.voice = {
      ...(creator.voice || {}),
      referenceAudio: uploadedVoice,
      generatedAt: new Date().toISOString(),
    };
  }
  if (inputs.voice_design !== undefined) {
    creator.voice = {
      ...(creator.voice || {}),
      voiceDesign: String(inputs.voice_design || "").trim(),
    };
  }
  if (inputs.voice_sample_text !== undefined) {
    creator.voice = {
      ...(creator.voice || {}),
      sampleText: String(inputs.voice_sample_text || "").trim(),
    };
  }

  await saveDocCas(framework, key, creator, loaded.revision);
  await updateSummary(framework, (summary) => {
    summary.creators[key] = summarizeCreator(creator);
  });

  const activeAnchor = resolveActiveCreatorAnchor(creator);
  log?.("info", "已保存包内全局人物档案", {
    creatorId: creator.creatorId,
    anchorCount: creator.anchorTakes.length,
    hasVoice: Boolean(creator.voice?.referenceAudio),
  });

  return {
    outputs: {
      action: "upsert_creator",
      creator: summarizeCreator(creator),
      creatorDoc: creator,
      activeAnchorImage: activeAnchor?.image || null,
      voiceAudio: creator.voice?.referenceAudio || null,
    },
  };
}

export async function generateCreatorAnchor({ framework, inputs, log }) {
  const creatorId = resolveCreatorId(inputs);
  const key = creatorStoreKey(creatorId);
  const loaded = await loadDoc(framework, key, () => createEmptyCreator(creatorId));
  const creator = loaded.value;

  if (inputs.creator_name) creator.name = String(inputs.creator_name).trim();
  if (inputs.appearance !== undefined && String(inputs.appearance).trim()) {
    creator.appearance = String(inputs.appearance).trim();
  }
  if (inputs.persona_note !== undefined && String(inputs.persona_note).trim()) {
    creator.personaNote = String(inputs.persona_note).trim();
  }
  if (inputs.voice_design !== undefined && String(inputs.voice_design).trim()) {
    creator.voice = {
      ...(creator.voice || {}),
      voiceDesign: String(inputs.voice_design).trim(),
    };
  }

  const prompt = buildCreatorAnchorPrompt({
    creator,
    extraPrompt: String(inputs.director_notes || inputs.visual_brief || "").trim(),
  });
  const dims = ratioToDimensions(inputs.ratio || "9:16");
  const existingRefs = normalizeMediaList(inputs.anchor_images);
  const imageInputs = {
    prompt,
    ratio: dims.ratio,
    mp: String(inputs.image_mp || "1"),
    ...(existingRefs.length ? { images: existingRefs } : {}),
  };

  if (inputs.dry_run === true) {
    return {
      outputs: {
        action: "generate_creator_anchor",
        dryRun: true,
        creatorId: creator.creatorId,
        prompt,
        imageInputsPreview: imageInputs,
      },
    };
  }

  const imgRes = await runImageScene(framework, {
    inputValues: imageInputs,
    title: `达人锚点 · ${creator.name || creator.creatorId}`,
    log,
  });
  const generatedImage = imgRes.media[0];
  const takeId = makeTakeId("anc");
  creator.anchorTakes.push({
    takeId,
    image: generatedImage,
    source: "generated",
    prompt,
    sceneRunId: imgRes.runId,
    createdAt: new Date().toISOString(),
  });
  creator.activeAnchorId = takeId;

  // 若配置了 voice_design 且当前没有参考音色，顺带生成一段锁定参考音色
  let generatedVoice = null;
  const uploadedVoice = normalizeSingleMedia(inputs.voice_audio);
  if (uploadedVoice) {
    creator.voice = {
      ...(creator.voice || {}),
      referenceAudio: uploadedVoice,
      generatedAt: new Date().toISOString(),
    };
  } else if (creator.voice?.voiceDesign && !creator.voice?.referenceAudio) {
    const { text: sampleText, language: sampleLanguage } = resolveVoiceSampleText({
      explicitText: inputs.voice_sample_text || creator.voice.sampleText,
      voiceDesign: creator.voice.voiceDesign,
    });
    const voiceRes = await runBoundScene(framework, {
      scene: "voice",
      inputValues: buildSceneVoiceInputs({ text: sampleText, voiceDesign: creator.voice.voiceDesign }),
      title: `达人音色锁 · ${creator.name || creator.creatorId}`,
      expectType: "audio_list",
      log,
    });
    generatedVoice = voiceRes.media[0];
    creator.voice = {
      ...(creator.voice || {}),
      referenceAudio: generatedVoice,
      sampleText,
      sampleLanguage,
      generatedAt: new Date().toISOString(),
    };
  }

  await saveDocCas(framework, key, creator, loaded.revision);
  await updateSummary(framework, (summary) => {
    summary.creators[key] = summarizeCreator(creator);
  });

  return {
    outputs: {
      action: "generate_creator_anchor",
      creator: summarizeCreator(creator),
      takeId,
      image: generatedImage,
      images: [generatedImage],
      previewUrl: mediaUrlOf(generatedImage),
      voiceAudio: creator.voice?.referenceAudio || null,
      generatedVoice: Boolean(generatedVoice),
    },
  };
}

export async function selectCreatorAnchor({ framework, inputs, log }) {
  const creatorId = resolveCreatorId(inputs);
  const takeId = normalizeId(inputs.take_id, "take_id");
  const key = creatorStoreKey(creatorId);
  const loaded = await loadDoc(framework, key);
  if (!loaded.exists || !loaded.value) {
    throw new Error(`未找到人物档案：${creatorId}`);
  }
  const creator = loaded.value;
  const hit = (creator.anchorTakes || []).find((t) => t && t.takeId === takeId);
  if (!hit) {
    throw new Error(`人物「${creatorId}」不存在锚点版本：${takeId}`);
  }
  creator.activeAnchorId = takeId;
  await saveDocCas(framework, key, creator, loaded.revision);
  await updateSummary(framework, (summary) => {
    summary.creators[key] = summarizeCreator(creator);
  });
  log?.("info", "已切换人物锚点版本", { creatorId, takeId });
  return {
    outputs: {
      action: "select_creator_anchor",
      creator: summarizeCreator(creator),
      takeId,
      image: hit.image,
    },
  };
}

export async function deleteCreator({ framework, inputs, log }) {
  const creatorId = resolveCreatorId(inputs);
  const key = creatorStoreKey(creatorId);
  const loaded = await loadDoc(framework, key);
  if (loaded.exists && typeof framework.store.delete === "function") {
    await framework.store.delete(key);
  }
  await updateSummary(framework, (summary) => {
    delete summary.creators[key];
  });
  log?.("info", "已删除包内全局人物", { creatorId });
  return {
    outputs: {
      action: "delete_creator",
      creatorId,
      deleted: loaded.exists,
    },
  };
}

export async function listCreators({ framework }) {
  const loaded = await loadDoc(framework, SUMMARY_KEY);
  const map = loaded.value?.creators || {};
  const creators = Object.values(map).sort((a, b) =>
    String(b.updatedAt || "").localeCompare(String(a.updatedAt || "")),
  );
  return {
    outputs: {
      action: "list_creators",
      count: creators.length,
      creators,
    },
  };
}
