/**
 * 导演工作台核心能力：导演风格预设、导演阐述拼装、分镜调度透传与段间自动衔接。
 */

export const DIRECTOR_STYLE_PRESETS = {
  "3D漫剧国漫爽燃流": {
    label: "3D漫剧国漫爽燃流",
    pacing: "剧情慢（单核微冲突跨 3–4 段深挖蓄压、拉扯与翻面，禁跑马灯快进）× 分镜快（每段 9–12 秒优先 3 个同空间硬切镜头，每镜约 3–4 秒，上限 4 镜）；以高密度对白交锋驱动推进，高潮前先抑一拍再翻面，死卡同一位质疑者笑容僵死破防反打与强断章。",
    camera: "极端低机位仰拍压迫、瞳孔/嘴角/兵器微距大特写、围观者震惊反打与能量爆发大纵深全景高频交替。",
    acting: "以角色当面对呛与第一人称内心 OS 为主线（每 10–12 秒 2–4 句紧凑交锋台词），物理反馈饱满（衣发被气浪掀飞、瞳孔骤缩、指节捏白、嘴角冷勾），拒绝站桩念词或无声哑剧。",
    sound: "高密度锋利对白（每 10–12 秒 2–4 句）配非 BGM 真实环境与群像声场烘托（寒风/旌旗、器物脆响、脚步回荡、人群哄笑→起哄→0.3 秒骤静→倒吸冷气、器物/灵压低鸣），全程无背景音乐/配乐。",
  },
  "2D漫剧表情反差流": {
    label: "2D漫剧表情反差流",
    pacing: "每段 10–12 秒内 1–4 镜硬切明快推进，以高密度吐槽对话与反差内心 OS 驱动（每 10–12 秒 2–4 句），高频切换正经高燃与夸张吐槽/社死反差，结尾强悬念卡点。",
    camera: "漫画斜构图、大特写黑边、速度线冲击与 Q 版/黑化瞬切，保持 2D 赛璐璐平涂与锐利线稿。",
    acting: "表情幅度干脆鲜明，内心吐槽与外在表情强烈反差，动作弹性利落。",
    sound: "高密度对话与吐槽咬字配轻快反差音效（咚/叮/冷场乌鸦），对白与吐槽压屏同步，全程无背景音乐/配乐。",
  },
  "动态漫高密度节奏流": {
    label: "动态漫高密度节奏流",
    pacing: "每段 10–12 秒 1–4 格高频推进，每 10 秒一个反转或金句爆点，以高密度对白/OS/旁白（每 10–12 秒 2–4 句）驱动画面翻页与推拉震屏，结尾强断章卡点。",
    camera: "条漫精绘构图配急推眼神、缓拉揭示全貌与局部粒子特效（流光/雷电/速度线），保持人物脸部稳态不变形。",
    acting: "重点突出关键帧微表情反差与局部动效（眨眼、冷笑、拔剑亮光），避免要求复杂多主体长镜头打斗。",
    sound: "高密度配音对白与吐槽重音托底，穿插震屏低频、翻页/闪现音效与反转 0.3 秒骤停，全程无背景音乐/配乐。",
  },
  "强反转爽剧快切流": {
    label: "强反转爽剧快切流",
    pacing: "剧情慢（单核微冲突跨 3–4 段层层蓄压与加码立赌）× 分镜快（每段 9–12 秒优先 3 个同空间硬切镜头，每镜约 3–4 秒）；以高频对白正反打推进，先抑一拍假落空再骤静翻面，死卡反派笑容僵死与阶梯破防强断章。",
    camera: "正反打密集切换、急推特写锁定眼神与反应、低机位仰拍强化压迫感，少无意义空镜。",
    acting: "情绪反差鲜明，每 10–12 秒安排 2–4 句针锋相对短句台词/OS，台词前留 0.3 秒冷场蓄力，眼神骤冷或瞳孔骤缩要有明确触发点。",
    sound: "高密度干脆对手戏对白配非 BGM 真实环境与群像声场烘托（摔杯/器物脆响、脚步回荡、人群哄笑→起哄→0.3 秒骤静→倒吸冷气）与反转重低音顿点，全程无背景音乐/配乐。",
  },
  "冷峻悬疑克制流": {
    label: "冷峻悬疑克制流",
    pacing: "慢起蓄压（8–12 秒缓推长镜）与突然打破寂静（5–6 秒急切）交替，重视呼吸与悬停感。",
    camera: "克制固定机位与极缓慢推轨，善用门框/雨幕/阴影前景遮挡制造窥视感与压迫感。",
    acting: "外冷内紧，禁止夸张表情；用视线游移、呼吸微顿、手指收紧传递心理暗涌。",
    sound: "环境底噪（雨滴、风声、钟摆、脚步）清晰压迫，对白前留白，以静衬动，全程无背景音乐/配乐。",
  },
  "东方武侠电影感": {
    label: "东方武侠电影感",
    pacing: "动静极端对比：对峙蓄势拉长（8–12 秒），出招交锋极短促凌厉（5–7 秒），收刀后留余韵定格。",
    camera: "雨夜/逆光剪影、大远景孤影与兵器/眼神大特写强烈对切，动作瞬间微慢镜接利落甩镜。",
    acting: "沉稳肃杀，身姿有重量感；先看手、再抬眼、最后开口，惜字如金。",
    sound: "风声雨声、衣袂猎猎、刀锋出鞘金属鸣响与骤然万籁俱寂形成张力，全程无背景音乐/配乐。",
  },
  "细腻情感长镜流": {
    label: "细腻情感长镜流",
    pacing: "自然生活流呼吸感（8–12 秒为主），在情绪破防点放慢节奏给足反应时间，结尾温暖留白。",
    camera: "贴近人物呼吸的轻微手持跟拍、浅景深暖光特写，尽量不打断表演连贯性。",
    acting: "真诚克制，重视说不出口的停顿、喉结微动、泛红眼眶与欲言又止的眼神闪躲。",
    sound: "真实生活环境音托底，轻呼吸与细微动作声清晰可闻，全程无背景音乐/配乐。",
  },
  "奇观史诗压迫流": {
    label: "奇观史诗压迫流",
    pacing: "先立宏大体量（8–10 秒），再切人物渺小仰望（6–8 秒），最后交互奇观爆发（8–12 秒）。",
    camera: "极端低机位仰拍与大纵深广角突出尺度反差，宏大缓慢摇移与气流震颤镜头结合。",
    acting: "身体姿态随巨物压迫产生真实重心反应（后退半步、衣发被气流吹乱、仰头凝视）。",
    sound: "低频轰鸣、狂风呼啸、沉重振翅/脚步震动贯穿声场，凸显物理体量感，全程无背景音乐/配乐。",
  },
  "自由发挥（由剧情决定）": null,
};

