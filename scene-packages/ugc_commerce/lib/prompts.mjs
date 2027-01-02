/**
 * AI 真人 UGC 带货（ugc_commerce）提示词与声音路由编译器。
 *
 * 核心纪律：
 * 1. 去 AI 感：默认手机原生实拍质感（自然窗光、手持轻晃、真实皮肤纹理与居家生活背景），避免电影棚拍塑料感。
 * 2. 首帧 + 参考 I2V：first_frame 硬锁第 0 帧构图，references 传入人物锚点图 + 商品实拍多角度图防漂移。
 * 3. 口播声音跟随人物：人物带参考音色时走 H3 原生对白 + <Audio 1>；无音色时走 H3 原生默认声音；B-roll 默认静音。
 */

export const UGC_REALISM_DIRECTIVE =
  "真实手机原生实拍 UGC 质感，自然窗光与居家环境光，真实皮肤毛孔与轻微自然瑕疵，生活化日常背景，无影棚硬打光、无过度美颜、无塑料 CGI 质感。";

export const A_ROLL_ROLES = new Set(["hook", "talking_head", "cta"]);
export const B_ROLL_ROLES = new Set(["product_demo", "comparison"]);

export const MOUTH_CONTACT_REGEX =
  /(喝|饮|抿|品尝|尝一口|吃|咬|嚼|舔|吞|咽|涂口红|抹口红|润唇|唇釉|唇膏|涂抹嘴|刷牙|漱口)/;

/**
 * 台词里的 `<` / `>` 必须先剥掉，否则整条 native 口播都会挂。
 *
 * 下游场景 `video-prompt-text` 的 tela_video_parameters 校验器用
 * `/<d>([^<>]*)<\/d>/g` 逐对剥离对白标签，剥完再对剩余文本跑
 * `/<\s*\/?\s*d\b/i`，命中即抛「对白标签不完整」→ CODE_EXECUTION_FAILED。
 * 台词自身带尖括号（"Save 5 > 3 dollars"、商品名 "<Pro>"）时这个成对正则匹配不上，
 * 于是 `<d>` 标签原样留在 rest 里，必挂。
 */
export function stripDialogueMarkers(text) {
  return String(text ?? "").replace(/[<>]/g, "");
}

/**
 * 时长填充类指令清洗：外部写入的 visualBrief 常带「把短台词拉满 N 秒」的从句
 * （生产实例：`relaxed pacing with brief pauses so the short script fills 30 seconds.`）。
 * 模型读到这句会靠重复台词去凑时长，所以拼 prompt 前必须先剥掉，但不能破坏 brief 的其他内容。
 */
export const DURATION_FILL_PATTERNS = [
  /[,;，；]?\s*so\s+(?:that\s+)?the\s+(?:short\s+)?(?:script|dialogue|line|lines|speech|sentences?)\s+fill(?:s|ing)?\s+(?:up\s+)?\d+\s*(?:second|seconds?|secs?|s)\b[^.;，；]*/gi,
  /[,;，；]?\s*fill(?:s|ing)?\s+(?:up\s+)?(?:the\s+)?\d+\s*(?:second|seconds?|secs?|s)\b[^.;，；]*/gi,
  /[,;，；]?\s*(?:relaxed|slow|even)\s+pacing\s+with\s+brief\s+pauses\b[^.;，；]*/gi,
  /[,;，；]?\s*(?:to\s+)?fill\s+(?:the\s+)?(?:full\s+)?(?:duration|time|airtime)\b[^.;，；]*/gi,
];

export function sanitizeDurationFillDirectives(text) {
  let out = String(text ?? "");
  for (const re of DURATION_FILL_PATTERNS) out = out.replace(re, "");
  return out
    .replace(/\s{2,}/g, " ")
    .replace(/\s+([.;,，；])/g, "$1")
    .replace(/([.;])(?:[ \t]*[.;,，；])+/g, "$1")
    .replace(/^[\s,;，；]+/, "")
    .replace(/[\s,;，；]+$/, "")
    .trim();
}

/**
 * native 原声口播最高优先级硬约束：严禁重复/复述已说过的台词。
 * 台词短于目标时长时只允许用自然停顿、呼吸与动作填充。
 */
