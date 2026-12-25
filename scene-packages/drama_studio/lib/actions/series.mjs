import { parseEpisodeSeconds, parseFormatOverrides, parseTargetBeats, resolveFormatPreset } from "../format_standards.mjs";
import {
  SUMMARY_KEY,
  archiveAssetVersions,
  createEmptyEpisode,
  createEmptySeries,
  episodeStoreKey,
  loadDoc,
  normalizeMpOption,
  normalizeRatioOption,
  removeSeriesFromSummary,
  safeId,
  seriesStoreKey,
  syncSeriesSummary,
  updateDoc,
} from "../state.mjs";

const ASSET_FIELDS = ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio"];

export async function createSeries({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const bible = typeof inputs.series_bible === "string" ? inputs.series_bible.trim() : "";
  if (!bible) throw new Error("请填写这部剧的全局设定（series_bible）");

  const { doc: existingSeriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  if (existingSeriesDoc && existingSeriesDoc.value && !existingSeriesDoc.value.deleted) {
    throw new Error("这部剧已存在，请在左侧选择该剧或修改剧名");
  }

  const { value: sDoc } = await updateDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
    (doc) => {
      delete doc.deleted;
      delete doc.deletedAt;
      doc.series = series;
      doc.series_bible = bible;
      const parsedOverrides = parseFormatOverrides(inputs.format_overrides);
      const preset = resolveFormatPreset(inputs.format_preset, parsedOverrides);
      doc.format_preset = preset.key;
      if (parsedOverrides) doc.format_overrides = parsedOverrides;
      if (typeof inputs.genre === "string" && inputs.genre.trim()) doc.genre = inputs.genre.trim();
      if (typeof inputs.style === "string" && inputs.style.trim()) doc.style = inputs.style.trim();
      else if (!doc.style && inputs.format_preset) doc.style = preset.defaultStyle;
      if (typeof inputs.style_lock === "boolean") doc.style_lock = inputs.style_lock;
      if (typeof inputs.style_negative === "string" && inputs.style_negative.trim()) doc.style_negative = inputs.style_negative.trim();
      if (typeof inputs.director_style === "string" && inputs.director_style.trim()) doc.director_style = inputs.director_style.trim();
      else if (!doc.director_style && inputs.format_preset) doc.director_style = preset.defaultDirectorStyle;
      if (typeof inputs.director_treatment === "string") doc.director_treatment = inputs.director_treatment.trim();
      if (typeof inputs.custom_prompt === "string" && inputs.custom_prompt.trim()) doc.custom_prompt = inputs.custom_prompt.trim();
      if (typeof inputs.prompt_mode === "string" && inputs.prompt_mode.trim()) {
      if (Array.isArray(inputs.payoff_styles)) {
        const joined = inputs.payoff_styles.map((s) => String(s || "").trim()).filter(Boolean).join(",");
        if (joined) doc.payoff_styles = joined;
      } else if (typeof inputs.payoff_styles === "string" && inputs.payoff_styles.trim()) {
        doc.payoff_styles = inputs.payoff_styles.trim();
      }
        doc.prompt_mode = inputs.prompt_mode.trim().toLowerCase() === "replace" ? "replace" : "append";
      }
      if (inputs.ratio) doc.ratio = normalizeRatioOption(inputs.ratio, preset.defaultRatio || "9:16 (Portrait Widescreen)");
      else if (inputs.format_preset && preset.defaultRatio) doc.ratio = normalizeRatioOption(preset.defaultRatio);
      if (inputs.mp !== undefined && inputs.mp !== null && inputs.mp !== "") doc.mp = normalizeMpOption(inputs.mp);
      if (inputs.episode_seconds !== undefined && inputs.episode_seconds !== null && inputs.episode_seconds !== "") {
        doc.episode_seconds = parseEpisodeSeconds(inputs.episode_seconds, { strict: true });
      }
      if (inputs.target_beats !== undefined && inputs.target_beats !== null && inputs.target_beats !== "") {
        doc.target_beats = parseTargetBeats(inputs.target_beats, { strict: true });
      }
      if (typeof inputs.symbolic_prop_mode === "boolean") doc.symbolic_prop_mode = inputs.symbolic_prop_mode;
      for (const assetKey of ASSET_FIELDS) {
        if (Array.isArray(inputs[assetKey]) && inputs[assetKey].length) {
          doc[assetKey] = inputs[assetKey];
        }
      }
      doc.updatedAt = new Date().toISOString();
    },
    log,
  );

  await syncSeriesSummary(framework, sDoc, log);
  log?.("info", "剧集档案已创建", { series });
  return { action: "create_series", series, outputs: { action: "create_series", series } };
}

export async function updateSeries({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const { doc: existingSeriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  if (!existingSeriesDoc || !existingSeriesDoc.value) {
    throw new Error("未找到这部剧，请先新建剧");
  }

  const { value: sDoc } = await updateDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
    (doc) => {
      if (typeof inputs.series_bible === "string" && inputs.series_bible.trim()) doc.series_bible = inputs.series_bible.trim();
      if (typeof inputs.format_preset === "string" && inputs.format_preset.trim()) {
        doc.format_preset = resolveFormatPreset(inputs.format_preset).key;
      }
      if (inputs.format_overrides !== undefined) {
        doc.format_overrides = parseFormatOverrides(inputs.format_overrides);
      }
      if (typeof inputs.genre === "string") doc.genre = inputs.genre.trim();
      if (typeof inputs.style === "string") doc.style = inputs.style.trim();
      if (typeof inputs.style_lock === "boolean") doc.style_lock = inputs.style_lock;
      if (Array.isArray(inputs.payoff_styles)) {
        doc.payoff_styles = inputs.payoff_styles.map((s) => String(s || "").trim()).filter(Boolean).join(",");
      } else if (typeof inputs.payoff_styles === "string") {
        doc.payoff_styles = inputs.payoff_styles.trim();
      }
      if (typeof inputs.style_negative === "string") doc.style_negative = inputs.style_negative.trim();
      if (typeof inputs.director_style === "string") doc.director_style = inputs.director_style.trim();
      if (typeof inputs.director_treatment === "string") doc.director_treatment = inputs.director_treatment.trim();
      if (typeof inputs.custom_prompt === "string") doc.custom_prompt = inputs.custom_prompt.trim();
      if (typeof inputs.prompt_mode === "string" && inputs.prompt_mode.trim()) {
        doc.prompt_mode = inputs.prompt_mode.trim().toLowerCase() === "replace" ? "replace" : "append";
      }
      if (inputs.ratio) doc.ratio = normalizeRatioOption(inputs.ratio);
      if (inputs.mp !== undefined && inputs.mp !== null && inputs.mp !== "") doc.mp = normalizeMpOption(inputs.mp);
      if (inputs.episode_seconds !== undefined) {
        doc.episode_seconds = (inputs.episode_seconds === null || inputs.episode_seconds === "")
          ? null
          : parseEpisodeSeconds(inputs.episode_seconds, { strict: true });
      }
      if (inputs.target_beats !== undefined) {
        doc.target_beats = (inputs.target_beats === null || inputs.target_beats === "")
          ? null
          : parseTargetBeats(inputs.target_beats, { strict: true });
      }
      for (const assetKey of ASSET_FIELDS) {
        if (Array.isArray(inputs[assetKey])) {
          if (Array.isArray(doc[assetKey]) && doc[assetKey].length) {
            archiveAssetVersions(doc, assetKey, doc[assetKey], { seriesName: series, source: "update_series_prev" });
          }
          doc[assetKey] = inputs[assetKey];
          if (inputs[assetKey].length) {
            archiveAssetVersions(doc, assetKey, inputs[assetKey], { seriesName: series, source: "update_series" });
          }
        }
      }
      doc.updatedAt = new Date().toISOString();
    },
    log,
  );

  await syncSeriesSummary(framework, sDoc, log);
  log?.("info", "剧集全局设定已更新", { series });
  return { action: "update_series", series, outputs: { action: "update_series", series } };
}

export async function deleteSeries({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const sStoreKey = seriesStoreKey(series);
  const { doc: existingSeriesDoc } = await loadDoc(
    framework,
    sStoreKey,
    () => createEmptySeries(series),
  );
  const { doc: summaryDoc } = await loadDoc(framework, SUMMARY_KEY, () => ({ series: {}, seriesList: [], episodes: {} }));
  const summaryVal = summaryDoc?.value || {};
  const inSummarySeries = Boolean(summaryVal.series && typeof summaryVal.series === "object" && series in summaryVal.series);
  const inSeriesList = Array.isArray(summaryVal.seriesList) && summaryVal.seriesList.includes(series);
  const prefix = `${series} #`;
  const hasEpisodes = Boolean(
    summaryVal.episodes
    && typeof summaryVal.episodes === "object"
    && Object.entries(summaryVal.episodes).some(([k, ep]) => (ep && ep.series === series) || k.startsWith(prefix)),
  );
  const existsInShard = Boolean(existingSeriesDoc?.value && !existingSeriesDoc.value.deleted);
  if (!existsInShard && !inSummarySeries && !inSeriesList && !hasEpisodes) {
    throw new Error("未找到该剧集档案，无法删除");
  }

  const deletedAt = new Date().toISOString();
  if (existingSeriesDoc?.value) {
    await updateDoc(
      framework,
      sStoreKey,
      () => createEmptySeries(series),
      (doc) => {
        for (const prop of Object.keys(doc)) {
          delete doc[prop];
        }
        doc.deleted = true;
        doc.series = series;
        doc.deletedAt = deletedAt;
      },
      log,
    );
  }

  const {
    deletedEpisodes,
    remainingSeriesCount,
    remainingEpisodesCount,
    activeSeries,
    activeEpisode,
  } = await removeSeriesFromSummary(framework, series, log);

  for (const ep of deletedEpisodes) {
    if (!ep.episodeNo) continue;
    const epKey = episodeStoreKey(series, ep.episodeNo);
    const { doc: existingEpDoc } = await loadDoc(
      framework,
      epKey,
      () => createEmptyEpisode(series, ep.episodeNo),
    );
    if (existingEpDoc?.value) {
      await updateDoc(
        framework,
        epKey,
        () => createEmptyEpisode(series, ep.episodeNo),
        (doc) => {
          for (const prop of Object.keys(doc)) {
            delete doc[prop];
          }
          doc.deleted = true;
          doc.key = ep.key;
          doc.series = series;
          doc.episode_no = ep.episodeNo;
          doc.deletedAt = deletedAt;
        },
        log,
      );
    }
  }

  log?.("info", "剧集已软删除（历史运行记录与底层素材保留）", {
    series,
    deletedEpisodesCount: deletedEpisodes.length,
    remainingSeriesCount,
    remainingEpisodesCount,
    activeSeries,
    activeEpisode,
  });

  const payload = {
    action: "delete_series",
    series,
    deleted: true,
    deletedAt,
    deletedEpisodesCount: deletedEpisodes.length,
    remainingSeriesCount,
    remainingEpisodesCount,
    activeSeries,
    activeEpisode,
  };
  return { ...payload, outputs: payload };
}