export function resolveDirectorStylePreset(styleName) {
  const key = String(styleName || "").trim();
  if (!key || !Object.prototype.hasOwnProperty.call(DIRECTOR_STYLE_PRESETS, key)) return null;
  return DIRECTOR_STYLE_PRESETS[key];
}

export function formatDirectorTreatmentBlock({ directorStyle = "", directorTreatment = "" } = {}) {
  const preset = resolveDirectorStylePreset(directorStyle);
  const custom = String(directorTreatment || "").trim();
  const lines = [];
  if (preset) {
    lines.push(`导演风格预设：${preset.label}`);
    lines.push(`- 节奏与长短句：${preset.pacing}`);
    lines.push(`- 摄影与运镜：${preset.camera}`);
    lines.push(`- 表演执导：${preset.acting}`);
    lines.push(`- 声音与留白：${preset.sound}`);
  }
  if (custom) {
    lines.push(preset ? `本剧/本集导演阐述补充：${custom}` : custom);
  }
  return lines.join("\n").trim();
}

export function extractBoardDirectorMeta(board) {
  if (!board || typeof board !== "object") return null;
  const meta = {
    beat_role: String(board.beat_role || "").trim(),
    emotion_arc: String(board.emotion_arc || "").trim(),
    camera_plan: String(board.camera_plan || "").trim(),
    acting_notes: String(board.acting_notes || "").trim(),
    sound_design: String(board.sound_design || "").trim(),
    cut_in: String(board.cut_in || "").trim(),
    cut_out: String(board.cut_out || "").trim(),
  };
  return Object.values(meta).some(Boolean) ? meta : null;
}

