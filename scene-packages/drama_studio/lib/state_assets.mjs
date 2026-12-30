// Asset identity, version archiving, prop filtering, coverage audit, and segment asset binding.

export function hashStoreToken(input) {
  const bytes = new TextEncoder().encode(String(input ?? ""));
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < bytes.length; i++) {
    const b = bytes[i];
    h1 = Math.imul(h1 ^ b, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ (b + i), 0x85ebca6b) >>> 0;
  }
  return h1.toString(16).padStart(8, "0") + h2.toString(16).padStart(8, "0");
}


export const MAX_ASSET_VERSIONS = 12;

export const ASSET_TYPE_FIELD_MAP = {
  character: "character_assets",
  characters: "character_assets",
  character_assets: "character_assets",
  scene: "scene_assets",
  scenes: "scene_assets",
  scene_assets: "scene_assets",
  prop: "prop_assets",
  props: "prop_assets",
  prop_assets: "prop_assets",
  voice: "voice_reference_audio",
  audio: "voice_reference_audio",
  voice_reference_audio: "voice_reference_audio",
};

export function getAssetFieldFromType(rawType) {
  const key = String(rawType || "character").trim().toLowerCase();
  const field = ASSET_TYPE_FIELD_MAP[key];
  if (!field) {
    throw new Error(`不支持的资产类型：${rawType}（可选：character / scene / prop / voice）`);
  }
  return field;
}

const ASSET_URL_ID_RE = /\/api\/v1\/assets\/([A-Za-z0-9_-]+)\/versions\/([0-9]+)\//;

function extractAssetIdFromUrl(value) {
  if (typeof value !== "string" || !value) return "";
  const match = value.match(ASSET_URL_ID_RE);
  return match ? match[1] : "";
}

function extractAssetVersionFromUrl(value) {
  if (typeof value !== "string" || !value) return null;
  const match = value.match(ASSET_URL_ID_RE);
  return match ? Number(match[2]) : null;
}

export function assetRefIdentity(ref) {
  if (!ref) return "";
  if (typeof ref === "object") {
    if (ref.assetId) return String(ref.assetId);
    const urlId = extractAssetIdFromUrl(ref.url) || extractAssetIdFromUrl(ref.previewUrl);
    if (urlId) return urlId;
    return String(ref.url || JSON.stringify(ref));
  }
  const text = String(ref);
  return extractAssetIdFromUrl(text) || text;
}

export function assetRefVersionKey(ref) {
  if (!ref) return null;
  if (typeof ref === "object") {
    if (ref.assetVersion !== undefined && ref.assetVersion !== null) return ref.assetVersion;
    const urlVer = extractAssetVersionFromUrl(ref.url) ?? extractAssetVersionFromUrl(ref.previewUrl);
    if (urlVer !== null) return urlVer;
    return null;
  }
  return extractAssetVersionFromUrl(String(ref));
}

const ENTITY_ID_PREFIX_MAP = {
  character_assets: "char",
  scene_assets: "scene",
  prop_assets: "prop",
  voice_reference_audio: "voice",
};

export function deriveStableEntityId(ref, field = "character_assets", seriesName = "") {
  if (ref && typeof ref === "object" && typeof ref.entityId === "string" && ref.entityId.trim()) {
    return ref.entityId.trim();
  }
  const prefix = ENTITY_ID_PREFIX_MAP[field] || "asset";
  const entityKey = extractAssetEntityKey(ref, seriesName);
  const basis = entityKey || assetRefIdentity(ref);
  if (!basis) return "";
  return `${prefix}_${hashStoreToken(basis).slice(0, 8)}`;
}

