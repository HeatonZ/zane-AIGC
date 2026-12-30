import {
  archiveAssetVersions,
  assetRefIdentity,
  createEmptyEpisode,
  createEmptySeries,
  deriveStableEntityId,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  extractAssetEntityKey,
  findEntityHistory,
  getAssetFieldFromType,
  loadDoc,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  syncSeriesSummary,
  syncSummary,
  toCompactAssetRef,
  updateDoc,
} from "../state.mjs";

const ASSET_FIELDS = ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio"];

function annotateAssetList(refs, { seriesName, doc, seriesDoc, field, effectiveSource }) {
  const list = Array.isArray(refs) ? refs.filter(Boolean) : [];
  const epHistory = doc?.asset_history?.[field] || {};
  const seriesHistory = seriesDoc?.asset_history?.[field] || {};
  const epIds = new Set((Array.isArray(doc?.[field]) ? doc[field] : []).map(assetRefIdentity).filter(Boolean));
  const seriesIds = new Set((Array.isArray(seriesDoc?.[field]) ? seriesDoc[field] : []).map(assetRefIdentity).filter(Boolean));

  return list.map((ref) => {
    const id = assetRefIdentity(ref);
    const entityKey = extractAssetEntityKey(ref, seriesName) || id;
    const refObj = typeof ref === "object" ? ref : { url: String(ref) };
    let source = effectiveSource;
    if (effectiveSource === "episode+series") {
      source = epIds.has(id) ? "episode" : (seriesIds.has(id) ? "series" : "episode");
    }
    const versions = Array.isArray(epHistory[entityKey])
      ? epHistory[entityKey]
      : (Array.isArray(seriesHistory[entityKey]) ? seriesHistory[entityKey] : []);
    return {
      entityId: refObj.entityId || deriveStableEntityId(refObj, field, seriesName) || null,
      entityKey,
      name: refObj.assetName || refObj.name || entityKey,
      assetId: refObj.assetId || null,
      assetVersion: refObj.assetVersion ?? null,
      url: refObj.url || null,
      ...(refObj.voiceRef ? { voiceRef: refObj.voiceRef } : {}),
      ...(refObj.voiceNote ? { voiceNote: refObj.voiceNote } : {}),
      ...(refObj.voiceSampleText ? { voiceSampleText: refObj.voiceSampleText } : {}),
      source,
      versionCount: versions.length,
      latestVersion: versions.length ? versions[versions.length - 1].version : null,
      ref,
    };
  });
}

function resolveVoiceRefInput(inputs) {
  if (inputs.unbind_voice === true) return null;
  if (inputs.voice_ref !== undefined) {
    if (inputs.voice_ref === null || inputs.voice_ref === "") return null;
    const raw = Array.isArray(inputs.voice_ref) ? inputs.voice_ref[0] : inputs.voice_ref;
    return toCompactAssetRef(raw);
  }
  if (Array.isArray(inputs.voice_reference_audio) && inputs.voice_reference_audio.length) {
    return toCompactAssetRef(inputs.voice_reference_audio[0]);
  }
  return undefined;
}

function resolveIncomingRefs(inputs, field, fallbackName, seriesName = "") {
  const voiceRef = field === "character_assets" ? resolveVoiceRefInput(inputs) : undefined;
  const voiceNote = field === "character_assets" && inputs.voice_note !== undefined ? inputs.voice_note : undefined;
  const voiceSampleText = field === "character_assets" && inputs.voice_sample_text !== undefined ? inputs.voice_sample_text : undefined;
  const opts = { field, seriesName, voiceRef, voiceNote, voiceSampleText };
  const out = [];
  if (inputs.asset_ref !== undefined && inputs.asset_ref !== null && inputs.asset_ref !== "") {
    const rawItems = Array.isArray(inputs.asset_ref) ? inputs.asset_ref : [inputs.asset_ref];
    for (const item of rawItems) {
      const norm = toCompactAssetRef(item, fallbackName, opts);
      if (norm) out.push(norm);
    }
  } else if (Array.isArray(inputs[field]) && inputs[field].length) {
    for (const item of inputs[field]) {
      const norm = toCompactAssetRef(item, fallbackName, opts);
      if (norm) out.push(norm);
    }
  } else if (inputs.asset_id && String(inputs.asset_id).trim()) {
    const assetId = String(inputs.asset_id).trim();
    const verRaw = Number(inputs.asset_version ?? inputs.assetVersion);
    const assetVersion = Number.isInteger(verRaw) && verRaw >= 1 ? verRaw : 1;
    const norm = toCompactAssetRef(
      {
        assetId,
        assetVersion,
        previewUrl: `/api/v1/assets/${assetId}/versions/${assetVersion}/media`,
        ...(fallbackName ? { assetName: fallbackName } : {}),
      },
      fallbackName,
      opts,
    );
    if (norm) out.push(norm);
  }
  return out;
}

