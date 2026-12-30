import { formatCharacterModelingBlock, resolveFormatPreset } from "../format_standards.mjs";
import { runBoundScene, saveMediaAsset } from "../sdk.mjs";
import {
  archiveAssetVersions,
  assetRefIdentity,
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  extractAssetEntityKey,
  loadDoc,
  mergeAssetRefsWithOverride,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  syncSeriesSummary,
  syncSummary,
  toCompactAssetRef,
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
      if (!prevHasAssetId && curHasAssetId) {
        out[prevIdx] = ref;
      }
      continue;
    }
    if (key) seen.set(key, out.length);
    out.push(ref);
  }
  return out;
}

function syncEpisodeCharacterVoices(epChars = [], updatedRefs = [], seriesName = "") {
  if (!Array.isArray(epChars) || !epChars.length || !Array.isArray(updatedRefs) || !updatedRefs.length) {
    return { nextList: epChars, changed: false };
  }
  const byIdentity = new Map();
  const byEntityId = new Map();
  const byEntityKey = new Map();
  for (const ref of updatedRefs) {
    if (!ref || typeof ref !== "object" || !ref.voiceRef) continue;
    const id = assetRefIdentity(ref);
    if (id && !byIdentity.has(id)) byIdentity.set(id, ref);
    if (ref.entityId && !byEntityId.has(ref.entityId)) byEntityId.set(ref.entityId, ref);
    const entityKey = extractAssetEntityKey(ref, seriesName);
    if (entityKey && !byEntityKey.has(entityKey)) byEntityKey.set(entityKey, ref);
  }
  let changed = false;
  const nextList = epChars.map((item) => {
    if (!item || typeof item !== "object") return item;
    const id = assetRefIdentity(item);
    const entityKey = extractAssetEntityKey(item, seriesName);
    const matched = (id && byIdentity.get(id))
      || (item.entityId && byEntityId.get(item.entityId))
      || (entityKey && byEntityKey.get(entityKey))
      || null;
    if (!matched?.voiceRef) return item;
    const nextVoiceRef = matched.voiceRef;
    const nextVoiceNote = matched.voiceNote;
    const nextVoiceSampleText = matched.voiceSampleText;
    const sameRef = JSON.stringify(item.voiceRef ?? null) === JSON.stringify(nextVoiceRef ?? null);
    const sameNote = (item.voiceNote ?? undefined) === (nextVoiceNote ?? undefined);
    const sameSampleText = (item.voiceSampleText ?? undefined) === (nextVoiceSampleText ?? undefined);
    if (sameRef && sameNote && sameSampleText) return item;
    changed = true;
    return toCompactAssetRef(item, item.assetName || "", {
      field: "character_assets",
      seriesName,
      voiceRef: nextVoiceRef,
      voiceNote: nextVoiceNote ?? "",
      ...(nextVoiceSampleText !== undefined ? { voiceSampleText: nextVoiceSampleText } : {}),
    }) || item;
  });
  return { nextList: changed ? dedupeAssetRefs(nextList) : epChars, changed };
}

function isPropOnlyScope(rawScope) {
  const text = String(rawScope || "").trim();
  if (!text) return false;
  return text.includes("道具") && !text.includes("角色") && !text.includes("场景");
}

function isVoiceOnlyScope(rawScope) {
  const text = String(rawScope || "").trim();
  if (!text) return false;
  return (text.includes("音色") || text.includes("声音")) && !text.includes("场景") && !text.includes("道具");
}

function normalizeVoiceDescriptions(raw) {
  if (!raw) return {};
  let obj = raw;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return {};
    try {
      obj = JSON.parse(trimmed);
    } catch {
      return {};
    }
  }
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) return {};
  const out = {};
  for (const [k, v] of Object.entries(obj)) {
    const key = normalizeCharacterMatchKey(k);
    if (!key) continue;
    if (typeof v === "string" && v.trim()) {
      out[key] = { description: v.trim(), text: "" };
    } else if (v && typeof v === "object") {
      const description = String(v.description || v.voice_description || v.desc || v.note || "").trim();
      const text = String(v.text || v.sample_text || v.line || "").trim();
      if (description || text) out[key] = { description, text };
    }
  }
  return out;
}

const CHARACTER_ASSET_SUFFIX_RE = /(?:[·・\-—_]\s*(?:定妆四视图设定页|四视图设定页|三视图设定页|定妆三视图设定页|定妆设定页|定妆四视图|定妆三视图|四视图|三视图|定妆照|设定页|设定图|母图))$/;

