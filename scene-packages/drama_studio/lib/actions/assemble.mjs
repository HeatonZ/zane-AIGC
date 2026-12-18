import {
  createEmptyEpisode,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
  safeId,
  syncSummary,
} from "../state.mjs";

export async function rebuildEpisode({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const key = episodeKey(series, episodeNo);
  const storeKey = episodeStoreKey(series, episodeNo);

  const { doc, value: target, revision } = await loadDoc(framework, storeKey, () => createEmptyEpisode(series, episodeNo));
  if (!doc || !doc.value) throw new Error("请先创建这一集");

  const ordered = Object.values(target.segments || {})
    .filter(seg => seg && typeof seg.segment === "string")
    .sort((a, b) => a.segment.localeCompare(b.segment, "en", { numeric: true }));

  if (!ordered.length || ordered.some(seg => seg.status !== "completed" || !seg.sceneRunId)) {
    throw new Error("所有已登记分段完成后才可拼片");
  }

  const result = await framework.localExport.writePlan({
    kind: "episode-video",
    title: target.label || episodeLabel(series, episodeNo),
    segments: ordered.map(seg => ({ runId: seg.sceneRunId, files: seg.files })),
  });

  const segments = ordered.map(seg => seg.segment);
  const current = await loadDoc(framework, storeKey, () => createEmptyEpisode(series, episodeNo));
  if (current.revision !== revision) {
    throw new Error("拼片期间工程账发生变化，请按当前选片重新拼接");
  }

  Object.assign(current.value, {
    mergedAt: new Date().toISOString(),
    mergedFile: result.url,
    mergedSegments: segments,
  });
  await framework.store.set(storeKey, current.value, { expectedRevision: revision });
  await syncSummary(framework, current.value, log);

  log("info", "整集拼片完成", { episodeKey: key, segments });
  return {
    outputs: {
      action: "rebuild_episode",
      episodeKey: key,
      file: result.url,
      result: [result.url],
      segments,
    },
  };
}
