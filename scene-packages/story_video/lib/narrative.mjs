/**
 * 故事视频强叙事引擎（v3.2.0）：
 * 1. 内置 4 类高完播静帧赛道模板（悬疑反转、现代暗黑寓言、冷门真实历史、反常识认知拆解）；
 * 2. 强制/建议「故事卖点三问」（hook_line / twist_or_insight / takeaway）；
 * 3. 5 拍短视频静帧骨架分配（hook → setup → escalation → twist → cost → aftermath）；
 * 4. AI 陈词滥调黑名单与空镜抒情开场检测，输出可量化叙事评分与修改建议。
 */

export const STORY_TRACKS = {
  suspense_twist: {
    id: "suspense_twist",
    label: "人性微悬疑 / 反转故事",
    recommendedStylePreset: "冷峻悬疑纪实",
    hookRule: "第 1 句必须抛出反常规矩、异常物品或反常识行为（含具体数字/时间/细节），严禁空镜抒情开场。",
    structure: "反常钩子 → 合理误导 → 线索升级 → 真相揭露（推翻前半段认知） → 有代价的抉择 → 克制留白",
    meaningRule: "真相必须指向一个真实的人性困境或情感代价，而不是为了吓人而反转。",
  },
  modern_fable: {
    id: "modern_fable",
    label: "现代暗黑寓言",
    recommendedStylePreset: "电影感叙事插画",
    hookRule: "第 1 句直接亮出荒诞但自洽的规则设定（如算法评分、时间交易、记忆赎当），立刻制造好奇。",
    structure: "荒诞规则开场 → 主角尝到甜头 → 规则漏洞/代价浮现 → 讽刺性反噬 → 冷静留白映射现实",
    meaningRule: "用极简设定照见当代真实困境（效率崇拜、消费异化、亲密关系算计），不说教但一针见血。",
  },
  hidden_history: {
    id: "hidden_history",
    label: "冷门真实历史 / 人物切片",
    recommendedStylePreset: "历史评书厚涂",
    hookRule: "第 1 句给出精确年代/地点与反常识结果，直接建立信息密度与真实重量。",
    structure: "反常识历史结果 → 还原当年死局 → 关键人物的孤注一掷 → 命运转折点 → 历史余波与对照",
    meaningRule: "用具体数字与史实反差呈现时代洪流下的个体选择，让观众记住一个真实名字或事件。",
  },
  counter_intuitive: {
    id: "counter_intuitive",
    label: "反常识认知拆解",
    recommendedStylePreset: "都市情感胶片",
    hookRule: "第 1 句直接推翻一个大众习以为常的结论，或给出反直觉的真实数据/对比。",
    structure: "推翻常识钩子 → 具象人物与案例 → 拆开隐蔽机制/盲区 → 认知翻转瞬间 → 可带走的锐利视角",
    meaningRule: "看完必须能带走一个可复述、可转发讨论的清晰认知，而非空泛鸡汤。",
  },
  silver_wisdom: {
    id: "silver_wisdom",
    label: "中老年现实反转 / 晚年清醒",
    recommendedStylePreset: "年代写实电影",
    hookRule: "第 1 句直接用大白话+具体岁数/金额/时间点抛出家庭或养老矛盾（如退休金、过户、拆迁款、旧欠条），严禁文艺抒情。",
    structure: "现实痛点开场 → 旁人误解/家人算计 → 矛盾升级逼到墙角 → 老人亮出早年底牌/因果反转 → 体面立规矩 → 实在可转发的晚年忠告",
    meaningRule: "不卖惨、不讲空道理，让 45–70 岁观众觉得通透解气、有真实避坑价值并愿意转发家族群。",
  },
  freeform: {
    id: "freeform",
    label: "自由创作",
    recommendedStylePreset: "电影感叙事插画",
    hookRule: "前 3 秒抛出具体问题、冲突或反常细节，避免缓慢环境描写开场。",
    structure: "强钩子 → 处境与阻力 → 关键转折 → 代价/落点 → 余味收尾",
    meaningRule: "必须有明确的冲突与可感知的主题落点，避免无冲突散文流水账。",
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
  ["freeform", "freeform"],
  ["自由创作", "freeform"],
]);