function stripCharacterAssetSuffix(raw) {
  return String(raw || "").trim().replace(CHARACTER_ASSET_SUFFIX_RE, "").trim();
}

function extractCharacterDisplayName(ref, series = "") {
  let raw = typeof ref === "object"
    ? String(ref.assetName || ref.name || ref.label || "").trim()
    : String(ref || "").trim();
  if (series && raw.startsWith(`${series}-`)) raw = raw.slice(series.length + 1);
  return stripCharacterAssetSuffix(raw) || raw;
}

function extractPureCharacterName(raw) {
  return stripCharacterAssetSuffix(raw).replace(/[（(][^）)]*[）)]/g, "").trim();
}

const VISUAL_ONLY_SPEC_RE = /【全局美术规范】|PBR|SSS通透|虚幻5|追光级|单排四格|四视图|三视图|无缝影棚底|后续分镜引用|镜头编号|调色统一|光源：|主光、|侧逆光|发丝与布料微动态|纸帛纤维|织物纤维/;
const DIALOGUE_NON_SPEECH_RE = /[】\[\]【｜|]|^(?:[一二三四五六七八九十\d]+岁|核心外观|外貌|外观|身份|人设|生父|反派|同龄)|头身比|官袍|锦袍|比甲|发髻|山羊须|滚边|袖口|粗麻|布袍|发饰|高髻|薄唇|玉带|银钗/;
const ELDER_ROLE_RE = /族老|长老|老者|老翁|老汉|老太|老妇|祖父|祖母|年迈|苍老|白发老/;

function sanitizeVoiceContextSnippet(raw) {
  let text = String(raw || "").trim();
  if (!text) return "";
  text = text.replace(/后续分镜引用[：:][\s\S]*$/u, "").trim();
  text = text.replace(/^[A-Za-z]\d+\s*[｜|]\s*character\s*[｜|]\s*/i, "").trim();
  text = text.replace(/[，,；;、。]+$/u, "").trim();
  return text.slice(0, 120);
}

function extractContextLineForCharacter(charName, sources = []) {
  const cleanName = extractPureCharacterName(charName);
  if (!cleanName) return "";
  const escaped = cleanName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const anchoredColonRe = new RegExp(`(?:^|[。；;\\n\\s])(${escaped}\\s*(?:[（(][^）)]{0,24}[）)])?\\s*[：:][^。；;\\n]{4,140})`);
  const anchoredParenRe = new RegExp(`${escaped}\\s*[（(]([^）)]{2,120})[）)]`);

  let fallbackLine = "";
  for (const src of sources) {
    if (!src) continue;
    const text = String(src);
    const colonMatch = text.match(anchoredColonRe);
    if (colonMatch?.[1]) {
      const candidate = sanitizeVoiceContextSnippet(colonMatch[1]);
      if (candidate && !VISUAL_ONLY_SPEC_RE.test(candidate)) return candidate;
    }
    const parenMatch = text.match(anchoredParenRe);
    if (parenMatch?.[1]) {
      const candidate = sanitizeVoiceContextSnippet(`${cleanName}（${parenMatch[1]}）`);
      if (candidate && !VISUAL_ONLY_SPEC_RE.test(candidate)) return candidate;
    }
    for (const rawLine of text.split(/\r?\n+/)) {
      const line = sanitizeVoiceContextSnippet(rawLine);
      if (line.length >= 6 && line.includes(cleanName) && !VISUAL_ONLY_SPEC_RE.test(line)) {
        if (!fallbackLine) fallbackLine = line;
      }
    }
  }
  return fallbackLine;
}

