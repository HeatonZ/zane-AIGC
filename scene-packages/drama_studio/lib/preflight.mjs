/**
 * Agent-first 静态前置校验与结构化自愈提示（Fail-Fast before GPU burn）。
 *
 * 在触发本地 Tela / 视频模型前拦截非法参数、缺失资产或越界约束，
 * 返回带 error_code / reason / fix_hint / suggested_inputs 的结构化错误，
 * 让 Agent 一次修正参数而不空跑浪费算力。
 */
import { CANONICAL_RATIO_MAP, assetRefIdentity, extractAssetEntityKey } from "./state.mjs";
import { MAX_SPEAKERS_PER_SEGMENT } from "./format_standards.mjs";

const SUPPORTED_PREV_FRAME_MODES = new Set(["reference", "first_frame", "keyframe"]);
const CANONICAL_RATIO_VALUES = new Set(Object.values(CANONICAL_RATIO_MAP));

export class PreflightError extends Error {
  constructor(code, reason, { fixHint = "", suggestedInputs = null, suggestedAssets = null } = {}) {
    const suffix = fixHint ? `｜修复建议：${fixHint}` : "";
    super(`[PREFLIGHT:${code}] ${reason}${suffix}`);
    this.name = "PreflightError";
    this.code = code;
    this.reason = reason;
    this.fixHint = fixHint;
    this.suggestedInputs = suggestedInputs;
    this.suggestedAssets = suggestedAssets;
    this.preflight = {
      code,
      reason,
      fix_hint: fixHint,
      ...(suggestedInputs ? { suggested_inputs: suggestedInputs } : {}),
      ...(suggestedAssets?.length ? { suggested_assets: suggestedAssets } : {}),
    };
  }
}

export function isSupportedRatio(value) {
  const raw = String(value ?? "").trim();
  if (!raw) return false;
  if (CANONICAL_RATIO_VALUES.has(raw)) return true;
  const token = raw.split(/\s+/)[0];
  return Object.prototype.hasOwnProperty.call(CANONICAL_RATIO_MAP, token);
}

export function parseSelectorList(raw) {
  if (raw == null || raw === "") return [];
  if (Array.isArray(raw)) {
    return raw.map((item) => String(item ?? "").trim()).filter(Boolean);
  }
  const text = String(raw).trim();
  if (!text) return [];
  if (text.startsWith("[")) {
    try {
      const parsed = JSON.parse(text);
      if (Array.isArray(parsed)) {
        return parsed.map((item) => String(item ?? "").trim()).filter(Boolean);
      }
    } catch {
      // fall through to delimiter split
    }
  }
  return text.split(/[,，、;\n]+/).map((item) => item.trim()).filter(Boolean);
}

function assetMatchesSelector(ref, selector, seriesName) {
  const rawSel = String(selector ?? "").trim();
  if (!rawSel) return false;
  const selLower = rawSel.toLowerCase();
  if (ref && typeof ref === "object") {
    if (ref.entityId && String(ref.entityId).trim().toLowerCase() === selLower) return true;
    if (ref.assetId && String(ref.assetId).trim().toLowerCase() === selLower) return true;
    const rawName = String(ref.assetName || ref.name || "").trim().toLowerCase();
    if (rawName && (rawName === selLower || rawName.includes(selLower))) return true;
  }
  const key = extractAssetEntityKey(ref, seriesName);
  const baseKey = key.includes("::") ? key.split("::")[0] : key;
  const selKey = extractAssetEntityKey({ assetName: rawSel }, seriesName);
  if (key && (key === selLower || baseKey === selLower || key === selKey || (selKey && baseKey === selKey))) {
    return true;
  }
  return assetRefIdentity(ref).toLowerCase() === selLower;
}

