/**
 * 故事视频（story_video v3.0.0）分片状态账本（基于 framework.store 乐观锁）。
 *
 * 借鉴短剧工坊的分片策略：
 * - story-state：轻量总览投影（seriesList、series 摘要、stories 摘要，控制在几十 KB 内）。
 * - series_<hash>：系列级档案（世界观、画风/画风锁、说书人音色、字幕/画幅默认配置、跨故事继承的定妆资产）。
 * - story_<hash>：单个故事详细档案（文案拆句、逐镜提示词与多版本 takes、缓存旁白音轨、配乐、成片记录）。
 */
import { DEFAULT_AUDIOCPP_VOICE_DESCRIPTION, DEFAULT_IMAGE_STYLE, DEFAULT_VOICE_INSTRUCT } from "./style_presets.mjs";

export const SUMMARY_KEY = "story-state";
const MAX_TAKES_PER_FRAME = 20;
const MAX_ASSET_HISTORY = 12;

const CANONICAL_RATIO_MAP = {
  "1:1": "1:1 (Square)",
  "3:4": "3:4 (Portrait Standard)",
  "4:3": "4:3 (Standard)",
  "9:16": "9:16 (Portrait Widescreen)",
  "16:9": "16:9 (Widescreen)",
};

export function normalizeRatioOption(value, fallback = "9:16 (Portrait Widescreen)") {
  const raw = String(value ?? "").trim();
  if (!raw) return fallback;
  const token = raw.split(/\s+/)[0];
  if (CANONICAL_RATIO_MAP[token]) return CANONICAL_RATIO_MAP[token];
  for (const [k, canonical] of Object.entries(CANONICAL_RATIO_MAP)) {
    if (raw.toLowerCase() === canonical.toLowerCase() || raw.startsWith(k + " ")) {
      return canonical;
    }
  }
  return raw;
}

export function normalizeMpOption(value, fallback = "1") {
  const raw = String(value ?? "").trim();
  return ["1", "2", "4"].includes(raw) ? raw : fallback;
}

export function normalizeImageProvider(value, fallback = "gpt") {
  const raw = String(value ?? "").trim().toLowerCase();
  if (raw === "gpt" || raw === "local" || raw === "auto") return raw;
  return fallback;
}

export function normalizeBool(value, fallback = false) {
  if (value === undefined || value === null || value === "") return fallback;
  if (typeof value === "boolean") return value;
  const s = String(value).trim().toLowerCase();
  if (["true", "1", "yes", "on"].includes(s)) return true;
  if (["false", "0", "no", "off"].includes(s)) return false;
  return fallback;
}

export function normalizeExportBackend(value, fallback = "ffmpeg") {
  const s = String(value ?? "").trim().toLowerCase();
  if (s === "vox" || s === "ffmpeg") return s;
  return fallback;
}

export function normalizeExportBackendFallback(value, fallback = "none") {
  const s = String(value ?? "").trim().toLowerCase();
  if (s === "none" || s === "ffmpeg") return s;
  return fallback;
}

export function normalizeVoxSpec(raw) {
  if (raw === undefined || raw === null || raw === "") return null;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    let parsed;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      const err = new Error("vox_spec 不是合法的 JSON 对象");
      err.code = "INVALID_VOX_SPEC";
      throw err;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      const err = new Error("vox_spec 必须是 JSON 对象");
      err.code = "INVALID_VOX_SPEC";
      throw err;
    }
    return parsed;
  }
  if (typeof raw === "object" && !Array.isArray(raw)) {
    return structuredClone(raw);
  }
  const err = new Error("vox_spec 必须是对象或 JSON 字符串");
  err.code = "INVALID_VOX_SPEC";
  throw err;
}

