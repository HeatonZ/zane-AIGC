/**
 * 故事视频强叙事引擎（v3.4.0）：
 * 1. 内置 6 类高完播静帧赛道（5 类强冲突/密钩子/强爽点赛道 + 1 类 warm_chronicle 温情纪实克制赛道）与 freeform；
 * 2. 强制「故事卖点三问」（hook_line / twist_or_insight / takeaway）与可选「爽点兑现」（payoff_line）；
 * 3. 多波峰波浪节拍引擎（hook → setup → mini_hook → escalation → foreshadow → twist → payoff → cost → aftermath）；
 * 4. 默认严格门禁（narrative_gate="strict"）：拦截 AI 散文套话、空洞机械动作流水账、中段钩子稀疏与爽点缺失。
 */

export const STORY_TRACKS = {
  suspense_twist: {
    id: "suspense_twist",
    label: "人性微悬疑 / 反转故事",
    styleMode: "punchy",
    recommendedStylePreset: "冷峻悬疑纪实",
    hookRule: "第 1 句必须抛出反常规矩、异常物品或反常识行为（含具体数字/时间/利益冲突），严禁空镜抒情开场。",
    structure: "反常强钩子 → 立局与误导 → 中段小钩子/新危机 → 线索加码与局部伏笔 → 绝境压迫 → 底牌拍脸大反转 → 爽点/因果兑现 → 短而狠的收束",
    meaningRule: "真相必须推翻前半段认知并指向真实人性代价或因果反噬，既有强悬念拉扯，又有干脆利落的揭晓爽感。",
  },
  modern_fable: {
    id: "modern_fable",
    label: "现代暗黑寓言",
    styleMode: "punchy",
    recommendedStylePreset: "电影感叙事插画",
    hookRule: "第 1 句直接亮出荒诞但自洽的硬规则与利益筹码（如算法评分、时间交易、记忆赎当），立刻制造强好奇。",
    structure: "荒诞硬规则钩子 → 主角尝甜头与欲望加码 → 规则漏洞小钩子 → 矛盾升级逼到死角 → 讽刺性大反转 → 反噬爽点兑现 → 一针见血收尾",
    meaningRule: "用极简设定照见当代真实困境，让算计者自食恶果，不说教但一针见血。",
  },
  hidden_history: {
    id: "hidden_history",
    label: "冷门真实历史 / 人物切片",
    styleMode: "punchy",
    recommendedStylePreset: "历史评书厚涂",
    hookRule: "第 1 句给出精确年代/地点与反常识历史结果，直接建立信息密度与强冲突张力。",
    structure: "反常识历史结果钩子 → 还原当年死局与对手压迫 → 首次破局小钩子 → 危局再升级 → 孤注一掷大反转 → 破局爽点与对手落败 → 历史余波对照",
    meaningRule: "用具体数字与史实反差呈现绝境翻盘与个体抉择，让观众记住一个真实名字与狠绝瞬间。",
  },
  counter_intuitive: {
    id: "counter_intuitive",
    label: "反常识认知拆解",
    styleMode: "punchy",
    recommendedStylePreset: "都市情感胶片",
    hookRule: "第 1 句直接推翻大众习以为常的结论，或给出反直觉的真实数据/利益对比。",
    structure: "推翻常识强钩子 → 具象反差人物案例 → 抛出第一层盲区小钩子 → 利益机制步步拆解 → 认知暴击大反转 → 实操反杀/避坑爽点 → 可转发金句收尾",
    meaningRule: "看完必须能带走一个可复述、能立刻用在现实博弈里的锐利认知，而非空泛鸡汤。",
  },
  silver_wisdom: {
    id: "silver_wisdom",
    label: "中老年现实反转 / 晚年清醒",
    styleMode: "punchy",
    recommendedStylePreset: "年代写实电影",
    hookRule: "第 1 句必须直接抛出具体的公开冲突事件、羞辱动作、利益赌注或反常异常本身；严禁仅靠“某岁+退休金多少”做纯人物简历开场（岁数与金额必须直接绑在冲突事件上）。",
    structure: "现实痛点立赌注 → 亲友嚣张加码/当众羞辱 → 老人埋伏笔小钩子 → 矛盾逼到墙角 → 老人亮硬底牌/证据拍脸大反转 → 反派当众吃瘪/赔钱/落败爽点兑现 → 实在通透的晚年规矩",
    meaningRule: "不卖惨、不憋屈、不写无冲突流水账，必须有硬底牌反杀和反派付出具体代价的解气爽点，让观众通透解气并愿意转发。",
  },
  warm_chronicle: {
    id: "warm_chronicle",
    label: "温情纪实 / 克制人间",
    styleMode: "restrained",
    recommendedStylePreset: "温情绘本电影感",
    hookRule: "第 1 句用具体生活细节、时间或反常习惯切入（如坚持十年的小动作、一张旧票据），避免泛泛空镜抒情。",
    structure: "生活切口钩子 → 真实处境与日常细节 → 隐蔽线索/误解浮现 → 情感或认知转折 → 克制抉择与陪伴 → 温厚余味收束",
    meaningRule: "保留温情纪实的克制质感，不强行制造恶毒反派或打脸爽点，但必须有真实细节锚点与一次可感知的情感/认知转折。",
  },
  freeform: {
    id: "freeform",
    label: "自由创作",
    styleMode: "punchy",
    recommendedStylePreset: "电影感叙事插画",
    hookRule: "前 3 秒抛出具体问题、利益冲突、赌注或反常细节，避免缓慢环境描写开场。",
    structure: "强钩子 → 立局与阻力 → 中段小钩子/升级 → 关键大反转 → 爽点/代价兑现 → 利落收尾",
    meaningRule: "必须有明确的冲突推进、信息差转折与可感知的爽点或主题落点，避免无冲突动作流水账。",
  },
};