function extractSampleLineForCharacter(charName, script = "") {
  const cleanName = extractPureCharacterName(charName);
  const continuation = "这件事没有回头路，现在轮到你把话说清楚。";
  if (cleanName && script) {
    const escaped = cleanName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const candidates = [];
    const seen = new Set();
    const pushCandidate = (raw) => {
      const cand = String(raw || "").trim().replace(/^[「“"]+|[」”"]+$/g, "").trim();
      if (!cand || seen.has(cand)) return;
      if (!/[\u4e00-\u9fff]/.test(cand) || DIALOGUE_NON_SPEECH_RE.test(cand)) return;
      seen.add(cand);
      candidates.push(cand);
    };
    const quotedRe = new RegExp(`${escaped}[^\\n「“"]{0,16}[：:]\\s*[「“"]([^」”"\\n]{4,60})[」”"]`, "g");
    for (const m of String(script).matchAll(quotedRe)) pushCandidate(m?.[1]);
    const plainRe = new RegExp(`(?:^|\\n)\\s*${escaped}[^\\n]{0,12}[：:]\\s*([^\\n]{4,50})`, "g");
    for (const m of String(script).matchAll(plainRe)) pushCandidate(m?.[1]);

    if (candidates.length) {
      let combined = "";
      for (let i = 0; i < Math.min(3, candidates.length); i += 1) {
        const piece = candidates[i];
        const sep = combined && !/[。！？!?…]$/.test(combined) ? "。" : "";
        const next = combined ? `${combined}${sep}${piece}` : piece;
        if (next.length > 75 && combined.length >= 24) break;
        combined = next;
        if (combined.length >= 28) break;
      }
      if (combined.length < 24) {
        const sep = !/[。！？!?…]$/.test(combined) ? "。" : "";
        combined = `${combined}${sep}${continuation}`;
      }
      return combined.slice(0, 80);
    }
  }
  return `我是${cleanName || stripCharacterAssetSuffix(charName)}，这件事从一开始就不简单，先把话说清楚，后面的账我们慢慢算。`.slice(0, 80);
}

const CHILD_AGE_RE = /(?<![0-9一二三四五六七八九十百千万两零])(10|[1-9]|[一二三四五六七八九十])\s*岁|奶团|奶娃|幼童|女童|男童|小女孩|小男孩|萝莉/;
const FEMALE_CHILD_RE = /女童|小女孩|女孩|小公主|小姑娘|萝莉|奶团/;
const MALE_CHILD_RE = /男童|小男孩|男孩|小公子|小少爷/;

function buildCharacterVoicePlan({ charName, record, visualBible, script, bible, voiceMap }) {
  const pureName = extractPureCharacterName(charName) || stripCharacterAssetSuffix(charName) || charName;
  const key = normalizeCharacterMatchKey(charName);
  const override = voiceMap[key] || Object.entries(voiceMap).find(([k]) => key.includes(k) || k.includes(key))?.[1] || null;
  const recordVoiceDesc = String(record?.voice_description || "").trim();
  const recordDesc = String(record?.description || "").trim();
  const recordPrompt = String(record?.prompt || "").trim();
  const safePrompt = recordPrompt && !VISUAL_ONLY_SPEC_RE.test(recordPrompt) ? recordPrompt : "";
  const metaDesc = [recordVoiceDesc, recordDesc, safePrompt].filter(Boolean).join(" ").trim();
  const ctxLine = extractContextLineForCharacter(charName, [recordVoiceDesc, recordDesc, bible, script, visualBible, safePrompt]);
  const escapedPure = pureName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const ctxDefinesSubject = Boolean(
    ctxLine && escapedPure && new RegExp(`^${escapedPure}\\s*(?:[（(][^）)]*[）)])?(?:$|[：:，,\\s])`).test(ctxLine),
  );
  const primaryProbe = `${charName} ${metaDesc}`;
  const ageProbe = CHILD_AGE_RE.test(primaryProbe) ? primaryProbe : (ctxDefinesSubject ? `${primaryProbe} ${ctxLine}` : primaryProbe);
  const childMatch = ageProbe.match(CHILD_AGE_RE);
  const isChild = Boolean(childMatch);
  let hasFemaleChild = FEMALE_CHILD_RE.test(ageProbe);
  let hasMaleChild = MALE_CHILD_RE.test(ageProbe);
  if (isChild && !hasFemaleChild && !hasMaleChild && ctxDefinesSubject && ctxLine) {
    hasFemaleChild = FEMALE_CHILD_RE.test(ctxLine);
    hasMaleChild = MALE_CHILD_RE.test(ctxLine);
  }
  const isMaleChild = isChild && hasMaleChild && !hasFemaleChild;
  const ageLabel = childMatch?.[1] ? `${childMatch[1]}岁` : "幼龄";
  const isElder = !isChild && ELDER_ROLE_RE.test(`${pureName} ${ctxLine}`);

  const defaultChildDesc = isMaleChild
    ? `贴合角色「${pureName}」的${ageLabel}小男孩稚嫩清脆男童童声，音调清亮灵动，吐字清晰，纯净干声无背景音。`
    : `贴合角色「${pureName}」的${ageLabel}小女孩软糯清脆稚嫩女童童声，音调清亮偏高、奶气灵动，吐字清晰，纯净干声无背景音。`;

  const voiceDescription = override?.description
    || (isChild
      ? defaultChildDesc
      : (ctxLine
        ? `贴合角色「${pureName}」人设的自然中文角色声线：${ctxLine}。吐字清晰自然，贴合年龄与性格，纯净干声无背景音。`
        : (isElder
          ? `贴合角色「${pureName}」的苍老沉稳长者中文声线，音色浑厚低沉，吐字清晰，纯净干声无背景音。`
          : `贴合角色「${pureName}」的自然中文角色声线，吐字清晰，情绪自然克制，纯净干声无背景音。`)));
  const sampleText = override?.text || extractSampleLineForCharacter(charName, script);
  const useChildInstruct = override?.description ? CHILD_AGE_RE.test(override.description) : isChild;
  const instruct = useChildInstruct
    ? "用稚嫩清脆的幼童童声自然清晰说话，贴合幼龄角色，纯净干声，无背景音"
    : "自然清晰地说话，贴合角色年龄与性格，纯净干声，无背景音";
  return {
    voice_description: voiceDescription.slice(0, 220),
    text: sampleText.slice(0, 80),
    instruct,
  };
}