export function resolveSelectedAssets(assetList, selectors, { fieldLabel, inputKey, seriesName = "" } = {}) {
  const list = Array.isArray(assetList) ? assetList.filter(Boolean) : [];
  if (Array.isArray(selectors) && selectors.length === 0) {
    return { filtered: [], applied: true, matchedSelectors: [] };
  }
  const wanted = parseSelectorList(selectors);
  if (!wanted.length) {
    return { filtered: list, applied: false, matchedSelectors: [] };
  }
  const available = list.map((ref, idx) => {
    const id = (typeof ref === "object" && (ref.entityId || ref.assetId)) || `idx_${idx + 1}`;
    const name = (typeof ref === "object" && (ref.assetName || ref.name)) || extractAssetEntityKey(ref, seriesName) || id;
    return `${id}(${name})`;
  });
  const selected = [];
  const seen = new Set();
  const missing = [];
  for (const sel of wanted) {
    const match = list.find((ref) => assetMatchesSelector(ref, sel, seriesName));
    if (!match) {
      missing.push(sel);
      continue;
    }
    const id = assetRefIdentity(match);
    if (!seen.has(id)) {
      seen.add(id);
      selected.push(match);
    }
  }
  if (missing.length) {
    const missingBaseKeys = missing.map((sel) => {
      const k = extractAssetEntityKey({ assetName: sel }, seriesName);
      return { selector: sel, baseKey: k.includes("::") ? k.split("::")[0] : k };
    });
    const ranked = list.map((ref, idx) => {
      const id = (typeof ref === "object" && (ref.entityId || ref.assetId)) || `idx_${idx + 1}`;
      const key = extractAssetEntityKey(ref, seriesName);
      const baseKey = key.includes("::") ? key.split("::")[0] : key;
      const name = (typeof ref === "object" && (ref.assetName || ref.name)) || key || id;
      const hit = baseKey ? missingBaseKeys.find((m) => m.baseKey && m.baseKey === baseKey) : null;
      return { ref, id, name, baseKey, matchedSelector: hit?.selector || null, score: hit ? 1 : 0, idx };
    }).sort((a, b) => (b.score - a.score) || (a.idx - b.idx));
    const suggestedAssets = ranked
      .filter((item) => item.score > 0 || ranked.every((r) => r.score === 0))
      .slice(0, 3)
      .map((item) => ({
        id: item.id,
        name: item.name,
        baseKey: item.baseKey,
        ...(item.matchedSelector ? { matchedSelector: item.matchedSelector } : {}),
      }));
    const suggestedIds = ranked.slice(0, 2).map((item) => (
      typeof item.ref === "object" ? (item.ref.entityId || item.ref.assetId || item.ref.assetName) : item.ref
    ));
    const availText = available.length ? available.join("、") : "当前剧集/分集尚未录入此类资产";
    throw new PreflightError(
      "UNKNOWN_ASSET_REF",
      `${fieldLabel || inputKey} 中找不到以下资产标识：${missing.join("、")}`,
      {
        fixHint: available.length
          ? `请改用已登记的资产 ID 或名称（可选：${availText}），或先调用 manage_assets(asset_op='list') 查看资产库。`
          : (inputKey === "props"
            ? "请先调用 design_visual_assets(asset_scope='仅核心道具', target_props=[...]) 生成道具参考图，或调用 manage_assets(asset_op='upsert', asset_type='prop') 录入，或直接传 prop_assets / 移除 props 参数。"
            : `请先调用 design_visual_assets 或 manage_assets(asset_op='upsert') 录入${fieldLabel || "对应资产"}，或移除 ${inputKey} 参数。`),
        suggestedInputs: available.length ? { [inputKey || "cast"]: suggestedIds } : null,
        suggestedAssets: available.length ? suggestedAssets : null,
      },
    );
  }
  return { filtered: selected, applied: true, matchedSelectors: wanted };
}