const TRACK_ALIAS_MAP = new Map([
  ["suspense_twist", "suspense_twist"],
  ["人性微悬疑", "suspense_twist"],
  ["悬疑反转", "suspense_twist"],
  ["人性微悬疑 / 反转故事", "suspense_twist"],
  ["modern_fable", "modern_fable"],
  ["现代暗黑寓言", "modern_fable"],
  ["暗黑寓言", "modern_fable"],
  ["现代寓言", "modern_fable"],
  ["hidden_history", "hidden_history"],
  ["冷门真实历史", "hidden_history"],
  ["真实历史", "hidden_history"],
  ["冷门真实历史 / 人物切片", "hidden_history"],
  ["counter_intuitive", "counter_intuitive"],
  ["反常识认知拆解", "counter_intuitive"],
  ["反常识", "counter_intuitive"],
  ["silver_wisdom", "silver_wisdom"],
  ["中老年现实反转", "silver_wisdom"],
  ["晚年清醒", "silver_wisdom"],
  ["中老年现实反转 / 晚年清醒", "silver_wisdom"],
  ["warm_chronicle", "warm_chronicle"],
  ["温情纪实", "warm_chronicle"],
  ["克制人间", "warm_chronicle"],
  ["温情纪实 / 克制人间", "warm_chronicle"],
  ["freeform", "freeform"],
  ["自由创作", "freeform"],
]);

export const BEAT_DEFS = {
  hook: {
    role: "hook",
    label: "开场强钩子",
    visualHint: "强冲突、赌注或反常物件焦点镜头，前 3 秒立刻抓人，严禁慢节奏空镜抒情",
  },
  setup: {
    role: "setup",
    label: "立局与筹码",
    visualHint: "交代具体人物站位、利益筹码与第一层预期，避免无信息增量的机械动作堆砌",
  },
  mini_hook: {
    role: "mini_hook",
    label: "中段小钩子",
    visualHint: "抛出新危机、嚣张加码、质问交锋或反常细节，每 4–5 镜强行拉回一次观众注意力",
  },
  escalation: {
    role: "escalation",
    label: "冲突加码",
    visualHint: "阻力升级、对手步步紧逼或主角被逼到墙角，景别推近增强压迫感与情绪张力",
  },
  foreshadow: {
    role: "foreshadow",
    label: "伏笔 / 小反转",
    visualHint: "亮出第一层反常证据、隐藏筹码或局部反击，打破单调直线铺垫",
  },
  twist: {
    role: "twist",
    label: "核心大反转",
    visualHint: "亮底牌、铁证拍脸或真相彻底翻盘的爆发瞬间，构图与神态与前镜形成强烈反差",
  },
  payoff: {
    role: "payoff",
    label: "爽点兑现",
    visualHint: "全场态度 180° 翻转，反派当众吃瘪、傻眼、赔钱或落败，把压抑情绪彻底释放出来",
  },
  cost: {
    role: "cost",
    label: "代价与立规",
    visualHint: "主角体面立规矩或做出有真实代价的决定，因果通过具体行动落地而非空洞说教",
  },
  aftermath: {
    role: "aftermath",
    label: "收束与留钩",
    visualHint: "干脆利落的金句定格或余韵收束，给最后一句短而狠的旁白留出呼吸空间",
  },
};

/**
 * 高频“AI 温情散文味”陈词滥调黑名单：命中即告警扣分，倒逼使用具象细节。
 */
export const AI_CLICHE_PHRASES = [
  "雨夜老街",
  "细雨蒙蒙",
  "青石板",
  "泛黄的信",
  "泛黄信纸",
  "老修表匠",
  "老手艺人",
  "岁月静好",
  "暖黄的灯光",
  "温柔的灯光",
  "背影渐远",
  "缓缓远去",
  "余韵悠长",
  "唇角微扬",
  "嘴角泛起一丝微笑",
  "眼眶湿润",
  "眼里泛着泪光",
  "微风拂过",
  "命运的齿轮",
  "悄然无声",
  "温暖了整座城",
  "时光仿佛静止",
  "尘封的记忆",
  "淡淡的忧伤",
  "治愈了",
];

