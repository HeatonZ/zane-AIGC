/**
 * 视觉定妆与资产库管理动作：generate_assets / manage_assets（list / upsert / remove / revert）。
 * 支持系列级与故事级双作用域沉淀及版本历史回滚。
 */
import { buildCharacterReferencePrompt, buildPropReferencePrompt, buildSceneReferencePrompt } from "../script.mjs";
import { runImageScene } from "../sdk.mjs";
import {
  archiveAssetVersions,
  assetRefIdentity,
  createEmptySeries,
  createEmptyStory,
  extractAssetEntityKey,
  getAssetFieldFromType,
  loadDoc,
  mergeAssetList,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  storyStoreKey,
  syncSeriesSummary,
  syncStorySummary,
  toCompactAssetRef,
  updateDoc,
} from "../state.mjs";
import { resolveEffectiveNegative } from "../style_presets.mjs";

export async function generateAssets({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const hasEp = inputs.episode_no !== undefined && inputs.episode_no !== null && String(inputs.episode_no).trim() !== "";
  const episodeNo = hasEp ? safeId(inputs.episode_no, "篇号/集号") : "";
  const saveScope = String(inputs.save_scope || (hasEp ? "story" : "series")).trim().toLowerCase() === "story" && hasEp
    ? "story"
    : "series";

  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: storyDoc } = hasEp
    ? await loadDoc(framework, storyStoreKey(series, episodeNo), () => createEmptyStory(series, episodeNo))
    : { value: null };

  const ctx = resolveInheritedContext(seriesDoc, storyDoc, inputs);
  const charPrompt = String(inputs.character_prompt ?? ctx.character_prompt ?? "").trim();
  const scenePrompt = String(inputs.scene_prompt ?? "").trim();
  const propPrompt = String(inputs.prop_prompt ?? "").trim();
  if (!charPrompt && !scenePrompt && !propPrompt) {
    throw new Error("请提供 character_prompt（主角定妆描述）、scene_prompt（场景参考描述）或 prop_prompt（道具基准描述）");
  }

  const styleNegative = resolveEffectiveNegative({
    stylePreset: ctx.style_preset,
    styleNegative: ctx.style_negative,
  });

  const generatedChars = [];
  const generatedScenes = [];
  const generatedProps = [];
  const runIds = [];
  const imageProviders = [];

  if (charPrompt) {
    const assetName = String(inputs.asset_name || "主角定妆参考图").trim();
    const prompt = buildCharacterReferencePrompt(charPrompt, ctx.image_style, {
      stylePreset: ctx.style_preset,
      styleLock: ctx.style_lock,
      styleNegative,
      assetLayout: inputs.asset_layout || "portrait",
    });
    const res = await runImageScene(framework, {
      inputValues: {
        provider: ctx.image_provider,
        prompt,
        ratio: ctx.ratio,
        mp: ctx.image_mp,
      },
      title: `故事定妆：${assetName}`,
      log,
    });
    const ref = toCompactAssetRef(res.media[0], assetName);
    if (ref) generatedChars.push(ref);
    runIds.push(res.runId);
    imageProviders.push(res.imageProvider);
  }

  if (scenePrompt) {
    const assetName = String(inputs.scene_name || inputs.asset_name || "主场景参考图").trim();
    const prompt = buildSceneReferencePrompt(scenePrompt, ctx.image_style, {
      stylePreset: ctx.style_preset,
      styleLock: ctx.style_lock,
      styleNegative,
      symbolicPropMode: ctx.symbolic_prop_mode,
    });
    const res = await runImageScene(framework, {
      inputValues: {
        provider: ctx.image_provider,
        prompt,
        ratio: ctx.ratio,
        mp: ctx.image_mp,
      },
      title: `故事场景基准：${assetName}`,
      log,
    });
    const ref = toCompactAssetRef(res.media[0], assetName);
    if (ref) generatedScenes.push(ref);
    runIds.push(res.runId);
    imageProviders.push(res.imageProvider);
  }

  if (propPrompt) {
    const propName = String(inputs.prop_name || inputs.asset_name || "关键道具参考图").trim();
    const prompt = buildPropReferencePrompt(propPrompt, ctx.image_style, {
      stylePreset: ctx.style_preset,
      styleLock: ctx.style_lock,
      styleNegative,
      symbolicPropMode: ctx.symbolic_prop_mode,
    });
    const res = await runImageScene(framework, {
      inputValues: {
        provider: ctx.image_provider,
        prompt,
        ratio: ctx.ratio,
        mp: ctx.image_mp,
      },
      title: `故事道具基准：${propName}`,
      log,
    });
    const ref = toCompactAssetRef(res.media[0], propName);
    if (ref) generatedProps.push(ref);
    runIds.push(res.runId);
    imageProviders.push(res.imageProvider);
  }

  const targetKey = saveScope === "story" ? storyStoreKey(series, episodeNo) : seriesStoreKey(series);
  const fallbackFactory = saveScope === "story"
    ? () => createEmptyStory(series, episodeNo)
    : () => createEmptySeries(series);

  const { value: updated } = await updateDoc(framework, targetKey, fallbackFactory, (doc) => {
    if (generatedChars.length) {
      doc.character_assets = mergeAssetList(doc.character_assets, generatedChars);
      archiveAssetVersions(doc, "character_assets", generatedChars, series);
    }
    if (generatedScenes.length) {
      doc.scene_assets = mergeAssetList(doc.scene_assets, generatedScenes);
      archiveAssetVersions(doc, "scene_assets", generatedScenes, series);
    }
    if (generatedProps.length) {
      doc.prop_assets = mergeAssetList(doc.prop_assets, generatedProps);
      archiveAssetVersions(doc, "prop_assets", generatedProps, series);
    }
    doc.updatedAt = new Date().toISOString();
  }, log);

  if (saveScope === "story") {
    await syncStorySummary(framework, updated, log);
  } else {
    await syncSeriesSummary(framework, updated, log);
  }

  const assets = [...generatedChars, ...generatedScenes, ...generatedProps];
  return {
    outputs: {
      action: "generate_assets",
      series,
      ...(hasEp ? { episodeNo } : {}),
      saveScope,
      assets,
      characterAssets: generatedChars,
      sceneAssets: generatedScenes,
      propAssets: generatedProps,
      runIds,
      receipt: {
        mode: "visual_assets",
        assetCount: assets.length,
        saveScope,
        requestedImageProvider: ctx.image_provider,
        imageProvider: imageProviders[imageProviders.length - 1] || ctx.image_provider,
        imageProviders,
        visualVerified: false,
      },
      message: `已生成 ${assets.length} 张参考资产并沉淀至${saveScope === "series" ? "系列全局" : "当前故事"}库。`,
    },
  };
}

