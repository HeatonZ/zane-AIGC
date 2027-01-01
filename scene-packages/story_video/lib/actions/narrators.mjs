/**
 * 包内全局说书人（常用语音）库管理动作：upsert_narrator / list_narrators / delete_narrator。
 *
 * 说书人在 story_video 场景包内全局通用，不归属单个系列或故事；
 * 支持保存参考音色音频（voice_reference）与参考台词文本（voice_reference_text，用于 VoxCPM2 高保真克隆）、
 * 默认语气指令（voice_instruct）与声音描述（voice），也支持直接用 TTS 生成一段试听样音锁作克隆参考音色。
 */
import { normalizeMediaList, runBoundScene } from "../sdk.mjs";
import {
  SUMMARY_KEY,
  createEmptyNarrator,
  createEmptySummary,
  loadDoc,
  narratorStoreKey,
  normalizeBool,
  normalizeNameList,
  safeId,
  summarizeNarrator,
  syncNarratorSummary,
  toCompactAssetRef,
  updateDoc,
} from "../state.mjs";
import { DEFAULT_AUDIOCPP_VOICE_DESCRIPTION, resolveAudioCppVoiceInstruct } from "../style_presets.mjs";

const DEFAULT_SAMPLE_TEXT =
  "夜色渐深，老巷口那盏昏黄的路灯又亮了起来。今天要讲的这件事，得从三年前那个雨夜说起。";

function resolveNarratorId(inputs = {}) {
  const raw = inputs.narrator_id ?? inputs.narrator_name;
  return safeId(raw, "说书人 ID");
}

export async function assertNarratorExists(framework, rawNarratorId) {
  const trimmed = String(rawNarratorId ?? "").trim();
  if (!trimmed) return null;
  const narratorId = safeId(trimmed, "说书人 ID");
  const { doc, value } = await loadDoc(framework, narratorStoreKey(narratorId), () => null);
  if (!doc || !value || value.deleted) {
    const err = new Error(`未找到说书人「${narratorId}」，请先通过 upsert_narrator 创建或用 list_narrators 查看可用说书人。`);
    err.code = "NARRATOR_NOT_FOUND";
    throw err;
  }
  return value;
}

export async function upsertNarrator({ framework, inputs = {}, log }) {
  const narratorId = resolveNarratorId(inputs);
  const key = narratorStoreKey(narratorId);
  const clearVoiceRef = normalizeBool(inputs.clear_voice_reference, false);
  const generateSample = normalizeBool(inputs.generate_voice_sample, false);

  const incomingRefs = normalizeMediaList(inputs.voice_reference)
    .map((item) => toCompactAssetRef(item, `${String(inputs.narrator_name || narratorId).trim()} 参考音色`))
    .filter(Boolean);

  let generatedSampleRef = null;
  let generatedSampleText = "";
  let sampleRunId = null;

  if (generateSample && !incomingRefs.length) {
    const { value: existing } = await loadDoc(framework, key, () => createEmptyNarrator(narratorId));
    const effectiveVoice = String(inputs.voice ?? existing?.voice ?? "").trim() || DEFAULT_AUDIOCPP_VOICE_DESCRIPTION;
    const effectiveInstruct = String(inputs.voice_instruct ?? existing?.voice_instruct ?? "").trim();
    generatedSampleText = String(inputs.narrator_sample_text || inputs.voice_reference_text || "").trim() || DEFAULT_SAMPLE_TEXT;
    const designInstruct = resolveAudioCppVoiceInstruct({
      voice: effectiveVoice,
      voiceInstruct: effectiveInstruct,
    });
    const res = await runBoundScene(framework, {
      scene: "tts",
      inputValues: {
        text: generatedSampleText,
        mode: "voice_design",
        ...(designInstruct ? { instruct: designInstruct } : {}),
      },
      title: `说书人参考音色样音 · ${String(inputs.narrator_name || existing?.name || narratorId).trim()}`,
      expectType: "audio_list",
      log,
    });
    generatedSampleRef = toCompactAssetRef(res.media[0], `${String(inputs.narrator_name || existing?.name || narratorId).trim()} 参考音色`);
    sampleRunId = res.runId;
  }

  const now = new Date().toISOString();
  const { value: saved } = await updateDoc(
    framework,
    key,
    () => createEmptyNarrator(narratorId),
    (doc) => {
      doc.narratorId = narratorId;
      if (inputs.narrator_name !== undefined && String(inputs.narrator_name).trim()) {
        doc.name = String(inputs.narrator_name).trim();
      } else if (!doc.name) {
        doc.name = narratorId;
      }
      if (inputs.narrator_description !== undefined) {
        doc.description = String(inputs.narrator_description ?? "").trim();
      }
      if (inputs.narrator_tags !== undefined) {
        doc.tags = normalizeNameList(inputs.narrator_tags);
      }
      if (inputs.voice !== undefined) {
        doc.voice = String(inputs.voice ?? "").trim();
      }
      if (inputs.voice_instruct !== undefined) {
        doc.voice_instruct = String(inputs.voice_instruct ?? "").trim();
      }
      if (inputs.voice_reference_text !== undefined) {
        doc.voice_reference_text = String(inputs.voice_reference_text ?? "").trim();
      }

      if (clearVoiceRef) {
        doc.voice_reference = [];
      } else if (incomingRefs.length) {
        doc.voice_reference = [incomingRefs[0]];
      } else if (generatedSampleRef) {
        doc.voice_reference = [generatedSampleRef];
        if (!doc.voice_reference_text && generatedSampleText) {
          doc.voice_reference_text = generatedSampleText;
        }
      }

      doc.deleted = false;
      doc.deletedAt = null;
      doc.updatedAt = now;
    },
    log,
  );

  await syncNarratorSummary(framework, saved, log);
  const summary = summarizeNarrator(saved);
  log?.("info", "已保存说书人常用语音档案", {
    narratorId: saved.narratorId,
    hasVoiceReference: summary.hasVoiceReference,
    generatedSample: Boolean(generatedSampleRef),
  });

  return {
    outputs: {
      action: "upsert_narrator",
      narratorId: saved.narratorId,
      narrator: summary,
      narratorDoc: saved,
      audio: summary.voiceReferenceUrl,
      generatedSample: Boolean(generatedSampleRef),
      ...(sampleRunId ? { ttsRunId: sampleRunId } : {}),
      message: `已保存说书人「${summary.name}」（ID: ${saved.narratorId}）${summary.hasVoiceReference ? "，已锁定克隆参考音色" : "，暂未绑定参考音色音频"}。`,
    },
  };
}