function matchesTarget(ref, { targetKey, targetNameLower, targetId, seriesName }) {
  const id = assetRefIdentity(ref);
  if (targetId) {
    const targetIdLower = targetId.toLowerCase();
    if (id.toLowerCase() === targetIdLower) return true;
    if (typeof ref === "object") {
      if (String(ref.assetId || "").toLowerCase() === targetIdLower) return true;
      if (String(ref.entityId || "").toLowerCase() === targetIdLower) return true;
      const derived = deriveStableEntityId(ref, "character_assets", seriesName);
      if (derived && derived.toLowerCase() === targetIdLower) return true;
    }
  }
  if (!targetNameLower) return false;
  const key = extractAssetEntityKey(ref, seriesName);
  if (key && targetKey && key === targetKey) return true;
  const rawName = typeof ref === "object" ? String(ref.assetName || ref.name || "").toLowerCase() : "";
  return Boolean(rawName && rawName.includes(targetNameLower));
}

function dedupeCharacterRefsPreferAssetId(refs = [], preferredRef = null) {
  const preferredId = preferredRef ? assetRefIdentity(preferredRef) : "";
  const seen = new Map();
  const out = [];
  for (const ref of refs) {
    if (!ref) continue;
    const key = assetRefIdentity(ref);
    if (key && seen.has(key)) {
      const prevIdx = seen.get(key);
      const prev = out[prevIdx];
      const prevHasAssetId = Boolean(prev && typeof prev === "object" && prev.assetId);
      const curHasAssetId = Boolean(ref && typeof ref === "object" && ref.assetId);
      if (key === preferredId && ref === preferredRef) {
        out[prevIdx] = ref;
      } else if (key !== preferredId && !prevHasAssetId && curHasAssetId) {
        out[prevIdx] = ref;
      }
      continue;
    }
    if (key) seen.set(key, out.length);
    out.push(ref);
  }
  return out;
}

