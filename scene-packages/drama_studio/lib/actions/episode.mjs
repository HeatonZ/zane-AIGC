import { parseEpisodeSeconds, parseFormatOverrides, parseTargetBeats, resolveFormatPreset } from "../format_standards.mjs";
import {
  archiveAssetVersions,
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
  normalizeMpOption,
  normalizeRatioOption,
  removeEpisodeFromSummary,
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
  if (existingEpDoc && existingEpDoc.value && !existingEpDoc.value.deleted) {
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
    if (Array.isArray(inputs.payoff_styles)) {
      const joined = inputs.payoff_styles.map((s) => String(s || "").trim()).filter(Boolean).join(",");
      if (joined) sDoc.payoff_styles = joined;
    } else if (typeof inputs.payoff_styles === "string" && inputs.payoff_styles.trim()) {
      sDoc.payoff_styles = inputs.payoff_styles.trim();
    }
    if (!existingSeriesDoc?.value || !sDoc.ratio) {
      if (inputs.ratio) sDoc.ratio = normalizeRatioOption(inputs.ratio);
    }
    if (!existingSeriesDoc?.value || !sDoc.mp) {
      if (inputs.mp !== undefined && inputs.mp !== null && inputs.mp !== "") sDoc.mp = normalizeMpOption(inputs.mp);
    }
    if (inputs.episode_seconds !== undefined && inputs.episode_seconds !== null && inputs.episode_seconds !== "") {
      const parsedEpSec = parseEpisodeSeconds(inputs.episode_seconds, { strict: true });
      if (!existingSeriesDoc?.value || sDoc.episode_seconds == null) sDoc.episode_seconds = parsedEpSec;
    }
    if (inputs.target_beats !== undefined && inputs.target_beats !== null && inputs.target_beats !== "") {
      const parsedBeats = parseTargetBeats(inputs.target_beats, { strict: true });
      if (!existingSeriesDoc?.value || sDoc.target_beats == null) sDoc.target_beats = parsedBeats;
    }
    if (typeof inputs.symbolic_prop_mode === "boolean") {
      sDoc.symbolic_prop_mode = inputs.symbolic_prop_mode;
    }
    for (const assetKey of ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio"]) {
      if (Array.isArray(inputs[assetKey]) && inputs[assetKey].length) {
        if (!Array.isArray(sDoc[assetKey]) || !sDoc[assetKey].length) {
          sDoc[assetKey] = inputs[assetKey];
        }
      }
    }
    sDoc.updatedAt = new Date().toISOString();
  }, log);

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      const wasDeleted = Boolean(ep.deleted);
      if (wasDeleted || !ep.segments || typeof ep.segments !== "object") {
        const fresh = createEmptyEpisode(series, episodeNo);
        if (wasDeleted) {
          for (const prop of Object.keys(ep)) delete ep[prop];
          Object.assign(ep, fresh);
        } else {
          ep.segments = fresh.segments;
        }
      }
      delete ep.deleted;
      delete ep.deletedAt;
      ep.series_bible = bible;
      ep.format_preset = resolveFormatPreset(inputs.format_preset || updatedSeries.format_preset).key;
      ep.format_overrides = (inputs.format_overrides !== undefined && inputs.format_overrides !== null && inputs.format_overrides !== "")
        ? parseFormatOverrides(inputs.format_overrides)
        : (updatedSeries.format_overrides || null);
      ep.style = String(inputs.style || updatedSeries.style || "").trim();
      ep.director_style = String(inputs.director_style || updatedSeries.director_style || "").trim();
      ep.payoff_styles = Array.isArray(inputs.payoff_styles)
        ? inputs.payoff_styles.map((s) => String(s || "").trim()).filter(Boolean).join(",")
        : String(inputs.payoff_styles || updatedSeries.payoff_styles || "").trim();
      ep.director_treatment = String(inputs.director_treatment || updatedSeries.director_treatment || "").trim();
      ep.custom_prompt = String(inputs.custom_prompt || updatedSeries.custom_prompt || "").trim();
      const rawMode = String(inputs.prompt_mode || updatedSeries.prompt_mode || "append").trim().toLowerCase();
      ep.prompt_mode = rawMode === "replace" ? "replace" : "append";
      ep.genre = String(inputs.genre || updatedSeries.genre || "").trim();
      if (typeof inputs.idea === "string" && inputs.idea.trim()) {
        ep.idea = inputs.idea.trim();
      }
      if (typeof inputs.script === "string" && inputs.script.trim()) {
        ep.script = inputs.script.trim();
      }
      for (const field of ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio"]) {
        if (Array.isArray(inputs[field]) && inputs[field].length) {
          ep[field] = inputs[field];
          if (field === "character_assets") ep.character_assets_override = true;
        } else if (Array.isArray(updatedSeries[field]) && updatedSeries[field].length) {
          ep[field] = updatedSeries[field];
          if (field === "character_assets") ep.character_assets_override = false;
        }
      }
      ep.ratio = normalizeRatioOption(
        inputs.ratio || updatedSeries.ratio,
        resolveFormatPreset(ep.format_preset, ep.format_overrides).defaultRatio || "9:16 (Portrait Widescreen)",
      );
      ep.mp = normalizeMpOption(inputs.mp ?? updatedSeries.mp, "0.98");
      ep.episode_seconds = (inputs.episode_seconds !== undefined && inputs.episode_seconds !== null && inputs.episode_seconds !== "")
        ? parseEpisodeSeconds(inputs.episode_seconds, { strict: true })
        : (updatedSeries.episode_seconds ?? null);
      ep.target_beats = (inputs.target_beats !== undefined && inputs.target_beats !== null && inputs.target_beats !== "")
        ? parseTargetBeats(inputs.target_beats, { strict: true })
        : (updatedSeries.target_beats ?? null);
      ep.symbolic_prop_mode = typeof inputs.symbolic_prop_mode === "boolean"
        ? inputs.symbolic_prop_mode
        : updatedSeries.symbolic_prop_mode !== false;
    },
    log,
  );

  await syncSummary(framework, epDoc, log, updatedSeries);
  log?.("info", "分集档案已创建", { series, episodeNo, episodeKey: key });
  return {
    action: "create_episode",
    episodeKey: key,
    episode: label,
    series,
    ...(epDoc.script || epDoc.idea
      ? { nextActionHint: `本集已创建，建议先调用 review_story(series="${series}", episode_no="${episodeNo}") 审查剧情与台词质量并确认通过，再进入定妆与分镜。` }
      : {}),
  };
}