export function buildVisualBriefFromBoard(board) {
  if (!board || typeof board !== "object") return "";
  const parts = [];
  const meta = extractBoardDirectorMeta(board);
  if (meta) {
    const header = [
      meta.beat_role ? `戏剧功能：${meta.beat_role}` : "",
      meta.emotion_arc ? `情绪曲线：${meta.emotion_arc}` : "",
    ].filter(Boolean).join("｜");
    if (header) parts.push(`【本段导演调度】${header}`);
    if (meta.camera_plan) parts.push(`运镜与动机：${meta.camera_plan}`);
    if (meta.acting_notes) parts.push(`表演执导：${meta.acting_notes}`);
    if (meta.sound_design) parts.push(`声画与静默：${meta.sound_design}`);
    if (meta.cut_in) parts.push(`入画衔接：${meta.cut_in}`);
  }
  if (board.summary) parts.push(`画面概要：${board.summary}`);
  if (Array.isArray(board.panels) && board.panels.length) {
    for (const p of board.panels) {
      const line = [
        p.panel_no || p.panel_index,
        p.shot_type,
        p.camera ? `机位/运镜：${p.camera}` : "",
        p.visual || p.action,
      ].filter(Boolean).join("｜");
      if (line) parts.push(line);
    }
  }
  if (meta?.cut_out) parts.push(`出画定格：${meta.cut_out}`);
  return parts.join("\n").trim() || board.image_prompt || "";
}

export function buildDirectorBriefFromBoard(board) {
  if (!board || typeof board !== "object") return "";
  const parts = [];
  const meta = extractBoardDirectorMeta(board);
  if (meta) {
    const header = [
      meta.beat_role ? `戏剧功能：${meta.beat_role}` : "",
      meta.emotion_arc ? `情绪曲线：${meta.emotion_arc}` : "",
    ].filter(Boolean).join("｜");
    if (header) parts.push(`【本段导演调度】${header}`);
    if (meta.camera_plan) parts.push(`运镜与动机：${meta.camera_plan}`);
    if (meta.acting_notes) parts.push(`表演执导：${meta.acting_notes}`);
    if (meta.sound_design) parts.push(`声画与静默：${meta.sound_design}`);
    if (meta.cut_in) parts.push(`入画衔接：${meta.cut_in}`);
  }
  if (board.summary) parts.push(`剧情概要：${board.summary}`);
  if (Array.isArray(board.panels) && board.panels.length) {
    for (const p of board.panels) {
      const line = [
        p.panel_no,
        p.shot_type,
        p.camera ? `机位/运镜：${p.camera}` : "",
        p.visual,
        p.dialogue ? `台词：${p.dialogue}` : "",
      ].filter(Boolean).join("｜");
      if (line) parts.push(line);
    }
  }
  if (meta?.cut_out) parts.push(`出画定格：${meta.cut_out}`);
  return parts.join("\n").trim() || board.image_prompt || "";
}