export const NO_REPEAT_DIALOGUE_DIRECTIVE =
  "【最高优先级 · 严禁重复台词】只允许把对白标签内的文本从第一个字说到最后一个字，一次性说完。" +
  "严禁把任何已说过的句子、短语或词再说一遍、复述或改述；严禁念完后再从开场句重新起头；" +
  "严禁为凑满视频时长而重复口播、加旁白、加语气填充词或加无意义音节。" +
  "台词本身短于本镜时长时，只允许用自然停顿、呼吸、微笑与自然的肢体/商品展示动作填充剩余时间，画面继续自然进行，" +
  "绝不允许靠重复台词来填时间。本条优先级高于画面描述里的任何时长与节奏安排。";

export const MOUTH_CONTACT_AVOIDANCE_DIRECTIVE =
  "【嘴部接触防穿帮约束】严禁拍摄杯口、吸管、食物或刷头直接接触嘴唇、张嘴咬合或吞咽咀嚼的特写画面；请改为自然举杯靠近镜头、展示质感/质地、手背试色或轻拿展示等安全动作，保持面部与口型干净自然。";

export function hasMouthContactAction(clip) {
  if (!clip || clip.creatorInFrame === false) return false;
  const text = `${String(clip.visualBrief || "")} ${String(clip.spokenLine || "")}`;
  return MOUTH_CONTACT_REGEX.test(text);
}

export function isSpokenARollClip(clip) {
  const role = String(clip?.role || "talking_head").trim().toLowerCase();
  const hasLine = Boolean(String(clip?.spokenLine || "").trim());
  const creatorInFrame = clip?.creatorInFrame !== false;
  if (!hasLine) return false;
  if (!creatorInFrame) return false;
  if (B_ROLL_ROLES.has(role)) return false;
  return true;
}

/**
 * 解析单镜声音执行策略：
 * - 口播默认跟随人物：人物有 referenceAudio -> H3 原生对白 + <Audio 1>；人物无 referenceAudio -> H3 默认原生声音。
 * - B-roll（商品特写/对比/无人物出镜）在 auto 下默认静音出片（audio: "none"），避免口型穿帮并专注商品还原。
 */
export function resolveClipAudioPlan({ clip, creator, audioModeOverride }) {
  const requested = String(audioModeOverride || clip?.audioMode || "auto").trim().toLowerCase();
  const creatorVoiceRef = creator?.voice?.referenceAudio || null;
  const spokenLine = String(clip?.spokenLine || "").trim();

  if (requested === "silent" || requested === "none") {
    return {
      effectiveMode: "silent",
      h3Audio: "none",
      audioReference: null,
      usesAudioTag: false,
      needsExternalTts: false,
      voiceSource: "none",
    };
  }

  if (requested === "forced") {
    return {
      effectiveMode: "forced",
      h3Audio: "forced",
      audioReference: creatorVoiceRef,
      usesAudioTag: false,
      needsExternalTts: true,
      voiceSource: creatorVoiceRef ? "creator_voice_clone_tts" : (creator?.voice?.voiceDesign ? "creator_voice_design_tts" : "default_tts"),
    };
  }

  const wantsNative = requested === "native" || (requested === "auto" && isSpokenARollClip(clip));
  if (wantsNative) {
    if (creatorVoiceRef) {
      return {
        effectiveMode: "native",
        h3Audio: "native",
        audioReference: creatorVoiceRef,
        usesAudioTag: true,
        needsExternalTts: false,
        voiceSource: "creator_voice_ref",
      };
    }
    return {
      effectiveMode: "native",
      h3Audio: "native",
      audioReference: null,
      usesAudioTag: false,
      needsExternalTts: false,
      voiceSource: "h3_default",
    };
  }

  if (spokenLine) {
    return {
      effectiveMode: "voiceover",
      h3Audio: "none",
      audioReference: creatorVoiceRef,
      usesAudioTag: false,
      needsExternalTts: true,
      voiceSource: creatorVoiceRef
        ? "creator_voice_clone_vo"
        : (creator?.voice?.voiceDesign ? "creator_voice_design_vo" : "default_vo"),
    };
  }

  return {
    effectiveMode: "silent",
    h3Audio: "none",
    audioReference: null,
    usesAudioTag: false,
    needsExternalTts: false,
    voiceSource: "none",
  };
}

