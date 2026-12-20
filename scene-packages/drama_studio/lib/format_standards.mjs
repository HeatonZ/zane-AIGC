/**
 * 商业短剧与漫剧内容标准引擎（优先 3D 漫剧，兼顾竖屏爽剧、2D 漫剧与奇观精品短片）。
 *
 * 覆盖四件事：
 * 1. 形态标准预设（FORMAT_PRESETS）：定义各形态的黄金开场、爽点密度、快切时长、对白纪律与视听规范。
 * 2. 分阶段标准提示词块（formatStandardPromptBlock）：向 story / plan / storyboard / segment 精准注入对应标准。
 * 3. 内容质量自动审计（auditEpisodeContent）：检测慢热铺垫、单段过长发闷、静音 MV 化与缺卡点收尾并输出整改建议。
 * 4. 后期自动字幕/压屏推导（deriveAutoOverlaysFromEpisode）：从分镜对白与戏剧节点自动生成精准中文叠加层。
 */

export const DEFAULT_FORMAT_PRESET = "3d_manju";

export const FORMAT_PRESETS = {
  "3d_manju": {
    key: "3d_manju",
    label: "3D 漫剧（国漫竖屏爽燃标准）",
    defaultDirectorStyle: "3D漫剧国漫爽燃流",
    defaultStyle:
      "国漫3D高精电影级渲染（虚幻5/追光/若森级PBR材质、发丝与布料微动态），高对比戏剧体积光与冷暖边缘轮廓光，竖屏大特写与极端低机位压迫构图，角色五官服饰跨镜头零漂移。",
    recommendedSegmentSeconds: 5,
    maxRecommendedSegmentSeconds: 6.5,
    recommendedEpisodeSeconds: 50,
    recommendedBeatsCount: 9,
    minDialogueRatio: 0.45,
    storyRules: [
      "【0–3秒必杀入戏】严禁世界观旁白和慢热铺垫！首帧直接砸进高冲突/羞辱/退婚/危机/异象名场面（先爆冲突、再在对抗中自然交代身份）。",
      "【10–15秒爽点微循环】单集 45–60 秒必须严格跑完「受压/嘲讽/危机 → 亮出底牌/异能/真实身份反杀 → 更大悬念卡点」三拍闭环，结尾必须断在最吊胃口的强卡点（Cliffhanger）。",
      "【高密度短句金句】单句台词 ≤ 14 字，句句带立场、压迫、嘲讽或信息差；拒绝寒暄与说明书式解释；每集至少安排 1 句强情绪反杀金句与 1 句反差内心 OS。",
      "【3D 漫剧视觉奇观锚点】每集必须有 1–2 个高辨识度 3D 视觉名场面（灵压气浪掀衣、瞳孔变色微距、法宝/神兵出鞘体积光爆发、众人跪压仰拍）。",
    ],
    storyboardRules: [
      "【3D 漫剧快切节奏】每段 4–6 秒严格只安排 1–2 个高张力连续节拍（禁止 8–12 秒慢动作壁纸镜头），交替使用「极端低机位仰拍压迫 → 瞳孔/嘴角/手部微距大特写 → 反派/围观者震惊反打 → 能量爆发全景」。",
      "【表演具体到微表情与物理反馈】禁止只写“震惊/霸气/愤怒”，必须写清瞳孔骤缩、衣发被气浪掀飞、指节捏白、嘴角冷勾、后退半步等可拍物理动作。",
      "【文字/数值/身份卡交后期叠加】角色身份头衔、修为等级、大额金额、宗门红章与对白字幕不要强行在画面里画死，保持画面干净并在台词/面板里写清文本，交由 assemble_episode overlays 精准压屏。",
    ],
    segmentRules: [
      "【3D 漫剧镜头张力】紧扣 4–6 秒快切节奏：起手即动、情绪反差鲜明、机位带压迫感与纵深层次。",
      "【拒绝静音 MV 感】明确人物说话情绪与嘴型动作（冷笑、低沉压迫、怒喝、倒吸冷气）及对应声效冲击（气浪低频、金属鸣响、反转 0.3 秒骤停留白）。",
    ],
  },
  vertical_shuangju: {
    key: "vertical_shuangju",
    label: "竖屏强反转爽剧（抖音/红果标准）",
    defaultDirectorStyle: "强反转爽剧快切流",
    defaultStyle:
      "竖屏精品短剧电影感，高对比冷暖戏剧光影，人物面部清晰锐利、景深突出情绪表情，节奏凌厉紧凑。",
    recommendedSegmentSeconds: 5,
    maxRecommendedSegmentSeconds: 6.5,
    recommendedEpisodeSeconds: 55,
    recommendedBeatsCount: 10,
    minDialogueRatio: 0.55,
    storyRules: [
      "【0–3秒极端冲突开场】开局即羞辱、背叛、抓奸、逼债或亮出离谱反差，零废话零背景介绍。",
      "【15秒一次打脸反转】单集至少 2 次情绪反转（反派越嚣张 → 主角底牌越硬），结尾留下一集必须点开的强悬念卡点。",
      "【高张力对手戏台词】短句对呛、节奏如机关枪，台词直接刺痛痛点或抛出颠覆性身份信息差。",
    ],
    storyboardRules: [
      "【密集正反打与反应特写】单段 4–6 秒，高频切换主角冷眼特写、反派嚣张/呆滞反应脸、关键道具（合同/黑卡/证据）特写。",
      "【金额/印章/身份标签后期压屏】凡大额金额、红章合同与字幕均由后期 overlays 精确叠加，镜头中仅做物理动作与情绪表达。",
    ],
    segmentRules: [
      "【爽剧快切纪律】前 0.5 秒直接入戏，反应特写利落有力，反转瞬间给足表情反差与声效顿点。",
    ],
  },
  "2d_manju": {
    key: "2d_manju",
    label: "2D 漫剧（国漫/日漫赛璐璐标准）",
    defaultDirectorStyle: "2D漫剧表情反差流",
    defaultStyle:
      "2D 精致赛璐璐动画平涂，清晰锐利黑色线稿与高饱和情绪色块，夸张表情反差与漫画速度线/黑边特写构图，严禁漂移为3D或厚涂。",
    recommendedSegmentSeconds: 5,
    maxRecommendedSegmentSeconds: 6.5,
    recommendedEpisodeSeconds: 45,
    recommendedBeatsCount: 9,
    minDialogueRatio: 0.5,
    storyRules: [
      "【0–3秒反差炸场】开场用强烈人设反差、社死瞬间或爽燃宣言瞬间抓人，节奏轻快毒舌。",
      "【高频吐槽与情绪反差】每集穿插内心吐槽 OS 与夸张表情反差，10–15 秒一个爆点，结尾强卡点。",
    ],
    storyboardRules: [
      "【漫画分镜语法】大胆使用斜构图、大特写黑边、速度线冲击、Q版/黑化瞬间反差切镜；单段 4–6 秒保持明快节奏。",
      "【字幕/吐槽花字后期叠加】对白与内心吐槽交由后期 overlays 叠加，避免模型手绘乱码气泡。",
    ],
    segmentRules: [
      "【2D 漫剧表演张力】表情变化干脆夸张、线稿与平涂色块高度统一，严禁混入 3D 渲染或写实材质。",
    ],
  },
  cinematic_short: {
    key: "cinematic_short",
    label: "悬疑/奇观精品短片（电影感标准）",
    defaultDirectorStyle: "奇观史诗压迫流",
    defaultStyle:
      "电影级高规格光影质感，大纵深广角与克制推轨运镜，真实物理尺度反差与强沉浸环境声场。",
    recommendedSegmentSeconds: 7,
    maxRecommendedSegmentSeconds: 10,
    recommendedEpisodeSeconds: 60,
    recommendedBeatsCount: 7,
    minDialogueRatio: 0.2,
    storyRules: [
      "【氛围与悬念双钩子】前 5 秒建立强烈视觉奇观或诡异悬念，中段层层递进压迫感，结尾留余韵或细思极恐反转。",
      "【克制留白】台词惜字如金，以视觉细节、光影变化与环境声推进叙事。",
    ],
    storyboardRules: [
      "【动静极端对比】蓄势镜头（6–9 秒缓推）与爆发镜头（4–5 秒急切）交替，突出尺度反差与电影构图。",
    ],
    segmentRules: [
      "【电影感视听纪律】注重镜头呼吸感、光影层次与真实物理重心反应，声场强调环境底噪与低频冲击。",
    ],
  },
};

