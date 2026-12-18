import {
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
  safeId,
  seriesStoreKey,
  syncSummary,
  updateDoc,
} from "../state.mjs";

export async function createEpisode({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const key = episodeKey(series, episodeNo);
  const label = episodeLabel(series, episodeNo);

  const { value: existingSeries } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const inputBible = typeof inputs.series_bible === "string" ? inputs.series_bible.trim() : "";
  const bible = inputBible || String(existingSeries.series_bible || "").trim();
  if (!bible) throw new Error("请填写这一集的全局设定（或先通过故事/策划步骤生成）");

  const { doc: existingEpDoc } = await loadDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo));
  if (existingEpDoc && existingEpDoc.value) {
    throw new Error("这一集已存在，请选择现有集");
  }

  await updateDoc(framework, seriesStoreKey(series), () => createEmptySeries(series), (sDoc) => {
    if (inputBible || !sDoc.series_bible) sDoc.series_bible = bible;
    if (inputs.style) sDoc.style = String(inputs.style).trim();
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
      ep.bible = bible;
      ep.style = String(inputs.style || existingSeries.style || "").trim();
      for (const field of ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio"]) {
        if (Array.isArray(inputs[field]) && inputs[field].length) {
          ep[field] = inputs[field];
        } else if (Array.isArray(existingSeries[field]) && existingSeries[field].length) {
          ep[field] = existingSeries[field];
        }
      }
      if (inputs.ratio) ep.ratio = inputs.ratio;
      if (inputs.mp) ep.mp = inputs.mp;
    },
    log,
  );

  await syncSummary(framework, epDoc, log);
  return { action: "create_episode", episodeKey: key, episode: label };
}
