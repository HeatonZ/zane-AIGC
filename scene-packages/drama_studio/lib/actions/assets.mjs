import { formatCharacterModelingBlock, resolveFormatPreset } from "../format_standards.mjs";
import { runBoundScene, saveMediaAsset } from "../sdk.mjs";
import {
  archiveAssetVersions,
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
  mergeAssetRefsWithOverride,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  syncSeriesSummary,
  syncSummary,
  updateDoc,
} from "../state.mjs";

const DEFAULT_CHARACTER_FOURVIEW_LAYOUT = "角色四视图 / 定妆设定页（特写+正/侧/背）";

function normalizeCharacterLayout(raw) {
  const text = String(raw || "").trim();
  if (!text) return DEFAULT_CHARACTER_FOURVIEW_LAYOUT;
  if (
    text === "单人全身定妆照"
    || text === "半身特写 + 全身对照"
    || text.includes("单人全身")
    || text.includes("单人高精")
    || text.includes("正面特写定妆母图")
    || text.includes("半身特写")
  ) {
    return text;
  }
  return DEFAULT_CHARACTER_FOURVIEW_LAYOUT;
}

function normalizeAssetMode(raw, hasExplicitMasters) {
  const text = String(raw || "").trim().toLowerCase();
  if (text === "hero_master" || text === "master" || text === "portrait_master") return "hero_master";
  if (text === "derive_from_masters" || text === "derive" || text === "from_masters") return "derive_from_masters";
  if (text === "two_stage" || text === "locked_two_stage" || text === "master_then_derive") return "two_stage";
  if (hasExplicitMasters) return "derive_from_masters";
  return "standard";
}

function dedupeAssetRefs(refs = []) {
  const seen = new Set();
  const out = [];
  for (const ref of refs) {
    if (!ref) continue;
    const key = typeof ref === "object" ? (ref.assetId || ref.url || JSON.stringify(ref)) : String(ref);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(ref);
  }
  return out;
}
function isPropOnlyScope(rawScope) {
  const text = String(rawScope || "").trim();
  if (!text) return false;
  return text.includes("道具") && !text.includes("角色") && !text.includes("场景");
}

function normalizeTargetCharacters(raw) {
  if (!raw) return [];
  const items = Array.isArray(raw)
    ? raw
    : (typeof raw === "string"
      ? raw.split(/[\n,，、;；]+/).map((s) => s.trim()).filter(Boolean)
      : [raw]);
  const out = [];
  for (const item of items) {
    if (typeof item === "string") {
      const name = item.trim();
      if (name) out.push(name);
    } else if (item && typeof item === "object") {
      const name = String(item.name || item.assetName || item.title || "").trim();
      if (name) out.push(name);
    }
  }
  return Array.from(new Set(out));
}

function normalizeCharacterMatchKey(raw, series = "") {
  let text = String(raw || "").trim();
  if (series && text.startsWith(`${series}-`)) {
    text = text.slice(series.length + 1);
  }
  text = text.replace(/-母图$/g, "").replace(/[（(][^）)]*[）)]/g, "").trim();
  return text.toLowerCase();
}

function matchCharacterRefsByNames(refs = [], targetNames = [], series = "") {
  if (!targetNames.length || !refs.length) return [];
  const targets = targetNames
    .map((n) => normalizeCharacterMatchKey(n, series))
    .filter(Boolean);
  if (!targets.length) return [];
  return dedupeAssetRefs(
    refs.filter((ref) => {
      const rawName = typeof ref === "object"
        ? (ref.assetName || ref.name || ref.label || "")
        : String(ref || "");
      const key = normalizeCharacterMatchKey(rawName, series);
      if (!key) return false;
      return targets.some((t) => key === t || key.includes(t) || t.includes(key));
    }),
  );
}