export function buildSegmentDirectorContext(episodeDoc, segmentId, sortSegmentIds) {
  const segmentsMap = episodeDoc?.segments || {};
  const ordered = sortSegmentIds({ ...segmentsMap, [segmentId]: segmentsMap[segmentId] || { segment: segmentId } });
  const idx = ordered.indexOf(segmentId);
  const total = ordered.length;
  const current = segmentsMap[segmentId] || {};
  const prevId = idx > 0 ? ordered[idx - 1] : null;
  const nextId = idx >= 0 && idx < total - 1 ? ordered[idx + 1] : null;
  const prevRec = prevId ? segmentsMap[prevId] : null;
  const nextRec = nextId ? segmentsMap[nextId] : null;

  const position = idx >= 0 ? `第 ${idx + 1}/${total} 段（${segmentId}）` : segmentId;
  const beatRole = current.director?.beat_role || "";
  const emotionArc = current.director?.emotion_arc || "";

  let autoContinuity = "";
  if (prevRec) {
    if (prevRec.director?.cut_out) {
      autoContinuity = `紧接上一段（${prevId}）出画定格：${prevRec.director.cut_out}`;
    } else if (typeof prevRec.brief === "string" && prevRec.brief.trim()) {
      const tailLine = prevRec.brief.trim().split("\n").filter(Boolean).slice(-1)[0] || "";
      if (tailLine) autoContinuity = `紧接上一段（${prevId}）结尾：${tailLine.slice(0, 160)}`;
    }
  }

  let nextCutHint = "";
  if (nextRec) {
    if (nextRec.director?.cut_in) {
      nextCutHint = `为下一段（${nextId}）预留衔接：${nextRec.director.cut_in}`;
    } else if (nextRec.director?.beat_role) {
      nextCutHint = `下一段（${nextId}）将转入「${nextRec.director.beat_role}」，本段结尾请留出呼吸与剪辑切点。`;
    }
  }

  return {
    position,
    index: idx + 1,
    total,
    beatRole,
    emotionArc,
    prevSegment: prevId,
    nextSegment: nextId,
    autoContinuity,
    nextCutHint,
  };
}

export function normalizeOrderedBeats(rawBeats) {
  if (rawBeats == null || rawBeats === "") return [];
  let parsed = rawBeats;
  if (typeof rawBeats === "string") {
    const trimmed = rawBeats.trim();
    if (!trimmed) return [];
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      throw new Error("beats 必须为合法 JSON 数组（每项包含 action、可选 duration_sec/camera/emotion/sound/transition）");
    }
  }
  if (!Array.isArray(parsed)) {
    throw new Error("beats 必须为有序数组（每段建议 1–3 个连续节拍）");
  }
  const normalized = [];
  parsed.forEach((item, idx) => {
    if (typeof item === "string" && item.trim()) {
      normalized.push({
        order: idx + 1,
        duration_sec: null,
        action: item.trim(),
        camera: "",
        emotion: "",
        sound: "",
        transition: "",
      });
      return;
    }
    if (!item || typeof item !== "object") {
      throw new Error(`beats[${idx}] 必须为对象或非空动作描述字符串`);
    }
    const action = String(item.action || item.visual || item.description || "").trim();
    if (!action) {
      throw new Error(`beats[${idx}] 缺少 action 动作描述`);
    }
    const durRaw = Number(item.duration_sec ?? item.durationSec ?? item.seconds);
    const duration_sec = Number.isFinite(durRaw) && durRaw > 0 && durRaw <= 30 ? Math.round(durRaw * 10) / 10 : null;
    normalized.push({
      order: Number.isFinite(Number(item.order)) ? Number(item.order) : idx + 1,
      duration_sec,
      action,
      camera: String(item.camera || item.shot_type || "").trim(),
      emotion: String(item.emotion || "").trim(),
      sound: String(item.sound || item.sound_design || "").trim(),
      transition: String(item.transition || "").trim(),
    });
  });
  normalized.sort((a, b) => a.order - b.order);
  return normalized.map((b, i) => ({ ...b, order: i + 1 }));
}

