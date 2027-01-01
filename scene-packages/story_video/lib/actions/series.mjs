/**
 * 系列管理动作：create_series / update_series / delete_series。
 * 系列级设定（画风、硬画风锁、说书人音色、字幕、画幅、定妆资产）配置一次，下属所有故事自动继承。
 */
import { normalizeMediaList } from "../sdk.mjs";
import {
  SUMMARY_KEY,
  archiveAssetVersions,
  createEmptySeries,
  createEmptySummary,
  loadDoc,
  mergeAssetList,
  normalizeBool,
  normalizeExportBackend,
  normalizeExportBackendFallback,
  normalizeImageProvider,
  normalizeMpOption,
  normalizeRatioOption,
  safeId,
  seriesStoreKey,
  storyStoreKey,
  syncSeriesSummary,
  toCompactAssetRef,
  updateDoc,
} from "../state.mjs";
import {
  DEFAULT_IMAGE_STYLE,
  DEFAULT_VOICE_INSTRUCT,
  isDefaultOrPresetStyle,
  isDefaultOrPresetVoiceInstruct,
  resolveEffectiveStyle,
  resolveEffectiveVoiceInstruct,
} from "../style_presets.mjs";
import { normalizeNarrativeGate, resolveStoryTrack } from "../narrative.mjs";
import { assertNarratorExists } from "./narrators.mjs";