export async function updateEpisode({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const key = episodeKey(series, episodeNo);
  const label = episodeLabel(series, episodeNo);

  const { doc: existingEpDoc } = await loadDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
  );
  if (!existingEpDoc || !existingEpDoc.value || existingEpDoc.value.deleted) {
    throw new Error("未找到该分集档案，请先新建这一集");
  }
  const { value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (!ep.segments || typeof ep.segments !== "object") ep.segments = {};
      if (typeof inputs.idea === "string" && inputs.idea.trim()) ep.idea = inputs.idea.trim();
      if (typeof inputs.script === "string") ep.script = inputs.script.trim();
      if (typeof inputs.style === "string") ep.style = inputs.style.trim();
      if (typeof inputs.director_style === "string") ep.director_style = inputs.director_style.trim();
      if (Array.isArray(inputs.payoff_styles)) {
        ep.payoff_styles = inputs.payoff_styles.map((s) => String(s || "").trim()).filter(Boolean).join(",");
      } else if (typeof inputs.payoff_styles === "string") {
        ep.payoff_styles = inputs.payoff_styles.trim();
      }
      if (typeof inputs.director_treatment === "string") ep.director_treatment = inputs.director_treatment.trim();
      if (typeof inputs.custom_prompt === "string") ep.custom_prompt = inputs.custom_prompt.trim();
      if (typeof inputs.prompt_mode === "string" && inputs.prompt_mode.trim()) {
        ep.prompt_mode = inputs.prompt_mode.trim().toLowerCase() === "replace" ? "replace" : "append";
      }
      if (inputs.ratio) ep.ratio = normalizeRatioOption(inputs.ratio);
      if (inputs.mp !== undefined && inputs.mp !== null && inputs.mp !== "") ep.mp = normalizeMpOption(inputs.mp);
      if (inputs.episode_seconds !== undefined) {
        ep.episode_seconds = (inputs.episode_seconds === null || inputs.episode_seconds === "")
          ? null
          : parseEpisodeSeconds(inputs.episode_seconds, { strict: true });
      }
      if (inputs.target_beats !== undefined) {
        ep.target_beats = (inputs.target_beats === null || inputs.target_beats === "")
          ? null
          : parseTargetBeats(inputs.target_beats, { strict: true });
      }
      if (typeof inputs.symbolic_prop_mode === "boolean") ep.symbolic_prop_mode = inputs.symbolic_prop_mode;
      for (const field of ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio"]) {
        if (Array.isArray(inputs[field])) {
          if (Array.isArray(ep[field]) && ep[field].length) {
            archiveAssetVersions(ep, field, ep[field], { seriesName: series, source: "update_episode_prev" });
          }
          ep[field] = inputs[field];
          if (inputs[field].length) {
            archiveAssetVersions(ep, field, inputs[field], { seriesName: series, source: "update_episode" });
          }
          if (field === "character_assets") {
            ep.character_assets_override = inputs[field].length > 0;
          }
        }
      }
      ep.updatedAt = new Date().toISOString();
    },
    log,
  );
  await syncSummary(framework, epDoc, log, seriesDoc);
  log?.("info", "分集设定与本集定妆资产已更新", {
    series,
    episodeNo,
    characterAssetsOverride: Boolean(epDoc.character_assets_override),
  });
  return {
    action: "update_episode",
    series,
    episodeKey: key,
    episode: label,
    characterAssetsOverride: Boolean(epDoc.character_assets_override),
    outputs: {
      action: "update_episode",
      series,
      episodeKey: key,
      episode: label,
      characterAssetsOverride: Boolean(epDoc.character_assets_override),
      character_assets: epDoc.character_assets || [],
      ...(typeof inputs.script === "string" && inputs.script.trim()
        ? { nextActionHint: `本集剧本已更新，建议先调用 review_story(series="${series}", episode_no="${episodeNo}") 复审剧情与台词质量，再进入定妆/分镜。` }
        : {}),
    },
  };
}