export function buildTemporalBeatsBlock(beats, brief, fallbackSeconds = 8) {
  const warnings = [];
  const arrowMatches = typeof brief === "string" ? brief.match(/→|->|=>/g) : null;
  if (arrowMatches && arrowMatches.length >= 3 && beats.length === 0) {
    warnings.push(
      `brief 中包含 ${arrowMatches.length} 次连续阶段跳变（→），单段塞入过多形态/事件极易导致时序回闪或重复帧；建议拆成多段或改用 1–3 个有序 beats。`,
    );
  }
  if (!beats.length) {
    return {
      block: "",
      derivedBrief: "",
      beatTimeline: [],
      plannedDurationSec: null,
      warnings,
    };
  }
  if (beats.length > 3) {
    warnings.push(`当前分段包含 ${beats.length} 个 beats（建议单段 1–3 个连续节拍），过多事件容易引发时序错乱，建议拆分为多段。`);
  }
  const hasExplicitDurs = beats.some((b) => b.duration_sec != null);
  const defaultPerBeat = Math.max(1.5, Math.round((fallbackSeconds / beats.length) * 10) / 10);
  let cursor = 0;
  const timeline = beats.map((b) => {
    const dur = b.duration_sec != null ? b.duration_sec : defaultPerBeat;
    const startSec = Math.round(cursor * 10) / 10;
    const endSec = Math.round((cursor + dur) * 10) / 10;
    cursor = endSec;
    return {
      order: b.order,
      startSec,
      endSec,
      durationSec: dur,
      action: b.action,
      ...(b.camera ? { camera: b.camera } : {}),
      ...(b.emotion ? { emotion: b.emotion } : {}),
      ...(b.sound ? { sound: b.sound } : {}),
      ...(b.transition ? { transition: b.transition } : {}),
    };
  });
  const totalSec = Math.round(cursor * 10) / 10;
  if (totalSec > 12) {
    warnings.push(`beats 累计时长 ${totalSec}s 偏长（单段建议 4–10s），长单段易出现姿态重复或空镜，建议拆段。`);
  }
  const lines = timeline.map((b) => {
    const extras = [
      b.camera ? `景别/运镜：${b.camera}` : "",
      b.emotion ? `情绪：${b.emotion}` : "",
      b.sound ? `声音：${b.sound}` : "",
      b.transition ? `过渡：${b.transition}` : "",
    ].filter(Boolean);
    return `- [${b.startSec}s–${b.endSec}s] Beat ${b.order}：${b.action}${extras.length ? `（${extras.join("；")}）` : ""}`;
  });
  return {
    block: [
      "【本段严格时序节拍（严格按时间顺序单向推进，严禁倒叙、回闪、退回已结束状态或重复前置镜头）】",
      ...lines,
    ].join("\n"),
    derivedBrief: timeline.map((b) => `Beat ${b.order}：${b.action}`).join("\n"),
    beatTimeline: timeline,
    plannedDurationSec: hasExplicitDurs ? Math.round(totalSec) : null,
    warnings,
  };
}

export function buildStyleLockBlock({ style = "", styleLock = true, styleNegative = "" } = {}) {
  const cleanStyle = String(style || "").trim();
  const cleanNeg = String(styleNegative || "").trim();
  if (styleLock === false || (!cleanStyle && !cleanNeg)) {
    return { applied: false, profile: null, block: "", negativeSummary: "" };
  }
  const lower = cleanStyle.toLowerCase();
  const is2D = /2d|赛璐璐|二次元|日漫|国漫|手绘|平涂|漫画|anime|cel/.test(lower);
  const is3D = /3d|写实|电影|实拍|cg|仙侠|虚幻|unreal|photoreal|live/.test(lower);
  let profile = "custom";
  let autoNeg = "严禁中途切换渲染体系、画风漂移、材质突变或引入不协调的平面贴纸/过曝白洞。";
  if (is2D && !is3D) {
    profile = "2d_cel";
    autoNeg = "严格锁定 2D 赛璐璐平涂画风与清晰闭合轮廓线；严禁漂移为厚涂、油画笔触、3D写实渲染、写实皮肤毛孔或混合画风。";
  } else if (is3D) {
    profile = "3d_cinematic";
    autoNeg = "严格锁定 3D 电影级物理光照与立体材质；严禁混入 2D 平面光环、卡通描边、贴纸式特效、过曝白洞或失控炫光。";
  }
  const lines = [];
  if (cleanStyle) lines.push(`锁定目标画风：${cleanStyle}`);
  lines.push(`硬性负向画风约束：${autoNeg}`);
  if (cleanNeg) lines.push(`附加负向禁忌：${cleanNeg}`);
  return {
    applied: true,
    profile,
    block: "【画风硬锁定与负向约束（跨镜头严禁漂移）】\n" + lines.join("\n"),
    negativeSummary: cleanNeg ? `${autoNeg} ${cleanNeg}` : autoNeg,
  };
}