function applySeriesFields(doc, inputs) {
  const now = new Date().toISOString();
  if (inputs.series_bible !== undefined) doc.series_bible = String(inputs.series_bible ?? "").trim();
  if (inputs.story_track !== undefined && String(inputs.story_track).trim()) {
    doc.story_track = resolveStoryTrack(inputs.story_track).id;
  }
  if (inputs.narrative_gate !== undefined && String(inputs.narrative_gate).trim()) {
    doc.narrative_gate = normalizeNarrativeGate(inputs.narrative_gate, "off");
  }
  if (inputs.style_preset !== undefined && String(inputs.style_preset).trim()) {
    doc.style_preset = String(inputs.style_preset).trim();
  }
  const incomingStyle = inputs.image_style !== undefined ? String(inputs.image_style ?? "").trim() : "";
  const isDefaultStyleInput = incomingStyle === DEFAULT_IMAGE_STYLE;
  if (incomingStyle && !(inputs.style_preset && isDefaultStyleInput)) {
    doc.image_style = incomingStyle;
  } else if (inputs.style_preset && (isDefaultOrPresetStyle(doc.image_style) || isDefaultStyleInput)) {
    doc.image_style = resolveEffectiveStyle({ stylePreset: doc.style_preset });
  }
  if (inputs.style_lock !== undefined) doc.style_lock = String(inputs.style_lock ?? "").trim();
  if (inputs.style_negative !== undefined) doc.style_negative = String(inputs.style_negative ?? "").trim();
  if (inputs.symbolic_prop_mode !== undefined && inputs.symbolic_prop_mode !== "") {
    doc.symbolic_prop_mode = normalizeBool(inputs.symbolic_prop_mode, Boolean(doc.symbolic_prop_mode));
  }
  if (inputs.inherit_prev_frame !== undefined && inputs.inherit_prev_frame !== "") {
    doc.inherit_prev_frame = normalizeBool(inputs.inherit_prev_frame, Boolean(doc.inherit_prev_frame));
  }
  if (inputs.ratio !== undefined && String(inputs.ratio).trim()) {
    doc.ratio = normalizeRatioOption(inputs.ratio);
  }
  if (inputs.image_mp !== undefined && String(inputs.image_mp).trim()) {
    doc.image_mp = normalizeMpOption(inputs.image_mp);
  }
  if (inputs.image_provider !== undefined && String(inputs.image_provider).trim()) {
    doc.image_provider = normalizeImageProvider(inputs.image_provider);
  }
  if (inputs.narrator_id !== undefined) {
    doc.narrator_id = String(inputs.narrator_id ?? "").trim();
  }
  if (inputs.voice !== undefined && String(inputs.voice).trim()) {
    doc.voice = String(inputs.voice).trim();
  }
  if (inputs.voice_reference_text !== undefined) {
    doc.voice_reference_text = String(inputs.voice_reference_text ?? "").trim();
  }
  const incomingVoiceInstruct = inputs.voice_instruct !== undefined ? String(inputs.voice_instruct ?? "").trim() : "";
  const isDefaultVoiceInput = incomingVoiceInstruct === DEFAULT_VOICE_INSTRUCT;
  if (incomingVoiceInstruct && !(inputs.style_preset && isDefaultVoiceInput)) {
    doc.voice_instruct = incomingVoiceInstruct;
  } else if (inputs.style_preset && (isDefaultOrPresetVoiceInstruct(doc.voice_instruct) || isDefaultVoiceInput)) {
    doc.voice_instruct = resolveEffectiveVoiceInstruct({ stylePreset: doc.style_preset });
  }
  if (inputs.subtitle_position !== undefined && String(inputs.subtitle_position).trim()) {
    doc.subtitle_position = String(inputs.subtitle_position).trim();
  }
  if (inputs.subtitle_size !== undefined && String(inputs.subtitle_size).trim()) {
    doc.subtitle_size = String(inputs.subtitle_size).trim();
  }
  if (inputs.subtitle_color !== undefined && String(inputs.subtitle_color).trim()) {
    doc.subtitle_color = String(inputs.subtitle_color).trim();
  }
  if (inputs.bgm_mode !== undefined && String(inputs.bgm_mode).trim()) {
    doc.bgm_mode = String(inputs.bgm_mode).trim();
  }
  if (inputs.bgm_prompt !== undefined) doc.bgm_prompt = String(inputs.bgm_prompt ?? "").trim();
  if (inputs.bgm_volume !== undefined && Number.isFinite(Number(inputs.bgm_volume))) {
    doc.bgm_volume = Math.max(0.05, Math.min(0.5, Number(inputs.bgm_volume)));
  }
  if (inputs.bgm_sidechain !== undefined && inputs.bgm_sidechain !== null && inputs.bgm_sidechain !== "") {
    doc.bgm_sidechain = normalizeBool(inputs.bgm_sidechain, Boolean(doc.bgm_sidechain));
  }
  if (inputs.export_backend !== undefined && String(inputs.export_backend).trim()) {
    doc.export_backend = normalizeExportBackend(inputs.export_backend, doc.export_backend || "ffmpeg");
  }
  if (inputs.export_backend_fallback !== undefined && String(inputs.export_backend_fallback).trim()) {
    doc.export_backend_fallback = normalizeExportBackendFallback(inputs.export_backend_fallback, doc.export_backend_fallback || "none");
  }
  if (inputs.vox_narration_pacing !== undefined && inputs.vox_narration_pacing !== null && inputs.vox_narration_pacing !== "") {
    doc.vox_narration_pacing = normalizeBool(inputs.vox_narration_pacing, true);
  }
  if (inputs.motion !== undefined && String(inputs.motion).trim()) doc.motion = String(inputs.motion).trim();
  if (inputs.transition !== undefined && String(inputs.transition).trim()) {
    doc.transition = String(inputs.transition).trim();
  }
  if (inputs.character_prompt !== undefined) {
    doc.character_prompt = String(inputs.character_prompt ?? "").trim();
  }

  const incomingChars = normalizeMediaList(inputs.reference_images || inputs.character_assets)
    .map((item) => toCompactAssetRef(item, "主角参考图"))
    .filter(Boolean);
  if (incomingChars.length) {
    doc.character_assets = mergeAssetList(doc.character_assets, incomingChars);
    archiveAssetVersions(doc, "character_assets", incomingChars, doc.series);
  }

  const incomingScenes = normalizeMediaList(inputs.scene_assets)
    .map((item) => toCompactAssetRef(item, "场景参考图"))
    .filter(Boolean);
  if (incomingScenes.length) {
    doc.scene_assets = mergeAssetList(doc.scene_assets, incomingScenes);
    archiveAssetVersions(doc, "scene_assets", incomingScenes, doc.series);
  }

  const incomingProps = normalizeMediaList(inputs.prop_assets)
    .map((item) => toCompactAssetRef(item, "道具参考图"))
    .filter(Boolean);
  if (incomingProps.length) {
    doc.prop_assets = mergeAssetList(doc.prop_assets, incomingProps);
    archiveAssetVersions(doc, "prop_assets", incomingProps, doc.series);
  }

  const incomingVoice = normalizeMediaList(inputs.voice_reference)
    .map((item) => toCompactAssetRef(item, "说书人参考音色"))
    .filter(Boolean);
  if (incomingVoice.length) {
    doc.voice_reference = mergeAssetList(doc.voice_reference, incomingVoice);
    archiveAssetVersions(doc, "voice_reference", incomingVoice, doc.series);
  }

  doc.deleted = false;
  doc.deletedAt = null;
  doc.updatedAt = now;
}