export function resolveFormatPreset(raw) {
  const text = String(raw || "").trim().toLowerCase();
  if (!text) return FORMAT_PRESETS[DEFAULT_FORMAT_PRESET];
  if (FORMAT_PRESETS[text]) return FORMAT_PRESETS[text];
  if (/3d|国漫|修仙|玄幻|机甲|漫剧/.test(text) && !/2d|赛璐璐|二次元/.test(text)) {
    return FORMAT_PRESETS["3d_manju"];
  }
  if (/2d|赛璐璐|二次元|日漫/.test(text)) {
    return FORMAT_PRESETS["2d_manju"];
  }
  if (/爽剧|竖屏|反转|短剧|霸总|打脸|红果/.test(text)) {
    return FORMAT_PRESETS.vertical_shuangju;
  }
  if (/奇观|悬疑|电影|精品|史诗|短片/.test(text)) {
    return FORMAT_PRESETS.cinematic_short;
  }
  return FORMAT_PRESETS[DEFAULT_FORMAT_PRESET];
}

export function formatStandardPromptBlock(formatPresetKey, stage = "plan") {
  const preset = resolveFormatPreset(formatPresetKey);
  const rules = stage === "story"
    ? preset.storyRules
    : stage === "storyboard"
      ? preset.storyboardRules
      : stage === "segment"
        ? preset.segmentRules
        : [...preset.storyRules, ...preset.storyboardRules.slice(0, 1)];
  return `【内容制作标准：${preset.label}（推荐单段 ${preset.recommendedSegmentSeconds} 秒）】\n`
    + rules.map((r) => `- ${r}`).join("\n");
}

