import { parseFormatOverrides, resolveFormatPreset } from "../format_standards.mjs";
import {
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
  normalizeMpOption,
  normalizeRatioOption,
  safeId,
  seriesStoreKey,
  syncSummary,
  updateDoc,
} from "../state.mjs";

export async function createEpisode({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const key = episodeKey(series, episodeNo);
  const label = episodeLabel(series, episodeNo);

  const { doc: existingSeriesDoc, value: existingSeries } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  const inputBible = typeof inputs.series_bible === "string" ? inputs.series_bible.trim() : "";
  const bible = inputBible || String(existingSeries.series_bible || "").trim();
  if (!bible) throw new Error("请先新建这部剧并配置全局设定（或在本次建集时填写全局设定）");

  const { doc: existingEpDoc } = await loadDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo));
  if (existingEpDoc && existingEpDoc.value) {
    throw new Error("这一集已存在，请选择现有集");
  }

  const { value: updatedSeries } = await updateDoc(framework, seriesStoreKey(series), () => createEmptySeries(series), (sDoc) => {
    if (inputBible || !sDoc.series_bible) sDoc.series_bible = bible;
    if (typeof inputs.format_preset === "string" && inputs.format_preset.trim()) {
      sDoc.format_preset = resolveFormatPreset(inputs.format_preset).key;
    }
    if (inputs.format_overrides !== undefined && inputs.format_overrides !== null && inputs.format_overrides !== "") {
      sDoc.format_overrides = parseFormatOverrides(inputs.format_overrides);
    }
    if (typeof inputs.style === "string" && inputs.style.trim()) sDoc.style = inputs.style.trim();
    if (typeof inputs.style_lock === "boolean") sDoc.style_lock = inputs.style_lock;
    if (typeof inputs.director_style === "string" && inputs.director_style.trim()) sDoc.director_style = inputs.director_style.trim();
    if (typeof inputs.director_treatment === "string" && inputs.director_treatment.trim()) sDoc.director_treatment = inputs.director_treatment.trim();
    if (typeof inputs.custom_prompt === "string" && inputs.custom_prompt.trim()) sDoc.custom_prompt = inputs.custom_prompt.trim();
    if (typeof inputs.prompt_mode === "string" && inputs.prompt_mode.trim()) {
      sDoc.prompt_mode = inputs.prompt_mode.trim().toLowerCase() === "replace" ? "replace" : "append";
    }
    if (typeof inputs.director_treatment === "string" && inputs.director_treatment.trim()) sDoc.director_treatment = inputs.director_treatment.trim();
    if (!existingSeriesDoc?.value || !sDoc.ratio) {
      if (inputs.ratio) sDoc.ratio = normalizeRatioOption(inputs.ratio);
    }
    if (!existingSeriesDoc?.value || !sDoc.mp) {
      if (inputs.mp !== undefined && inputs.mp !== null && inputs.mp !== "") sDoc.mp = normalizeMpOption(inputs.mp);
    }
    if (typeof inputs.symbolic_prop_mode === "boolean") {
      sDoc.symbolic_prop_mode = inputs.symbolic_prop_mode;
    }
    for (const assetKey of ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio"]) {
      if (Array.isArray(inputs[assetKey]) && inputs[assetKey].length) {
        sDoc[assetKey] = inputs[assetKey];
      }
    }
    sDoc.updatedAt = new Date().toISOString();
  }, log);

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      ep.series_bible = bible;
      ep.format_preset = resolveFormatPreset(inputs.format_preset || updatedSeries.format_preset).key;
      ep.format_overrides = (inputs.format_overrides !== undefined && inputs.format_overrides !== null && inputs.format_overrides !== "")
        ? parseFormatOverrides(inputs.format_overrides)
        : (updatedSeries.format_overrides || null);
      ep.style = String(inputs.style || updatedSeries.style || "").trim();
      ep.director_style = String(inputs.director_style || updatedSeries.director_style || "").trim();
      ep.director_treatment = String(inputs.director_treatment || updatedSeries.director_treatment || "").trim();
      ep.custom_prompt = String(inputs.custom_prompt || updatedSeries.custom_prompt || "").trim();
      const rawMode = String(inputs.prompt_mode || updatedSeries.prompt_mode || "append").trim().toLowerCase();
      ep.prompt_mode = rawMode === "replace" ? "replace" : "append";
      ep.director_style = String(inputs.director_style || updatedSeries.director_style || "").trim();
      ep.director_treatment = String(inputs.director_treatment || updatedSeries.director_treatment || "").trim();
      ep.genre = String(inputs.genre || updatedSeries.genre || "").trim();
      if (typeof inputs.idea === "string" && inputs.idea.trim()) {
        ep.idea = inputs.idea.trim();
      }
      for (const field of ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio"]) {
        if (Array.isArray(inputs[field]) && inputs[field].length) {
          ep[field] = inputs[field];
        } else if (Array.isArray(updatedSeries[field]) && updatedSeries[field].length) {
          ep[field] = updatedSeries[field];
        }
      }
      ep.ratio = normalizeRatioOption(
        inputs.ratio || updatedSeries.ratio,
        resolveFormatPreset(ep.format_preset, ep.format_overrides).defaultRatio || "9:16 (Portrait Widescreen)",
      );
      ep.mp = normalizeMpOption(inputs.mp ?? updatedSeries.mp, "0.98");
      ep.symbolic_prop_mode = typeof inputs.symbolic_prop_mode === "boolean"
        ? inputs.symbolic_prop_mode
        : updatedSeries.symbolic_prop_mode !== false;
    },
    log,
  );

  await syncSummary(framework, epDoc, log, updatedSeries);
  log?.("info", "分集档案已创建", { series, episodeNo, episodeKey: key });
  return { action: "create_episode", episodeKey: key, episode: label, series };
}