export function buildCreatorAnchorPrompt({ creator, extraPrompt = "" }) {
  const parts = [
    `手机前置自然自拍半身人像：${creator.name || creator.creatorId}。`,
    creator.appearance ? `人物外貌与日常穿搭：${creator.appearance}` : "自然亲切的中国年轻达人，日常休闲穿搭，居家客厅自然采光。",
    creator.personaNote ? `气质与状态：${creator.personaNote}` : "表情自然放松，直视镜头略带真实笑意，适合生活化种草口播。",
    UGC_REALISM_DIRECTIVE,
    "画面主体居中、肩部以上至胸口半身构图，五官清晰无遮挡，严禁出现任何文字、水印、字幕条或拼图分格。",
  ];
  if (extraPrompt) parts.push(`补充要求：${extraPrompt}`);
  return parts.join("\n");
}
export const PRODUCT_ANGLE_PRESETS = {
  front: {
    key: "front",
    label: "正面平视",
    directive: "【拍摄视角：0° 正前方平视主图】镜头与商品完全水平正对，商品正面主标签/Logo 完整居中、左右对称清晰，简洁浅色桌面纯实拍。",
  },
  side: {
    key: "side",
    label: "侧面轮廓",
    directive: "【强制旋转 90° 纯侧面视角】把商品水平旋转 90° 后平视拍摄纯侧面轮廓（严禁再拍正面主标！），清晰呈现商品侧面厚度、瓶身弧线、按键/接口/握柄侧影，浅色桌面侧拍。",
  },
  angle45: {
    key: "angle45",
    label: "45° 斜拍",
    directive: "【45° 斜前侧微俯拍立体视角】相机移至商品前侧 45° 并抬高约 20° 微俯拍，同时展示正面局部、侧面立体厚度与顶部瓶盖/结构轮廓，带自然窗光斜影。",
  },
  handheld: {
    key: "handheld",
    label: "手持特写",
    directive: "【第一人称生活化手持特写】严禁再放在桌面上！改为真实自然单手五指轻握商品举在居家窗边浅景深生活背景前（仅入镜手部与商品，不露人脸），直观展示商品真实握持比例与手感。",
  },
};

export function normalizeRefWeight(raw) {
  const v = String(raw || "").trim().toLowerCase();
  if (v === "low" || v === "medium" || v === "high") return v;
  return "high";
}

export function formatProductNegativeConstraints(product) {
  const neg = String(product?.negativeConstraints || "").trim();
  if (!neg) return "";
  return `【商品细节负面硬约束（最高优先级，严禁违反）】${neg}。以上禁忌细节在画面中绝对不允许出现，一旦出现视为废片，必须 100% 规避！`;
}