export async function createSeries({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  if (inputs.narrator_id !== undefined && String(inputs.narrator_id ?? "").trim()) {
    await assertNarratorExists(framework, inputs.narrator_id);
  }
  const key = seriesStoreKey(series);
  const { value: doc } = await updateDoc(
    framework,
    key,
    () => createEmptySeries(series),
    (current) => {
      applySeriesFields(current, inputs);
    },
    log,
  );
  await syncSeriesSummary(framework, doc, log);
  const trackGuide = resolveStoryTrack(doc.story_track);
  log?.("info", "故事系列已创建/更新", { series, stylePreset: doc.style_preset, storyTrack: trackGuide.id });
  return {
    outputs: {
      action: "create_series",
      series,
      storyTrack: trackGuide.id,
      storyTrackLabel: trackGuide.label,
      narrativeGate: doc.narrative_gate || "off",
      stylePreset: doc.style_preset,
      imageStyle: doc.image_style,
      ratio: doc.ratio,
      imageProvider: normalizeImageProvider(doc.image_provider, "gpt"),
      narratorId: doc.narrator_id || "",
      voice: doc.voice,
      symbolicPropMode: Boolean(doc.symbolic_prop_mode),
      inheritPrevFrame: Boolean(doc.inherit_prev_frame),
      characterAssets: doc.character_assets,
      sceneAssets: doc.scene_assets,
      propAssets: doc.prop_assets,
      message: `已保存系列「${series}」全局设定，后续故事将自动继承画风、音色与定妆参考资产。`,
    },
  };
}

export async function updateSeries({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  if (inputs.narrator_id !== undefined && String(inputs.narrator_id ?? "").trim()) {
    await assertNarratorExists(framework, inputs.narrator_id);
  }
  const key = seriesStoreKey(series);
  const { value: doc } = await updateDoc(
    framework,
    key,
    () => createEmptySeries(series),
    (current) => {
      applySeriesFields(current, inputs);
    },
    log,
  );
  await syncSeriesSummary(framework, doc, log);
  const trackGuide = resolveStoryTrack(doc.story_track);
  return {
    outputs: {
      action: "update_series",
      series,
      storyTrack: trackGuide.id,
      storyTrackLabel: trackGuide.label,
      narrativeGate: doc.narrative_gate || "off",
      stylePreset: doc.style_preset,
      imageStyle: doc.image_style,
      ratio: doc.ratio,
      imageProvider: normalizeImageProvider(doc.image_provider, "gpt"),
      narratorId: doc.narrator_id || "",
      voice: doc.voice,
      symbolicPropMode: Boolean(doc.symbolic_prop_mode),
      inheritPrevFrame: Boolean(doc.inherit_prev_frame),
      characterAssets: doc.character_assets,
      sceneAssets: doc.scene_assets,
      propAssets: doc.prop_assets,
      message: `已更新系列「${series}」全局设定。`,
    },
  };
}

export async function deleteSeries({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const now = new Date().toISOString();
  const { value: seriesDoc } = await updateDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
    (current) => {
      current.deleted = true;
      current.deletedAt = now;
      current.updatedAt = now;
    },
    log,
  );
  await syncSeriesSummary(framework, seriesDoc, log);

  const { value: summary } = await loadDoc(framework, SUMMARY_KEY, createEmptySummary);
  const removedStories = [];
  for (const [k, item] of Object.entries(summary.stories || {})) {
    if (item && item.series === series) {
      removedStories.push({ key: k, episodeNo: item.episode_no });
    }
  }
  for (const item of removedStories) {
    await updateDoc(
      framework,
      storyStoreKey(series, item.episodeNo),
      () => ({ series, episode_no: item.episodeNo, deleted: true, deletedAt: now, updatedAt: now }),
      (sDoc) => {
        sDoc.deleted = true;
        sDoc.deletedAt = now;
        sDoc.updatedAt = now;
      },
      log,
    );
  }
  if (removedStories.length) {
    await updateDoc(framework, SUMMARY_KEY, createEmptySummary, (sum) => {
      for (const item of removedStories) {
        if (sum.stories) delete sum.stories[item.key];
      }
    }, log);
  }

  return {
    outputs: {
      action: "delete_series",
      series,
      deleted: true,
      deletedStoryCount: removedStories.length,
      message: `已软删除系列「${series}」及其下属 ${removedStories.length} 篇故事记录。`,
    },
  };
}