export async function manageAssets({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const hasEpisodeNo = inputs.episode_no !== undefined && inputs.episode_no !== null && String(inputs.episode_no).trim() !== "";
  const episodeNo = hasEpisodeNo ? safeId(inputs.episode_no, "集号") : "";
  const rawScope = String(inputs.save_scope || inputs.scope || (hasEpisodeNo ? "episode" : "series")).trim().toLowerCase();
  const targetScope = rawScope === "series" ? "series" : "episode";

  if (targetScope === "episode" && !hasEpisodeNo) {
    throw new Error("按分集管理资产时请提供 episode_no（或传 save_scope='series' 管理全剧资产）");
  }

  const op = String(inputs.asset_op || inputs.op || "list").trim().toLowerCase();
  if (!["list", "upsert", "remove", "revert", "bind_voice"].includes(op)) {
    throw new Error(`不支持的资产操作：${op}（可选：list / upsert / remove / revert / bind_voice）`);
  }

  const { doc: existingSeriesDoc, value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  if (!existingSeriesDoc?.value) {
    throw new Error("未找到这部剧，请先新建剧");
  }

  let epDoc = null;
  if (hasEpisodeNo) {
    const loadedEp = await loadDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo));
    const isEpAlive = Boolean(loadedEp.doc?.value && !loadedEp.doc.value.deleted);
    if (!isEpAlive && targetScope === "episode" && op !== "list") {
      throw new Error("未找到该分集档案，请先新建这一集");
    }
    epDoc = isEpAlive ? loadedEp.value : null;
  }

  if (op === "list") {
    const inherited = resolveInheritedContext({}, epDoc, seriesDoc);
    const activeDoc = targetScope === "episode" && epDoc ? epDoc : seriesDoc;
    const assetsByType = {};
    for (const field of ASSET_FIELDS) {
      const effectiveList = targetScope === "episode" && epDoc
        ? (field === "character_assets"
          ? inherited.character_assets
          : (Array.isArray(epDoc[field]) && epDoc[field].length ? epDoc[field] : (seriesDoc[field] || [])))
        : (Array.isArray(seriesDoc[field]) ? seriesDoc[field] : []);
      const effectiveSource = targetScope === "episode" && epDoc
        ? (field === "character_assets"
          ? inherited.character_assets_source
          : (Array.isArray(epDoc[field]) && epDoc[field].length ? "episode" : "series"))
        : "series";
      assetsByType[field] = annotateAssetList(effectiveList, {
        seriesName: series,
        doc: activeDoc,
        seriesDoc,
        field,
        effectiveSource,
      });
    }
    const payload = {
      action: "manage_assets",
      op: "list",
      scope: targetScope,
      series,
      ...(hasEpisodeNo ? { episode: episodeLabel(series, episodeNo), episodeKey: episodeKey(series, episodeNo) } : {}),
      characterAssetsSource: targetScope === "episode" && epDoc ? inherited.character_assets_source : "series",
      characterAssetsOverride: targetScope === "episode" && epDoc ? Boolean(epDoc.character_assets_override) : false,
      assets: assetsByType,
      history: activeDoc?.asset_history || {},
      ...(targetScope === "episode" ? { seriesHistory: seriesDoc?.asset_history || {} } : {}),
    };
    return { ...payload, outputs: payload };
  }

  const field = op === "bind_voice" ? "character_assets" : getAssetFieldFromType(inputs.asset_type);
  const assetName = String(inputs.asset_name || "").trim();
  const assetId = String(inputs.asset_id || inputs.entity_id || "").trim();
  const note = String(inputs.asset_note || "").trim();
  const targetKey = assetName ? extractAssetEntityKey({ assetName }, series) : "";
  const targetNameLower = assetName.toLowerCase();

  let mutateResult = null;
  const applyMutation = (doc) => {
    const currentList = Array.isArray(doc[field]) ? [...doc[field]] : [];

    if (op === "upsert") {
      const incoming = resolveIncomingRefs(inputs, field, assetName, series);
      if (!incoming.length) {
        throw new Error(`upsert 需要提供 asset_ref（或 ${field} / asset_id）`);
      }
      const nextList = [...currentList];
      let voiceNoteChangedWithoutNewAudio = false;
      for (const ref of incoming) {
        const refKey = extractAssetEntityKey(ref, series) || targetKey;
        const refId = assetRefIdentity(ref);
        const idx = nextList.findIndex(item => {
          const itemId = assetRefIdentity(item);
          if (refId && itemId === refId) return true;
          if (typeof item === "object" && typeof ref === "object" && ref.entityId && item.entityId === ref.entityId) return true;
          const itemKey = extractAssetEntityKey(item, series);
          return Boolean(refKey && itemKey && itemKey === refKey);
        });
        if (idx >= 0) {
          const prevItem = nextList[idx];
          const merged = (typeof prevItem === "object" && typeof ref === "object")
            ? {
                ...(prevItem.entityId ? { entityId: prevItem.entityId } : {}),
                ...(prevItem.voiceRef && ref.voiceRef === undefined ? { voiceRef: prevItem.voiceRef } : {}),
                ...(prevItem.voiceNote && ref.voiceNote === undefined ? { voiceNote: prevItem.voiceNote } : {}),
                ...ref,
              }
            : ref;
          if (
            field === "character_assets"
            && typeof prevItem === "object"
            && typeof merged === "object"
            && merged.voiceNote
            && merged.voiceNote !== prevItem.voiceNote
            && merged.voiceRef
            && merged.voiceRef === prevItem.voiceRef
          ) {
            voiceNoteChangedWithoutNewAudio = true;
          }
          archiveAssetVersions(doc, field, [prevItem], { seriesName: series, source: "manage_upsert_prev" });
          nextList[idx] = merged;
        } else {
          nextList.push(ref);
        }
        archiveAssetVersions(doc, field, [ref], { seriesName: series, source: "manage_upsert", note });
      }
      doc[field] = nextList;
      if (targetScope === "episode" && field === "character_assets") {
        doc.character_assets_override = nextList.length > 0;
      }
      mutateResult = {
        updated: incoming,
        count: nextList.length,
        ...(voiceNoteChangedWithoutNewAudio
          ? {
              voiceRegenerateHint:
                "提示：本次仅更新了角色音色备注（voice_note），绑定的参考音频文件（voice_ref）未重新生成；如需按新描述重新合成音色 WAV，请调用 generate_assets(asset_scope='仅角色音色', regenerate_voices=true)。",
            }
          : {}),
      };
    } else if (op === "bind_voice") {
      if (!assetName && !assetId) {
        throw new Error("bind_voice 需要提供 asset_name 或 asset_id（角色名或角色 ID）");
      }
      const voiceRef = resolveVoiceRefInput(inputs);
      const voiceNote = inputs.voice_note !== undefined ? inputs.voice_note : undefined;
      const voiceSampleText = inputs.voice_sample_text !== undefined ? inputs.voice_sample_text : undefined;
      if (voiceRef === undefined && voiceNote === undefined && voiceSampleText === undefined) {
        throw new Error("bind_voice 需要提供 voice_ref（或 voice_reference_audio / voice_note / voice_sample_text / unbind_voice=true）");
      }
      const idx = currentList.findIndex((item) =>
        matchesTarget(item, { targetKey, targetNameLower, targetId: assetId, seriesName: series }),
      );
      if (idx < 0) {
        throw new Error(
          targetScope === "episode"
            ? `本集角色覆盖列表中未找到「${assetName || assetId}」（若该角色保存在全剧资产中，请传 save_scope='series' 绑定音色）`
            : `未找到要绑定音色的角色资产：${assetName || assetId}`,
        );
      }
      const prevItem = currentList[idx];
      const targetIdentity = assetRefIdentity(prevItem) || assetId;
      const preferredBase = (!prevItem.assetId && targetIdentity)
        ? (currentList.find((item) => item && typeof item === "object" && item.assetId && assetRefIdentity(item) === targetIdentity) || prevItem)
        : prevItem;
      const updatedChar = toCompactAssetRef(preferredBase, assetName || prevItem.assetName || "", {
        field: "character_assets",
        seriesName: series,
        voiceRef,
        voiceNote,
        voiceSampleText,
      });
      archiveAssetVersions(doc, field, [prevItem], { seriesName: series, source: "manage_bind_voice_prev" });
      const nextList = [...currentList];
      nextList[idx] = updatedChar;
      const dedupedList = dedupeCharacterRefsPreferAssetId(nextList, updatedChar);
      archiveAssetVersions(doc, field, [updatedChar], { seriesName: series, source: "manage_bind_voice", note });
      doc[field] = dedupedList;
      mutateResult = {
        entityId: updatedChar.entityId || null,
        character: updatedChar,
        voiceBound: Boolean(updatedChar.voiceRef),
        voiceRef,
        voiceNote,
        voiceSampleText,
        targetId: assetRefIdentity(updatedChar) || assetId,
        targetNameLower,
        targetKey,
      };
    } else if (op === "remove") {
      if (!assetName && !assetId) {
        throw new Error("remove 需要提供 asset_name 或 asset_id");
      }
      const removed = [];
      const kept = [];
      for (const item of currentList) {
        if (matchesTarget(item, { targetKey, targetNameLower, targetId: assetId, seriesName: series })) {
          removed.push(item);
        } else {
          kept.push(item);
        }
      }
      if (!removed.length) {
        throw new Error(
          targetScope === "episode"
            ? "本集覆盖列表中未找到匹配资产（若该资产继承自全剧，请传 save_scope='series' 删除）"
            : `未找到要删除的资产：${assetName || assetId}`,
        );
      }
      archiveAssetVersions(doc, field, removed, { seriesName: series, source: "manage_remove", note: note || "removed" });
      doc[field] = kept;
      if (targetScope === "episode" && field === "character_assets") {
        doc.character_assets_override = kept.length > 0;
      }
      mutateResult = { removed, remainingCount: kept.length };
    } else if (op === "revert") {
      if (!assetName) {
        throw new Error("revert 需要提供 asset_name（角色/场景/道具名）");
      }
      const targetVersion = Number(inputs.asset_version ?? inputs.version);
      if (!Number.isInteger(targetVersion) || targetVersion < 1) {
        throw new Error("revert 需要提供正整数 asset_version（历史版本号）");
      }
      const { entityKey, versions } = findEntityHistory(doc, field, assetName, series);
      const entry = versions.find(v => Number(v.version) === targetVersion);
      if (!entry) {
        const available = versions.map(v => v.version).join(", ") || "无";
        throw new Error(`未找到「${assetName}」的历史版本 v${targetVersion}（可用版本：${available}）`);
      }
      const restoredRef = entry.ref || {
        ...(entry.assetId ? { assetId: entry.assetId } : {}),
        ...(entry.assetVersion != null ? { assetVersion: entry.assetVersion } : {}),
        ...(entry.assetName ? { assetName: entry.assetName } : {}),
        ...(entry.url ? { url: entry.url } : {}),
      };
      const idx = currentList.findIndex(item => {
        const k = extractAssetEntityKey(item, series);
        return Boolean(k && entityKey && k === entityKey);
      });
      if (idx >= 0) {
        archiveAssetVersions(doc, field, [currentList[idx]], { seriesName: series, source: "manage_revert_prev" });
        currentList[idx] = restoredRef;
      } else {
        currentList.push(restoredRef);
      }
      doc[field] = currentList;
      if (targetScope === "episode" && field === "character_assets") {
        doc.character_assets_override = currentList.length > 0;
      }
      mutateResult = { entityKey, revertedToVersion: targetVersion, restoredRef, count: currentList.length };
    }

    doc.updatedAt = new Date().toISOString();
  };

  let updatedDoc = null;
  let episodeVoiceSynced = false;
  if (targetScope === "series") {
    const res = await updateDoc(framework, seriesStoreKey(series), () => createEmptySeries(series), applyMutation, log);
    updatedDoc = res.value;
    await syncSeriesSummary(framework, updatedDoc, log);
    if (op === "upsert" && field === "character_assets" && epDoc && mutateResult && Array.isArray(mutateResult.updated) && mutateResult.updated.length) {
      const updatedSeriesChars = Array.isArray(updatedDoc.character_assets) ? updatedDoc.character_assets : [];
      const epChars = Array.isArray(epDoc.character_assets) ? epDoc.character_assets : [];
      if (epChars.length && updatedSeriesChars.length) {
        const { value: syncedEp } = await updateDoc(
          framework,
          episodeStoreKey(series, episodeNo),
          () => createEmptyEpisode(series, episodeNo),
          (ep) => {
            if (ep.deleted || !Array.isArray(ep.character_assets) || !ep.character_assets.length) return;
            let changed = false;
            const nextEpList = ep.character_assets.map((epItem) => {
              if (!epItem || typeof epItem !== "object") return epItem;
              const epIdLower = assetRefIdentity(epItem).toLowerCase();
              const epKey = extractAssetEntityKey(epItem, series);
              const matched = updatedSeriesChars.find((sc) => {
                if (!sc || typeof sc !== "object") return false;
                if (epIdLower && assetRefIdentity(sc).toLowerCase() === epIdLower) return true;
                if (epItem.entityId && sc.entityId === epItem.entityId) return true;
                return Boolean(epKey && extractAssetEntityKey(sc, series) === epKey);
              });
              if (!matched) return epItem;
              const sameRef = (epItem.voiceRef ?? undefined) === (matched.voiceRef ?? undefined);
              const sameNote = (epItem.voiceNote ?? undefined) === (matched.voiceNote ?? undefined);
              const sameSample = (epItem.voiceSampleText ?? undefined) === (matched.voiceSampleText ?? undefined);
              if (sameRef && sameNote && sameSample) return epItem;
              changed = true;
              return toCompactAssetRef(epItem, epItem.assetName || matched.assetName || "", {
                field: "character_assets",
                seriesName: series,
                voiceRef: matched.voiceRef ?? "",
                voiceNote: matched.voiceNote ?? "",
                ...(matched.voiceSampleText !== undefined ? { voiceSampleText: matched.voiceSampleText } : {}),
              }) || epItem;
            });
            if (changed) {
              ep.character_assets = nextEpList;
              ep.updatedAt = new Date().toISOString();
              episodeVoiceSynced = true;
            }
          },
          log,
        );
        if (episodeVoiceSynced) {
          await syncSummary(framework, syncedEp, log, updatedDoc);
          mutateResult = { ...mutateResult, episodeVoiceSynced: true };
        }
      }
    }
    if (op === "bind_voice" && epDoc && mutateResult) {
      const boundVoiceRef = mutateResult.voiceRef;
      const boundVoiceNote = mutateResult.voiceNote;
      const boundVoiceSampleText = mutateResult.voiceSampleText;
      const boundEntityId = mutateResult.entityId;
      const boundTargetKey = extractAssetEntityKey(mutateResult.character, series) || mutateResult.targetKey;
      const boundTargetIdLower = String(mutateResult.targetId || assetRefIdentity(mutateResult.character) || "").toLowerCase();
      if (epDoc.character_assets_override === true && Array.isArray(epDoc.character_assets) && epDoc.character_assets.length) {
        const epMatches = epDoc.character_assets.some((item) => {
          if (!item || typeof item !== "object") return false;
          const itemIdLower = assetRefIdentity(item).toLowerCase();
          if (boundTargetIdLower && itemIdLower === boundTargetIdLower) return true;
          if (boundEntityId && item.entityId === boundEntityId) return true;
          const itemKey = extractAssetEntityKey(item, series);
          return Boolean(boundTargetKey && itemKey && itemKey === boundTargetKey);
        });
        if (epMatches) {
          const { value: syncedEp } = await updateDoc(
            framework,
            episodeStoreKey(series, episodeNo),
            () => createEmptyEpisode(series, episodeNo),
            (ep) => {
              episodeVoiceSynced = false;
              if (ep.deleted || ep.character_assets_override !== true || !Array.isArray(ep.character_assets) || !ep.character_assets.length) return;
              const epIdx = ep.character_assets.findIndex((item) => {
                if (!item || typeof item !== "object") return false;
                const itemIdLower = assetRefIdentity(item).toLowerCase();
                if (boundTargetIdLower && itemIdLower === boundTargetIdLower) return true;
                if (boundEntityId && item.entityId === boundEntityId) return true;
                const itemKey = extractAssetEntityKey(item, series);
                return Boolean(boundTargetKey && itemKey && itemKey === boundTargetKey);
              });
              if (epIdx < 0) return;
              const prevEpItem = ep.character_assets[epIdx];
              const epTargetIdentity = assetRefIdentity(prevEpItem);
              const epPreferredBase = (!prevEpItem.assetId && epTargetIdentity)
                ? (ep.character_assets.find((item) => item && typeof item === "object" && item.assetId && assetRefIdentity(item) === epTargetIdentity) || prevEpItem)
                : prevEpItem;
              const updatedEpChar = toCompactAssetRef(epPreferredBase, assetName || prevEpItem.assetName || "", {
                field: "character_assets",
                seriesName: series,
                voiceRef: boundVoiceRef,
                voiceNote: boundVoiceNote,
                voiceSampleText: boundVoiceSampleText,
              });
              archiveAssetVersions(ep, "character_assets", [prevEpItem], { seriesName: series, source: "manage_bind_voice_sync_prev" });
              const nextEpList = [...ep.character_assets];
              nextEpList[epIdx] = updatedEpChar;
              ep.character_assets = dedupeCharacterRefsPreferAssetId(nextEpList, updatedEpChar);
              archiveAssetVersions(ep, "character_assets", [updatedEpChar], { seriesName: series, source: "manage_bind_voice_sync", note: note || "sync_from_series" });
              ep.updatedAt = new Date().toISOString();
              episodeVoiceSynced = true;
            },
            log,
          );
          if (episodeVoiceSynced) {
            await syncSummary(framework, syncedEp, log, updatedDoc);
          }
        }
      }
    }
    if (op === "bind_voice" && mutateResult) {
      mutateResult = {
        entityId: mutateResult.entityId,
        character: mutateResult.character,
        voiceBound: mutateResult.voiceBound,
        ...(hasEpisodeNo ? { episodeVoiceSynced } : {}),
      };
    }
  } else {
    const res = await updateDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo), applyMutation, log);
    updatedDoc = res.value;
    await syncSummary(framework, updatedDoc, log, seriesDoc);
  }

  log?.("info", "剧集资产已变更", { series, episodeNo: episodeNo || null, scope: targetScope, op, field });
  const payload = {
    action: "manage_assets",
    op,
    scope: targetScope,
    field,
    series,
    ...(hasEpisodeNo ? { episode: episodeLabel(series, episodeNo), episodeKey: episodeKey(series, episodeNo) } : {}),
    ...(targetScope === "episode" ? { characterAssetsOverride: Boolean(updatedDoc.character_assets_override) } : {}),
    result: mutateResult,
    current: updatedDoc[field] || [],
  };
  return { ...payload, outputs: payload };
}