export const BEAT_DEFS = {
  hook: {
    role: "hook",
    label: "开场强钩子",
    visualHint: "强冲突或反常物件焦点镜头，立刻制造悬念，禁止慢节奏空镜抒情",
  },
  setup: {
    role: "setup",
    label: "处境与误导",
    visualHint: "交代具体人物处境、职业与生活细节，埋下第一层预期",
  },
  escalation: {
    role: "escalation",
    label: "矛盾升级",
    visualHint: "阻力加剧或关键线索浮现，景别推近增强压迫感与信息密度",
  },
  twist: {
    role: "twist",
    label: "真相反转",
    visualHint: "打破前半段认知的揭示瞬间，光影或构图与前镜形成鲜明反差",
  },
  cost: {
    role: "cost",
    label: "代价与抉择",
    visualHint: "人物做出有真实代价的动作或决定，意义通过动作落地而非说教",
  },
  aftermath: {
    role: "aftermath",
    label: "克制留白",
    visualHint: "克制收束与余味定格，给最后一句短而狠的旁白留出呼吸空间",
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
const HOOK_SIGNAL_REGEX = /([0-9一二三四五六七八九十百千万两]+(年|岁|天|小时|分钟|点|元|块|万|次|个|条|号|楼|米|公里)|？|\?|从不|一律|从来不|禁止|规矩|秘密|谎言|死|失踪|拒绝|退钱|只有|竟然|却|突然|每天|最后一次|没人知道|恰恰相反|其实|错了)/;
const CONCRETE_DETAIL_REGEX = /([0-9]+|凌晨|点[0-9一二三四五六七八九十]+分|元|块钱|万元|公里|平米|楼|号|岁|年|合同|账本|发票|监控|病历|遗嘱|表冠|指纹|钥匙|档案|判决|车牌|工号)/;
const TURNING_SIGNAL_REGEX = /(但|却|然而|直到|原来|其实|没想到|真相|反过来|恰恰|揭开|发现|竟然|偏偏|唯独|可|不过)/;

export function resolveStoryTrack(rawTrack) {
  const key = String(rawTrack ?? "").trim();
  if (!key) return STORY_TRACKS.freeform;
  const normalized = TRACK_ALIAS_MAP.get(key) || TRACK_ALIAS_MAP.get(key.toLowerCase());
  return STORY_TRACKS[normalized] || STORY_TRACKS.freeform;
}

export function normalizeNarrativeGate(rawGate, fallback = "warn") {
  const s = String(rawGate ?? "").trim().toLowerCase();
  if (["strict", "warn", "off"].includes(s)) return s;
  return fallback;
}

export function assignFrameBeats(totalFrames) {
  const n = Math.max(0, Number(totalFrames) || 0);
  if (n <= 0) return [];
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
  const roles = [];
  for (let i = 0; i < n; i += 1) {
    if (i === 0) roles.push("hook");
    else if (i === n - 1) roles.push("aftermath");
    else if (i === n - 2) roles.push("cost");
    else if (i === Math.floor(n * 0.58)) roles.push("twist");
    else if (i < Math.floor(n * 0.35)) roles.push("setup");
    else roles.push("escalation");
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
  storyTrack = "",
  frameCount = 0,
} = {}) {
  const track = resolveStoryTrack(storyTrack);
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
  const firstLine = cleanHook || lines[0] || "";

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
      suggestion: "先用一句话分别写清前 3 秒钩子、中后段反转/洞察、以及结尾落点，再进入分帧与出图。",
    });
  }

  // 2. 前 3 秒钩子力度检查（反空镜抒情开场）
  if (firstLine) {
    const isSoftOpener = SOFT_OPENER_REGEX.test(firstLine) && !HOOK_SIGNAL_REGEX.test(firstLine);
    const lacksHookSignal = firstLine.length >= 8 && !HOOK_SIGNAL_REGEX.test(firstLine);
    if (isSoftOpener) {
      score -= 22;
      issues.push({
        code: "SOFT_SCENIC_OPENER",
        severity: "error",
        message: `开场句「${firstLine.slice(0, 28)}…」偏空镜/环境慢抒情，短视频前 3 秒容易划走。`,
        suggestion: track.hookRule,
      });
    } else if (lacksHookSignal) {
      score -= 10;
      issues.push({
        code: "WEAK_HOOK",
        severity: "warn",
        message: `开场句「${firstLine.slice(0, 28)}…」缺少明确反常细节、具体数字或冲突信号。`,
        suggestion: track.hookRule,
      });
    }
  }

  // 3. AI 陈词滥调黑名单扫描
  const clichesFound = findAiCliches(`${fullText}\n${cleanHook}\n${cleanTwist}\n${cleanTakeaway}`);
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

  // 4. 转折与冲突密度检查（仅在正文超过 60 字时评估）
  if (fullText.length >= 60) {
    if (!TURNING_SIGNAL_REGEX.test(fullText)) {
      score -= 15;
      issues.push({
        code: "NO_TURNING_SIGNAL",
        severity: "error",
        message: "正文缺少明显的转折或认知翻转信号，容易沦为平铺直叙的流水账。",
        suggestion: "在故事 55%–70% 处安排一次信息差揭露（用“直到/原来/但/却”打破前半段预期）。",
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
  }

  // 5. 说书人篇幅、短句动作化与切镜密度检查
  const charCount = fullText.replace(/\s+/g, "").length;
  const lineCount = lines.length;
  const avgLineChars = lineCount > 0 ? Number((charCount / lineCount).toFixed(1)) : 0;
  const effectiveFrames = Math.max(1, Number(frameCount) || Math.min(24, lineCount || 6));
  const estSeconds = Number((charCount / 3.2).toFixed(1));
  const estSecondsPerFrame = charCount > 0 ? Number((estSeconds / effectiveFrames).toFixed(1)) : 0;

  if (charCount > 0 && charCount < 80) {
    score -= 6;
    issues.push({
      code: "STORY_TOO_SHORT",
      severity: "warn",
      message: `正文仅 ${charCount} 字，较难完整展开说书人「钩子 → 蓄力 → 反转 → 余韵」结构。`,
      suggestion: "说书人标准建议 240–550 字（18–36 句短动作句，约 75–180 秒），配 12–24 张静帧（每张 5–8 秒）。",
    });
  }
  if (charCount >= 120 && avgLineChars > 28) {
    score -= 8;
    issues.push({
      code: "SUMMARY_STYLE_LINES",
      severity: "warn",
      message: `平均每句 ${avgLineChars} 字，偏长段梗概/新闻摘要味，缺少说书人一句一画面的动作张力。`,
      suggestion: "拆成 10–18 字的短动作句，每句只写一个具体动作或细节（如“他顺坡走出半里，俯身听铜钱”）。",
    });
  }
  if (charCount >= 120 && estSecondsPerFrame > 9.5) {
    score -= 8;
    issues.push({
      code: "LOW_FRAME_DENSITY",
      severity: "warn",
      message: `当前仅 ${effectiveFrames} 张静帧，平均每张预计停留 ${estSecondsPerFrame} 秒（偏慢，像 PPT）。`,
      suggestion: `说书人连环画标准建议每 5–8 秒换一张图，本篇（约 ${estSeconds} 秒）建议配 ${Math.min(24, Math.max(10, Math.round(estSeconds / 6.5)))} 张静帧。`,
    });
  }

  score = Math.max(0, Math.min(100, score));
  const grade = score >= 88 ? "S" : score >= 75 ? "A" : score >= 65 ? "B" : "C";
  const blockingIssues = issues.filter((it) => it.severity === "error");
  const passed = score >= 65 && blockingIssues.length === 0;

  return {
    score,
    grade,
    passed,
    track: {
      id: track.id,
      label: track.label,
      structure: track.structure,
      recommendedStylePreset: track.recommendedStylePreset,
    },
    brief: {
      hookLine: cleanHook,
      twistOrInsight: cleanTwist,
      takeaway: cleanTakeaway,
      complete: missingBrief.length === 0,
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
    beatPlan: assignFrameBeats(frameCount || 6).map((b, idx) => ({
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
  lines.push("请先按上述建议改写故事并补齐 hook_line / twist_or_insight / takeaway 后重新提交（如需先跳过门禁可传 narrative_gate=\"warn\"）。");
  return lines.join("\n");
}