export function buildSubjectStateBlock(subjectState) {
  const text = typeof subjectState === "string"
    ? subjectState.trim()
    : (subjectState && typeof subjectState === "object"
      ? Object.entries(subjectState)
          .filter(([, v]) => v != null && String(v).trim())
          .map(([k, v]) => `${k}：${String(v).trim()}`)
          .join("；")
      : "");
  if (!text) return { text: "", block: "" };
  return {
    text,
    block: `【跨段主体形态锁定（严禁同段内出现矛盾形态或退回前置阶段）】\n${text}`,
  };
}

export function classifyUpstreamFailure(errorMessage) {
  const raw = String(errorMessage || "");
  const lower = raw.toLowerCase();
  if (/policy|safety|content.?filter|blocked|敏感|违规|审核|prohibited|unsafe/.test(lower)) {
    return {
      category: "POLICY_OR_SAFETY",
      advice: "检测到可能的内容安全/策略误杀：请将敏感实体或冲突动词改写为中性视觉描述（如以“金色神禽/古玉灵兽/光影对峙”替代易触发词），或直接调用 produce_segment 并传入结构化有序 beats 数组逐段出片（不要退回裸写整段长 brief）。",
    };
  }
  if (/parse|schema|json|validation|format|结构|解析/.test(lower)) {
    return {
      category: "SCHEMA_OR_PARSE",
      advice: "检测到上游结构化输出解析失败：建议缩减单次 max_sheets（如设为 3–4）重试，或保留策划节奏结构，直接用 produce_segment 配合有序 beats 数组（每段 1–3 个节拍）逐段出片。",
    };
  }
  return {
    category: "UPSTREAM_ERROR",
    advice: "可稍后重试，或直接调用 produce_segment 配合有序 beats 数组（每段 1–3 个节拍）逐段出片以保持结构可控。",
  };
}

export function buildStoryReviewChecklist(contentAudit = null) {
  const checks = Array.isArray(contentAudit?.checks) ? contentAudit.checks : [];
  const findFailed = (kw) => checks.filter((c) => !c.passed && String(c.dimension || "").includes(kw));
  const formatItem = (dimension, check, kwList = []) => {
    const failed = kwList.flatMap((kw) => findFailed(kw));
    const uniqueFailed = Array.from(new Map(failed.map((c) => [c.dimension, c])).values());
    return {
      dimension,
      passed: uniqueFailed.length === 0,
      check: uniqueFailed.length
        ? `${check}（自动审计未通过：${uniqueFailed.map((c) => c.detail || c.message || c.dimension).join("；")}）`
        : check,
    };
  };
  return [
    formatItem(
      "赌注与规则参照系前置",
      "前 10 秒是否通过角色交锋把具体赌注/危机后果与衡量高低的明确参照系（门槛/及格线/对比对象）说透。",
      ["赌注", "规则"],
    ),
    formatItem(
      "冲突角色闭环（禁一次性路人甲）",
      "开场挑衅/质疑者是否使用有名字或已定妆角色，并在反转后 1–2 镜切回同一位质疑者的破防反应。",
      ["冲突角色闭环"],
    ),
    formatItem(
      "剧情慢 × 分镜快微回合呼吸感",
      "1 个核心微冲突是否拆成多轮蓄压—拉扯—翻面，且单段 9–10 秒优先安排 2–3 个同空间硬切镜头、避免静音水段。",
      ["呼吸感", "水段", "快切", "钩子"],
    ),
    formatItem(
      "对白主导与潜台词 / 反口号",
      "剧情是否以角色对白交锋与第一人称 OS 为主体（对白占比达标、每 10–12 秒 2–4 句紧凑台词），且直指利益筹码、无空洞网文口号、单段说话人 ≤ 3 名、无第三人称旁白。",
      ["对白", "台词", "口号", "旁白", "说话人"],
    ),
    formatItem(
      "主角反差戏眼与爆款套路轮换",
      "前 2 段是否落地带利益筹码或反差张力的金句/反套路动作，且多元爽点交替轮换不单调。",
      ["主角", "爽点", "套路", "断章"],
    ),
    formatItem(
      "无 BGM 真实气氛声场与符号化道具",
      "是否写清真实物理环境音与群像声场（拒绝干瘪默片与非法 BGM），且文字/数字道具已做符号化保底。",
      ["BGM", "音乐", "配乐"],
    ),
  ];
}