async function ensureCharacterVoices({
  framework,
  series,
  characterRefs = [],
  existingCharacterRefs = [],
  generatedRecords = [],
  visualBible = "",
  script = "",
  bible = "",
  voiceDescriptions = null,
  regenerateVoices = false,
  log,
}) {
  if (!characterRefs.length) {
    return { characterRefs, characterVoices: [], voiceWarnings: [] };
  }
  const voiceMap = normalizeVoiceDescriptions(voiceDescriptions);
  const existingByKey = new Map();
  for (const ref of existingCharacterRefs) {
    if (!ref || typeof ref !== "object" || !ref.voiceRef) continue;
    const key = normalizeCharacterMatchKey(ref.assetName || ref.name || "", series);
    if (key && !existingByKey.has(key)) existingByKey.set(key, ref);
  }
  const recordByKey = new Map();
  for (const rec of generatedRecords) {
    if (!rec || rec.asset_type !== "character") continue;
    const key = normalizeCharacterMatchKey(rec.name || "", series);
    if (key && !recordByKey.has(key)) recordByKey.set(key, rec);
  }

  const updatedRefs = [];
  const characterVoices = [];
  const voiceWarnings = [];
  const generatedCacheByKey = new Map();

  for (const ref of characterRefs) {
    const displayName = extractCharacterDisplayName(ref, series);
    const key = normalizeCharacterMatchKey(displayName, series);
    const prevBound = (!regenerateVoices && ref && typeof ref === "object" && ref.voiceRef)
      ? ref
      : (!regenerateVoices && key ? existingByKey.get(key) : null);

    if (prevBound?.voiceRef) {
      const boundRef = toCompactAssetRef(ref, typeof ref === "object" ? (ref.assetName || "") : `${series}-${displayName}`, {
        field: "character_assets",
        seriesName: series,
        voiceRef: prevBound.voiceRef,
        ...(prevBound.voiceNote ? { voiceNote: prevBound.voiceNote } : {}),
        ...(prevBound.voiceSampleText ? { voiceSampleText: prevBound.voiceSampleText } : {}),
      }) || ref;
      updatedRefs.push(boundRef);
      characterVoices.push({
        character: displayName,
        voiceRef: prevBound.voiceRef,
        voiceNote: prevBound.voiceNote || "",
        ...(prevBound.voiceSampleText ? { sampleText: prevBound.voiceSampleText } : {}),
        reused: true,
      });
      continue;
    }

    if (key && generatedCacheByKey.has(key)) {
      const cached = generatedCacheByKey.get(key);
      const boundRef = toCompactAssetRef(ref, typeof ref === "object" ? (ref.assetName || "") : `${series}-${displayName}`, {
        field: "character_assets",
        seriesName: series,
        voiceRef: cached.voiceRef,
        voiceNote: cached.voiceNote,
        ...(cached.sampleText ? { voiceSampleText: cached.sampleText } : {}),
      }) || ref;
      updatedRefs.push(boundRef);
      characterVoices.push({ character: displayName, ...cached, reused: true });
      continue;
    }

    const plan = buildCharacterVoicePlan({
      charName: displayName,
      record: key ? recordByKey.get(key) : null,
      visualBible,
      script,
      bible,
      voiceMap,
    });
    try {
      log?.("info", "开始为角色生成锁定音色参考", { series, character: displayName });
      const voiceRes = await runBoundScene(framework, {
        scene: "voice",
        title: `${series}-${displayName} 角色音色参考`,
        inputValues: {
          mode: "voice_design",
          text: plan.text,
          voice_description: plan.voice_description,
          instruct: plan.instruct,
        },
      });
      const rawAudio = voiceRes.audios?.[0] || (Array.isArray(voiceRes.get("audio")) ? voiceRes.get("audio")[0] : voiceRes.get("audio"));
      if (!rawAudio) {
        throw new Error("语音生成场景未返回音频文件");
      }
      const savedVoiceRef = await saveMediaAsset(framework, {
        name: `${series}-${displayName}-音色参考`,
        runId: voiceRes.runId,
        outputKey: "audio",
        mediaIndex: 0,
        mediaValue: rawAudio,
        log,
      });
      const voiceNote = plan.voice_description.slice(0, 80);
      const boundRef = toCompactAssetRef(ref, typeof ref === "object" ? (ref.assetName || "") : `${series}-${displayName}`, {
        field: "character_assets",
        seriesName: series,
        voiceRef: savedVoiceRef,
        voiceNote,
        voiceSampleText: plan.text,
      }) || ref;
      updatedRefs.push(boundRef);
      const voiceEntry = {
        character: displayName,
        voiceRef: savedVoiceRef,
        voiceNote,
        sampleText: plan.text,
        voiceRunId: voiceRes.runId,
        reused: false,
      };
      if (key) generatedCacheByKey.set(key, { voiceRef: savedVoiceRef, voiceNote, sampleText: plan.text, voiceRunId: voiceRes.runId });
      characterVoices.push(voiceEntry);
    } catch (error) {
      const errMsg = String(error?.message ?? error);
      log?.("warn", "角色音色自动生成失败，已保留视觉定妆资产", { series, character: displayName, error: errMsg });
      voiceWarnings.push(`角色「${displayName}」音色参考生成失败（${errMsg}），后续可通过 generate_assets(asset_scope='仅角色音色') 或 manage_assets(asset_op='bind_voice') 补绑。`);
      updatedRefs.push(ref);
    }
  }

  return { characterRefs: updatedRefs, characterVoices, voiceWarnings };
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
  text = stripCharacterAssetSuffix(text).replace(/[（(][^）)]*[）)]/g, "").trim();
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
      ...(meta.description ? { description: meta.description } : {}),
      ...(meta.prompt ? { prompt: meta.prompt } : {}),
      ...(meta.voice_description ? { voice_description: meta.voice_description } : {}),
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
  const propOnlyScope = isPropOnlyScope(inputs.asset_scope);
  const voiceOnlyScope = isVoiceOnlyScope(inputs.asset_scope);
  const generateCharacterVoices = voiceOnlyScope || inputs.generate_character_voices !== false;
  const regenerateVoices = inputs.regenerate_voices === true;
  if (!script && !voiceOnlyScope) throw new Error("请提供本集剧本/梗概（script / idea），或先运行 AI 创作故事 / 长文改编");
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

  const bibleLockGuidance = (!isReplacePromptMode && inherited.bible && !script.includes(inherited.bible))
    ? `【已锁定剧集全局设定（角色外貌、服装款式/配色、场景与道具必须 100% 忠实于本段，严禁擅自更改服装款式、颜色或道具特征）】\n${inherited.bible}`
    : "";

  let masterBatch = null;
  let finalBatch = null;
  if (voiceOnlyScope) {
    const existingChars = dedupeAssetRefs([
      ...(Array.isArray(epBefore.character_assets) ? epBefore.character_assets : []),
      ...(Array.isArray(seriesDoc?.character_assets) ? seriesDoc.character_assets : []),
    ]);
    const targetVoiceChars = targetCharacters.length
      ? matchCharacterRefsByNames(existingChars, targetCharacters, series)
      : existingChars;
    if (!targetVoiceChars.length) {
      throw new Error("未找到可绑定音色的已有角色定妆资产；请先运行视觉资产定妆生成角色后再补生成音色。");
    }
    finalBatch = {
      runId: "",
      visualBible: seriesDoc?.visual_bible || inherited.bible || "",
      images: [],
      savedCharacterRefs: targetVoiceChars,
      savedSceneRefs: [],
      savedPropRefs: [],
      generatedRecords: [],
    };
  } else if (assetMode === "hero_master" || assetMode === "two_stage") {
    const masterMax = Math.min(4, Math.max(1, Number(inputs.master_max_assets || (assetMode === "hero_master" ? (inputs.max_assets || 2) : 2))));
    const masterInputs = {
      script: [customPromptBlock, bibleLockGuidance, script, characterModelingGuidance, heroMasterGuidance].filter(Boolean).join("\n\n"),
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

  if (voiceOnlyScope) {
    // finalBatch already populated from existing character assets above
  } else if (assetMode === "hero_master") {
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
        bibleLockGuidance,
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
  const baseCharacterRefs = voiceOnlyScope
    ? dedupeAssetRefs([...finalBatch.savedCharacterRefs])
    : assetMode === "hero_master"
      ? dedupeAssetRefs([...masterBatch.savedCharacterRefs, ...(Array.isArray(seriesDoc?.character_assets) ? seriesDoc.character_assets : [])])
      : (effectiveSaveScope === "episode"
        ? dedupeAssetRefs([...finalBatch.savedCharacterRefs])
        : dedupeAssetRefs([...persistedMasters, ...finalBatch.savedCharacterRefs]));
  const existingCharsForVoiceReuse = dedupeAssetRefs([
    ...(Array.isArray(epBefore.character_assets) ? epBefore.character_assets : []),
    ...(Array.isArray(seriesDoc?.character_assets) ? seriesDoc.character_assets : []),
  ]);
  const voiceResult = generateCharacterVoices && !propOnlyScope && baseCharacterRefs.length
    ? await ensureCharacterVoices({
        framework,
        series,
        characterRefs: baseCharacterRefs,
        existingCharacterRefs: existingCharsForVoiceReuse,
        generatedRecords: masterBatch && assetMode === "two_stage"
          ? [...masterBatch.generatedRecords, ...finalBatch.generatedRecords]
          : finalBatch.generatedRecords,
        visualBible,
        script,
        bible: inherited.bible,
        voiceDescriptions: inputs.voice_descriptions,
        regenerateVoices,
        log,
      })
    : { characterRefs: baseCharacterRefs, characterVoices: [], voiceWarnings: [] };
  const savedCharacterRefs = voiceResult.characterRefs;
  const savedPropRefs = finalBatch.savedPropRefs;
  const savedSceneRefs = finalBatch.savedSceneRefs;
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
            : (targetCharacters.length
              ? (Array.isArray(seriesDoc?.character_assets) && seriesDoc.character_assets.length
                ? seriesDoc.character_assets
                : (Array.isArray(ep.character_assets) ? ep.character_assets : []))
              : []);
          if (prevEpOverrides.length) {
            archiveAssetVersions(ep, "character_assets", prevEpOverrides, { seriesName: series, source: "design_visual_assets_prev" });
          }
          ep.character_assets = mergeAssetRefsWithOverride(savedCharacterRefs, prevEpOverrides, series);
          archiveAssetVersions(ep, "character_assets", savedCharacterRefs, { seriesName: series, source: "design_visual_assets", note: assetMode });
          ep.character_assets_override = true;
        }
      } else {
        if (persistedMasters.length) ep.character_masters = persistedMasters;
        if (savedCharacterRefs.length) {
          if (ep.character_assets_override !== true) {
            ep.character_assets = Array.isArray(updatedSeries?.character_assets) && updatedSeries.character_assets.length
              ? updatedSeries.character_assets
              : savedCharacterRefs;
            ep.character_assets_override = false;
          } else if ((voiceOnlyScope || regenerateVoices) && Array.isArray(ep.character_assets) && ep.character_assets.length) {
            const synced = syncEpisodeCharacterVoices(ep.character_assets, savedCharacterRefs, series);
            if (synced.changed) {
              archiveAssetVersions(ep, "character_assets", ep.character_assets, { seriesName: series, source: "design_visual_assets_voice_sync_prev" });
              ep.character_assets = synced.nextList;
              archiveAssetVersions(ep, "character_assets", savedCharacterRefs, { seriesName: series, source: "design_visual_assets_voice_sync", note: "sync_from_series" });
            }
          }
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
      ...(voiceResult.characterVoices.length ? { characterVoices: voiceResult.characterVoices } : {}),
      ...(voiceResult.voiceWarnings.length ? { voiceWarnings: voiceResult.voiceWarnings } : {}),
      ...(assetMode === "hero_master"
        ? {
            nextStepHint: "请先验收主角母图颜值与骨相；满意后调用 generate_assets(asset_mode='derive_from_masters') 锁脸衍生四视图与主场景，不满意可直接重抽母图。",
          }
        : {}),
    },
  };
}