function normalizeTargetProps(raw) {
  if (!raw) return [];
  const items = Array.isArray(raw)
    ? raw
    : (typeof raw === "string"
      ? raw.split(/[\n,，、;；]+/).map((s) => s.trim()).filter(Boolean)
      : [raw]);
  const out = [];
  for (const item of items) {
    if (typeof item === "string") {
      const name = item.trim();
      if (name) out.push({ name, description: "" });
    } else if (item && typeof item === "object") {
      const name = String(item.name || item.assetName || item.title || "").trim();
      const description = String(item.description || item.desc || item.prompt || "").trim();
      if (name || description) out.push({ name: name || description.slice(0, 24), description });
    }
  }
  return out;
}

async function runVisualAssetBatch({ framework, series, title, sceneInputs, nameSuffix = "", forceAssetType = "", log }) {
  const res = await runBoundScene(framework, {
    scene: "visual_assets",
    inputValues: sceneInputs,
    title,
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
    const resolvedType = forceAssetType || meta.asset_type || "character";
    const assetLabel = `${meta.name || (resolvedType === "prop" ? `道具${i + 1}` : `资产${i + 1}`)}${nameSuffix}`;
    const savedRef = await saveMediaAsset(framework, {
      name: `${series}-${assetLabel}`,
      runId: res.runId,
      outputKey: "images",
      mediaIndex: i,
      mediaValue: images[i],
      log,
    });
    generatedRecords.push({
      asset_index: i + 1,
      asset_type: resolvedType,
      name: assetLabel,
      ref: savedRef,
      url: images[i],
    });
    if (resolvedType === "scene") savedSceneRefs.push(savedRef);
    else if (resolvedType === "prop") savedPropRefs.push(savedRef);
    else savedCharacterRefs.push(savedRef);
  }

  return {
    runId: res.runId,
    visualBible,
    images,
    savedCharacterRefs,
    savedSceneRefs,
    savedPropRefs,
    generatedRecords,
  };
}

export async function generateAssets({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: epBefore } = await loadDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo));
  const inherited = resolveInheritedContext(inputs, epBefore, seriesDoc);
  const script = String(
    inputs.script
      || inputs.idea
      || epBefore.script
      || epBefore.plan?.storyboard_story
      || epBefore.story?.downstream_story
      || epBefore.idea
      || inherited.bible
      || "",
  ).trim();
  if (!script) throw new Error("请提供本集剧本/梗概（script / idea），或先运行 AI 创作故事 / 长文改编");
  const propOnlyScope = isPropOnlyScope(inputs.asset_scope);
  const targetCharacters = normalizeTargetCharacters(inputs.target_characters);
  const targetProps = normalizeTargetProps(inputs.target_props);
  const explicitPropRefs = Array.isArray(inputs.prop_assets) ? inputs.prop_assets.filter(Boolean) : [];
  const explicitRefs = Array.isArray(inputs.reference_images) ? inputs.reference_images.filter(Boolean) : [];
  const explicitMasters = Array.isArray(inputs.character_master_images)
    ? inputs.character_master_images.filter(Boolean)
    : [];
  const assetMode = propOnlyScope ? "standard" : normalizeAssetMode(inputs.asset_mode, explicitMasters.length > 0);
  const isReplacePromptMode = inherited.prompt_mode === "replace";
  const customPromptBlock = inherited.custom_prompt
    ? (isReplacePromptMode
      ? `【外部自定义提示词（完全接管内置默认标准）】\n${inherited.custom_prompt}`
      : `【外部自定义提示词（高于默认标准，冲突时以本段为准）】\n${inherited.custom_prompt}`)
    : "";
  const formatPreset = resolveFormatPreset(inherited.format_preset, inherited.format_overrides);
  const characterModelingGuidance = isReplacePromptMode
    ? ""
    : formatCharacterModelingBlock(
        inherited.format_preset,
        inherited.format_overrides,
      );
  const symbolicPropGuidance = (!isReplacePromptMode && inherited.symbolic_prop_mode)
    ? "【文字道具符号化保底要求】当前已开启文字道具符号化模式：严禁在道具/牌匾/账本/平板屏幕/全息悬浮面板/印章/票据上生成可读中英文文字或具体金额数字（如三亿）；请一律改用大号高辨识度几何符文、抽象发光徽记、醒目色块/红章轮廓或留白表面表达其戏剧含义。"
    : "";
  const propGuidanceLines = [];
  if (propOnlyScope) {
    propGuidanceLines.push("【核心道具设定图专拍标准】本阶段只生成核心道具的独立高清设定图：纯色中性背景、严禁出现人物或手部、居中完整展示道具几何轮廓、材质质感、战损/破损断口与标志性细节，严格保持与剧集统一画风一致。");
  }
  if (targetProps.length) {
    const propListText = targetProps
      .map((item, idx) => `${idx + 1}. ${item.name}${item.description ? `：${item.description}` : ""}`)
      .join("\n");
    propGuidanceLines.push(`【指定生成的核心道具清单（必须逐件对应输出，asset_type="prop"）】\n${propListText}`);
  }
  const propGuidance = propGuidanceLines.join("\n\n");
  const effectiveStyle = String(inherited.style || (isReplacePromptMode ? "" : formatPreset.defaultStyle) || "").trim();
  const effectiveRatio = inputs.asset_ratio || inherited.ratio || formatPreset.defaultRatio || "9:16 (Portrait Widescreen)";
  const seedField = inputs.seed !== undefined && inputs.seed !== null && inputs.seed !== ""
    ? { seed: Number(inputs.seed) }
    : {};

  const heroMasterGuidance = isReplacePromptMode
    ? ""
    : "【主角高精母图定妆专拍标准（锁脸基准图）】本阶段只产出核心主角的高清正面/微侧半身特写定妆母图（严禁拼格、严禁远景小脸、严禁杂乱背景遮挡五官）；五官骨相、瞳孔高光、皮肤质感、发型与代表服饰必须达到剧集封面级高颜值水准，作为后续四视图与全剧跨镜头 100% 锁脸的唯一母本。";
  const deriveLockGuidance = isReplacePromptMode
    ? ""
    : "【母图锁脸衍生硬约束】参考图中的主角定妆母图是全剧唯一颜值与五官基准：严禁篡改母图的五官骨相、瞳色、发型轮廓、年龄感与服饰主配色；必须 100% 忠实于母图衍生角色四视图、关键微表情设定与统一画风的主场景。";

  let masterBatch = null;
  let finalBatch = null;

  if (assetMode === "hero_master" || assetMode === "two_stage") {
    const masterMax = Math.min(4, Math.max(1, Number(inputs.master_max_assets || (assetMode === "hero_master" ? (inputs.max_assets || 2) : 2))));
    const masterInputs = {
      script: [customPromptBlock, script, characterModelingGuidance, heroMasterGuidance].filter(Boolean).join("\n\n"),
      ...(effectiveStyle ? { style: effectiveStyle } : {}),
      asset_scope: "仅核心角色",
      character_layout: inputs.master_character_layout || "单人高精正面特写定妆母图（无拼格、光照通透、五官经得起大特写检验）",
      max_assets: masterMax,
      ratio: effectiveRatio,
      ...(explicitMasters.length ? { reference_images: explicitMasters.slice(0, 16) } : {}),
      ...seedField,
    };
    log("info", "开始生成主角高精锁脸母图", { series, assetMode, maxAssets: masterInputs.max_assets });
    masterBatch = await runVisualAssetBatch({
      framework,
      series,
      title: series + " 主角高精母图定妆",
      sceneInputs: masterInputs,
      nameSuffix: "-母图",
      log,
    });
  }

  if (assetMode === "hero_master") {
    finalBatch = masterBatch;
  } else {
    const activeMasters = dedupeAssetRefs([
      ...(masterBatch ? masterBatch.savedCharacterRefs : []),
      ...explicitMasters,
      ...(Array.isArray(inherited.character_masters) ? inherited.character_masters : []),
    ]);
    const isDeriveFromMasters = assetMode === "derive_from_masters" || assetMode === "two_stage";
    if (assetMode === "derive_from_masters" && !activeMasters.length) {
      throw new Error("derive_from_masters 模式需要先有主角母图：请先运行 asset_mode=hero_master 或传入 character_master_images");
    }
    const useExistingRefs = inputs.use_existing_refs === true;
    const matchedTargetCharRefs = targetCharacters.length
      ? matchCharacterRefsByNames(
          [...activeMasters, ...inherited.character_assets],
          targetCharacters,
          series,
        )
      : [];
    const targetCharGuidance = targetCharacters.length
      ? (matchedTargetCharRefs.length
        ? `【指定角色换装/定妆目标】本次只生成以下角色：${targetCharacters.join("、")}。参考图仅为上述目标角色的已有定妆图，请严格保持其五官骨相、瞳色、年龄感与发型轮廓一致，仅按本次剧本/提示词更换服装与造型，严禁混入或生成其他角色。`
        : `【指定角色定妆目标】本次只生成以下角色：${targetCharacters.join("、")}，严禁生成清单外的其他角色。`)
      : "";
    const refImages = dedupeAssetRefs(
      isDeriveFromMasters
        ? [...activeMasters, ...matchedTargetCharRefs, ...explicitRefs, ...explicitPropRefs]
        : propOnlyScope
          ? [...inherited.prop_assets, ...explicitPropRefs, ...explicitRefs]
          : useExistingRefs
            ? [
                ...activeMasters,
                ...inherited.character_assets,
                ...inherited.scene_assets,
                ...inherited.prop_assets,
                ...explicitPropRefs,
                ...explicitRefs,
              ]
            : [...matchedTargetCharRefs, ...explicitRefs, ...explicitPropRefs],
    ).slice(0, 16);

    const defaultMaxAssets = propOnlyScope
      ? Math.min(6, Math.max(1, targetProps.length || 2))
      : (targetCharacters.length ? Math.min(6, targetCharacters.length) : 4);
    const sceneInputs = {
      script: [
        customPromptBlock,
        script,
        propOnlyScope ? "" : characterModelingGuidance,
        isDeriveFromMasters ? deriveLockGuidance : "",
        targetCharGuidance,
        propGuidance,
        symbolicPropGuidance,
      ].filter(Boolean).join("\n\n"),
      ...(effectiveStyle ? { style: effectiveStyle } : {}),
      asset_scope: inputs.asset_scope || "核心角色 + 主场景（推荐）",
      character_layout: normalizeCharacterLayout(inputs.character_layout),
      max_assets: Math.min(6, Math.max(1, Number(inputs.max_assets || defaultMaxAssets))),
      ratio: effectiveRatio,
      ...(refImages.length ? { reference_images: refImages } : {}),
      ...seedField,
    };
    log("info", "开始生成剧集视觉定妆资产", { series, assetMode, propOnlyScope, targetPropCount: targetProps.length, maxAssets: sceneInputs.max_assets, masterRefCount: activeMasters.length });
    finalBatch = await runVisualAssetBatch({
      framework,
      series,
      title: series + (propOnlyScope ? " 核心道具设定图" : (isDeriveFromMasters ? " 锁脸衍生视觉资产" : " 视觉资产定妆")),
      sceneInputs,
      forceAssetType: propOnlyScope ? "prop" : "",
      log,
    });
  }

  const rawSaveScope = String(inputs.save_scope || "auto").trim().toLowerCase();
  const seriesAlreadyHasChars = Array.isArray(seriesDoc?.character_assets) && seriesDoc.character_assets.length > 0;
  const effectiveSaveScope = rawSaveScope === "series"
    ? "series"
    : rawSaveScope === "episode"
      ? "episode"
      : (seriesAlreadyHasChars ? "episode" : "series");

  const visualBible = finalBatch.visualBible || masterBatch?.visualBible || "";
  const persistedMasters = dedupeAssetRefs([
    ...(masterBatch ? masterBatch.savedCharacterRefs : []),
    ...explicitMasters,
    ...(Array.isArray(seriesDoc?.character_masters) ? seriesDoc.character_masters : []),
  ]);
  const baseCharacterRefs = assetMode === "hero_master"
    ? dedupeAssetRefs([...masterBatch.savedCharacterRefs, ...(Array.isArray(seriesDoc?.character_assets) ? seriesDoc.character_assets : [])])
    : (effectiveSaveScope === "episode"
      ? dedupeAssetRefs([...finalBatch.savedCharacterRefs])
      : dedupeAssetRefs([...persistedMasters, ...finalBatch.savedCharacterRefs]));
  const savedCharacterRefs = baseCharacterRefs;
  const savedSceneRefs = finalBatch.savedSceneRefs;
  const savedPropRefs = finalBatch.savedPropRefs;
  const generatedRecords = masterBatch && assetMode === "two_stage"
    ? [...masterBatch.generatedRecords, ...finalBatch.generatedRecords]
    : finalBatch.generatedRecords;

  const { value: updatedSeries } = await updateDoc(framework, seriesStoreKey(series), () => createEmptySeries(series), (sDoc) => {
    if (visualBible && !sDoc.series_bible) sDoc.series_bible = visualBible;
    if (effectiveSaveScope === "series") {
      if (persistedMasters.length) sDoc.character_masters = persistedMasters;
      if (savedCharacterRefs.length) {
        if (Array.isArray(sDoc.character_assets) && sDoc.character_assets.length) {
          archiveAssetVersions(sDoc, "character_assets", sDoc.character_assets, { seriesName: series, source: "design_visual_assets_prev" });
        }
        sDoc.character_assets = targetCharacters.length
          ? mergeAssetRefsWithOverride(savedCharacterRefs, Array.isArray(sDoc.character_assets) ? sDoc.character_assets : [], series)
          : savedCharacterRefs;
        archiveAssetVersions(sDoc, "character_assets", savedCharacterRefs, { seriesName: series, source: "design_visual_assets", note: assetMode });
      }
      if (savedSceneRefs.length) {
        if (Array.isArray(sDoc.scene_assets) && sDoc.scene_assets.length) {
          archiveAssetVersions(sDoc, "scene_assets", sDoc.scene_assets, { seriesName: series, source: "design_visual_assets_prev" });
        }
        sDoc.scene_assets = savedSceneRefs;
        archiveAssetVersions(sDoc, "scene_assets", savedSceneRefs, { seriesName: series, source: "design_visual_assets", note: assetMode });
      }
      if (savedPropRefs.length) {
        const prevSeriesProps = Array.isArray(sDoc.prop_assets) ? sDoc.prop_assets : [];
        if (prevSeriesProps.length) {
          archiveAssetVersions(sDoc, "prop_assets", prevSeriesProps, { seriesName: series, source: "design_visual_assets_prev" });
        }
        sDoc.prop_assets = mergeAssetRefsWithOverride(savedPropRefs, prevSeriesProps, series);
        archiveAssetVersions(sDoc, "prop_assets", savedPropRefs, { seriesName: series, source: "design_visual_assets", note: propOnlyScope ? "prop_only" : assetMode });
      }
      sDoc.generated_assets = generatedRecords;
      sDoc.visual_bible = visualBible;
    } else {
      if (savedSceneRefs.length && (!Array.isArray(sDoc.scene_assets) || !sDoc.scene_assets.length)) {
        sDoc.scene_assets = savedSceneRefs;
        archiveAssetVersions(sDoc, "scene_assets", savedSceneRefs, { seriesName: series, source: "design_visual_assets", note: assetMode });
      }
      if (savedPropRefs.length && (!Array.isArray(sDoc.prop_assets) || !sDoc.prop_assets.length)) {
        sDoc.prop_assets = mergeAssetRefsWithOverride(savedPropRefs, Array.isArray(sDoc.prop_assets) ? sDoc.prop_assets : [], series);
        archiveAssetVersions(sDoc, "prop_assets", savedPropRefs, { seriesName: series, source: "design_visual_assets", note: propOnlyScope ? "prop_only" : assetMode });
      }
    }
    sDoc.updatedAt = new Date().toISOString();
  }, log);
  await syncSeriesSummary(framework, updatedSeries, log);

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (visualBible && !ep.series_bible) {
        ep.series_bible = visualBible;
        ep.bible = visualBible;
      }
      if (effectiveSaveScope === "episode") {
        if (savedCharacterRefs.length) {
          const prevEpOverrides = ep.character_assets_override === true && Array.isArray(ep.character_assets)
            ? ep.character_assets
            : [];
          if (prevEpOverrides.length) {
            archiveAssetVersions(ep, "character_assets", prevEpOverrides, { seriesName: series, source: "design_visual_assets_prev" });
          }
          ep.character_assets = mergeAssetRefsWithOverride(savedCharacterRefs, prevEpOverrides, series);
          archiveAssetVersions(ep, "character_assets", savedCharacterRefs, { seriesName: series, source: "design_visual_assets", note: assetMode });
          ep.character_assets_override = true;
        }
      } else {
        if (persistedMasters.length) ep.character_masters = persistedMasters;
        if (savedCharacterRefs.length && ep.character_assets_override !== true) {
          ep.character_assets = savedCharacterRefs;
          ep.character_assets_override = false;
        }
      }
      if (savedSceneRefs.length) {
        if (Array.isArray(ep.scene_assets) && ep.scene_assets.length) {
          archiveAssetVersions(ep, "scene_assets", ep.scene_assets, { seriesName: series, source: "design_visual_assets_prev" });
        }
        ep.scene_assets = savedSceneRefs;
        archiveAssetVersions(ep, "scene_assets", savedSceneRefs, { seriesName: series, source: "design_visual_assets", note: assetMode });
      }
      if (savedPropRefs.length) {
        const prevEpProps = Array.isArray(ep.prop_assets) ? ep.prop_assets : [];
        if (prevEpProps.length) {
          archiveAssetVersions(ep, "prop_assets", prevEpProps, { seriesName: series, source: "design_visual_assets_prev" });
        }
        ep.prop_assets = mergeAssetRefsWithOverride(savedPropRefs, prevEpProps, series);
        archiveAssetVersions(ep, "prop_assets", savedPropRefs, { seriesName: series, source: "design_visual_assets", note: propOnlyScope ? "prop_only" : assetMode });
      }
    },
    log,
  );
  await syncSummary(framework, epDoc, log, updatedSeries);

  return {
    outputs: {
      action: "generate_assets",
      assetMode,
      savedScope: effectiveSaveScope,
      episode: episodeLabel(series, episodeNo),
      episodeKey: episodeKey(series, episodeNo),
      sceneRunId: finalBatch.runId,
      ...(masterBatch && assetMode === "two_stage" ? { masterSceneRunId: masterBatch.runId, twoStage: true } : {}),
      visual_bible: visualBible,
      ...(masterBatch ? { masterAssets: masterBatch.generatedRecords } : {}),
      assets: generatedRecords,
      images: finalBatch.images,
      ...(assetMode === "hero_master"
        ? {
            nextStepHint: "请先验收主角母图颜值与骨相；满意后调用 generate_assets(asset_mode='derive_from_masters') 锁脸衍生四视图与主场景，不满意可直接重抽母图。",
          }
        : {}),
    },
  };
}