const SOFT_OPENER_REGEX = /^(深秋|寒冬|冬日|初夏|春日|暮色|细雨|微雨|清晨|黄昏|夜幕降临|夜色渐深|很久以前|在一个|那一年(的)?(冬天|秋天|春天|夏天)?|江南|老街的)/;
const HOOK_SIGNAL_REGEX = /([0-9一二三四五六七八九十百千万两]+(年|岁|天|小时|分钟|点|元|块|万|次|个|条|号|楼|米|公里)|？|\?|从不|一律|从来不|禁止|规矩|秘密|谎言|死|失踪|拒绝|退钱|只有|竟然|却|突然|每天|最后一次|没人知道|恰恰相反|其实|错了|当场|赌|过户|拆迁|欠条|遗嘱|反咬|踢出)/;
const CONCRETE_DETAIL_REGEX = /([0-9]+|凌晨|点[0-9一二三四五六七八九十]+分|元|块钱|万元|公里|平米|楼|号|岁|年|合同|账本|发票|监控|病历|遗嘱|表冠|指纹|钥匙|档案|判决|车牌|工号|录音|公证|存折|房本|欠条)/;
const TURNING_SIGNAL_REGEX = /(但|却|然而|直到|原来|其实|没想到|真相|反过来|恰恰|揭开|发现|竟然|偏偏|唯独|可|不过|谁知|不料|话音刚落|下一秒|万万没想到|反转|露馅|穿帮|这才明白|改口|不是[^。！？\n]{1,12}，?是|公证员|律师函|报派出所|报警|摊开|亮出|拍出|甩出|笑僵|脸色一变|脸色一紧|嘴唇发白|哑口无言|停在半空|猛地|先一步)/;
const DIALOGUE_OR_STAKES_REGEX = /(“|”|"|：|:|？|\?|！|!|冷笑|质问|反问|怒吼|大喊|威胁|嘲笑|打赌|赌注|筹码|条件|合同|契约|公证|欠条|遗嘱|房本|退休金|拆迁款|出价|赔|退钱|万|块钱|元|底牌|铁证|录音|监控)/;
const PAYOFF_SIGNAL_REGEX = /(当众|傻眼|变了脸|脸色大变|脸白|脸绿|哑口无言|说不出话|跪|求饶|赔|退钱|扣|开除|撤职|报警|起诉|公证|合同|欠条|录音|监控|铁证|底牌|真相大白|掌声|鸦雀无声|愣在原地|呆住|慌了|跌|摔|灰溜溜|狼狈|自食恶果|彻底翻盘|反杀|打脸|不敢吭声|低头|认错|签字|归还|净身出户|拉出来|没再动|空着|抬回|立规矩|说了算|彻底明白)/;
const SCRIPT_COLON_QUOTED_REGEX = /^([\u4e00-\u9fa5]{1,5})(?:[（(][^）)\n]{1,10}[）)])?[：:]\s*[「『“"']/;
const SCRIPT_COLON_STAGE_REGEX = /^([\u4e00-\u9fa5]{1,5})[（(][^）)\n]{1,10}[）)][：:]\s*\S/;
const SPEECH_VERB_TAIL_REGEX = /(?:说|道|问|喊|叫|骂|笑|叹|哼|回|答|催|怒|吼|嘀咕|插话|冷笑|追问|反问|提醒|补充|开口|出声|打断|发话|摆手|抬头|低声|大声|轻声|高声|厉声|冷声|笑道|说道|问道|喊道|喝道)$/;
const BIO_OPENER_REGEX = /([0-9一二三四五六七八九十百]+岁|老人|大爷|大妈|老头|老太太|老[一-龥])[^。！？\n]{0,18}(退休金|工资|月薪|存款|低保|养老金)/;
const OPENER_CONFLICT_REGEX = /(逼|拦|抢|骂|砸|告|退钱|退货|退款|退还|退婚|退租|踹|骗|鼓包|掀翻|赌|却|竟|突然|从不|只有|当众|反咬|踢出|被|赶|撕|摔|报警|过户|拆迁|欠条|遗嘱|？|\?|！|!)/;
const MULTIPLIER_STAKE_REGEX = /(十倍赔|百倍赔|赔十倍|赔百倍|假一赔十|假一赔三|退一赔三|双倍赔|赔双倍)/;
const MULTIPLIER_PAYOFF_REGEX = /(十倍|百倍|三倍|双倍|翻倍|假一赔|退一赔|报警|市监|工商|查封|关门|罚款|拘留|抵债|赔惨|倾家荡产)/;

export function isScriptColonDialogueLine(line) {
  const s = String(line ?? "").trim();
  if (!s) return false;
  if (SCRIPT_COLON_STAGE_REGEX.test(s)) return true;
  const m = s.match(SCRIPT_COLON_QUOTED_REGEX);
  if (!m) return false;
  const speaker = m[1] || "";
  if (SPEECH_VERB_TAIL_REGEX.test(speaker)) return false;
  return true;
}