export async function manageAssets({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const hasEp = inputs.episode_no !== undefined && inputs.episode_no !== null && String(inputs.episode_no).trim() !== "";
  const episodeNo = hasEp ? safeId(inputs.episode_no, "篇号/集号") : "";
  const rawScope = String(inputs.save_scope || inputs.scope || (hasEp ? "story" : "series")).trim().toLowerCase();
  const scope = rawScope === "story" && hasEp ? "story" : "series";
  const op = String(inputs.asset_op || inputs.op || "list").trim().toLowerCase();
  if (!["list", "upsert", "remove", "revert"].includes(op)) {
    throw new Error(`不支持的资产操作：${op}（仅支持 list / upsert / remove / revert）`);
  }

  const field = getAssetFieldFromType(inputs.asset_type);
  const targetKey = scope === "story" ? storyStoreKey(series, episodeNo) : seriesStoreKey(series);
  const fallbackFactory = scope === "story"
    ? () => createEmptyStory(series, episodeNo)
    : () => createEmptySeries(series);

  if (op === "list") {
    const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
    const { value: storyDoc } = hasEp
      ? await loadDoc(framework, storyStoreKey(series, episodeNo), () => createEmptyStory(series, episodeNo))
      : { value: null };
    const ctx = resolveInheritedContext(seriesDoc, storyDoc, {});
    return {
      outputs: {
        action: "manage_assets",
        op: "list",
        series,
        ...(hasEp ? { episodeNo } : {}),
        scope,
        characterAssets: ctx.character_assets,
        sceneAssets: ctx.scene_assets,
        propAssets: ctx.prop_assets,
        voiceReference: ctx.voice_reference,
        history: (scope === "story" ? storyDoc?.asset_history : seriesDoc?.asset_history) || {},
      },
    };
  }

  if (op === "upsert") {
    const rawRefs = Array.isArray(inputs.asset_ref)
      ? inputs.asset_ref
      : inputs.asset_ref
        ? [inputs.asset_ref]
        : inputs.asset_id
          ? [{
              assetId: String(inputs.asset_id).trim(),
              assetVersion: Math.max(1, Number(inputs.asset_version) || 1),
              assetName: inputs.asset_name,
            }]
          : [];
    const incoming = rawRefs
      .map((item) => toCompactAssetRef(item, inputs.asset_name || "参考资产"))
      .filter(Boolean);
    if (!incoming.length) {
      throw new Error("upsert 操作需要提供 asset_ref 或 asset_id");
    }
    const { value: updated } = await updateDoc(framework, targetKey, fallbackFactory, (doc) => {
      doc[field] = mergeAssetList(doc[field], incoming);
      archiveAssetVersions(doc, field, incoming, series);
      doc.updatedAt = new Date().toISOString();
    }, log);
    if (scope === "story") await syncStorySummary(framework, updated, log);
    else await syncSeriesSummary(framework, updated, log);
    return {
      outputs: {
        action: "manage_assets",
        op: "upsert",
        series,
        scope,
        field,
        count: updated[field].length,
        items: updated[field],
        message: `已写入 ${incoming.length} 项资产至 ${field}。`,
      },
    };
  }

  if (op === "remove") {
    const targetId = String(inputs.asset_id || "").trim();
    const targetName = String(inputs.asset_name || "").trim().toLowerCase();
    if (!targetId && !targetName) {
      throw new Error("remove 操作需要提供 asset_id 或 asset_name");
    }
    let removedCount = 0;
    const { value: updated } = await updateDoc(framework, targetKey, fallbackFactory, (doc) => {
      const before = Array.isArray(doc[field]) ? doc[field] : [];
      const kept = before.filter((ref) => {
        const id = assetRefIdentity(ref);
        const name = String(ref?.assetName || ref?.name || "").toLowerCase();
        const match = (targetId && (id === targetId || ref?.assetId === targetId)) ||
          (targetName && name.includes(targetName));
        if (match) removedCount += 1;
        return !match;
      });
      doc[field] = kept;
      doc.updatedAt = new Date().toISOString();
    }, log);
    if (scope === "story") await syncStorySummary(framework, updated, log);
    else await syncSeriesSummary(framework, updated, log);
    return {
      outputs: {
        action: "manage_assets",
        op: "remove",
        series,
        scope,
        field,
        removedCount,
        remainingCount: updated[field].length,
        message: `已从 ${field} 移除 ${removedCount} 项资产。`,
      },
    };
  }

  // revert
  const targetName = String(inputs.asset_name || "").trim().toLowerCase();
  const targetVersion = Number(inputs.target_version || 0);
  if (!targetName || targetVersion <= 0) {
    throw new Error("revert 操作需要提供 asset_name 与正整数 target_version");
  }
  let revertedRef = null;
  const { value: updated } = await updateDoc(framework, targetKey, fallbackFactory, (doc) => {
    const bucket = doc.asset_history?.[field] || {};
    const entryKey = Object.keys(bucket).find((k) => k === targetName || k.includes(targetName));
    const versions = entryKey ? bucket[entryKey] : [];
    const hit = Array.isArray(versions) ? versions.find((v) => Number(v.version) === targetVersion) : null;
    if (!hit || !hit.ref) {
      throw new Error(`未找到「${inputs.asset_name}」的 v${targetVersion} 历史版本`);
    }
    revertedRef = structuredClone(hit.ref);
    const list = Array.isArray(doc[field]) ? doc[field] : [];
    const keyToReplace = extractAssetEntityKey(revertedRef, series);
    const filtered = list.filter((item) => extractAssetEntityKey(item, series) !== keyToReplace);
    doc[field] = [...filtered, revertedRef];
    archiveAssetVersions(doc, field, [revertedRef], series);
    doc.updatedAt = new Date().toISOString();
  }, log);
  if (scope === "story") await syncStorySummary(framework, updated, log);
  else await syncSeriesSummary(framework, updated, log);
  return {
    outputs: {
      action: "manage_assets",
      op: "revert",
      series,
      scope,
      field,
      targetVersion,
      revertedRef,
      message: `已将「${inputs.asset_name}」回滚至 v${targetVersion}。`,
    },
  };
}
