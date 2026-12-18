import { runBoundScene, saveMediaAsset } from "../sdk.mjs";
import {
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  syncSummary,
  updateDoc,
} from "../state.mjs";

export async function generateAssets({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: epBefore } = await loadDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo));
  const inherited = resolveInheritedContext(inputs, epBefore, seriesDoc);

  const script = String(
    inputs.script
      || inputs.idea
      || epBefore.plan?.storyboard_story
      || epBefore.story?.downstream_story
      || epBefore.idea
      || inherited.bible
      || "",
  ).trim();
  if (!script) throw new Error("请提供策划案/剧情/设定描述，或先运行故事或短视频策划步骤");

  const refImages = [
    ...inherited.character_assets,
    ...inherited.scene_assets,
  ].slice(0, 4);

  const sceneInputs = {
    script,
    ...(inherited.style ? { style: inherited.style } : {}),
    asset_scope: inputs.asset_scope || "核心角色 + 主场景（推荐）",
    character_layout: inputs.character_layout || "角色三视图 / 定妆设定页",
    max_assets: Math.min(6, Math.max(1, Number(inputs.max_assets || 4))),
    ratio: inputs.asset_ratio || inherited.ratio || "9:16 (Portrait Widescreen)",
    ...(refImages.length ? { reference_images: refImages } : {}),
    ...(inputs.seed !== undefined && inputs.seed !== null && inputs.seed !== "" ? { seed: Number(inputs.seed) } : {}),
  };

  log("info", "开始生成剧集视觉定妆资产", { series, maxAssets: sceneInputs.max_assets });
  const res = await runBoundScene(framework, {
    scene: "visual_assets",
    inputValues: sceneInputs,
    title: series + " 视觉资产定妆",
  });

  const visualBible = String(res.get("visual_bible") || "").trim();
  const assetsMeta = Array.isArray(res.get("assets")) ? res.get("assets") : [];
  const images = res.images;

  const savedCharacterRefs = [];
  const savedSceneRefs = [];
  const savedPropRefs = [];
  const generatedRecords = [];

  for (let i = 0; i < images.length; i++) {
    const meta = assetsMeta[i] || { asset_type: "character", name: `资产${i + 1}` };
    const savedRef = await saveMediaAsset(framework, {
      name: `${series}-${meta.name || `资产${i + 1}`}`,
      runId: res.runId,
      outputKey: "images",
      mediaIndex: i,
      mediaValue: images[i],
      log,
    });
    generatedRecords.push({
      asset_index: i + 1,
      asset_type: meta.asset_type || "character",
      name: meta.name || `资产${i + 1}`,
      ref: savedRef,
      url: images[i],
    });
    if (meta.asset_type === "scene") savedSceneRefs.push(savedRef);
    else if (meta.asset_type === "prop") savedPropRefs.push(savedRef);
    else savedCharacterRefs.push(savedRef);
  }

  await updateDoc(framework, seriesStoreKey(series), () => createEmptySeries(series), (sDoc) => {
    if (visualBible && !sDoc.series_bible) sDoc.series_bible = visualBible;
    if (savedCharacterRefs.length) sDoc.character_assets = savedCharacterRefs;
    if (savedSceneRefs.length) sDoc.scene_assets = savedSceneRefs;
    if (savedPropRefs.length) sDoc.prop_assets = savedPropRefs;
    sDoc.generated_assets = generatedRecords;
    sDoc.visual_bible = visualBible;
    sDoc.updatedAt = new Date().toISOString();
  }, log);

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (visualBible && !ep.series_bible) {
        ep.series_bible = visualBible;
        ep.bible = visualBible;
      }
      if (savedCharacterRefs.length) ep.character_assets = savedCharacterRefs;
      if (savedSceneRefs.length) ep.scene_assets = savedSceneRefs;
      if (savedPropRefs.length) ep.prop_assets = savedPropRefs;
    },
    log,
  );
  await syncSummary(framework, epDoc, log);

  return {
    outputs: {
      action: "generate_assets",
      episode: episodeLabel(series, episodeNo),
      episodeKey: episodeKey(series, episodeNo),
      sceneRunId: res.runId,
      visual_bible: visualBible,
      assets: generatedRecords,
      images,
    },
  };
}