export function resolveStoryTrack(rawTrack) {
  const key = String(rawTrack ?? "").trim();
  if (!key) return STORY_TRACKS.freeform;
  const normalized = TRACK_ALIAS_MAP.get(key) || TRACK_ALIAS_MAP.get(key.toLowerCase());
  return STORY_TRACKS[normalized] || STORY_TRACKS.freeform;
}

export function normalizeNarrativeGate(rawGate, fallback = "strict") {
  const s = String(rawGate ?? "").trim().toLowerCase();
  if (s === "off") return "off";
  if (s === "strict" || s === "warn") return "strict";
  return fallback === "off" ? "off" : "strict";
}

export function assignFrameBeats(totalFrames, { storyTrack = "" } = {}) {
  const n = Math.max(0, Number(totalFrames) || 0);
  if (n <= 0) return [];
  const track = resolveStoryTrack(storyTrack);
  const restrained = track.styleMode === "restrained";

  const patterns = {
    1: ["hook"],
    2: ["hook", "twist"],
    3: ["hook", "twist", "aftermath"],
    4: ["hook", "escalation", "twist", "aftermath"],
    5: ["hook", "setup", "twist", "cost", "aftermath"],
    6: ["hook", "setup", "escalation", "twist", "cost", "aftermath"],
  };
  if (patterns[n]) {
    return patterns[n].map((role) => ({ ...BEAT_DEFS[role] }));
  }

  const roles = new Array(n).fill("escalation");
  roles[0] = "hook";
  roles[n - 1] = "aftermath";
  roles[n - 2] = "cost";

  if (restrained) {
    const twistIdx = Math.max(2, Math.min(n - 3, Math.floor(n * 0.62)));
    const setupEnd = Math.max(1, Math.min(twistIdx - 1, Math.floor(n * 0.3)));
    for (let i = 1; i <= setupEnd; i += 1) roles[i] = "setup";
    roles[twistIdx] = "twist";
    for (let i = setupEnd + 1; i < twistIdx; i += 1) {
      roles[i] = (i - setupEnd) % 4 === 0 ? "foreshadow" : "escalation";
    }
    return roles.map((role) => ({ ...BEAT_DEFS[role] }));
  }

  // 强冲突/密钩子赛道：多波峰波浪节奏（每 4–5 镜插入一次 mini_hook 或 foreshadow，大反转后紧接 payoff 爽点兑现）
  const payoffIdx = n >= 8 ? n - 3 : -1;
  const twistIdx = Math.max(3, Math.min((payoffIdx > 0 ? payoffIdx : n - 2) - 1, Math.floor(n * 0.66)));
  const setupEnd = Math.max(1, Math.min(twistIdx - 2, Math.floor(n * 0.18)));

  for (let i = 1; i <= setupEnd; i += 1) {
    roles[i] = "setup";
  }
  roles[twistIdx] = "twist";
  if (payoffIdx > 0) {
    roles[payoffIdx] = "payoff";
  }

  let waveStep = 0;
  for (let i = setupEnd + 1; i < twistIdx; i += 1) {
    if (waveStep % 4 === 0) {
      roles[i] = "mini_hook";
    } else if (waveStep % 4 === 2) {
      roles[i] = "foreshadow";
    } else {
      roles[i] = "escalation";
    }
    waveStep += 1;
  }

  if (payoffIdx > twistIdx + 1) {
    for (let i = twistIdx + 1; i < payoffIdx; i += 1) {
      roles[i] = (i - twistIdx) % 2 === 1 ? "payoff" : "escalation";
    }
  }

  return roles.map((role) => ({ ...BEAT_DEFS[role] }));
}

export function findAiCliches(text) {
  const source = String(text ?? "");
  if (!source) return [];
  const hits = [];
  for (const phrase of AI_CLICHE_PHRASES) {
    if (source.includes(phrase)) hits.push(phrase);
  }
  return hits;
}