const HOOK_SIGNAL_RE = /冲突|羞辱|退婚|巴掌|危机|爆发|骤变|血|雷|崩塌|剑|怒|嘲讽|冷笑|震惊|坠落|爆炸|异象|反杀|倒计时|破壳|苏醒|逼宫|抓|吼|刺|砸|撞|碎|死|跪|滚|亮牌|惊/;
const CLIFFHANGER_SIGNAL_RE = /悬念|卡点|反转|真相|未完|黑影|突然|猛地|下一秒|竟然|原来|睁眼|亮出|锁定|危机|杀意|冷笑|来袭|倒计时|门开了|谁/;

/**
 * 商业短剧/漫剧内容质量自动审计：
 * 在策划/分镜完成后立即评估是否符合所选形态的商业完播标准，并输出可执行整改提示。
 */
export function auditEpisodeContent({ formatPreset, storyText = "", planJson = null, boards = [], segments = {} } = {}) {
  const preset = resolveFormatPreset(formatPreset);
  const checks = [];
  const warnings = [];
  const recommendations = [];
  let score = 100;

  const boardList = Array.isArray(boards) ? boards : [];
  const segList = Object.values(segments || {}).filter((s) => s && typeof s.segment === "string");

  // 1. 0-3s 黄金开场钩子检查
  const firstText = [
    planJson?.opening_hook || planJson?.hook || "",
    boardList[0]?.summary || "",
    boardList[0]?.beat_role || "",
    ...(Array.isArray(boardList[0]?.panels) ? boardList[0].panels.map((p) => `${p.visual || ""} ${p.dialogue || ""}`) : []),
    String(storyText || "").slice(0, 260),
  ].join(" ");
  const hasOpeningHook = HOOK_SIGNAL_RE.test(firstText);
  checks.push({
    dimension: "0–3秒开场钩子",
    passed: hasOpeningHook,
    detail: hasOpeningHook ? "首段包含明确冲突/异象/情绪钩子" : "首段偏平淡铺垫，缺少前 3 秒强冲突或视觉奇观钩子",
  });
  if (!hasOpeningHook) {
    score -= 20;
    warnings.push("开场钩子偏弱：前 3 秒未见明确冲突、羞辱、异象或情绪爆发，容易导致观众划走。");
    recommendations.push("把最具冲击力的冲突瞬间或反差画面提到 s01 首帧，删掉世界观旁白铺垫。");
  }

  // 2. 镜头平均时长与快切节奏检查
  const durations = boardList.length
    ? boardList.map((b) => Number(b.duration_sec || preset.recommendedSegmentSeconds)).filter((n) => Number.isFinite(n) && n > 0)
    : segList.map((s) => Number(s.target_seconds || preset.recommendedSegmentSeconds)).filter((n) => Number.isFinite(n) && n > 0);
  if (durations.length) {
    const avgSec = Math.round((durations.reduce((a, b) => a + b, 0) / durations.length) * 10) / 10;
    const pacingOk = avgSec <= preset.maxRecommendedSegmentSeconds;
    checks.push({
      dimension: "镜头快切节奏",
      passed: pacingOk,
      detail: `平均单段 ${avgSec}s（${preset.label}建议 ≤ ${preset.maxRecommendedSegmentSeconds}s）`,
    });
    if (!pacingOk) {
      score -= 20;
      warnings.push(`单段平均时长 ${avgSec}s 偏长（${preset.label}建议 ${preset.recommendedSegmentSeconds}s 左右快切），成片容易发闷像慢动作壁纸。`);
      recommendations.push(`将超过 ${preset.maxRecommendedSegmentSeconds}s 的段落拆短，或在 assemble_episode 中用 clips 精确裁切到 2–5s 快切。`);
    }
  }

  // 3. 对白信息密度检查（防静音 MV 化）
  if (boardList.length) {
    const boardsWithDialogue = boardList.filter((b) => {
      if (Array.isArray(b.speakers) && b.speakers.length) return true;
      if (Array.isArray(b.panels) && b.panels.some((p) => String(p.dialogue || "").trim().length > 0)) return true;
      return false;
    }).length;
    const ratio = boardsWithDialogue / boardList.length;
    const dialogueOk = ratio >= preset.minDialogueRatio;
    checks.push({
      dimension: "对白与情绪密度",
      passed: dialogueOk,
      detail: `${boardsWithDialogue}/${boardList.length} 段含对白（${Math.round(ratio * 100)}%，标准 ≥ ${Math.round(preset.minDialogueRatio * 100)}%）`,
    });
    if (!dialogueOk) {
      score -= 20;
      warnings.push(`对白占比仅 ${Math.round(ratio * 100)}%，存在“静音 MV 拼图感”风险，戏剧推进力不足。`);
      recommendations.push("为关键镜头补充 ≤14 字强立场短句台词或反差内心 OS，并在 assemble_episode 开启 auto_subtitles 叠加精准中文字幕。");
    }
  }

  // 4. 结尾强卡点检查
  const lastBoard = boardList.length ? boardList[boardList.length - 1] : null;
  const endingText = [
    planJson?.cliffhanger || planJson?.ending_hook || "",
    lastBoard?.beat_role || "",
    lastBoard?.cut_out || "",
    lastBoard?.summary || "",
    ...(Array.isArray(lastBoard?.panels) ? lastBoard.panels.map((p) => `${p.visual || ""} ${p.dialogue || ""}`) : []),
    String(storyText || "").slice(-220),
  ].join(" ");
  const hasCliffhanger = CLIFFHANGER_SIGNAL_RE.test(endingText);
  checks.push({
    dimension: "结尾强卡点",
    passed: hasCliffhanger,
    detail: hasCliffhanger ? "尾段包含悬念/反转/强定格卡点" : "尾段收束偏平，缺少追更强卡点",
  });
  if (!hasCliffhanger) {
    score -= 15;
    warnings.push("结尾缺少强悬念/反转卡点，完播后追更动力弱。");
    recommendations.push("把最后一段结尾改成“新危机逼近 / 底牌刚露半角 / 狠话定格”的强卡点。");
  }

  score = Math.max(0, Math.min(100, score));
  const level = score >= 85 ? "commercial_ready" : score >= 65 ? "needs_polish" : "below_standard";
  return {
    format: preset.key,
    formatLabel: preset.label,
    score,
    level,
    checks,
    warnings,
    recommendations,
  };
}