export function buildReviewAuditChecklist(segmentRecord, prevSegmentRecord, qc = null, styleLockInfo = null) {
  const director = segmentRecord?.director || {};
  const list = [
    {
      dimension: "开场前3秒防穿模/防扭身核验（密集帧 openingSheet）",
      check: "逐帧核对 openingSheet（前 3 秒 4fps 密集帧）与本段分镜第 1 格：起帧朝向、机位和左右站位是否顺应分镜，有无 0.1–1.5 秒原地 180° 扭身形变、下肢穿进地面/台阶、垂直下沉出画或背景人群同步镜像克隆抬手。",
    },
    {
      dimension: "音轨与角色年龄声线核验（必须实听实际音频）",
      check: "实际试听成片音轨（绝不以台词脚本代替），核对每个说话人的音色年龄感（如 5 岁幼童奶音 vs 成年人）、男女声归属是否全程稳定，有无中途变声、串龄、嘴型错配或非法 BGM。",
    },
    {
      dimension: "分镜图逐格对照核验（景别/光点与道具状态/表情强度）",
      check: "逐格将成片 contactSheet/关键帧 与本段分镜图并排对照：每格景别是否拉太远、主体占比是否一致、道具发光点位置/激活态是否跳位（如底点误跳碑顶）、关键人物表情强度是否到位且无多余烟雾贴片。",
    },
    {
      dimension: "景别与构图",
      check: director.camera_plan
        ? `核对是否执行了预定运镜与构图：${director.camera_plan}`
        : "核对首/中/尾帧景别变化是否清晰、主体构图是否有张力且未裁切关键五官/道具。",
    },
    {
      dimension: "表演与情绪张力",
      check: director.acting_notes
        ? `核对微表情、视线落点与表演节奏是否到位：${director.acting_notes}`
        : "核对人物眼神、嘴型与肢体反应是否符合本段情绪强度，避免呆板站桩。",
    },
    {
      dimension: "跨段视觉连续性",
      check: prevSegmentRecord?.lastFrame
        ? `将本段首帧与上一段（${prevSegmentRecord.segment}）尾帧对照：检查服装、发型、主道具与光影色温是否跳变。`
        : "核对本段首/中/尾帧之间的人物服装、脸部特征与核心道具是否稳定无畸变。",
    },
    {
      dimension: "出画切点与声画节奏",
      check: director.cut_out || director.sound_design
        ? `核对尾帧定格与声画节点：${[director.cut_out, director.sound_design].filter(Boolean).join("；")}`
        : "核对结尾是否留出干净的剪辑切点、无突然截断台词或画面闪烁。",
    },
  ];
  if (styleLockInfo?.applied) {
    list.push({
      dimension: "画风锁定核验",
      check: `对照 contactSheet 逐秒检查是否满足画风锁（${styleLockInfo.profile}）：${styleLockInfo.negativeSummary}`,
    });
  }
  if (segmentRecord?.subject_state) {
    list.push({
      dimension: "主体形态一致性",
      check: `核对全段主体形态是否严格符合设定「${segmentRecord.subject_state}」，无倒退或形态分裂。`,
    });
  }
  if (qc && Array.isArray(qc.warnings) && qc.warnings.length) {
    list.push({
      dimension: "自动质检告警（ffmpeg）",
      check: qc.warnings.join("；"),
    });
  }
  return list;
}