export function evaluateStoryCraft({
  story = "",
  storyLines = [],
  hookLine = "",
  twistOrInsight = "",
  takeaway = "",
  payoffLine = "",
  storyTrack = "",
  frameCount = 0,
} = {}) {
  const track = resolveStoryTrack(storyTrack);
  const isRestrained = track.styleMode === "restrained";
  const fullText = String(story ?? "").trim();
  const lines = Array.isArray(storyLines) && storyLines.length
    ? storyLines.map((s) => String(s ?? "").trim()).filter(Boolean)
    : fullText
      ? fullText
          .replace(/\r\n/g, "\n")
          .replace(/\r/g, "\n")
          .split("\n")
          .flatMap((line) => line.split(/(?<=[。！？；!?])/))
          .map((s) => s.trim())
          .filter(Boolean)
      : [];

  const cleanHook = String(hookLine ?? "").trim();
  const cleanTwist = String(twistOrInsight ?? "").trim();
  const cleanTakeaway = String(takeaway ?? "").trim();
  const cleanPayoff = String(payoffLine ?? "").trim();

  let score = 100;
  const issues = [];

  // 1. 故事卖点三问完整度（Hook / Twist / Meaning）
  const missingBrief = [];
  if (!cleanHook) missingBrief.push("hook_line（前 3 秒钩子句）");
  if (!cleanTwist) missingBrief.push("twist_or_insight（核心反转或认知洞察）");
  if (!cleanTakeaway) missingBrief.push("takeaway（观众带走的意义/讨论点）");
  if (missingBrief.length) {
    score -= missingBrief.length * 10;
    issues.push({
      code: "MISSING_STORY_BRIEF",
      severity: "error",
      message: `缺少故事卖点三问：${missingBrief.join("、")}。`,
      suggestion: "先用一句话分别写清前 3 秒钩子、中后段反转/洞察、以及结尾落点（强冲突赛道建议同时补 payoff_line 写明反杀与代价），再进入分帧与出图。",
    });
  }

  // 2. 前 3 秒钩子力度检查（同时检查 hook_line 与正文实际首句 lines[0]，防止 hook_line 掩盖正文空镜开场）
  const actualFirstLine = lines[0] || "";
  const openerCandidates = [];
  if (actualFirstLine) openerCandidates.push(actualFirstLine);
  if (cleanHook && cleanHook !== actualFirstLine) openerCandidates.push(cleanHook);

  const softOpenerHit = openerCandidates.find(
    (line) => SOFT_OPENER_REGEX.test(line) && !HOOK_SIGNAL_REGEX.test(line),
  );
  const weakHookHit = !softOpenerHit
    ? openerCandidates.find((line) => line.length >= 8 && !HOOK_SIGNAL_REGEX.test(line))
    : null;

  if (softOpenerHit) {
    score -= 22;
    issues.push({
      code: "SOFT_SCENIC_OPENER",
      severity: "error",
      message: `开场句「${softOpenerHit.slice(0, 28)}…」偏空镜/环境慢抒情，短视频前 3 秒容易划走。`,
      suggestion: track.hookRule,
    });
  } else if (weakHookHit) {
    score -= 10;
    issues.push({
      code: "WEAK_HOOK",
      severity: "warn",
      message: `开场句「${weakHookHit.slice(0, 28)}…」缺少明确反常细节、具体数字或冲突信号。`,
      suggestion: track.hookRule,
    });
  }

  // 3. AI 陈词滥调黑名单扫描
  const clichesFound = findAiCliches(`${fullText}\n${cleanHook}\n${cleanTwist}\n${cleanTakeaway}\n${cleanPayoff}`);
  if (clichesFound.length > 0) {
    const penalty = Math.min(30, clichesFound.length * 10);
    score -= penalty;
    issues.push({
      code: "AI_CLICHE_DETECTED",
      severity: clichesFound.length >= 2 ? "error" : "warn",
      message: `命中 ${clichesFound.length} 个高重复“AI 散文味”套话：${clichesFound.join("、")}。`,
      suggestion: "删除空泛氛围词，换成具体时间、职业、动作、数字或物件异常（如“停在 3 点 17 分的表冠”）。",
    });
  }

  // 4. 转折、钩子密度、对话/筹码拉扯与爽点兑现检查
  const charCount = fullText.replace(/\s+/g, "").length;
  const lineCount = lines.length;
  const turningLineCount = lines.filter((line) => TURNING_SIGNAL_REGEX.test(line)).length;
  const dialogueOrStakesLineCount = lines.filter((line) => DIALOGUE_OR_STAKES_REGEX.test(line)).length;
  const scriptColonLines = lines.filter((line) => isScriptColonDialogueLine(line));
  const scriptColonLineCount = scriptColonLines.length;
  const lateStartIdx = Math.floor(lines.length * 0.55);
  const lateContext = `${lines.slice(lateStartIdx).join("\n")}\n${cleanTwist}\n${cleanPayoff}`;
  const payoffSignalFound = PAYOFF_SIGNAL_REGEX.test(lateContext);

  if (fullText.length >= 60) {
    if (!TURNING_SIGNAL_REGEX.test(fullText)) {
      score -= 18;
      issues.push({
        code: "NO_TURNING_SIGNAL",
        severity: "error",
        message: "正文缺少明显的转折或认知翻转信号，容易沦为平铺直叙的流水账。",
        suggestion: isRestrained
          ? "在故事中后段安排至少 1 次情感或认知转折（用“直到/原来/却/这才明白”打破前半段预期）。"
          : "在故事中段与高潮处埋入多次信息差揭露（用“直到/原来/却/没想到/话音刚落”层层翻盘）。",
      });
    } else if (!isRestrained && charCount >= 240 && turningLineCount < 2) {
      score -= 14;
      issues.push({
        code: "LOW_HOOK_DENSITY",
        severity: "error",
        message: `正文共 ${charCount} 字，但仅出现 ${turningLineCount} 处转折/信息差信号，中段钩子过稀、节奏偏平。`,
        suggestion: "强冲突赛道每 120–150 字至少埋 1 次小危机、嚣张加码、伏笔小反转或意外揭露，形成多波峰拉扯。",
      });
    }

    if (!CONCRETE_DETAIL_REGEX.test(fullText)) {
      score -= 10;
      issues.push({
        code: "LOW_CONCRETE_DETAIL",
        severity: "warn",
        message: "正文缺少具象锚点（具体数字、时间点、金额、物件细节或职业场景），画面与真实感偏弱。",
        suggestion: "至少补入 2 个具体可验证的细节锚点，让旁白和静帧画面有真实抓手。",
      });
    }

    if (!isRestrained && lineCount >= 14 && charCount >= 180 && turningLineCount < 2 && dialogueOrStakesLineCount < 2) {
      score -= 14;
      issues.push({
        code: "FLAT_ACTION_LIST",
        severity: "error",
        message: `正文连续堆砌 ${lineCount} 句机械动作，缺少台词交锋、利益筹码与悬念拉扯，像无声分镜提纲且偏空洞。`,
        suggestion: "删掉连续无信息增量的过程动作（搬、放、端、站、走），改写为具体赌注、反派嚣张台词与主角步步设局反杀。",
      });
    }

    if (scriptColonLineCount > 0) {
      const isBlocking = scriptColonLineCount >= 2;
      score -= isBlocking ? 16 : 6;
      const sample = scriptColonLines.slice(0, 2).map((s) => `「${s.slice(0, 18)}」`).join("、");
      issues.push({
        code: "SCRIPT_COLON_DIALOGUE",
        severity: isBlocking ? "error" : "warn",
        message: `正文出现 ${scriptColonLineCount} 处剧本式冒号对白（如 ${sample}），第三人称说书人配音朗读会生硬割裂。`,
        suggestion: "把「人名：“台词”」改为自然第三人称说书句（如“陈叔拍桌喊道，今天不签字就别指望养老”或“老周笑着反问，账单你敢不敢当众对一遍”）。",
      });
    }

    if (!isRestrained && charCount >= 180 && !payoffSignalFound) {
      score -= 12;
      issues.push({
        code: "WEAK_PAYOFF",
        severity: charCount >= 240 ? "error" : "warn",
        message: "后半段缺少清晰的爽点兑现或反派具体代价（如亮底牌、铁证拍脸、当众吃瘪/赔钱/落败或全场态度翻转）。",
        suggestion: "在大反转后紧接写清爽点结果（也可补填 payoff_line），让压抑情绪彻底释放，避免草草收尾。",
      });
    }
  }

  // 5. 说书人篇幅、短句动作化与切镜密度检查
  const avgLineChars = lineCount > 0 ? Number((charCount / lineCount).toFixed(1)) : 0;
  const effectiveFrames = Math.max(1, Number(frameCount) || Math.max(1, lineCount || 6));
  const estSeconds = Number((charCount / 3.2).toFixed(1));
  const estSecondsPerFrame = charCount > 0 ? Number((estSeconds / effectiveFrames).toFixed(1)) : 0;

  if (!isRestrained && charCount >= 80 && actualFirstLine && BIO_OPENER_REGEX.test(actualFirstLine) && !OPENER_CONFLICT_REGEX.test(actualFirstLine)) {
    score -= 8;
    issues.push({
      code: "BIO_ONLY_OPENER",
      severity: "warn",
      message: `首句「${actualFirstLine.slice(0, 28)}」偏纯人物简历/收入介绍，缺少冲突动作或反常事件，容易浪费前 3 秒。`,
      suggestion: "把岁数与金额直接绑进冲突动作（例如“老周刚花三百八换了三天的新电瓶鼓包了，修车铺老板反倒堵门骂他自己充坏的”）。",
    });
  }
  if (!isRestrained && MULTIPLIER_STAKE_REGEX.test(fullText) && !MULTIPLIER_PAYOFF_REGEX.test(lateContext)) {
    score -= 8;
    issues.push({
      code: "UNFULFILLED_MULTIPLIER_STAKE",
      severity: "warn",
      message: "前文立下了明确的倍数赔偿赌注（如十倍赔/退一赔三/双倍赔），但后半段未看到对应倍数赔付或升级惩戒兑现。",
      suggestion: "保持赌注与兑现严格对账：要么前文改为“假一赔原价/当众全退”，要么后半段明确兑现倍数赔付或监管/报警惩戒。",
    });
  }

  if (charCount > 0 && charCount < 80) {
    score -= 6;
    issues.push({
      code: "STORY_TOO_SHORT",
      severity: "warn",
      message: `正文仅 ${charCount} 字，较难完整展开说书人「钩子 → 蓄力 → 反转 → 兑现」结构。`,
      suggestion: "单集静帧故事目标约 2 分钟（360–460 字）、最高不超过 3 分钟（≤576 字 / 180 秒），每 5–8 秒配 1 张静帧（单集镜数不设上限）。",
    });
  }
  if (estSeconds > 180) {
    score -= 18;
    issues.push({
      code: "STORY_TOO_LONG",
      severity: "error",
      message: `正文共 ${charCount} 字，预计时长约 ${estSeconds} 秒，已超过单集最高 3 分钟（180 秒）上限。`,
      suggestion: "单集静帧故事目标约 2 分钟（360–460 字）、最高不超过 3 分钟（≤576 字 / 180 秒），请精简冗余桥段或拆到下一篇。",
    });
  }
  if (charCount >= 120 && avgLineChars > 28) {
    score -= 8;
    issues.push({
      code: "SUMMARY_STYLE_LINES",
      severity: "warn",
      message: `平均每句 ${avgLineChars} 字，偏长段梗概/新闻摘要味，缺少说书人利落推进的节奏张力。`,
      suggestion: "拆成 12–22 字的利落短句，每句推进一个冲突、台词交锋或信息差细节。",
    });
  }
  if (charCount >= 120 && estSecondsPerFrame > 9.5) {
    score -= 8;
    issues.push({
      code: "LOW_FRAME_DENSITY",
      severity: "warn",
      message: `当前仅 ${effectiveFrames} 张静帧，平均每张预计停留 ${estSecondsPerFrame} 秒（偏慢，像 PPT）。`,
      suggestion: `说书人连环画标准建议每 5–8 秒换一张图，本篇（约 ${estSeconds} 秒）建议配 ${Math.max(10, Math.round(estSeconds / 6.5))} 张静帧（单集不设镜数上限）。`,
    });
  }

  score = Math.max(0, Math.min(100, score));
  const blockingIssues = issues.filter((it) => it.severity === "error");
  const passed = score >= 70 && blockingIssues.length === 0;
  const rawGrade = score >= 88 ? "S" : score >= 78 ? "A" : score >= 70 ? "B" : "C";
  const grade = passed ? rawGrade : "C";

  return {
    score,
    grade,
    passed,
    track: {
      id: track.id,
      label: track.label,
      styleMode: track.styleMode || "punchy",
      structure: track.structure,
      recommendedStylePreset: track.recommendedStylePreset,
    },
    brief: {
      hookLine: cleanHook,
      twistOrInsight: cleanTwist,
      takeaway: cleanTakeaway,
      payoffLine: cleanPayoff,
      complete: missingBrief.length === 0,
    },
    metrics: {
      styleMode: track.styleMode || "punchy",
      turningLineCount,
      dialogueOrStakesLineCount,
      payoffSignalFound,
      scriptColonLineCount,
    },
    clichesFound,
    blockingCount: blockingIssues.length,
    pacing: {
      charCount,
      lineCount,
      avgLineChars,
      estSeconds,
      frameCount: effectiveFrames,
      estSecondsPerFrame,
    },
    issues,
    beatPlan: assignFrameBeats(frameCount || 6, { storyTrack: track.id }).map((b, idx) => ({
      frameId: `f${String(idx + 1).padStart(2, "0")}`,
      role: b.role,
      label: b.label,
      visualHint: b.visualHint,
    })),
  };
}