export async function listNarrators({ framework, inputs = {} }) {
  const singleId = inputs.narrator_id !== undefined && inputs.narrator_id !== null
    ? String(inputs.narrator_id).trim()
    : "";
  if (singleId) {
    const narratorId = safeId(singleId, "说书人 ID");
    const { doc, value } = await loadDoc(framework, narratorStoreKey(narratorId), () => null);
    const exists = Boolean(doc && value && !value.deleted);
    return {
      outputs: {
        action: "list_narrators",
        narratorId,
        exists,
        narrator: exists ? summarizeNarrator(value) : null,
        narratorDoc: exists ? value : null,
        narrators: exists ? [summarizeNarrator(value)] : [],
        count: exists ? 1 : 0,
        message: exists
          ? `已查到说书人「${value.name || narratorId}」。`
          : `未找到说书人「${narratorId}」。`,
      },
    };
  }

  const { value: summary } = await loadDoc(framework, SUMMARY_KEY, createEmptySummary);
  const q = String(inputs.search ?? "").trim().toLowerCase();
  const filterTags = normalizeNameList(inputs.narrator_tags).map((t) => t.toLowerCase());

  const narrators = Object.values(summary.narrators || {})
    .filter(Boolean)
    .filter((item) => {
      if (q) {
        const hay = `${item.narratorId} ${item.name} ${item.description} ${(item.tags || []).join(" ")} ${item.voice}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (filterTags.length) {
        const itemTags = (item.tags || []).map((t) => String(t).toLowerCase());
        if (!filterTags.some((ft) => itemTags.includes(ft))) return false;
      }
      return true;
    })
    .sort((a, b) => String(b.updatedAt || "").localeCompare(String(a.updatedAt || "")));

  return {
    outputs: {
      action: "list_narrators",
      count: narrators.length,
      narrators,
      message: narrators.length
        ? `当前共有 ${narrators.length} 位说书人（常用语音）。`
        : "当前尚未创建任何说书人，可通过 upsert_narrator 新增常用语音。",
    },
  };
}

export async function deleteNarrator({ framework, inputs = {}, log }) {
  const narratorId = resolveNarratorId(inputs);
  const now = new Date().toISOString();
  const { value: saved } = await updateDoc(
    framework,
    narratorStoreKey(narratorId),
    () => createEmptyNarrator(narratorId),
    (doc) => {
      doc.deleted = true;
      doc.deletedAt = now;
      doc.updatedAt = now;
    },
    log,
  );
  await syncNarratorSummary(framework, saved, log);

  return {
    outputs: {
      action: "delete_narrator",
      narratorId,
      deleted: true,
      message: `已软删除说书人「${saved.name || narratorId}」。`,
    },
  };
}