/**
 * 从分集分镜（boards / segments.dialogue_lines）自动推导精准中文压屏字幕时间轴，
 * 供 assemble_episode(auto_subtitles=true) 直接送入 ffmpeg drawtext 管线。
 */
export function deriveAutoOverlaysFromEpisode(episodeDoc, orderedSegmentIds = [], clipSpecs = []) {
  const overlays = [];
  const segMap = episodeDoc?.segments || {};
  const boardBySeg = new Map();
  const boards = Array.isArray(episodeDoc?.storyboard?.boards) ? episodeDoc.storyboard.boards : [];
  boards.forEach((b, idx) => {
    const segId = "s" + String(b.sheet_index || idx + 1).padStart(2, "0");
    boardBySeg.set(segId, b);
  });

  let cursor = 0;
  orderedSegmentIds.forEach((segId, idx) => {
    const seg = segMap[segId] || {};
    const clip = clipSpecs[idx] || {};
    const board = boardBySeg.get(segId);

    const clipDur = Number.isFinite(Number(clip.durationSec)) && Number(clip.durationSec) > 0
      ? Number(clip.durationSec)
      : (Number.isFinite(Number(clip.trimEnd)) && Number.isFinite(Number(clip.trimStart)) && Number(clip.trimEnd) > Number(clip.trimStart))
        ? Number(clip.trimEnd) - Number(clip.trimStart)
        : Number(seg.qc?.durationSec || seg.target_seconds || board?.duration_sec || 5);

    const lines = [];
    if (Array.isArray(seg.dialogue_lines) && seg.dialogue_lines.length) {
      for (const line of seg.dialogue_lines) {
        const clean = String(line || "").trim();
        if (clean) lines.push(clean);
      }
    } else if (board && Array.isArray(board.panels)) {
      for (const p of board.panels) {
        const clean = String(p?.dialogue || "").trim();
        if (clean) lines.push(clean);
      }
    }

    if (lines.length) {
      const slot = Math.max(0.8, clipDur / lines.length);
      lines.forEach((line, lineIdx) => {
        const startSec = Math.round((cursor + lineIdx * slot) * 100) / 100;
        const endSec = Math.round(Math.min(cursor + clipDur, cursor + (lineIdx + 1) * slot - 0.05) * 100) / 100;
        if (endSec > startSec + 0.1) {
          overlays.push({
            type: "text",
            text: line,
            startSec,
            endSec,
            position: "bottom",
          });
        }
      });
    }
    cursor = Math.round((cursor + clipDur) * 100) / 100;
  });

  return overlays;
}