export function formatStrictGateError(audit) {
  const lines = [
    `故事叙事门禁未通过（评分 ${audit.score}/100，评级 ${audit.grade}，赛道：${audit.track.label}）：`,
  ];
  for (const item of audit.issues) {
    lines.push(`- [${item.severity === "error" ? "必改" : "建议"}] ${item.message} 改法：${item.suggestion}`);
  }
  lines.push(
    "请按上述「必改」项重写故事正文并补齐 hook_line / twist_or_insight / takeaway（强冲突赛道建议补 payoff_line）后重新提交；若本篇确属偏温情/纪实克制题材请切到 story_track=\"warm_chronicle\"。叙事门禁已锁定为 strict，不支持降级跳过。",
  );
  return lines.join("\n");
}

/**
 * 为底层编剧场景（story_creation / long_text_adaptation / topic_ideation）编译故事工坊硬规范提示块。
 */
export function buildStoryWriterPromptBlock(storyTrack, options = {}) {
  const track = resolveStoryTrack(storyTrack);
  const isRestrained = track.styleMode === "restrained";
  const rewriteIssues = Array.isArray(options.rewriteIssues) ? options.rewriteIssues : [];
  const rewriteInstructions = String(options.rewriteInstructions || "").trim();
  const existingDraft = String(options.existingDraft || "").trim();
  const constraintsText = String(options.constraints || "").trim();
  const audienceText = String(options.audience || "").trim();
  const symbolicPropMode = Boolean(options.symbolicPropMode);
  const logicRewriteBrief = String(options.logicRewriteBrief || "").trim();

  const rules = [
    `【故事工坊 · 第三人称说书人硬规范（赛道：${track.label} / ${track.id}）】`,
    `- 叙事视角与篇幅：默认 1 集完整讲完，目标成片约 2 分钟（360–460 字、22–32 句），最高严禁超过 3 分钟（≤576 字 / 180 秒）；全文用第三人称说书人口吻直接讲故事，拆成 12–22 字的利落短句，禁止写镜头号/场次号/括号动作说明/旁白标签。`,
    `- 禁止剧本式冒号对白：严禁出现「陈叔：「养老谁管？」」「儿媳：“不签别想走”」「老周（冷笑）：……」这类剧本对话体（TTS 说书朗读会生硬割裂）；人物台词必须自然揉进第三人称叙述句（如“儿子拍桌喊着今天不签字就不管养老”或“老周笑着问他敢不敢当众对账”）。`,
    `- 开场铁律：${track.hookRule}`,
    `- 节奏骨架：${track.structure}`,
    `- 核心落点：${track.meaningRule}`,
  ];

  if (audienceText) {
    rules.push(`- 目标受众：${audienceText}（用词、常识、生活细节必须贴合该群体日常经验，绝不能出现一眼穿帮的伪常识）。`);
  }

  rules.push(
    "【逻辑与常识自洽铁律（写前必自检）】",
    "- 物理与生活常识自洽：核心道具与事件必须符合基本物理和生活常识（如纯水泥不能通电骑行或鼓包，骗局应写“翻新旧电芯+半块水泥配重”这类真实可信的手法）；拆解/取证动作须有合理工具与操作过程。",
    "- 反派智商在线：反派绝不能明知自己卖假货却无缘由主动喊“十倍赔”且坐看对方拆穿；若要设计当众对赌，必须交代反派的合理误判或防拆心理（例如吃准对方舍不得砸坏花钱买的东西、以为封胶严实拆不开、以为没人能证明货源）。",
    "- 赌注与兑现严格对账：前文立下什么赌注/惩罚条件（如假一赔三、十倍赔、查封），后文必须明确兑现相应赔付或监管/报警升级惩戒；严禁前脚喊十倍赔、后脚只退原价了事。",
    "- 因果时间线与金句回扣：主角提前准备反杀筹码或召集证人，必须交代怎么发现真相的与时间来源；结尾压轴金句的关键词（如“沉是料足”）必须在前文有明确台词或情节铺垫，绝不能结尾凭空冒出。",
    "- 视觉铁证无文字依赖：" + (symbolicPropMode
      ? "当前已开启无可读文字/符号化约束，核心反转与取证严禁只靠“收据文字/壳底编号”核对，必须设计肉眼可见的物理特征铁证（如独有色漆/防水封胶、特殊焊点、同款模具）。"
      : "若画面要求无可读文字/招牌，核心反转与取证优先采用肉眼可见的物理特征（如色漆/封胶/磨损痕迹），避免高度依赖清晰文字或数字编号。"),
  );

  if (constraintsText) {
    rules.push(`【调用方额外硬约束（必须严格遵守）】\n${constraintsText}`);
  }

  if (isRestrained) {
    rules.push(
      "- 温情纪实纪律：用具体物件、时间、微动作与真实对话推进，保留克制温厚的余味，不硬塞恶毒反派或打脸爽点；但全文必须有 1 次明确的情感或认知转折。",
    );
  } else {
    rules.push(
      "- 密集钩子与爽点铁律：每 4–6 句（约 120–150 字）必须抛出 1 个中段小钩子/新危机/嚣张加码或反常细节；严禁连续 3 句只写搬、放、端、站、走等无信息增量的机械动作流水账。",
      "- 反转与爽点闭环：后半段必须有清晰转折信号（突然/其实/没想到/直到/原来）并紧接硬底牌拍脸、反派当众吃瘪/赔钱/落败或全场态度 180° 翻转的解气爽点，最后用 1 句狠而实在的金句收束。",
    );
  }

  rules.push(
    `- 禁用陈词滥调：严禁出现「${AI_CLICHE_PHRASES.slice(0, 10).join(" / ")}」等 AI 散文套话。`,
  );

  if (rewriteInstructions) {
    rules.push(`- 定向改稿要求：${rewriteInstructions}`);
  }

  if (logicRewriteBrief) {
    rules.push("【语义逻辑审稿整改指令（必须逐条修复）】", logicRewriteBrief);
  }

  if (rewriteIssues.length) {
    rules.push("【上轮初稿未通过严格质检，本次重写必须逐条修正以下问题】");
    for (const item of rewriteIssues) {
      rules.push(`- [${item.severity === "error" ? "必改" : "建议"}] ${item.message} 改法：${item.suggestion}`);
    }
  }

  if (existingDraft) {
    rules.push("【待重写初稿参考（保留核心人物与好设定，彻底修复节奏、钩子与爽点短板）】", existingDraft.slice(0, 1200));
  }

  return rules.join("\n");
}