export function validateSegmentPreflight({
  inputs = {},
  effectiveRatio,
  effectiveMp,
  formatPreset,
  brief,
  explicitDialogueSpeakers = [],
} = {}) {
  if (inputs.shots !== undefined && inputs.shots !== null && inputs.shots !== "") {
    throw new PreflightError(
      "UNSUPPORTED_SHOTS_INPUT",
      "Tela 不支持 shots/storyboard；请用 brief 提交每段剧情描述",
      {
        fixHint: "请移除 shots 参数，改用 brief 描述本段镜头动作或传 beats 有序节拍数组。",
        suggestedInputs: { brief: "描述本段镜头动作、情绪与对白" },
      },
    );
  }

  if (!brief || !String(brief).trim()) {
    throw new PreflightError(
      "MISSING_BRIEF",
      "请填写这一段要拍什么的剧情描述（brief）或有序节拍列表（beats）",
      {
        fixHint: "请先运行 generate_storyboard 派生本段剧情，或在 produce_segment 中直接传入 brief 或 beats。",
      },
    );
  }

  if (effectiveRatio && !isSupportedRatio(effectiveRatio)) {
    const validTokens = Object.keys(CANONICAL_RATIO_MAP).join(" / ");
    throw new PreflightError(
      "INVALID_RATIO",
      `不支持的画幅参数：${effectiveRatio}`,
      {
        fixHint: `请使用标准画幅（${validTokens}），3D 漫剧竖屏默认推荐 9:16 (Portrait Widescreen)。`,
        suggestedInputs: { ratio: formatPreset?.defaultRatio || "9:16 (Portrait Widescreen)" },
      },
    );
  }

  if (effectiveMp !== undefined && effectiveMp !== null && effectiveMp !== "") {
    const mpNum = Number(effectiveMp);
    if (!Number.isFinite(mpNum) || mpNum < 0.25 || mpNum > 2.5) {
      throw new PreflightError(
        "INVALID_MP",
        `无效的分辨率像素量（mp=${effectiveMp}），必须在 0.25–2.5 之间`,
        {
          fixHint: "本地 Tela / H3 推荐保持 mp='0.98'（供下游超分至 1080p）。",
          suggestedInputs: { mp: "0.98" },
        },
      );
    }
  }

  if (inputs.target_seconds !== undefined && inputs.target_seconds !== null && inputs.target_seconds !== "") {
    const sec = Number(inputs.target_seconds);
    if (!Number.isFinite(sec) || sec < 1 || sec > 30) {
      const rec = formatPreset?.recommendedSegmentSeconds || 12;
      throw new PreflightError(
        "INVALID_TARGET_SECONDS",
        `单段目标时长 target_seconds=${inputs.target_seconds} 超出视频场景可生成范围（1–30 秒）`,
        {
          fixHint: `请将 target_seconds 调整为 1–30 之间（当前体裁推荐 ${rec} 秒）。`,
          suggestedInputs: { target_seconds: rec },
        },
      );
    }
  }

  if (inputs.prev_frame_mode !== undefined && inputs.prev_frame_mode !== null && String(inputs.prev_frame_mode).trim() !== "") {
    const mode = String(inputs.prev_frame_mode).trim().toLowerCase();
    if (!SUPPORTED_PREV_FRAME_MODES.has(mode)) {
      throw new PreflightError(
        "INVALID_PREV_FRAME_MODE",
        `不支持的衔接模式 prev_frame_mode=${inputs.prev_frame_mode}`,
        {
          fixHint: "prev_frame_mode 仅支持 reference / first_frame / keyframe。",
          suggestedInputs: { prev_frame_mode: "reference" },
        },
      );
    }
  }

  if (Array.isArray(explicitDialogueSpeakers) && explicitDialogueSpeakers.length > MAX_SPEAKERS_PER_SEGMENT) {
    throw new PreflightError(
      "TOO_MANY_SPEAKERS",
      `单段显式台词包含 ${explicitDialogueSpeakers.length} 名说话人（${explicitDialogueSpeakers.join("、")}），超出单段最多 ${MAX_SPEAKERS_PER_SEGMENT} 名说话人/声音的稳定上限`,
      {
        fixHint: `请拆分为两个连续分段，或精简本段台词至最多 ${MAX_SPEAKERS_PER_SEGMENT} 名说话人/声音，避免音色与口型错位。`,
      },
    );
  }
}