const ASSET_MEDIA_URL_RE = /^\/api\/v1\/(?:self\/)?assets\/([^/?#]+)\/versions\/(\d+)\/media(?:\?.*)?$/;

function parseAssetMediaUrl(raw) {
  if (typeof raw !== "string") return null;
  const match = raw.trim().match(ASSET_MEDIA_URL_RE);
  if (!match) return null;
  const ver = Number(match[2]);
  if (!Number.isInteger(ver) || ver < 1) return null;
  return { assetId: match[1], assetVersion: ver, previewUrl: raw.trim() };
}

export function toCompactAssetRef(ref, fallbackName = "", options = {}) {
  if (!ref) return null;
  const { field = "", seriesName = "", voiceRef, voiceNote, voiceSampleText } = options || {};
  let out = null;
  if (typeof ref === "string") {
    const trimmed = ref.trim();
    if (!trimmed) return null;
    const parsed = parseAssetMediaUrl(trimmed);
    if (fallbackName || field || voiceRef !== undefined || voiceNote !== undefined || voiceSampleText !== undefined) {
      out = {
        url: trimmed,
        ...(parsed ? { assetId: parsed.assetId, assetVersion: parsed.assetVersion, previewUrl: parsed.previewUrl } : {}),
        ...(fallbackName ? { assetName: fallbackName } : {}),
      };
    } else if (parsed) {
      return {
        assetId: parsed.assetId,
        assetVersion: parsed.assetVersion,
        previewUrl: parsed.previewUrl,
        url: trimmed,
      };
    } else {
      return trimmed;
    }
  } else if (typeof ref === "object") {
    out = { ...ref };
    const parsed = parseAssetMediaUrl(out.previewUrl || out.url || "");
    if (parsed) {
      if (!out.assetId) out.assetId = parsed.assetId;
      if (!Number.isInteger(Number(out.assetVersion)) || Number(out.assetVersion) < 1) {
        out.assetVersion = parsed.assetVersion;
      }
      if (!out.previewUrl) out.previewUrl = parsed.previewUrl;
    }
    if (out.assetVersion !== undefined) {
      const verNum = Number(out.assetVersion);
      if (Number.isInteger(verNum) && verNum >= 1) out.assetVersion = verNum;
    }
    if (fallbackName && !out.assetName && !out.name) out.assetName = fallbackName;
  } else {
    return null;
  }
  if (field && !out.entityId) {
    const derived = deriveStableEntityId(out, field, seriesName);
    if (derived) out.entityId = derived;
  }
  if (voiceRef !== undefined) {
    if (voiceRef === null || voiceRef === "") {
      delete out.voiceRef;
    } else {
      out.voiceRef = typeof voiceRef === "string" ? voiceRef.trim() : { ...voiceRef };
    }
  }
  if (voiceNote !== undefined) {
    const noteText = String(voiceNote ?? "").trim();
    if (noteText) out.voiceNote = noteText.slice(0, 200);
    else delete out.voiceNote;
  }
  if (voiceSampleText !== undefined) {
    const sampleText = String(voiceSampleText ?? "").trim();
    if (sampleText) out.voiceSampleText = sampleText.slice(0, 120);
    else delete out.voiceSampleText;
  }
  return out;
}

export function archiveAssetVersions(doc, field, refs = [], { seriesName = "", source = "manual", note = "" } = {}) {
  if (!doc || typeof doc !== "object" || !field) return;
  const list = Array.isArray(refs) ? refs.filter(Boolean) : [];
  if (!list.length) return;
  if (!doc.asset_history || typeof doc.asset_history !== "object") doc.asset_history = {};
  if (!doc.asset_history[field] || typeof doc.asset_history[field] !== "object") doc.asset_history[field] = {};
  const bucket = doc.asset_history[field];

  for (const ref of list) {
    const id = assetRefIdentity(ref);
    if (!id) continue;
    const entityKey = extractAssetEntityKey(ref, seriesName) || id;
    if (!Array.isArray(bucket[entityKey])) bucket[entityKey] = [];
    const history = bucket[entityKey];
    const latest = history[history.length - 1];
    const latestRef = latest?.ref ?? latest;
    const sameId = latest && assetRefIdentity(latestRef) === id;
    const sameVersion = sameId && assetRefVersionKey(latestRef) === assetRefVersionKey(ref);
    const nextVer = history.length ? Math.max(...history.map(h => Number(h.version || 0))) + 1 : 1;
    const refObj = typeof ref === "object" ? ref : { url: String(ref) };
    const latestVoice = latestRef && typeof latestRef === "object" ? JSON.stringify(latestRef.voiceRef ?? null) : "null";
    const curVoice = typeof refObj.voiceRef !== "undefined" ? JSON.stringify(refObj.voiceRef ?? null) : "null";
    const latestNote = latestRef && typeof latestRef === "object" ? String(latestRef.voiceNote || "") : "";
    const curNote = String(refObj.voiceNote || "");
    if (sameVersion && latestVoice === curVoice && latestNote === curNote) continue;
    history.push({
      version: nextVer,
      assetId: refObj.assetId || null,
      assetVersion: refObj.assetVersion ?? null,
      assetName: refObj.assetName || refObj.name || null,
      url: refObj.url || null,
      ref,
      source,
      ...(note ? { note: String(note).slice(0, 200) } : {}),
      at: new Date().toISOString(),
    });
    if (history.length > MAX_ASSET_VERSIONS) {
      history.splice(0, history.length - MAX_ASSET_VERSIONS);
    }
  }
}

export function findEntityHistory(doc, field, nameOrKey, seriesName = "") {
  const bucket = doc?.asset_history?.[field];
  if (!bucket || typeof bucket !== "object") return { entityKey: "", versions: [] };
  const raw = String(nameOrKey || "").trim();
  if (!raw) return { entityKey: "", versions: [] };
  const normalized = extractAssetEntityKey({ assetName: raw }, seriesName) || raw.toLowerCase();
  if (Array.isArray(bucket[normalized])) {
    return { entityKey: normalized, versions: bucket[normalized] };
  }
  const rawLower = raw.toLowerCase();
  if (Array.isArray(bucket[rawLower])) {
    return { entityKey: rawLower, versions: bucket[rawLower] };
  }
  for (const [k, versions] of Object.entries(bucket)) {
    if (!Array.isArray(versions)) continue;
    if (k.includes(normalized) || normalized.includes(k)) {
      return { entityKey: k, versions };
    }
    if (versions.some(v => String(v.assetName || "").toLowerCase().includes(rawLower))) {
      return { entityKey: k, versions };
    }
  }
  return { entityKey: normalized, versions: [] };
}

const STATE_VARIANT_RE = /(未激活|未启动|休眠|暗淡|无光|灰白|爆发|激活|发光|雷光|觉醒|点燃|战损|黑化|破损|变装|换装)/;
const GENERIC_ASSET_SPEAKER_RE = /^(?:os|旁白|画外音|解说|众人|人群|围观.*|路人.*|群众.*|弟子[甲乙丙丁戊]?|家长[甲乙丙丁戊]?|长老[甲乙丙丁戊]?|男孩|女孩|小女孩|小男孩|孩童|村民|宾客|侍卫|家丁)$/i;
const INACTIVE_PROP_CONTEXT_RE = /(未激活|完全不发光|不发光|完全无光|灰白浑浊|严禁[^。；\n]{0,18}(?:发光|亮光|紫光|雷光|提前出现紫))/;
const ACTIVE_PROP_CONTEXT_RE = /(雷灵根爆发|紫白雷光|雷光冲出|雷光吞没|猛然爆亮|瞬间爆亮|光爆压迫|冲击波扫开|球心紫光骤缩后猛冲|全面激活)/;
const ACTIVE_PROP_NAME_RE = /(爆发|激活|发光|雷光|觉醒|点燃|充能)/;
const INACTIVE_PROP_NAME_RE = /(未激活|未启动|无光|灰白|休眠|暗淡|熄灭)/;

export function extractAssetEntityKey(ref, seriesName = "") {
  if (!ref || typeof ref !== "object") return "";
  let raw = String(ref.assetName || ref.name || "").trim();
  if (!raw) return "";
  const seriesText = String(seriesName || "").trim();
  if (seriesText && raw.startsWith(seriesText)) {
    raw = raw.slice(seriesText.length).replace(/^[\s\-—_：:]+/, "").trim();
  }
  const head = raw.split(/[\-—_（(：:·・\s]/)[0].trim();
  if (!head) return "";
  const parenMatch = raw.match(/[（(]([^）)]+)[）)]/);
  const qualifier = parenMatch ? parenMatch[1].trim() : "";
  if (qualifier && STATE_VARIANT_RE.test(qualifier)) {
    return `${head}::${qualifier}`.toLowerCase();
  }
  return head.toLowerCase();
}

export function filterPropsForContext(propAssets = [], contextText = "") {
  const list = Array.isArray(propAssets) ? propAssets.filter(Boolean) : [];
  const text = String(contextText || "");
  if (!list.length || !text.trim()) {
    return { filtered: list, excluded: [], mode: "none" };
  }
  const wantsInactive = INACTIVE_PROP_CONTEXT_RE.test(text);
  const wantsActive = !wantsInactive && ACTIVE_PROP_CONTEXT_RE.test(text);
  if (!wantsInactive && !wantsActive) {
    return { filtered: list, excluded: [], mode: "none" };
  }
  const propName = (ref) => (typeof ref === "object" ? String(ref.assetName || ref.name || "") : String(ref || ""));
  const hasInactiveVariant = list.some((ref) => INACTIVE_PROP_NAME_RE.test(propName(ref)));
  const hasActiveVariant = list.some((ref) => ACTIVE_PROP_NAME_RE.test(propName(ref)) && !INACTIVE_PROP_NAME_RE.test(propName(ref)));

  if (wantsInactive) {
    const filtered = [];
    const excluded = [];
    for (const ref of list) {
      const name = propName(ref);
      const isInactive = INACTIVE_PROP_NAME_RE.test(name);
      const isActive = !isInactive && ACTIVE_PROP_NAME_RE.test(name);
      if (isActive) {
        excluded.push({ name: name || assetRefIdentity(ref), reason: "本段要求道具未激活/不发光，自动排除爆发发光版参考图" });
      } else {
        filtered.push(ref);
      }
    }
    return { filtered, excluded, mode: excluded.length ? "prefer_inactive" : "none" };
  }

  if (wantsActive && hasActiveVariant && hasInactiveVariant) {
    const filtered = [];
    const excluded = [];
    for (const ref of list) {
      const name = propName(ref);
      if (INACTIVE_PROP_NAME_RE.test(name)) {
        excluded.push({ name: name || assetRefIdentity(ref), reason: "本段为道具爆发高潮，自动排除未激活版参考图" });
      } else {
        filtered.push(ref);
      }
    }
    return { filtered, excluded, mode: excluded.length ? "prefer_active" : "none" };
  }
  return { filtered: list, excluded: [], mode: "none" };
}

export function auditEpisodeAssetCoverage({ segments = {}, characterAssets = [], seriesName = "" } = {}) {
  const segList = Array.isArray(segments)
    ? segments.filter(Boolean)
    : Object.values(segments || {}).filter((s) => s && typeof s === "object");
  const chars = Array.isArray(characterAssets) ? characterAssets.filter(Boolean) : [];
  const charMeta = chars.map((ref) => {
    const rawName = typeof ref === "object" ? String(ref.assetName || ref.name || "") : "";
    const key = extractAssetEntityKey(ref, seriesName);
    const baseKey = key.includes("::") ? key.split("::")[0] : key;
    const hasVoice = Boolean(typeof ref === "object" && ref.voiceRef);
    return { rawName, key, baseKey, hasVoice };
  });

  const matchSpeaker = (speaker) => {
    const sp = String(speaker || "").trim();
    const spLow = sp.toLowerCase();
    if (!spLow) return null;
    return charMeta.find((c) => (
      (c.key && (c.key === spLow || c.baseKey === spLow))
      || (c.rawName && c.rawName.toLowerCase().includes(spLow))
      || (c.baseKey && c.baseKey.length >= 2 && spLow.includes(c.baseKey))
    )) || null;
  };

  const speakerCounts = new Map();
  const missingImageSegments = [];
  for (const seg of segList) {
    const segId = String(seg.segment || "").trim();
    if (segId && !seg.storyboard_image && !seg.keyframe_image) {
      missingImageSegments.push(segId);
    }
    const speakers = Array.isArray(seg.speakers) ? seg.speakers : [];
    for (const rawSp of speakers) {
      const sp = String(rawSp || "").trim();
      if (!sp || GENERIC_ASSET_SPEAKER_RE.test(sp)) continue;
      speakerCounts.set(sp, (speakerCounts.get(sp) || 0) + 1);
    }
  }

  const missingCharacterAssets = [];
  const missingVoiceCharacters = [];
  for (const [speaker, count] of speakerCounts.entries()) {
    const matched = matchSpeaker(speaker);
    if (!matched) {
      missingCharacterAssets.push({ speaker, segmentCount: count });
    } else if (!matched.hasVoice) {
      missingVoiceCharacters.push({ speaker, assetName: matched.rawName || matched.baseKey, segmentCount: count });
    }
  }
  missingCharacterAssets.sort((a, b) => b.segmentCount - a.segmentCount);
  missingVoiceCharacters.sort((a, b) => b.segmentCount - a.segmentCount);

  const warnings = [];
  if (missingImageSegments.length) {
    warnings.push(`以下分段缺少分镜图锚定（建议先补绘分镜图再出片）：${missingImageSegments.join("、")}`);
  }
  if (missingCharacterAssets.length) {
    warnings.push(`以下高频/具名角色缺少定妆参考图（易导致分镜与视频换脸）：${missingCharacterAssets.map((x) => `${x.speaker}(${x.segmentCount}段)`).join("、")}`);
  }
  if (missingVoiceCharacters.length) {
    warnings.push(`以下角色已定妆但尚未绑定专属音色（建议 generate_assets(asset_scope='仅角色音色') 补绑）：${missingVoiceCharacters.map((x) => x.speaker).join("、")}`);
  }
  return { missingImageSegments, missingCharacterAssets, missingVoiceCharacters, warnings };
}

function assetDisplayName(ref, seriesName = "") {
  if (!ref || typeof ref !== "object") return "";
  let raw = String(ref.assetName || ref.name || "").trim();
  const seriesText = String(seriesName || "").trim();
  if (seriesText && raw.startsWith(seriesText)) {
    raw = raw.slice(seriesText.length).replace(/^[\s\-—_：:]+/, "").trim();
  }
  return raw;
}

function extractMatchTokens(ref, seriesName = "") {
  const key = extractAssetEntityKey(ref, seriesName);
  const baseKey = key.includes("::") ? key.split("::")[0] : key;
  const display = assetDisplayName(ref, seriesName);
  const tokens = new Set();
  if (baseKey && baseKey.length >= 2) tokens.add(baseKey);
  // Split compound names like "玄冥宗太上长老·萧毅墨" into ["玄冥宗太上长老", "萧毅墨"]
  for (const part of display.split(/[·・\-—_（(）)：:\s]+/)) {
    const t = part.trim().toLowerCase();
    if (t.length >= 2 && !/^(定妆|四视图|设定页|三视图|参考图|未激活版|爆发版|雷灵根爆发版|暗青铜三足底座)$/.test(t)) {
      tokens.add(t);
    }
  }
  return { key, baseKey, display, tokens: Array.from(tokens) };
}
function matchesExplicitList(meta, explicitList) {
  if (!Array.isArray(explicitList) || !explicitList.length) return false;
  const wanted = explicitList.map((s) => String(s || "").trim().toLowerCase()).filter(Boolean);
  return wanted.some((w) => (
    (meta.key && (meta.key === w || meta.baseKey === w))
    || (meta.display && meta.display.toLowerCase().includes(w))
    || meta.tokens.some((t) => t === w || w.includes(t))
  ));
}

function matchesTextOrSelectors(meta, textLower, speakerSet, explicitList = null) {
  if (!meta.tokens.length) return true; // unnamed fixture ref: keep for backwards compatibility
  if (matchesExplicitList(meta, explicitList)) return true;
  for (const tok of meta.tokens) {
    if (speakerSet.has(tok) || textLower.includes(tok)) return true;
  }
  return false;
}

const NEGATED_ASSET_CLAUSE_RE = /(?:画面中|本段|本镜|镜头中|场景中|全程|台上|台下)?(?:无|没有|未出现|不出现|不见|不含|严禁出现|禁止出现|不要出现|不得出现|未携带)[^。！？!\n；;]{0,36}/g;

export function stripNegatedAssetMentions(text) {
  return String(text || "").replace(NEGATED_ASSET_CLAUSE_RE, " ");
}

export function extractExplicitlyNegatedText(text) {
  const matches = String(text || "").match(NEGATED_ASSET_CLAUSE_RE);
  return matches ? matches.join("\n") : "";
}

export function resolveSegmentAssetBindings({
  characterAssets = [],
  sceneAssets = [],
  propAssets = [],
  contextText = "",
  speakers = [],
  seriesName = "",
  savedManifest = null,
  explicitCast = false,
  explicitLocation = false,
  explicitProps = false,
} = {}) {
  const chars = Array.isArray(characterAssets) ? characterAssets.filter(Boolean) : [];
  const scenes = Array.isArray(sceneAssets) ? sceneAssets.filter(Boolean) : [];
  const props = Array.isArray(propAssets) ? propAssets.filter(Boolean) : [];
  const rawContext = String(contextText || "");
  const positiveTextLower = stripNegatedAssetMentions(rawContext).toLowerCase();
  const negatedTextLower = extractExplicitlyNegatedText(rawContext).toLowerCase();
  const speakerSet = new Set((Array.isArray(speakers) ? speakers : []).map((s) => String(s || "").trim().toLowerCase()).filter(Boolean));
  const hasContext = Boolean(positiveTextLower.trim() || speakerSet.size);
  const manifestObj = savedManifest && typeof savedManifest === "object" ? savedManifest : null;

  const isNegatedOnly = (meta) => {
    if (!negatedTextLower || !meta.tokens.length) return false;
    const hitNegated = meta.tokens.some((tok) => negatedTextLower.includes(tok));
    if (!hitNegated) return false;
    const hitPositive = meta.tokens.some((tok) => speakerSet.has(tok) || positiveTextLower.includes(tok));
    return !hitPositive;
  };

  const excludedAssets = [];

  // 1. Characters: in multi-character episodes, bind only characters mentioned in savedManifest.cast or segment text/speakers
  // (fall back to keeping all when 0 characters match so generic/establishing briefs never drop protagonist refs)
  let boundChars = chars;
  if (!explicitCast && chars.length > 1) {
    const namedCount = chars.filter((r) => extractMatchTokens(r, seriesName).tokens.length > 0).length;
    if (namedCount > 0 && (Array.isArray(manifestObj?.cast) || hasContext)) {
      const kept = [];
      const dropped = [];
      for (const ref of chars) {
        const meta = extractMatchTokens(ref, seriesName);
        if (!meta.tokens.length || matchesTextOrSelectors(meta, positiveTextLower, speakerSet, Array.isArray(manifestObj?.cast) ? manifestObj.cast : null)) {
          kept.push(ref);
        } else {
          dropped.push({ type: "character", name: meta.display || assetRefIdentity(ref), reason: "本段剧情与说话人未出现该角色，自动省略" });
        }
      }
      if (kept.length > 0) {
        boundChars = kept;
        excludedAssets.push(...dropped);
      }
    }
  }

  // 2. Scenes: bind only matching scene(s); if none explicitly named in text, keep first scene as lighting anchor
  let boundScenes = scenes;
  if (!explicitLocation && scenes.length > 1) {
    const namedCount = scenes.filter((r) => extractMatchTokens(r, seriesName).tokens.length > 0).length;
    if (namedCount > 0 && (Array.isArray(manifestObj?.location) || hasContext)) {
      const kept = [];
      const dropped = [];
      for (const ref of scenes) {
        const meta = extractMatchTokens(ref, seriesName);
        if (!meta.tokens.length || matchesTextOrSelectors(meta, positiveTextLower, speakerSet, Array.isArray(manifestObj?.location) ? manifestObj.location : null)) {
          kept.push(ref);
        } else {
          dropped.push({ type: "scene", name: meta.display || assetRefIdentity(ref), reason: "本段未切换到该场景，自动省略" });
        }
      }
      if (kept.length) {
        boundScenes = kept;
        excludedAssets.push(...dropped);
      } else {
        boundScenes = [scenes[0]];
        for (const ref of scenes.slice(1)) {
          const meta = extractMatchTokens(ref, seriesName);
          excludedAssets.push({ type: "scene", name: meta.display || assetRefIdentity(ref), reason: "本段未点名场景，保留主场景并省略其余场景" });
        }
      }
    }
  }

  // 3. Props: reject explicitly negated props even if props.length === 1 or stale savedManifest listed them,
  // then in multi-prop episodes prune named props not mentioned positively in segment text (or savedManifest.props),
  // then apply state conflict filter using the FULL raw contextText (so "未激活/不发光" still works!)
  let candidateProps = props;
  if (!explicitProps && props.length > 0) {
    const afterNegation = [];
    for (const ref of candidateProps) {
      const meta = extractMatchTokens(ref, seriesName);
      if (isNegatedOnly(meta)) {
        excludedAssets.push({ type: "prop", name: meta.display || assetRefIdentity(ref), reason: "本段脚本明确声明画面中无该道具，已自动排除" });
      } else {
        afterNegation.push(ref);
      }
    }
    candidateProps = afterNegation;
  }
  if (!explicitProps && candidateProps.length > 1) {
    const namedCount = candidateProps.filter((r) => extractMatchTokens(r, seriesName).tokens.length > 0).length;
    if (namedCount > 0 && (Array.isArray(manifestObj?.props) || hasContext)) {
      const kept = [];
      for (const ref of candidateProps) {
        const meta = extractMatchTokens(ref, seriesName);
        if (!meta.tokens.length || matchesTextOrSelectors(meta, positiveTextLower, speakerSet, Array.isArray(manifestObj?.props) ? manifestObj.props : null)) {
          kept.push(ref);
        } else {
          excludedAssets.push({ type: "prop", name: meta.display || assetRefIdentity(ref), reason: "本段剧情未出现该道具，自动省略" });
        }
      }
      candidateProps = kept;
    }
  }
  const propStateFilter = explicitProps
    ? { filtered: candidateProps, excluded: [], mode: "none" }
    : filterPropsForContext(candidateProps, rawContext);
  const boundProps = propStateFilter.filtered;

  const toLabel = (ref) => assetDisplayName(ref, seriesName) || extractAssetEntityKey(ref, seriesName) || assetRefIdentity(ref);
  return {
    characterAssets: boundChars,
    sceneAssets: boundScenes,
    propAssets: boundProps,
    excludedProps: propStateFilter.excluded,
    excludedAssets,
    manifest: {
      cast: boundChars.map(toLabel).filter(Boolean),
      location: boundScenes.map(toLabel).filter(Boolean),
      props: boundProps.map(toLabel).filter(Boolean),
    },
  };
}

export function mergeAssetRefsWithOverride(overrideList = [], fallbackList = [], seriesName = "") {
  const overrides = Array.isArray(overrideList) ? overrideList.filter(Boolean) : [];
  const fallbacks = Array.isArray(fallbackList) ? fallbackList.filter(Boolean) : [];
  if (!overrides.length) return fallbacks;

  const dedupeList = (list) => {
    const seen = new Map();
    const out = [];
    for (const ref of list) {
      const id = assetRefIdentity(ref);
      if (id && seen.has(id)) {
        const prevIdx = seen.get(id);
        const prevRef = out[prevIdx];
        const prevHasAssetId = Boolean(prevRef && typeof prevRef === "object" && prevRef.assetId);
        const curHasAssetId = Boolean(ref && typeof ref === "object" && ref.assetId);
        const prevVer = assetRefVersionKey(prevRef);
        const curVer = assetRefVersionKey(ref);
        if ((!prevHasAssetId && curHasAssetId) || (prevHasAssetId && curHasAssetId && curVer !== null && prevVer !== null && Number(curVer) > Number(prevVer))) {
          out[prevIdx] = ref;
        }
        continue;
      }
      if (id) seen.set(id, out.length);
      out.push(ref);
    }
    return out;
  };

  if (!fallbacks.length) return dedupeList(overrides);

  const hasNamedOverride = overrides.some((ref) => Boolean(extractAssetEntityKey(ref, seriesName)));
  if (!hasNamedOverride) return dedupeList(overrides);

  const seenIds = new Map();
  const overriddenKeys = new Set();
  const out = [];
  for (const ref of dedupeList(overrides)) {
    const id = assetRefIdentity(ref);
    if (id) seenIds.set(id, out.length);
    const key = extractAssetEntityKey(ref, seriesName);
    if (key) overriddenKeys.add(key);
    out.push(ref);
  }
  for (const ref of dedupeList(fallbacks)) {
    const id = assetRefIdentity(ref);
    if (id && seenIds.has(id)) continue;
    const key = extractAssetEntityKey(ref, seriesName);
    if (key && overriddenKeys.has(key)) continue;
    if (id) seenIds.set(id, out.length);
    out.push(ref);
  }
  return out;
}