export function deriveProductFeatureChecklist(product) {
  const items = [];
  const seen = new Set();
  const push = (raw, prefix = "") => {
    const clean = String(raw || "").trim();
    if (!clean) return;
    const text = prefix ? `${prefix}${clean}` : clean;
    if (seen.has(text)) return;
    seen.add(text);
    items.push(text);
  };
  if (Array.isArray(product?.featureChecklist)) {
    for (const item of product.featureChecklist) push(item);
  }
  const lockParts = String(product?.appearanceLock || "")
    .split(/[；;。\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  for (const part of lockParts) push(part, "外观锁定：");
  const negParts = String(product?.negativeConstraints || "")
    .split(/[；;。\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  for (const part of negParts) push(part, "禁止出现：");
  return items.slice(0, 12);
}
export function buildProductAnchorPrompt({ product, angle = "", extraPrompt = "" }) {
  const angleKey = String(angle || "").trim().toLowerCase();
  const anglePreset = PRODUCT_ANGLE_PRESETS[angleKey] || null;
  const parts = [
    `真实手机高清商品实拍参考图：${product.name || product.productId}。`,
    product.brand ? `品牌：${product.brand}` : "",
    product.category ? `品类：${product.category}` : "",
    anglePreset ? anglePreset.directive : "",
    angleKey && angleKey !== "front"
      ? "【强制切换机位视角】参考图仅用于保持商品本身的配色、材质、Logo 与结构一致，严禁照抄参考图的正面角度与原构图，必须严格按本张指定的新视角重新拍摄！"
      : "",
    formatProductNegativeConstraints(product),
    product.appearanceLock
      ? `商品外观硬约束（必须严格还原结构、配色、材质与标签细节）：${product.appearanceLock}`
      : "清晰展示商品完整主体、材质质感与细节结构，无变形与多余配件。",
    anglePreset?.key === "handheld"
      ? "自然窗光居家环境浅景深实拍，焦点锐利在商品主体与标签上，颜色真实无滤镜。"
      : "自然窗光室内桌面实拍，干净柔和浅色桌面背景，商品完整居中占画面 60%-75%，焦点锐利，颜色真实无滤镜。",
    "严禁出现任何促销文字、价格标签、水印、拼图分格。",
  ].filter(Boolean);
  if (extraPrompt) parts.push(`补充要求：${extraPrompt}`);
  return parts.join("\n");
}

export function buildKeyframePrompt({
  creator,
  product,
  video,
  clip,
  creatorRefIndex,
  productRefIndices,
  directorNotes = "",
}) {
  const parts = [];
  if (directorNotes) {
    parts.push(`【最高优先返工指令】${directorNotes}`);
  }
  const refLegend = [];
  if (creatorRefIndex) {
    refLegend.push(`图${creatorRefIndex} 是出镜达人「${creator.name || creator.creatorId}」的真人外貌锚点`);
  }
  if (productRefIndices.length) {
    const tags = productRefIndices.map((idx) => `图${idx}`).join("、");
    refLegend.push(`${tags} 是带货商品「${product.name || product.productId}」的真实外观参考`);
  }
  if (refLegend.length) {
    parts.push(`【参考图对应关系】${refLegend.join("；")}。严格保持人物五官一致与商品包装外形、配色、比例还原。`);
  }
  const roleKey = String(clip.role || "talking_head").trim().toLowerCase();
  const roleFramingHint = {
    hook: "开场钩子镜：近景自然面对镜头，强调第一时间抓人眼球与真实亲近感",
    talking_head: "中段口播镜：与开场镜拉开景别或微侧角度差异，姿态更舒展自然",
    cta: "收尾种草镜：与前序口播镜明显区分构图、机位角度或背景光线（如换为偏侧三分构图、半身带环境景深或不同姿态），严禁与开场镜雷同复刻",
    product_demo: "商品实拍特写镜：聚焦商品主体材质、细节与真实使用动作",
    demo: "商品实拍特写镜：聚焦商品主体材质、细节与真实使用动作",
    comparison: "对比实测镜：画面主体清晰突出对比卖点，构图干净利落",
  }[roleKey];
  parts.push(`【单镜静态首帧（0.00s 起势画面）】镜头 ${clip.clipId}（${clip.role || "talking_head"}）`);
  if (roleFramingHint) {
    parts.push(`景别与差异化要求：${roleFramingHint}。`);
  }
  if (clip.visualBrief) {
    parts.push(`画面内容：${clip.visualBrief}`);
  }
  if (clip.cameraStyle) {
    parts.push(`机位与构图：${clip.cameraStyle}`);
  }
  if (video.setting) {
    parts.push(`拍摄环境：${video.setting}`);
  }
  if (creator && clip.creatorInFrame !== false) {
    const outfit = video.outfitOverride || creator.appearance;
    if (outfit) parts.push(`人物状态与穿搭：${outfit}`);
  }
  if (product && clip.productInFrame !== false) {
    if (product.appearanceLock) {
      parts.push(`商品外观硬约束：${product.appearanceLock}`);
    }
    const negBlock = formatProductNegativeConstraints(product);
    if (negBlock) {
      parts.push(negBlock);
    }
    parts.push("手部持握商品自然真实（五指结构正常），商品主体清晰完整、保持闭合形态不强行拆解，无多余文字乱码，切勿遮挡人物嘴部与面部。");
  }
  if (hasMouthContactAction(clip)) {
    parts.push(MOUTH_CONTACT_AVOIDANCE_DIRECTIVE);
  }
  parts.push(UGC_REALISM_DIRECTIVE);
  parts.push("单张完整竖屏实拍画面，严禁拼格、严禁字幕条、严禁贴纸或水印。");
  return parts.join("\n");
}

export function buildI2vRefPrompt({
  creator,
  product,
  video,
  clip,
  audioPlan,
  creatorRefIndex,
  productRefIndices,
  refWeight = "high",
  hasLastFrame = false,
  directorNotes = "",
}) {
  const parts = [];
  if (directorNotes) {
    parts.push(`【返工指令】${directorNotes}`);
  }

  const normWeight = normalizeRefWeight(refWeight);
  const weightSpec = {
    high: {
      label: "高（强锁定）",
      rule: "严格 100% 锁定参考图中的商品外形、配色、材质、包装结构与比例，禁止任何形态漂移、简化或替换细节。",
    },
    medium: {
      label: "中（平衡）",
      rule: "保持商品主体造型、主色调与核心包装特征与参考图一致，允许自然光影与手持角度轻微变化。",
    },
    low: {
      label: "低（自然优先）",
      rule: "优先保证首帧自然衔接与肢体动作流畅，商品整体外观参照参考图保持大致一致即可。",
    },
  }[normWeight];

  const refHints = [];
  if (creatorRefIndex) {
    refHints.push(`出镜人物外貌严格锚定 <Picture ${creatorRefIndex}>（${creator.name || creator.creatorId}）`);
  }
  if (productRefIndices.length) {
    const tags = productRefIndices.map((idx) => `<Picture ${idx}>`).join("、");
    refHints.push(`商品外观、配色与造型严格锚定 ${tags}（${product.name || product.productId}）`);
  }
  if (refHints.length) {
    parts.push(`【参考图一致性约束 · 权重：${weightSpec.label}】${refHints.join("；")}。${weightSpec.rule}`);
  }
  parts.push(
    hasLastFrame
      ? "【首尾帧硬锁 + 参考图 I2V（真人 UGC 实拍）】本镜 0.00s 起帧已硬锁为 first_frame，结尾落帧已硬锁为 last_frame；请 100% 顺应首帧构图、光线、人物姿态与商品位置自然起势动作，并在本镜时长内平滑连续过渡到尾帧构图、姿态与商品落位，严禁生硬跳切或中途变形。"
      : "【首帧硬锁 + 参考图 I2V（真人 UGC 实拍）】本镜 0.00s 起帧已硬锁为 first_frame，请 100% 顺应首帧构图、光线、人物姿态与商品位置自然起势动作，严禁开场跳切或变形。",
  );
  const dur = Number(clip.durationSeconds || 5);
  // 外部写入的 visualBrief 可能带「把短台词拉满 N 秒」的从句，拼 prompt 前必须先清洗，
  // 否则模型会靠重复台词填时长（生产 run f2595377 把整段台词说了两遍）。
  const visualBrief = sanitizeDurationFillDirectives(clip.visualBrief);
  parts.push(`【本镜动作与表演（约 ${dur} 秒）】${visualBrief || "达人自然面向镜头展示并讲解商品。"}`);
  const cameraBase = clip.cameraStyle
    ? `${clip.cameraStyle}；`
    : "手机手持轻微自然呼吸晃动；";
  parts.push(
    `【镜头运动与防跳切硬锁】${cameraBase}全程一镜到底连续实拍，严禁中途切镜头、严禁切换场景背景或机位、严禁转场跳切。`,
  );

  if (product && clip.productInFrame !== false) {
    const lockDetail = product.appearanceLock ? `${product.appearanceLock}；` : "";
    parts.push(
      `【商品结构保护与防遮挡】${lockDetail}全程严格保持商品外形、配色、比例与闭合结构（杯盖/瓶盖/包装）完全一致，严禁凭空变形、替换商品或强行拆解闭合配件；持握或举起展示时切勿遮挡人物嘴部与面部。`,
    );
    const negBlock = formatProductNegativeConstraints(product);
    if (negBlock) {
      parts.push(negBlock);
    }
  }
  if (hasMouthContactAction(clip)) {
    parts.push(MOUTH_CONTACT_AVOIDANCE_DIRECTIVE);
  }

  const spokenLine = stripDialogueMarkers(String(clip.spokenLine || "").trim());
  if (audioPlan.effectiveMode === "native" && spokenLine) {
    const langTag = /[一-鿿]/.test(spokenLine) ? "Chinese" : "English";
    const voiceTag = audioPlan.usesAudioTag
      ? "说话人音色严格跟随 <Audio 1>"
      : "使用自然生活化的真人口播原声";
    parts.push(NO_REPEAT_DIALOGUE_DIRECTIVE);
    parts.push(
      `【真人原声口播】${voiceTag}，口型、呼吸停顿与自然微表情同步逐字说出 <d>[${langTag}] ${spokenLine}</d>。` +
      "必须逐字完整说出对白标签内的全部台词，不增词、不减词、不重复；语速自然连贯，口播文本完整性优先于动作描述中的秒数分配" +
      "（即使动作 brief 写了 0-5s/5-10s 分段，也不要把一句话拆开去卡动作点或为填时长拉长停顿）；念完对白标签内的台词后自然收口，" +
      "严禁即兴添加对白标签以外的任何台词、旁白或填充词（不添加多余词语）。无背景音乐，保留轻微真实室内环境底噪。",
    );
  } else if (audioPlan.effectiveMode === "forced") {
    parts.push("【外部音频驱动口型】人物面向镜头自然口播，口型节奏与手势贴合输入音轨，表情自然松弛。");
  } else {
    parts.push("【静音画面】本镜仅专注画面动作与商品细节呈现，人物不开口说话（或无人物口播特写），动作连贯自然。");
  }

  parts.push(UGC_REALISM_DIRECTIVE);
  return parts.join("\n\n");
}