export function safeId(value, label) {
  const text = String(value ?? "").trim();
  if (!text) throw new Error(`${label}不能为空`);
  if (text.length > 48) throw new Error(`${label}最多 48 个字符`);
  if (/[\\/\x00-\x1f:*?"<>|]/.test(text) || text.includes("..") || /^\./.test(text) || /\.$/.test(text)) {
    throw new Error(`${label}里不能包含斜杠、冒号、问号、星号、竖线、引号或连续的点`);
  }
  return text;
}

export function storyKey(series, episodeNo) {
  return `${series} #${episodeNo}`;
}

export function storyLabel(series, episodeNo) {
  return `${series} 第${episodeNo}篇`;
}

function hashStoreToken(input) {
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

export function seriesStoreKey(series) {
  return "series_" + hashStoreToken(series);
}

export function narratorStoreKey(narratorId) {
  return "narrator_" + hashStoreToken(narratorId);
}
export function storyStoreKey(series, episodeNo) {
  return "story_" + hashStoreToken(series + "\0" + episodeNo);
}

export function hasStore(framework) {
  return Boolean(framework && framework.store && typeof framework.store.get === "function" && typeof framework.store.set === "function");
}

export async function loadDoc(framework, key, fallbackFactory) {
  if (!hasStore(framework)) {
    return { doc: null, value: fallbackFactory(), revision: 0 };
  }
  const doc = await framework.store.get(key);
  const value = doc && doc.value && typeof doc.value === "object"
    ? structuredClone(doc.value)
    : fallbackFactory();
  return { doc, value, revision: doc?.revision ?? 0 };
}

export function isKvConflictError(error) {
  if (!error) return false;
  const code = String(error?.code || "");
  if (code === "PACKAGE_KV_CONFLICT" || /CONFLICT/i.test(code)) return true;
  const msg = String(error?.message ?? error ?? "");
  return /CONFLICT|409|已被修改|版本冲突/i.test(msg);
}

const ASSET_PREVIEW_URL_RE = /^\/api\/v1\/(?:self\/)?assets\/([^/?#]+)\/versions\/(\d+)\/media(?:\?.*)?$/;

export function parseAssetPreviewUrl(value) {
  if (typeof value !== "string") return null;
  const m = ASSET_PREVIEW_URL_RE.exec(value.trim());
  if (!m) return null;
  const assetVersion = Number(m[2]);
  if (!Number.isInteger(assetVersion) || assetVersion <= 0) return null;
  try {
    return { assetId: decodeURIComponent(m[1]), assetVersion };
  } catch {
    return null;
  }
}

export function nextTakeId(takes = [], prefix = "take") {
  const list = Array.isArray(takes) ? takes : [];
  const re = new RegExp(`^${prefix}-(\\d+)$`);
  let maxSeen = 0;
  for (const item of list) {
    const id = String(item?.takeId || "").trim();
    const m = re.exec(id);
    if (m) {
      const n = Number(m[1]);
      if (Number.isFinite(n) && n > maxSeen) maxSeen = n;
    }
  }
  const next = Math.max(maxSeen, list.length) + 1;
  return `${prefix}-${String(next).padStart(2, "0")}`;
}

export async function updateDoc(framework, key, fallbackFactory, mutate, log) {
  if (!hasStore(framework)) {
    const value = fallbackFactory();
    const result = await mutate(value, 0);
    return { value, result };
  }
  const maxAttempts = 5;
  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    const { value, revision } = await loadDoc(framework, key, fallbackFactory);
    const result = await mutate(value, revision);
    try {
      await framework.store.set(key, value, { expectedRevision: revision });
      return { value, result };
    } catch (error) {
      const conflict = isKvConflictError(error);
      if (!conflict || attempt === maxAttempts - 1) throw error;
      log?.("warn", "故事账本写入遇到并发冲突，重读最新 revision 后重试", { key, attempt: attempt + 1 });
      const delayMs = 30 + attempt * 40 + Math.floor(Math.random() * 40);
      await new Promise((resolve) => setTimeout(resolve, delayMs));
    }
  }
  throw new Error(`故事账本写入失败：${key}`);
}

export function createEmptySummary() {
  return { schemaVersion: 3, seriesList: [], series: {}, stories: {}, narrators: {} };
}

export function createEmptyNarrator(narratorId) {
  const now = new Date().toISOString();
  return {
    narratorId,
    name: narratorId,
    description: "",
    tags: [],
    voice: "",
    voice_instruct: "",
    voice_reference: [],
    voice_reference_text: "",
    deleted: false,
    deletedAt: null,
    createdAt: now,
    updatedAt: now,
  };
}

export function summarizeNarrator(doc) {
  const refs = Array.isArray(doc?.voice_reference) ? doc.voice_reference.filter(Boolean) : [];
  const primary = refs[0] || null;
  const primaryUrl = primary
    ? (typeof primary === "string"
        ? primary
        : (primary.url || (primary.assetId && Number(primary.assetVersion) > 0
            ? `/api/v1/assets/${encodeURIComponent(primary.assetId)}/versions/${primary.assetVersion}/media`
            : "")))
    : "";
  return {
    narratorId: doc.narratorId,
    name: doc.name || doc.narratorId,
    description: doc.description || "",
    tags: Array.isArray(doc.tags) ? doc.tags : [],
    voice: doc.voice || "",
    voiceInstruct: doc.voice_instruct || "",
    voiceReferenceText: doc.voice_reference_text || "",
    hasVoiceReference: refs.length > 0,
    voiceReferenceCount: refs.length,
    voiceReferenceUrl: primaryUrl || null,
    voiceReference: primary ? structuredClone(primary) : null,
    updatedAt: doc.updatedAt || null,
  };
}
export function createEmptySeries(series) {
  return {
    series,
    series_bible: "",
    story_track: "",
    narrative_gate: "off",
    style_preset: "电影级叙事分镜",
    image_style: DEFAULT_IMAGE_STYLE,
    style_lock: "",
    style_negative: "",
    symbolic_prop_mode: false,
    ratio: "9:16 (Portrait Widescreen)",
    image_mp: "1",
    image_provider: "gpt",
    narrator_id: "",
    voice: DEFAULT_AUDIOCPP_VOICE_DESCRIPTION,
    voice_instruct: DEFAULT_VOICE_INSTRUCT,
    voice_reference: [],
    voice_reference_text: "",
    subtitle_position: "center",
    subtitle_size: "large",
    subtitle_color: "white_outline",
    bgm_mode: "none",
    bgm_prompt: "",
    bgm_volume: 0.18,
    bgm_sidechain: false,
    export_backend: "",
    export_backend_fallback: "none",
    vox_narration_pacing: null,
    motion: "cinematic",
    transition: "crossfade",
    character_prompt: "",
    character_assets: [],
    scene_assets: [],
    prop_assets: [],
    inherit_prev_frame: false,
    asset_history: {
      character_assets: {},
      scene_assets: {},
      prop_assets: {},
      voice_reference: {},
    },
    deleted: false,
    deletedAt: null,
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
  };
}

export function createEmptyStory(series, episodeNo) {
  return {
    series,
    episode_no: episodeNo,
    title: "",
    story_track: "",
    storyId: storyKey(series, episodeNo),
    narrative_gate: "",
    hook_line: "",
    twist_or_insight: "",
    takeaway: "",
    payoff_line: "",
    narrativeAudit: null,
    logicReview: null,
    story: "",
    storyLines: [],
    style_preset: "",
    image_style: "",
    style_lock: "",
    style_negative: "",
    symbolic_prop_mode: null,
    image_mp: "",
    image_provider: "",
    narrator_id: "",
    voice: "",
    voice: "",
    voice_instruct: "",
    voice_reference: [],
    voice_reference_text: "",
    subtitle_position: "",
    subtitle_size: "",
    subtitle_color: "",
    bgm_mode: "",
    bgm_prompt: "",
    bgm_volume: null,
    bgm_sidechain: null,
    export_backend: "",
    export_backend_fallback: "",
    vox_narration_pacing: null,
    vox_spec: null,
    motion: "",
    transition: "",
    character_prompt: "",
    character_assets: [],
    scene_assets: [],
    prop_assets: [],
    inherit_prev_frame: null,
    asset_history: {
      character_assets: {},
      scene_assets: {},
      prop_assets: {},
      voice_reference: {},
    },
    frames: [],
    cover: null,
    narration: null,
    bgm: null,
    finalVideo: null,
    deleted: false,
    deletedAt: null,
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
  };
}

export function toCompactAssetRef(item, fallbackName = "") {
  if (!item) return null;
  if (typeof item === "string") {
    const url = item.trim();
    if (!url) return null;
    const parsed = parseAssetPreviewUrl(url);
    return {
      ...(parsed ? { assetId: parsed.assetId, assetVersion: parsed.assetVersion } : {}),
      url,
      ...(fallbackName ? { assetName: fallbackName } : {}),
    };
  }
  if (typeof item === "object") {
    const out = {};
    if (item.assetId) out.assetId = String(item.assetId).trim();
    if (Number(item.assetVersion) > 0) out.assetVersion = Number(item.assetVersion);
    const rawUrl = (typeof item.url === "string" && item.url.trim())
      ? item.url.trim()
      : ((typeof item.previewUrl === "string" && item.previewUrl.trim()) ? item.previewUrl.trim() : "");
    if (rawUrl) out.url = rawUrl;
    if ((!out.assetId || !out.assetVersion) && rawUrl) {
      const parsed = parseAssetPreviewUrl(rawUrl);
      if (parsed) {
        if (!out.assetId) out.assetId = parsed.assetId;
        if (!out.assetVersion) out.assetVersion = parsed.assetVersion;
      }
    }
    const name = String(item.assetName || item.name || fallbackName || "").trim();
    if (name) out.assetName = name;
    if (!out.assetId && !out.url) return null;
    return out;
  }
  return null;
}

export function toRuntimeMediaRef(ref) {
  if (!ref) return null;
  if (typeof ref === "string") {
    const trimmed = ref.trim();
    if (!trimmed) return null;
    const parsed = parseAssetPreviewUrl(trimmed);
    return parsed || trimmed;
  }
  if (typeof ref === "object") {
    if (ref.assetId && Number(ref.assetVersion) > 0) {
      return { assetId: String(ref.assetId).trim(), assetVersion: Number(ref.assetVersion) };
    }
    const rawUrl = (typeof ref.url === "string" && ref.url.trim())
      ? ref.url.trim()
      : ((typeof ref.previewUrl === "string" && ref.previewUrl.trim()) ? ref.previewUrl.trim() : "");
    if (rawUrl) {
      const parsed = parseAssetPreviewUrl(rawUrl);
      return parsed || rawUrl;
    }
  }
  return null;
}

export function assetRefIdentity(ref) {
  if (!ref) return "";
  if (typeof ref === "string") return ref.trim();
  if (ref.assetId) return `${ref.assetId}@${ref.assetVersion || 1}`;
  if (ref.url) return String(ref.url).trim();
  return "";
}

export function extractAssetEntityKey(ref, fallback = "default") {
  if (ref && typeof ref === "object") {
    const name = String(ref.assetName || ref.name || "").trim();
    if (name) return name.toLowerCase();
  }
  return assetRefIdentity(ref) || fallback;
}

export function getAssetFieldFromType(rawType) {
  const t = String(rawType || "character").trim().toLowerCase();
  if (["scene", "scenes", "scene_assets", "背景", "场景"].includes(t)) return "scene_assets";
  if (["prop", "props", "prop_assets", "道具", "物件"].includes(t)) return "prop_assets";
  if (["voice", "voice_reference", "音色", "配音"].includes(t)) return "voice_reference";
  return "character_assets";
}

export function archiveAssetVersions(doc, field, refs, seriesName) {
  if (!doc.asset_history || typeof doc.asset_history !== "object") {
    doc.asset_history = { character_assets: {}, scene_assets: {}, prop_assets: {}, voice_reference: {} };
  }
  if (!doc.asset_history[field] || typeof doc.asset_history[field] !== "object") {
    doc.asset_history[field] = {};
  }
  const bucket = doc.asset_history[field];
  const now = new Date().toISOString();
  for (const ref of refs) {
    const key = extractAssetEntityKey(ref, seriesName || "asset");
    const list = Array.isArray(bucket[key]) ? bucket[key] : [];
    const nextVersion = list.length ? (list[list.length - 1].version || list.length) + 1 : 1;
    list.push({ version: nextVersion, savedAt: now, ref: structuredClone(ref) });
    bucket[key] = list.slice(-MAX_ASSET_HISTORY);
  }
}

export function mergeAssetList(existing = [], incoming = []) {
  const out = [];
  const seen = new Set();
  for (const item of [...(Array.isArray(existing) ? existing : []), ...(Array.isArray(incoming) ? incoming : [])]) {
    const compact = toCompactAssetRef(item);
    if (!compact) continue;
    const id = assetRefIdentity(compact);
    if (seen.has(id)) continue;
    seen.add(id);
    out.push(compact);
  }
  return out;
}

const ASSET_NAME_SUFFIX_RE = /(?:[·・\-—_\s]*(?:定妆参考图|场景参考图|道具参考图|参考图|设定图|设定页|道具图|定妆照|三视图|四视图))$/;
const INACTIVE_PROP_CONTEXT_RE = /未发光|未亮|熄灭|暗淡|静止|合上|关闭/;
const ACTIVE_PROP_CONTEXT_RE = /发光|爆发|点亮|激活|燃烧|开启/;
const INACTIVE_PROP_NAME_RE = /未发光|未亮|熄灭|暗淡|静止|合上|关闭/;
const ACTIVE_PROP_NAME_RE = /发光|爆发|点亮|激活|燃烧|开启/;

function normalizeAssetDisplayName(raw, seriesName = "") {
  let text = String(raw ?? "").trim();
  if (seriesName && text.startsWith(`${seriesName}-`)) {
    text = text.slice(seriesName.length + 1);
  }
  text = text.replace(ASSET_NAME_SUFFIX_RE, "").replace(/[（(][^）)]*[）)]/g, "").trim();
  return text.toLowerCase();
}

export function normalizeNameList(raw) {
  if (!raw) return [];
  if (Array.isArray(raw)) {
    return Array.from(new Set(raw.map((item) => String(item ?? "").trim()).filter(Boolean)));
  }
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return [];
    if (trimmed.startsWith("[")) {
      try {
        const parsed = JSON.parse(trimmed);
        if (Array.isArray(parsed)) {
          return Array.from(new Set(parsed.map((item) => String(item ?? "").trim()).filter(Boolean)));
        }
      } catch {
        // Fall through to delimiter splitting.
      }
    }
    return Array.from(new Set(trimmed.split(/[\n,，、;；]+/).map((item) => item.trim()).filter(Boolean)));
  }
  return [];
}

export function filterAssetsForShot(assets = [], {
  explicitNames = [],
  contextText = "",
  matchByContext = false,
  emptyExplicitMeansNone = false,
  seriesName = "",
} = {}) {
  const list = Array.isArray(assets) ? assets.filter(Boolean) : [];
  if (!list.length) return [];

  const targets = normalizeNameList(explicitNames)
    .map((name) => ({
      raw: name.toLowerCase(),
      norm: normalizeAssetDisplayName(name, seriesName),
    }))
    .filter((entry) => entry.raw);

  if (targets.length) {
    return list.filter((ref) => {
      const rawName = typeof ref === "object" ? String(ref.assetName || ref.name || "").trim() : String(ref || "").trim();
      const rawLower = rawName.toLowerCase();
      const normName = normalizeAssetDisplayName(rawName, seriesName);
      const assetId = typeof ref === "object" ? String(ref.assetId || "").trim().toLowerCase() : "";
      return targets.some((t) => {
        if (assetId && assetId === t.raw) return true;
        if (rawLower && (rawLower === t.raw || rawLower.includes(t.raw) || t.raw.includes(rawLower))) return true;
        if (normName && t.norm && (normName === t.norm || normName.includes(t.norm) || t.norm.includes(normName))) return true;
        return false;
      });
    });
  }

  if (emptyExplicitMeansNone && Array.isArray(explicitNames)) {
    return [];
  }

  if (!matchByContext) {
    return list;
  }

  const ctxLower = String(contextText || "").toLowerCase();
  if (!ctxLower.trim()) return [];

  const matched = list.filter((ref) => {
    const rawName = typeof ref === "object" ? String(ref.assetName || ref.name || "").trim() : String(ref || "").trim();
    const normName = normalizeAssetDisplayName(rawName, seriesName);
    return normName.length >= 2 && ctxLower.includes(normName);
  });

  if (matched.length <= 1) return matched;

  const propLabel = (ref) => (typeof ref === "object" ? String(ref.assetName || ref.name || "") : String(ref || ""));
  const wantsInactive = INACTIVE_PROP_CONTEXT_RE.test(ctxLower);
  const wantsActive = !wantsInactive && ACTIVE_PROP_CONTEXT_RE.test(ctxLower);
  const hasInactiveVariant = matched.some((ref) => INACTIVE_PROP_NAME_RE.test(propLabel(ref)));
  const hasActiveVariant = matched.some((ref) => ACTIVE_PROP_NAME_RE.test(propLabel(ref)) && !INACTIVE_PROP_NAME_RE.test(propLabel(ref)));

  if (wantsInactive && hasInactiveVariant && hasActiveVariant) {
    return matched.filter((ref) => {
      const name = propLabel(ref);
      const isInactive = INACTIVE_PROP_NAME_RE.test(name);
      const isActive = !isInactive && ACTIVE_PROP_NAME_RE.test(name);
      return !isActive;
    });
  }
  if (wantsActive && hasActiveVariant && hasInactiveVariant) {
    return matched.filter((ref) => !INACTIVE_PROP_NAME_RE.test(propLabel(ref)));
  }
  return matched;
}

export function resolveInheritedContext(seriesDoc, storyDoc, inputs = {}) {
  const s = seriesDoc || {};
  const e = storyDoc || {};
  const pickStr = (key, fallback = "") => {
    const iv = inputs[key];
    if (iv !== undefined && iv !== null && String(iv).trim() !== "") return String(iv).trim();
    if (e[key] !== undefined && e[key] !== null && String(e[key]).trim() !== "") return String(e[key]).trim();
    if (s[key] !== undefined && s[key] !== null && String(s[key]).trim() !== "") return String(s[key]).trim();
    return fallback;
  };
  const pickBool = (key, fallback = false) => {
    if (inputs[key] !== undefined && inputs[key] !== null && inputs[key] !== "") return normalizeBool(inputs[key], fallback);
    if (e[key] !== undefined && e[key] !== null) return Boolean(e[key]);
    if (s[key] !== undefined && s[key] !== null) return Boolean(s[key]);
    return fallback;
  };
  const pickNum = (key, fallback) => {
    const raw = inputs[key] ?? e[key] ?? s[key];
    const num = Number(raw);
    return Number.isFinite(num) ? num : fallback;
  };

  const characterAssets = mergeAssetList(s.character_assets, e.character_assets);
  const sceneAssets = mergeAssetList(s.scene_assets, e.scene_assets);
  const propAssets = mergeAssetList(s.prop_assets, e.prop_assets);
  const voiceReference = mergeAssetList(s.voice_reference, e.voice_reference);

  return {
    series_bible: pickStr("series_bible", ""),
    story_track: pickStr("story_track", ""),
    narrative_gate: pickStr("narrative_gate", "off"),
    style_preset: pickStr("style_preset", "电影级叙事分镜"),
    image_style: pickStr("image_style", DEFAULT_IMAGE_STYLE),
    style_lock: pickStr("style_lock", ""),
    style_negative: pickStr("style_negative", ""),
    symbolic_prop_mode: pickBool("symbolic_prop_mode", false),
    inherit_prev_frame: pickBool("inherit_prev_frame", false),
    ratio: normalizeRatioOption(pickStr("ratio", "9:16 (Portrait Widescreen)")),
    image_mp: normalizeMpOption(pickStr("image_mp", "1")),
    image_provider: normalizeImageProvider(pickStr("image_provider", "gpt"), "gpt"),
    narrator_id: pickStr("narrator_id", ""),
    voice: pickStr("voice", DEFAULT_AUDIOCPP_VOICE_DESCRIPTION),
    voice_instruct: pickStr("voice_instruct", DEFAULT_VOICE_INSTRUCT),
    voice_reference: voiceReference,
    voice_reference_text: pickStr("voice_reference_text", ""),
    subtitle_position: pickStr("subtitle_position", "center"),
    subtitle_size: pickStr("subtitle_size", "large"),
    subtitle_color: pickStr("subtitle_color", "white_outline"),
    auto_subtitles: pickBool("auto_subtitles", true),
    bgm_mode: pickStr("bgm_mode", "none"),
    bgm_prompt: pickStr("bgm_prompt", ""),
    bgm_volume: Math.max(0.05, Math.min(0.5, pickNum("bgm_volume", 0.18))),
    export_backend: normalizeExportBackend(pickStr("export_backend", "ffmpeg"), "ffmpeg"),
    export_backend_fallback: normalizeExportBackendFallback(pickStr("export_backend_fallback", "none"), "none"),
    bgm_sidechain: pickBool("bgm_sidechain", normalizeExportBackend(pickStr("export_backend", "ffmpeg"), "ffmpeg") === "vox"),
    vox_narration_pacing: pickBool("vox_narration_pacing", normalizeExportBackend(pickStr("export_backend", "ffmpeg"), "ffmpeg") === "vox"),
    motion: pickStr("motion", "cinematic"),
    transition: pickStr("transition", "crossfade"),
    character_prompt: pickStr("character_prompt", ""),
    character_assets: characterAssets,
    scene_assets: sceneAssets,
    prop_assets: propAssets,
  };
}

export async function resolveNarratorVoiceContext(framework, { seriesDoc = null, storyDoc = null, inputs = {}, log } = {}) {
  const inputNarratorId = inputs.narrator_id !== undefined && inputs.narrator_id !== null
    ? String(inputs.narrator_id).trim()
    : "";
  const storyNarratorId = storyDoc?.narrator_id ? String(storyDoc.narrator_id).trim() : "";
  const seriesNarratorId = seriesDoc?.narrator_id ? String(seriesDoc.narrator_id).trim() : "";
  const effectiveNarratorId = inputNarratorId || storyNarratorId || seriesNarratorId;

  let narrator = null;
  if (effectiveNarratorId) {
    const safeNarratorId = safeId(effectiveNarratorId, "说书人 ID");
    const { doc, value } = await loadDoc(framework, narratorStoreKey(safeNarratorId), () => null);
    const exists = Boolean(doc && value && !value.deleted);
    if (!exists) {
      if (inputNarratorId) {
        const err = new Error(`未找到说书人「${safeNarratorId}」，请先通过 upsert_narrator 创建或用 list_narrators 查看可用说书人。`);
        err.code = "NARRATOR_NOT_FOUND";
        throw err;
      }
      log?.("warn", "绑定的说书人不存在或已删除，已回退到默认音色配置", { narratorId: safeNarratorId });
    } else {
      narrator = value;
    }
  }

  const pickAudioRefs = (raw) => {
    if (!raw) return [];
    const list = Array.isArray(raw) ? raw : [raw];
    return list.map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  };

  const inputRefs = pickAudioRefs(inputs.voice_reference);
  const narratorRefs = narrator ? pickAudioRefs(narrator.voice_reference) : [];
  const storyRefs = pickAudioRefs(storyDoc?.voice_reference);
  const seriesRefs = pickAudioRefs(seriesDoc?.voice_reference);

  let voiceReference = [];
  if (inputRefs.length) {
    voiceReference = inputRefs;
  } else if (inputNarratorId && narratorRefs.length) {
    voiceReference = narratorRefs;
  } else if (storyRefs.length) {
    voiceReference = storyRefs;
  } else if (storyNarratorId && narratorRefs.length) {
    voiceReference = narratorRefs;
  } else if (seriesRefs.length) {
    voiceReference = seriesRefs;
  } else if (seriesNarratorId && narratorRefs.length) {
    voiceReference = narratorRefs;
  }

  const pickTieredStr = (inputVal, storyVal, seriesVal, narratorVal, fallback = "") => {
    const sInput = inputVal !== undefined && inputVal !== null ? String(inputVal).trim() : "";
    if (sInput) return sInput;
    const sNarrator = narratorVal !== undefined && narratorVal !== null ? String(narratorVal).trim() : "";
    if (inputNarratorId && sNarrator) return sNarrator;
    const sStory = storyVal !== undefined && storyVal !== null ? String(storyVal).trim() : "";
    if (sStory) return sStory;
    if (storyNarratorId && sNarrator) return sNarrator;
    const sSeries = seriesVal !== undefined && seriesVal !== null ? String(seriesVal).trim() : "";
    if (sSeries) return sSeries;
    if (seriesNarratorId && sNarrator) return sNarrator;
    return fallback;
  };

  const voiceReferenceText = pickTieredStr(
    inputs.voice_reference_text,
    storyDoc?.voice_reference_text,
    seriesDoc?.voice_reference_text,
    narrator?.voice_reference_text,
    "",
  );
  const voice = pickTieredStr(
    inputs.voice,
    storyDoc?.voice,
    seriesDoc?.voice,
    narrator?.voice,
    DEFAULT_AUDIOCPP_VOICE_DESCRIPTION,
  );
  // For voice_instruct, narrator's explicit instruct should take precedence over series's auto-filled default instruct
  const rawSeriesInstruct = seriesDoc?.voice_instruct ? String(seriesDoc.voice_instruct).trim() : "";
  const seriesCustomInstruct = rawSeriesInstruct && rawSeriesInstruct !== DEFAULT_VOICE_INSTRUCT ? rawSeriesInstruct : "";
  const voiceInstruct = pickTieredStr(
    inputs.voice_instruct,
    storyDoc?.voice_instruct,
    seriesCustomInstruct,
    narrator?.voice_instruct,
    rawSeriesInstruct || DEFAULT_VOICE_INSTRUCT,
  );

  return {
    narratorId: narrator?.narratorId || "",
    narrator,
    voiceReference,
    voiceReferenceText,
    voice,
    voiceInstruct,
  };
}

export async function syncNarratorSummary(framework, narratorDoc, log) {
  if (!hasStore(framework)) return;
  await updateDoc(framework, SUMMARY_KEY, createEmptySummary, (summary) => {
    if (!summary.narrators || typeof summary.narrators !== "object") summary.narrators = {};
    if (narratorDoc.deleted) {
      delete summary.narrators[narratorDoc.narratorId];
      return;
    }
    summary.narrators[narratorDoc.narratorId] = summarizeNarrator(narratorDoc);
  }, log);
}

export function appendFrameTake(frame, take) {
  const takes = Array.isArray(frame.takes) ? [...frame.takes] : [];
  takes.push(take);
  frame.takes = takes.slice(-MAX_TAKES_PER_FRAME);
  frame.selectedTakeId = take.takeId;
  frame.updatedAt = take.createdAt || new Date().toISOString();
}

export function getSelectedFrameImage(frame) {
  if (!frame || !Array.isArray(frame.takes) || !frame.takes.length) return null;
  const hit = frame.selectedTakeId
    ? frame.takes.find((t) => t.takeId === frame.selectedTakeId)
    : null;
  return (hit || frame.takes[frame.takes.length - 1])?.image || null;
}
export function appendCoverTake(doc, take, customPrompt = "") {
  const current = doc.cover && typeof doc.cover === "object" ? doc.cover : { selectedTakeId: null, prompt: "", ratio: "", takes: [] };
  const takes = Array.isArray(current.takes) ? [...current.takes] : [];
  takes.push(take);
  doc.cover = {
    selectedTakeId: take.takeId,
    prompt: customPrompt || current.prompt || "",
    ratio: take.ratio || current.ratio || "",
    takes: takes.slice(-MAX_TAKES_PER_FRAME),
    updatedAt: take.createdAt || new Date().toISOString(),
  };
}

export function getSelectedCoverImage(doc) {
  const cover = doc?.cover;
  if (!cover || !Array.isArray(cover.takes) || !cover.takes.length) return null;
  const hit = cover.selectedTakeId
    ? cover.takes.find((t) => t.takeId === cover.selectedTakeId)
    : null;
  return (hit || cover.takes[cover.takes.length - 1])?.image || null;
}


export async function syncSeriesSummary(framework, seriesDoc, log) {
  if (!hasStore(framework)) return;
  await updateDoc(framework, SUMMARY_KEY, createEmptySummary, (summary) => {
    if (!summary.series || typeof summary.series !== "object") summary.series = {};
    if (!Array.isArray(summary.seriesList)) summary.seriesList = [];
    if (seriesDoc.deleted) {
      delete summary.series[seriesDoc.series];
      summary.seriesList = summary.seriesList.filter((name) => name !== seriesDoc.series);
      return;
    }
    if (!summary.seriesList.includes(seriesDoc.series)) {
      summary.seriesList.push(seriesDoc.series);
    }
    summary.series[seriesDoc.series] = {
      series: seriesDoc.series,
      story_track: seriesDoc.story_track || "",
      narrative_gate: seriesDoc.narrative_gate || "off",
      style_preset: seriesDoc.style_preset,
      image_style: seriesDoc.image_style,
      ratio: seriesDoc.ratio,
      image_provider: normalizeImageProvider(seriesDoc.image_provider, "gpt"),
      narrator_id: seriesDoc.narrator_id || "",
      voice: seriesDoc.voice,
      symbolic_prop_mode: Boolean(seriesDoc.symbolic_prop_mode),
      inherit_prev_frame: Boolean(seriesDoc.inherit_prev_frame),
      characterAssetCount: Array.isArray(seriesDoc.character_assets) ? seriesDoc.character_assets.length : 0,
      sceneAssetCount: Array.isArray(seriesDoc.scene_assets) ? seriesDoc.scene_assets.length : 0,
      propAssetCount: Array.isArray(seriesDoc.prop_assets) ? seriesDoc.prop_assets.length : 0,
      updatedAt: seriesDoc.updatedAt,
    };
  }, log);
}

export async function syncStorySummary(framework, storyDoc, log) {
  if (!hasStore(framework)) return;
  const key = storyKey(storyDoc.series, storyDoc.episode_no);
  await updateDoc(framework, SUMMARY_KEY, createEmptySummary, (summary) => {
    if (!summary.stories || typeof summary.stories !== "object") summary.stories = {};
    if (storyDoc.deleted) {
      delete summary.stories[key];
      return;
    }
    const frames = Array.isArray(storyDoc.frames) ? storyDoc.frames : [];
    const completedFrames = frames.filter((f) => Boolean(getSelectedFrameImage(f))).length;
    summary.stories[key] = {
      storyId: key,
      series: storyDoc.series,
      episode_no: storyDoc.episode_no,
      title: storyDoc.title || storyLabel(storyDoc.series, storyDoc.episode_no),
      storyTrack: storyDoc.story_track || storyDoc.narrativeAudit?.track?.id || "",
      narrativeScore: storyDoc.narrativeAudit?.score ?? null,
      narrativeGrade: storyDoc.narrativeAudit?.grade ?? null,
      narrativePassed: storyDoc.narrativeAudit?.passed ?? null,
      completedFrames,
      hasCover: Boolean(getSelectedCoverImage(storyDoc)),
      coverUrl: getSelectedCoverImage(storyDoc) || null,
      coverTakeCount: Array.isArray(storyDoc.cover?.takes) ? storyDoc.cover.takes.length : 0,
      coverSelectedTakeId: storyDoc.cover?.selectedTakeId || null,
      narratorId: storyDoc.narrator_id || storyDoc.narration?.narratorId || "",
      hasNarration: Boolean(storyDoc.narration?.audio),
      hasBgm: Boolean(storyDoc.bgm?.audio),
      hasFinalVideo: Boolean(storyDoc.finalVideo?.url),
      finalVideoUrl: storyDoc.finalVideo?.url || null,
      exportBackend: storyDoc.finalVideo?.exportBackend || null,
      duration: storyDoc.finalVideo?.duration || null,
      frames: frames.map((f) => ({
        frameId: f.frameId,
        selectedTakeId: f.selectedTakeId || null,
        takeCount: Array.isArray(f.takes) ? f.takes.length : 0,
        hasImage: Boolean(getSelectedFrameImage(f)),
      })),
      updatedAt: storyDoc.updatedAt,
    };
  }, log);
}