export async function deleteEpisode({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const key = episodeKey(series, episodeNo);
  const label = episodeLabel(series, episodeNo);

  const epStoreKey = episodeStoreKey(series, episodeNo);
  const { doc: existingEpDoc } = await loadDoc(
    framework,
    epStoreKey,
    () => createEmptyEpisode(series, episodeNo),
  );
  const { doc: summaryDoc } = await loadDoc(framework, "episode-state", () => ({ episodes: {} }));
  const inSummary = Boolean(summaryDoc?.value?.episodes && key in summaryDoc.value.episodes);
  const existsInShard = Boolean(existingEpDoc?.value && !existingEpDoc.value.deleted);
  if (!existsInShard && !inSummary) {
    throw new Error("未找到该分集档案，无法删除");
  }

  const deletedAt = new Date().toISOString();
  if (existingEpDoc?.value) {
    await updateDoc(
      framework,
      epStoreKey,
      () => createEmptyEpisode(series, episodeNo),
      (ep) => {
        for (const prop of Object.keys(ep)) {
          delete ep[prop];
        }
        ep.deleted = true;
        ep.key = key;
        ep.series = series;
        ep.episode_no = episodeNo;
        ep.deletedAt = deletedAt;
      },
      log,
    );
  }
  const { remainingEpisodesCount, activeEpisode } = await removeEpisodeFromSummary(framework, key, series, log);
  log?.("info", "分集已删除（保留剧集全局设定与底层素材库）", {
    series,
    episodeNo,
    episodeKey: key,
    remainingEpisodesCount,
    activeEpisode,
  });
  const payload = {
    action: "delete_episode",
    series,
    episodeKey: key,
    episode: label,
    deleted: true,
    deletedAt,
    remainingEpisodesCount,
    activeEpisode,
  };
  return { ...payload, outputs: payload };
}
