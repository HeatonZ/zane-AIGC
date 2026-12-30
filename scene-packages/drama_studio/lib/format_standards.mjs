/**
 * 商业短剧与漫剧通用内容标准引擎（统一配置驱动，默认优先 3D 漫剧，全覆盖竖屏爽剧、2D 漫剧、动态漫与悬疑奇观精品短片）。
 *
 * 覆盖四件事：
 * 1. 统一形态标准预设（FORMAT_PRESETS）+ 通用参数覆盖（format_overrides）：
 *    所有体裁共享同一套 schema（推荐画幅、快切时长、对白密度、画风负向锁、动态审计权重、自适应压屏字幕样式与分阶段硬约束）。
 * 2. 分阶段标准提示词块（formatStandardPromptBlock）：向 story / plan / storyboard / segment 精准注入对应标准。
 * 3. 内容质量自动审计与可选硬门禁（auditEpisodeContent / assertContentGate）：按体裁动态加权评估，支持 strict_content_gate 拦截不达标稿件。
 * 4. 自适应后期字幕/压屏推导（deriveAutoOverlaysFromEpisode）：按体裁、画幅与自定义样式自动生成精准中文叠加层。
 */

export const DEFAULT_FORMAT_PRESET = "3d_manju";
export const MIN_EPISODE_SECONDS = 15;
export const MAX_EPISODE_SECONDS = 600;
export const MIN_EPISODE_BEATS = 2;
export const MAX_EPISODE_BEATS = 100;
export const MAX_STORYBOARD_SHEETS = 100;
export const MAX_SPEAKERS_PER_SEGMENT = 3;
export const MAX_VOICES_PER_SEGMENT = 3;

export function parseEpisodeSeconds(raw, { strict = false } = {}) {
  if (raw === undefined || raw === null || raw === "") return null;
  const n = Number(raw);
  if (!Number.isFinite(n)) {
    if (strict) throw new Error(`单集目标时长 episode_seconds 无效（${raw}），请填写 ${MIN_EPISODE_SECONDS}–${MAX_EPISODE_SECONDS} 秒（最高 10 分钟）之间的数字`);
    return null;
  }
  const rounded = Math.round(n);
  if (rounded < MIN_EPISODE_SECONDS || rounded > MAX_EPISODE_SECONDS) {
    if (strict) {
      throw new Error(`单集目标时长超出支持范围（${rounded} 秒）：单集支持 ${MIN_EPISODE_SECONDS}–${MAX_EPISODE_SECONDS} 秒（最高 10 分钟）`);
    }
    return Math.min(MAX_EPISODE_SECONDS, Math.max(MIN_EPISODE_SECONDS, rounded));
  }
  return rounded;
}

export function parseTargetBeats(raw, { strict = false } = {}) {
  if (raw === undefined || raw === null || raw === "") return null;
  const n = Number(raw);
  if (!Number.isFinite(n)) {
    if (strict) throw new Error(`目标节拍数 target_beats 无效（${raw}），请填写 ${MIN_EPISODE_BEATS}–${MAX_EPISODE_BEATS} 之间的整数`);
    return null;
  }
  const rounded = Math.round(n);
  if (rounded < MIN_EPISODE_BEATS || rounded > MAX_EPISODE_BEATS) {
    if (strict) {
      throw new Error(`目标节拍数超出支持范围（${rounded} 拍）：支持 ${MIN_EPISODE_BEATS}–${MAX_EPISODE_BEATS} 拍`);
    }
    return Math.min(MAX_EPISODE_BEATS, Math.max(MIN_EPISODE_BEATS, rounded));
  }
  return rounded;
}

export function deriveTargetBeatsForDuration(targetSeconds, formatPreset = null, explicitTargetBeats = null) {
  const explicit = parseTargetBeats(explicitTargetBeats, { strict: false });
  if (explicit !== null) return explicit;
  const sec = parseEpisodeSeconds(targetSeconds, { strict: false }) ?? Number(formatPreset?.recommendedEpisodeSeconds || 60);
  const recSeg = Math.max(4, Number(formatPreset?.recommendedSegmentSeconds || 12));
  const maxSeg = Math.max(recSeg, Number(formatPreset?.maxRecommendedSegmentSeconds || 15));
  const derived = Math.max(
    MIN_EPISODE_BEATS,
    Math.round(sec / recSeg),
    Math.ceil(sec / maxSeg),
  );
  return Math.min(MAX_EPISODE_BEATS, derived);
}

export const FORMAT_PRESETS = {
  neutral: {
    key: "neutral",
    label: "中性生产工具模式（不注入内置爽剧套路/禁BGM/禁旁白约束）",
    neutral: true,
    defaultDirectorStyle: "自由发挥（由剧情决定）",
    defaultStyle: "",
    characterModelingStandard: "",
    defaultRatio: "9:16 (Portrait Widescreen)",
    styleLockNegative: "",
    recommendedSegmentSeconds: 10,
    maxRecommendedSegmentSeconds: 15,
    recommendedEpisodeSeconds: 60,
    recommendedBeatsCount: 6,
    payoffIntervalSeconds: 0,
    minDialogueRatio: 0,
    minDialogueLinesPer10s: 0,
    minStoryDialogueRatio: 0,
    allowNarration: true,
    allowInnerMonologue: true,
    allowBackgroundMusic: true,
    auditWeights: { openingHook: 0, pacing: 100, dialogueDensity: 0, cliffhanger: 0 },
    subtitleStyle: { position: "bottom", fontSize: 40, color: "#FFFFFF", speakerPrefix: false },
    storyRules: [],
    storyboardRules: [],
    segmentRules: [],
  },
  "3d_manju": {
    key: "3d_manju",
    label: "3D 漫剧（国漫竖屏爽燃标准）",
    defaultDirectorStyle: "3D漫剧国漫爽燃流",
    defaultStyle:
      "国漫3D高精电影级渲染（虚幻5/追光/若森级PBR材质、发丝与布料微动态），高对比戏剧体积光与冷暖边缘轮廓光，竖屏大特写与极端低机位压迫构图，角色五官服饰跨镜头零漂移。",
    characterModelingStandard:
      "顶级国漫3D电影级角色建模与颜值标准（虚幻5/追光/若森/玄机级精模）：五官立体精致、黄金骨相比例、高颜值俊美耐看（绝非路人脸或网红蛇精脸），眼神清澈有神带高光反射与自然次表面散射（SSS）通透肌肤质感；发丝根根分明且有自然蓬松层次与微动态，服饰刺绣/织物纹理/金属饰件/配饰细节考究贴合人设；身材比例修长挺拔、姿态自然有气场；三视图/定妆照正面与侧背面五官发型服饰高度一致，严禁畸形崩脸、斗鸡眼、五官模糊、塑料蜡像皮、廉价低模锯齿或油腻畸变。",
    defaultRatio: "9:16 (Portrait Widescreen)",
    styleLockNegative: "严禁混入2D平面光环、卡通贴片、过曝白洞、塑料蜡像感或廉价低模锯齿",
    recommendedSegmentSeconds: 12,
    maxRecommendedSegmentSeconds: 15,
    recommendedEpisodeSeconds: 60,
    recommendedBeatsCount: 5,
    payoffIntervalSeconds: 10,
    minDialogueRatio: 0.8,
    minDialogueLinesPer10s: 1.2,
    minStoryDialogueRatio: 0.45,
    allowNarration: false,
    allowInnerMonologue: true,
    allowBackgroundMusic: false,
    auditWeights: { openingHook: 25, pacing: 20, dialogueDensity: 30, cliffhanger: 25 },
    subtitleStyle: { position: "bottom", fontSize: 42, color: "#FFFFFF", speakerPrefix: false },
    storyRules: [
      "【0–3秒必杀入戏】严禁世界观旁白和慢热铺垫！首帧直接砸进高冲突/羞辱/退婚/危机/异象名场面（先爆冲突、再在对抗中自然交代身份）。",
      "【对白驱动主线（对白占比 ≥ 60%–70%，拒绝默片式剧情）】整集剧情以角色你来我往的当面交锋对白与第一人称内心 OS 为主体（对白/OS 占比 ≥ 60%–70%），动作描写只做台词前后的微表情与物理反馈，禁止大段纯动作流水账或哑剧式推进。",
      "【严禁第三人称旁白，允许第一人称内心戏】禁止第三人称上帝视角旁白、画外音复述剧情或纪录片式解说！必须由画面内角色直接张口说第一人称台词，或用该角色本人声线的第一人称内心独白/心声（OS，角色闭嘴、以眼神与微表情配合）推进冲突。",
      "【高密度短句金句】单句台词 ≤ 14 字，句句带立场、压迫、嘲讽或信息差；拒绝寒暄与说明书式解释；每轮冲突回合以 2–4 句短促交锋对白/OS 推进，每集安排多句强情绪反杀金句与反差第一人称内心 OS。",
      "【单核事件拆碎，拒绝名场面跑马灯】一集只聚焦 1 个核心冲突事件（最多 1 主 1 副），通过「蓄压（轻视/加码立赌/拱火）→ 小爽（局部反刺/微异常）→ 反扑（反派强撑升级）→ 大爽（彻底破防/阶梯变脸）→ 断章钩子」的多轮微回合把一件事演透，严禁无铺垫连切多个大事件或堆砌高光集锦。",
      "【剧情慢 × 分镜快双轨节奏】严格区分“剧情推进速度”与“分镜剪辑节奏”：1 个核心微冲突应跨 3–4 段深挖蓄压、拉扯与翻面（禁跑马灯快进），但单段 9–10 秒内优先安排 3 个同空间硬切镜头（每镜约 3 秒：极端低机位压迫 ↔ 手/眼/道具微距 ↔ 围观/反派反应反打），兼顾剧情深度与快切抓力。",
      "【高频交锋对白 + 非 BGM 真实气氛声场】单段（10–12 秒）优先 2–4 句紧凑交锋对白/第一人称 OS（单句 ≤ 14 字、总字数约 35–60 字留出 0.3 秒反转音效气口，单段说话人 ≤ 3 名保音色锁定，且同一 3 秒镜头内避免同一角色既张口说话又切闭嘴 OS 引发口型冲突）；在严禁 BGM 的前提下，强制在 sound_design 与画面动作中写出真实物理环境音与群像声场（风雪/旌旗、器物坠地、脚步回荡、人群哄笑→起哄→0.3 秒骤静→倒吸冷气、器物低鸣），严禁把无 BGM 拍成干瘪真空默片。",
      "【短剧/漫剧爆款常用套路库】按剧情有机组合 5 套高留存经典结构（不生硬喊口号）：① 黄金 3 秒死局倒计时 + 穿书/弹幕式内心 OS（开局即生死危机与内外反差）；② 踩一捧一 + 反派立死规 + 围观拱火（先立门槛参照系与全场嘲讽压迫）；③ 装乖反杀 + 反向加码架火烤（主角反问顺杆挖坑，逼反派当众立毒誓自己跳坑）；④ 先抑一拍再翻面（高潮前先给 1 秒假落空与台下爆笑，再 0.3 秒骤静炸出首兆、死卡反派笑容僵死强断章）；⑤ 嘴硬质疑 → 二次加倍打脸 → 围观迪化脑补 → 大人物意外护短（阶梯释放，不一口气抖完）。",
      "【3D 漫剧视觉奇观与阶梯反应并重】视觉奇观（灵压气浪、瞳孔微距、神兵体积光等）必须服务于冲突爆发节点，切忌无蓄力干炸；爆发前后必须给足反派与围观者的阶梯式变脸反应（轻蔑→狐疑→嘴硬→破防）。",
    ],
    storyboardRules: [
      "【对白驱动分镜（≥80% 分段含台词交锋）】至少 80% 的分段必须承载明确对白/OS 交锋（每段 10–12 秒优先 2–4 句、正反打切镜），严禁拆镜时删空台词或改拍静音动作戏。",
      "【3D 漫剧 1–4 镜硬切节奏】每段 10–12 秒（上限 15 秒）按剧情松紧灵活拆为 1–4 个高张力硬切镜头（对应 1 张 1–4 格分镜图，最多 4 镜，不硬凑），交替使用「极端低机位仰拍压迫 → 瞳孔/嘴角/手部微距大特写 → 反派/围观者震惊反打 → 能量爆发全景」，严禁慢动作壁纸镜头。",
      "【表演具体到微表情与物理反馈】禁止只写“震惊/霸气/愤怒”，必须写清瞳孔骤缩、衣发被气浪掀飞、指节捏白、嘴角冷勾、后退半步等可拍物理动作。",
      "【文字/数值/身份卡交后期叠加】角色身份头衔、修为等级、大额金额、宗门红章与对白字幕不要强行在画面里画死，保持画面干净并在台词/面板里写清文本，交由 assemble_episode overlays 精准压屏。",
      "【打破“一句一镜”乒乓：穿插无台词反应镜与动作插切】关键转折/压迫/反转处主动插入 1.2–1.8s 纯动作或反应镜头（dialogue: []，闭嘴眼神与手部/道具细节），与对白镜及纯 OS 镜交替推进，杜绝站桩念完一句硬切。",
    ],
    segmentRules: [
      "【3D 漫剧镜头节奏（1–10 秒按戏份自由分配）】每镜支持 1–10 秒灵活时长（1–2s 短反应/道具微距插切，3–5s 常规对白交锋，5–10s 情绪递进与自然呼吸停顿长镜头，不强制统一 3 秒），按剧情需要安排清晰切镜与机位纵深。",
      "【拒绝静音 MV 感、严禁第三方旁白、允许第一人称内心戏】对白必须由指定画面内角色张口原声说出（其余入画人物全程闭嘴），内心戏（OS）必须用该角色本人第一人称声线且画面内角色闭嘴配合微表情；严禁第三人称画外音解说；配对应声效冲击（气浪低频、金属鸣响、反转 0.3 秒骤停留白）。",
      "【呼吸与声场设计】对白镜保留 0.25s 开场入画呼吸（voice_lead_in_sec）与按节拍区分的句尾留白（常规对白 0.35s / 动作揭示与尾钩 0.6–0.9s）；合片搭配 room_tone 环境底噪床与动作锚点 sfx_tracks，杜绝切镜真空断电感。",
    ],
  },
  vertical_shuangju: {
    key: "vertical_shuangju",
    label: "竖屏强反转爽剧（抖音/红果标准）",
    defaultDirectorStyle: "强反转爽剧快切流",
    defaultStyle:
      "竖屏精品写实短剧电影感，高对比冷暖戏剧光影，人脸肤质自然锐利、浅景深突出情绪微表情，构图预留 9:16 底部字幕与右侧交互安全区。",
    defaultRatio: "9:16 (Portrait Widescreen)",
    characterModelingStandard:
      "精品写实短剧高颜值主角标准：五官端正精致上镜、骨相立体辨识度强、眼神有戏，皮肤质感自然细腻保留真实光影细节（严禁过度网红磨皮塑料脸或畸形变形），发型妆造干练考究、服装剪裁合身有质感，人物精气神与身份气质一眼入戏。",
    styleLockNegative: "严禁塑料网红磨皮、过曝死白、二次元卡通滤镜或无焦晃动镜头",
    recommendedSegmentSeconds: 12,
    maxRecommendedSegmentSeconds: 15,
    recommendedEpisodeSeconds: 60,
    recommendedBeatsCount: 5,
    payoffIntervalSeconds: 10,
    minDialogueRatio: 0.85,
    minDialogueLinesPer10s: 1.5,
    minStoryDialogueRatio: 0.55,
    allowNarration: false,
    allowInnerMonologue: true,
    allowBackgroundMusic: false,
    auditWeights: { openingHook: 25, pacing: 15, dialogueDensity: 35, cliffhanger: 25 },
    subtitleStyle: { position: "bottom", fontSize: 44, color: "#FFE866", speakerPrefix: false },
    storyRules: [
      "【0–3秒极端冲突开场】开局即羞辱、背叛、抓奸、逼债、退婚或离谱身份反差，零废话零背景介绍，第一句台词即见血。",
      "【对白驱动主线（对白占比 ≥ 65%–75%，拒绝默片式剧情）】爽剧核心是高频对手戏交锋，整集正文以角色你来我往的对白/第一人称 OS 为主体（占比 ≥ 65%–75%），动作描写仅衬托微表情、道具动作与反差张力。",
      "【严禁第三人称旁白，允许第一人称内心戏】短剧绝不能拍成“电影解说”或“纪录片旁白”！冲突与反转由剧中角色当面对呛说出，必要时可使用角色本人音色的第一人称内心戏/心声（OS，角色闭嘴给眼神特写）。",
      "【高张力对手戏台词】单句 ≤ 14 字、节奏如机关枪，句句直刺利益或尊严痛点，禁止客套寒暄与长篇说教；每轮冲突回合以 2–4 句短促交锋对白/OS 推进，每集安排多句反杀金句与反差内心 OS。",
      "【剧情慢 × 分镜快双轨节奏】1 个核心微冲突跨 3–4 段深挖蓄压、拉扯与翻面（禁跑马灯快进），单段 9–10 秒内优先安排 3 个同空间硬切镜头（每镜约 3 秒，正反打与证据/微表情特写高频交替）。",
      "【高频交锋对白 + 非 BGM 真实气氛声场】单段（10–12 秒）优先 2–4 句锋利交锋对白/OS（总字数约 35–60 字、留出 0.3 秒反转音效气口、说话人 ≤ 3 名、同镜禁混开口与闭嘴 OS）；严禁 BGM 的同时写清现场环境音与群像反应声（摔杯、耳光、人群倒吸冷气、0.3 秒骤静），杜绝干瘪默片。",
      "【短剧/漫剧爆款常用套路库】按剧情有机组合：① 黄金 3 秒死局倒计时 + 反差内心 OS；② 踩一捧一 + 立死规 + 围观拱火；③ 装乖反杀 + 反向加码架火立毒誓；④ 先抑一拍假落空再骤静翻面强断章；⑤ 嘴硬质疑 → 二次打脸 → 迪化脑补 → 大人物意外护短。",
      "【强记忆道具与身份锚点】每集绑定 1–2 个高辨识视觉证据（黑卡、红章合同、婚书、亲子鉴定、玉佩等）推动反转。",
    ],
    storyboardRules: [
      "【对白驱动分镜（≥85% 分段含台词交锋）】至少 85% 的分段必须承载锋利对白/OS 正反打交锋（每段 10–12 秒优先 2–4 句），严禁把爽剧拆成静音过场。",
      "【密集正反打 1–4 镜快切】每段 10–12 秒按冲突节奏灵活安排 1–4 个锋利硬切镜头（对应 1 张 1–4 格分镜图），高频切换「主角冷眼近景 → 反派嚣张/呆滞反应脸 → 关键证据特写 → 全场哗然反打」。",
      "【9:16 竖屏安全区纪律】人物眼部位于画面上 1/3 黄金线，下方预留 18% 压屏字幕区，核心动作居中不被手机底部遮挡。",
      "【单核事件拆碎与强记忆道具拉扯】一集只打透 1 个核心事件，围绕 1–2 个高辨识视觉证据（黑卡、红章合同、婚书、亲子鉴定、玉佩等）设计多轮加码与反转拉扯，绝不做无铺垫的名场面跑马灯。",
    ],
    segmentRules: [
      "【爽剧快切纪律】前 0.5 秒直接入戏，反应特写利落有力，反转瞬间给足表情反差、眼神骤冷与 0.3 秒声效顿点。",
      "【表演写实有锋芒、角色原声对戏】明确抬眼、冷笑、甩出文件、下颌绷紧与开口说话嘴型，严禁画面静音后改配第三方旁白解说。",
    ],
  },
  "2d_manju": {
    key: "2d_manju",
    label: "2D 漫剧（国漫/日漫赛璐璐标准）",
    defaultDirectorStyle: "2D漫剧表情反差流",
    defaultStyle:
      "2D 精致赛璐璐动画平涂，清晰锐利黑色线稿与高饱和情绪色块，夸张表情反差与漫画速度线/黑边特写构图，角色五官发型跨镜零漂移。",
    defaultRatio: "9:16 (Portrait Widescreen)",
    styleLockNegative: "严禁漂移为3D渲染、写实摄影、油画厚涂或模糊水彩质感",
    characterModelingStandard:
      "精品2D国漫/日漫高颜值立绘标准：五官清俊精致、眼眸透亮有层次高光、头身比修长舒展，线条利落干净、赛璐璐光影配色高级，发型轮廓与服饰配色极具记忆点且跨角度零崩坏，严禁五官歪斜、敷衍草稿线或廉价贴图感。",
    recommendedSegmentSeconds: 12,
    maxRecommendedSegmentSeconds: 15,
    recommendedEpisodeSeconds: 60,
    recommendedBeatsCount: 5,
    minDialogueRatio: 0.8,
    minDialogueLinesPer10s: 1.3,
    minStoryDialogueRatio: 0.5,
    allowNarration: false,
    allowInnerMonologue: true,
    allowBackgroundMusic: false,
    auditWeights: { openingHook: 25, pacing: 20, dialogueDensity: 30, cliffhanger: 25 },
    subtitleStyle: { position: "bottom", fontSize: 42, color: "#FFF4A3", speakerPrefix: true },
    storyRules: [
      "【0–3秒反差炸场】开场用强烈人设反差、社死瞬间、逆天外挂或爽燃宣言瞬间抓人，节奏轻快毒舌。",
      "【对白驱动主线（对白占比 ≥ 60%–70%，拒绝默片式剧情）】以角色密集对话交锋与第一人称内心吐槽 OS 为剧情主体（占比 ≥ 60%–70%），表情/动作描写服务于反差笑点与情绪转折。",
      "【严禁第三人称解说旁白】必须以角色直接对话与第一人称内心吐槽推进，禁止上帝视角旁白复述画面。",
      "【短促网感金句】台词简短带梗、有记忆点（单句 ≤ 14 字），善用“表面平静 + 内心狂飙”双层表达；每轮冲突回合以 2–4 句短促交锋对白/OS 推进，每集安排多句反杀金句与反差内心 OS。",
    ],
    storyboardRules: [
      "【对白驱动分镜（≥80% 分段含台词交锋）】至少 80% 的分段必须承载对白/内心吐槽交锋（每段 10–12 秒优先 2–4 句），以正反打与表情反差承接台词节奏。",
      "【漫画 1–4 格分镜语法】大胆使用斜构图、大特写黑边、速度线冲击、Q版/黑化瞬间反差切镜；每段 10–12 秒按剧情需要灵活规划 1–4 个硬切镜头（对应 1 张 1–4 格分镜图），保持明快节奏。",
      "【清晰色块与情绪背景】紧张/社死/爆发时刻用抽象情绪色块、闪电/暗影压顶强化喜剧或燃感。",
      "【字幕/吐槽花字后期叠加】对白与内心吐槽交由后期 overlays 叠加，严禁让模型在画面里手绘乱码气泡文字。",
    ],
    segmentRules: [
      "【2D 漫剧表演张力】表情变化干脆夸张、线稿与平涂色块高度统一，动作带漫画弹性与停顿抽帧感。",
      "【声画反差拍点】明确吐槽变调、冷场顿点、叮/咚反差音效与高燃爆发切换。",
    ],
  },
  dynamic_manga: {
    key: "dynamic_manga",
    label: "动态漫 / 有声漫剧（高密度花字节奏标准）",
    defaultDirectorStyle: "动态漫高密度节奏流",
    defaultStyle:
      "精品条漫/国漫插画动态化质感，锐利精绘线稿、强对比阴影与局部动态特效（飘发、流光、速度线、镜头推拉摇移），主体清晰稳定。",
    defaultRatio: "9:16 (Portrait Widescreen)",
    styleLockNegative: "严禁大幅度失真扭曲、写实3D混入、画面糊成残影或模型手绘乱码对话框",
    characterModelingStandard:
      "精品条漫/高精插画级人物立绘标准：主角与核心配角颜值出众、五官刻画精细（睫毛、虹膜高光、唇部与发丝层次清晰），服化道华丽有辨识度、光影立体耐看，确保推拉特写镜头下脸部依旧精致不糊不崩。",
    recommendedSegmentSeconds: 12,
    maxRecommendedSegmentSeconds: 15,
    recommendedEpisodeSeconds: 60,
    recommendedBeatsCount: 5,
    payoffIntervalSeconds: 10,
    minDialogueRatio: 0.85,
    minDialogueLinesPer10s: 1.5,
    minStoryDialogueRatio: 0.55,
    allowNarration: true,
    allowInnerMonologue: true,
    allowBackgroundMusic: false,
    auditWeights: { openingHook: 25, pacing: 20, dialogueDensity: 35, cliffhanger: 20 },
    subtitleStyle: { position: "bottom", fontSize: 46, color: "#FFE033", speakerPrefix: true },
    storyRules: [
      "【0–3秒强信息量炸开】首句旁白或对白直接抛出核心冲突、奇葩设定或致命悬念，第一时间锁住完播。",
      "【对白驱动主线（对白占比 ≥ 65%–75%，拒绝默片式剧情）】动态漫高度依赖密集配音台词推进，整集正文对白/OS/配音占比 ≥ 65%–75%，每轮冲突回合以 2–4 句紧凑交锋台词推进，多埋金句与反差内心 OS。",
      "【高密度台词与快进推进】以高密度配音对白 + 关键帧局部动效高速推进剧情，10 秒内必有小反转或金句爆点，结尾强断章卡点。",
      "【适合动态漫的动作设计】聚焦单镜头强构图冲击与局部动态（眼神骤变、拔刀亮光、气浪震屏、人物闪入），避免要求复杂多体长镜头打斗。",
    ],
    storyboardRules: [
      "【对白驱动分镜（≥85% 分段含台词交锋）】至少 85% 的分段必须承载高密度配音对白/OS（每段 10–12 秒优先 2–4 句），严禁留出无台词慢动作水段。",
      "【1–4 格推拉与震屏语法】每段 10–12 秒按节奏灵活拆为 1–4 个精绘强构图分镜（对应 1 张 1–4 格分镜图），通过急推眼神、缓慢拉远揭示全貌、局部特效（雷电/血雾/星芒）制造动感。",
      "【留出压屏花字区】画面下方与人物头侧保持干净低杂乱，所有台词、旁白与吐槽花字交由 assemble_episode overlays 精准压屏。",
    ],
    segmentRules: [
      "【动态漫稳态动效纪律】保持人物脸部与服饰高度稳定不变形，用镜头推拉摇移、眼神/嘴型微动与前景光效粒子体现强烈节奏感。",
      "【高密度声音驱动】确保每段都有清晰的说话节奏、旁白重音或情绪音效卡点。",
    ],
  },
  cinematic_short: {
    key: "cinematic_short",
    label: "悬疑/奇观精品短片（电影感标准）",
    defaultDirectorStyle: "奇观史诗压迫流",
    defaultStyle:
      "电影级高规格实拍/CG光影质感，大纵深广角与克制推轨运镜，真实物理尺度反差、丰富暗部细节与强沉浸环境声场。",
    defaultRatio: "16:9 (Widescreen)",
    styleLockNegative: "严禁廉价塑料霓虹、过度锐化磨皮、卡通贴片或浮夸短视频剪辑特效",
    characterModelingStandard:
      "电影级高精度写实/CG人物造型标准：面部解剖结构精准真实、微表情与皮肤纹理细腻自然、光影塑造出强烈立体骨相与银幕质感，服饰道具做旧与材质真实可信，严禁廉价CG塑料感、恐怖谷僵硬或面部比例失衡。",
    recommendedSegmentSeconds: 12,
    maxRecommendedSegmentSeconds: 15,
    recommendedEpisodeSeconds: 60,
    recommendedBeatsCount: 5,
    payoffIntervalSeconds: null,
    minDialogueRatio: 0.2,
    minDialogueLinesPer10s: 0,
    minStoryDialogueRatio: 0,
    allowNarration: false,
    allowInnerMonologue: true,
    allowBackgroundMusic: false,
    auditWeights: { openingHook: 30, pacing: 25, dialogueDensity: 10, cliffhanger: 35 },
    subtitleStyle: { position: "bottom", fontSize: 32, color: "#F2F2F2", speakerPrefix: false },
    storyRules: [
      "【氛围与悬念双钩子】前 5 秒建立强烈视觉奇观、异常细节或诡异悬念，中段层层递进压迫感，结尾留余韵或细思极恐反转。",
      "【克制留白与潜台词】台词惜字如金，优先以视觉线索、光影变化、人物微动作与环境声推进叙事。",
      "【尺度与质感统一】围绕 1–2 个核心意象或奇观贯穿全片，避免碎片化堆砌。",
    ],
    storyboardRules: [
      "【动静极端对比】每段 10–12 秒（上限 15 秒）按剧情呼吸灵活安排 1–4 镜硬切（对应 1 张 1–4 格分镜图），蓄势缓推与急切爆发交替，突出尺度反差与电影构图纵深。",
      "【前景遮挡与光影叙事】善用雨幕、门框、逆光剪影、雾气景深建立窥视感与沉浸感。",
    ],
    segmentRules: [
      "【电影感视听纪律】注重镜头呼吸感、光影层次与真实物理重心反应，声场强调环境底噪、低频压迫与骤静留白。",
    ],
  },
};

export function parseFormatOverrides(raw) {
  if (raw == null || raw === "") return null;
  let obj = raw;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    try {
      obj = JSON.parse(trimmed);
    } catch {
      throw new Error("format_overrides 必须为合法 JSON 对象");
    }
  }
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) {
    throw new Error("format_overrides 必须为 JSON 对象");
  }
  const out = {};
  const numFields = [
    ["recommendedSegmentSeconds", 2, 20],
    ["maxRecommendedSegmentSeconds", 2.5, 25],
    ["recommendedEpisodeSeconds", MIN_EPISODE_SECONDS, MAX_EPISODE_SECONDS],
    ["recommendedBeatsCount", MIN_EPISODE_BEATS, MAX_EPISODE_BEATS],
    ["payoffIntervalSeconds", 4, 30],
    ["minDialogueRatio", 0, 1],
    ["minDialogueLinesPer10s", 0, 10],
    ["minStoryDialogueRatio", 0, 1],
  ];
  for (const [key, min, max] of numFields) {
    if (obj[key] !== undefined && obj[key] !== null && obj[key] !== "") {
      const n = Number(obj[key]);
      if (Number.isFinite(n)) out[key] = Math.min(max, Math.max(min, n));
    }
  }
  if (typeof obj.characterModelingStandard === "string" && obj.characterModelingStandard.trim()) {
    out.characterModelingStandard = obj.characterModelingStandard.trim();
  }
  if (typeof obj.styleLockNegative === "string" && obj.styleLockNegative.trim()) {
    out.styleLockNegative = obj.styleLockNegative.trim();
  }
  if (typeof obj.defaultRatio === "string" && obj.defaultRatio.trim()) {
    out.defaultRatio = obj.defaultRatio.trim();
  }
  if (typeof obj.allowNarration === "boolean") {
    out.allowNarration = obj.allowNarration;
  }
  if (typeof obj.allowInnerMonologue === "boolean") {
    out.allowInnerMonologue = obj.allowInnerMonologue;
  }
  if (typeof obj.allowBackgroundMusic === "boolean") {
    out.allowBackgroundMusic = obj.allowBackgroundMusic;
  }
  if (obj.auditWeights && typeof obj.auditWeights === "object" && !Array.isArray(obj.auditWeights)) {
    const w = {};
    for (const k of ["openingHook", "pacing", "dialogueDensity", "cliffhanger"]) {
      if (obj.auditWeights[k] !== undefined && Number.isFinite(Number(obj.auditWeights[k]))) {
        w[k] = Math.max(0, Math.min(100, Number(obj.auditWeights[k])));
      }
    }
    if (Object.keys(w).length) out.auditWeights = w;
  }
  if (obj.subtitleStyle && typeof obj.subtitleStyle === "object" && !Array.isArray(obj.subtitleStyle)) {
    const s = {};
    if (typeof obj.subtitleStyle.position === "string" && obj.subtitleStyle.position.trim()) {
      s.position = obj.subtitleStyle.position.trim();
    }
    if (obj.subtitleStyle.fontSize !== undefined && Number.isFinite(Number(obj.subtitleStyle.fontSize))) {
      s.fontSize = Math.max(16, Math.min(96, Math.round(Number(obj.subtitleStyle.fontSize))));
    }
    if (typeof obj.subtitleStyle.color === "string" && obj.subtitleStyle.color.trim()) {
      s.color = obj.subtitleStyle.color.trim();
    }
    if (typeof obj.subtitleStyle.speakerPrefix === "boolean") {
      s.speakerPrefix = obj.subtitleStyle.speakerPrefix;
    }
    if (Object.keys(s).length) out.subtitleStyle = s;
  }
  return Object.keys(out).length ? out : null;
}

export function resolveFormatPreset(raw, rawOverrides = null) {
  const text = String(raw || "").trim().toLowerCase();
  let base = FORMAT_PRESETS[DEFAULT_FORMAT_PRESET];
  if (text && FORMAT_PRESETS[text]) {
    base = FORMAT_PRESETS[text];
  } else if (/^(?:neutral|tool|tool_only)$|中性|纯工具/.test(text)) {
    base = FORMAT_PRESETS.neutral;
  } else if (/动态漫|有声漫|沙雕漫|条漫|dynamic_manga|manga/.test(text)) {
    base = FORMAT_PRESETS.dynamic_manga;
  } else if (/2d|赛璐璐|二次元|日漫/.test(text)) {
    base = FORMAT_PRESETS["2d_manju"];
  } else if (/3d|国漫|修仙|玄幻|机甲|漫剧/.test(text)) {
    base = FORMAT_PRESETS["3d_manju"];
  } else if (/爽剧|竖屏|反转|短剧|霸总|打脸|红果/.test(text)) {
    base = FORMAT_PRESETS.vertical_shuangju;
  } else if (/奇观|悬疑|电影|精品|史诗|短片/.test(text)) {
    base = FORMAT_PRESETS.cinematic_short;
  }

  const overrides = parseFormatOverrides(rawOverrides);
  if (!overrides) return base;
  const resolved = {
    ...base,
    ...overrides,
    auditWeights: { ...base.auditWeights, ...(overrides.auditWeights || {}) },
    subtitleStyle: { ...base.subtitleStyle, ...(overrides.subtitleStyle || {}) },
    appliedOverrides: overrides,
  };
  if (overrides.recommendedEpisodeSeconds !== undefined && overrides.recommendedBeatsCount === undefined) {
    resolved.recommendedBeatsCount = deriveTargetBeatsForDuration(resolved.recommendedEpisodeSeconds, resolved);
  }
  return resolved;
}

export const PAYOFF_TYPE_LIBRARY = [
  {
    key: "unexpected_twist",
    label: "预期违背 / 反套路破局",
    desc: "打破观众惯性预判，不按老套路忍辱自证或听反派念狠话，改用意料之外但合情合理的招数直接掀桌、反锁或打断施法。",
  },
  {
    key: "info_gap",
    label: "信息差 / 上帝视角暗爽",
    desc: "观众比反派多知道关键真相，看反派自吹自擂、炫耀假货或主动加码往坑里跳，每 10 秒拉满待社死期待感。",
  },
  {
    key: "rule_exploit",
    label: "规则卡 Bug / 智商碾压",
    desc: "不靠凭空开挂，抓住对方刚立下的规矩、合同条款或赌约字眼反将一军，制造高智商解气感。",
  },
  {
    key: "overthinking_recoil",
    label: "反派自我迪化 / 脑补反差",
    desc: "主角随手小动作或一句大实话，被反派和围观者脑补成深不可测的绝世布局自己吓跪，配合主角第一人称内心 OS 反差吐槽。",
  },
  {
    key: "last_second_turn",
    label: "极限卡秒 / 绝境翻盘",
    desc: "倒计时最后一秒截胡、将计就计引蛇出洞、看似败局已定却瞬间触发暗手，靠极度紧绷到瞬间释放制造强烈落差。",
  },
  {
    key: "unexpected_ally",
    label: "意外护短 / 反向偏爱",
    desc: "全场踩主角时，原本冷漠或看似站在对立面的大人物当众护短撑腰，或冷脸前任/家族瞬间破防倒追。",
  },
  {
    key: "sharp_clapback",
    label: "毒舌反刺 / 一句话噎死人",
    desc: "10 字以内精准戳穿虚伪面具或利益死穴，让反派当场语塞脸色铁青，作为高频 10 秒微爽点填满节奏空档。",
  },
  {
    key: "layered_reveal",
    label: "逐层剥洋葱 / 阶梯亮牌",
    desc: "底牌/身份不一次抖完，拆成「微小异常 → 懂行配角先认出变脸 → 全场后知后觉彻底崩塌」三层阶梯释放。",
  },
  {
    key: "countdown_os",
    label: "黄金3秒死局倒计时 / 穿书吐槽OS",
    desc: "开局直接卡在生死倒计时或被逐绝境上，用角色本人第一人称吐槽/弹幕式内心 OS 制造强烈内外反差与紧迫感。",
  },
  {
    key: "reverse_bet_trap",
    label: "装乖反杀 / 反向加码架火立毒誓",
    desc: "主角不苦情自证，反而乖巧反问顺杆挖坑，借全场围观目光把反派架在火上烤，逼其当众立下毒誓自己跳坑。",
  },
  {
    key: "fake_dud_reveal",
    label: "先抑一拍假落空 / 轻蔑未落首兆炸裂断章",
    desc: "高潮出手前先给 1 秒毫无动静的假落空与全场哄笑，再 0.3 秒空气骤静炸出首兆、死卡反派笑容僵死失声强断章。",
  },
];

function formatPayoffVarietyRule(payoffStylesRaw, gap = 10) {
  const rawList = Array.isArray(payoffStylesRaw)
    ? payoffStylesRaw.map((x) => String(x || "").trim()).filter(Boolean)
    : String(payoffStylesRaw || "")
        .split(/[,，、;；/\n]+/)
        .map((x) => x.trim())
        .filter(Boolean);

  const selected = [];
  if (rawList.length) {
    for (const token of rawList) {
      const lower = token.toLowerCase();
      const matched = PAYOFF_TYPE_LIBRARY.find(
        (p) => p.key === lower || p.label.toLowerCase().includes(lower) || lower.includes(p.key),
      );
      if (matched && !selected.includes(matched)) selected.push(matched);
    }
  }
  const pool = selected.length ? selected : PAYOFF_TYPE_LIBRARY;
  const poolLines = pool.map((p) => `（${p.label}：${p.desc}）`).join("；");
  const focusHint = selected.length
    ? `本集重点采用指定的 ${selected.length} 类爽点：${selected.map((p) => p.label).join(" + ")}。`
    : "本集必须从爽点武器库中至少混搭 3 种不同类型，且至少包含 1 个「预期违背 / 反套路破局」让观众“没想到”的转折。";

  return `【密集钩子 + 多元爽点轮换（每 ${gap} 秒必有微爽点/钩子，拒绝单调打脸）】${focusHint}严禁连续两段（${gap * 2} 秒内）重复同一种“羞辱→亮底牌”套路，必须按「0–3 秒强开局钩子 → 每 ${gap} 秒轮换不同微爽点（预期违背/毒舌反刺/信息差挖坑/规则卡Bug/迪化脑补/极限卡秒/意外护短/阶梯亮牌）→ 结尾最后 3 秒意外断章钩子」密集推进，零水戏零空转。可选武器库：${poolLines}`;
}

export function formatStandardPromptBlock(
  formatPresetKey,
  stage = "plan",
  formatOverrides = null,
  { customPrompt = "", promptMode = "append", payoffStyles = "" } = {},
) {
  const trimmedCustom = String(customPrompt || "").trim();
  const mode = String(promptMode || "append").trim().toLowerCase() === "replace" ? "replace" : "append";
  if (mode === "replace") {
    return trimmedCustom
      ? `【外部自定义提示词（完全接管内置默认标准）】\n${trimmedCustom}`
      : "";
  }
  const preset = resolveFormatPreset(formatPresetKey, formatOverrides);
  if (preset.neutral === true) {
    return trimmedCustom
      ? `【外部自定义提示词】\n${trimmedCustom}`
      : "";
  }
  const baseRules = stage === "story"
    ? preset.storyRules
    : stage === "storyboard"
      ? preset.storyboardRules
      : stage === "segment"
        ? preset.segmentRules
        : [...preset.storyRules, ...preset.storyboardRules.slice(0, 1)];
  const rules = [...baseRules];
  if (stage === "story" || stage === "plan" || stage === "storyboard") {
    rules.push(
      "【赌注前置 + 规则参照系（拒绝悬空爽点）】前 10 秒必须通过角色交锋把「具体赌注/危机后果」与「衡量高低的明确参照系（门槛、及格线、对比对象成绩）」说透；严禁不立规则就直接亮底牌，严禁只靠旁观者大喊“好厉害/才几岁”硬替观众解释爽点。",
    );
    rules.push(
      "【冲突角色闭环（谁立靶子谁挨打脸，禁用一次性路人甲）】开场挑衅、质疑或立赌的角色必须优先使用有名字、有定妆或后续持续出场的角色（严禁在 s01 塞入骂完就永久消失的一次性路人甲）；反转高潮后 1–2 个镜头内必须切回同一位质疑者的阶梯破防反应（得意→僵死→失色/语塞），严禁“A 挑衅、从未露面的 B 震惊”的断链写法。",
    );
    rules.push(
      "【主角人设反差戏眼（拒绝工具人冷面与空洞口号）】主角不得只会皱眉瞪眼或默默走路，必须紧扣剧名核心反差（如外软内狠、表面乖巧 vs 毒舌反杀/内心吐槽），前 2 段内至少落地 1 句带具体利益筹码或反差张力的金句/反套路动作；严禁空洞网文口号（如「拿稳满级开局」「记住这名字」「我是废物？」）。",
    );
    rules.push(
      "【剧情慢 × 分镜快双轨节奏】1 个核心微冲突应跨 3–4 段深挖蓄压、拉扯与翻面（禁跑马灯快进），但单段 9–10 秒内优先安排 3 个同空间硬切镜头（每镜约 3 秒：极端低机位压迫 ↔ 手/眼/道具微距 ↔ 围观/反派反应反打），兼顾剧情深度与快切抓力。",
    );
    if (Number(preset.minDialogueRatio || 0) >= 0.6) {
      rules.push(
        `【以对白为主导推进剧情（严禁哑剧式空描写）】短剧/漫剧的核心观感来自角色当面对峙、你来我往的语言交锋与第一人称内心 OS，剧情正文中角色对白/OS 必须占主体（≥ 60%–70% 篇幅），用台词直接亮明矛盾、立赌注、戳痛点、反转打脸，动作描写只服务于台词前后的微表情与物理反馈；除极少数 1 个纯视觉大爆点外，至少 ${Math.round(preset.minDialogueRatio * 100)}% 的节拍/分段必须包含明确对白，每 10–12 秒分段优先写足 2–4 句紧凑交锋台词/OS（总字数约 35–60 字），禁止把整集写成大段纯动作流水账或每段仅敷衍 1 句短台词。`,
      );
    }
    rules.push(
      "【高频交锋对白 + 非 BGM 真实气氛声场】单段（10–12 秒）优先 2–4 句紧凑交锋对白/第一人称 OS（单句 ≤ 14 字、总字数约 35–60 字留出 0.3 秒反转音效气口、单段说话人 ≤ 3 名保音色锁定，且同一 3 秒镜头内避免同一角色既张口说话又切闭嘴 OS 引发口型冲突）；严禁 BGM 时必须在 sound_design 与动作描述里写清真实物理环境音与群像声场（风雪/旌旗、器物坠地、脚步回荡、人群哄笑→起哄→0.3 秒骤静→倒吸冷气、器物低鸣），严禁把无 BGM 拍成干瘪真空默片。",
    );
    rules.push(
      "【短剧/漫剧爆款常用套路库】有机组合 5 套高留存经典结构（不生硬喊口号）：① 黄金 3 秒死局倒计时 + 穿书/弹幕式内心 OS；② 踩一捧一 + 反派立死规 + 围观拱火；③ 装乖反杀 + 反向加码架火烤（逼反派当众立毒誓自己跳坑）；④ 先抑一拍再翻面（1 秒假落空与哄笑 → 0.3 秒骤静炸出首兆、死卡反派笑容僵死强断章）；⑤ 嘴硬质疑 → 二次加倍打脸 → 围观迪化脑补 → 大人物意外护短。",
    );
  }
  if (stage === "story" || stage === "plan") {
    rules.push(
      "【单核事件拆碎与微回合呼吸感（严禁名场面跑马灯）】支持 1–10 分钟单集：1–3 分钟聚焦 1 个核心冲突事件（最多 1 主 1 副），3–10 分钟按多幕递进展开 1–2 个强关联核心冲突，每幕仍保持多轮微回合拉扯；严禁无铺垫连切多个大事件或做成高光集锦——先用 1–2 轮有效蓄压（轻视、加码赌注、当众立誓、围观拱火、信息差刺痛）把张力压紧，再通过局部反刺与反派强撑升级拉扯，最后集中释放大爽点与阶梯式变脸反应，结尾留新钩子。",
    );
    rules.push(
      "【反口号化、强戏剧潜台词】严禁空洞网文口号式台词（如“记住这名字”“我是废物？”“抢光女主资源”）；台词必须直指具体利益筹码、当面反讽或致命信息差，让情绪靠动作反差、停顿与微表情演透，绝不靠角色喊口号。",
    );
  }
  if (stage === "plan" || stage === "storyboard") {
    rules.push(
      "【单段 2–3 镜呼吸感 + 禁止动作机械腰斩与静音水段】8–12 秒单段优先安排 2–3 个可读镜头（每镜约 3–4 秒），避免 8 秒内硬塞 4 镜跳戏；严禁把同一个单一微动作（如亮金点/走路）机械腰斩成两段纯过场，每段必须有明确的新信息、新台词/OS 或情绪翻面，严禁整段零对白、零新冲突的纯走路/纯发光水段。",
    );
    rules.push(
      "【画面具体可拍 + 单段 1–4 镜硬切结构】严禁写不可拍的抽象概念词（如“灰白线框”“气运金线”“眼底嫉恨一闪”），一律改写为具体物理光影、材质破坏、道具交互与面部肌肉微动作；每段按 1–4 个独立硬切镜头（Shot 1 → Shot 2…，最多 4 镜）编排，每个镜头写清「景别 + 单一主体动作 + 情绪转折 + 对应台词」，严禁把多个切镜动作揉成一整段推拉甩镜一镜到底。",
    );
  }
  if (Number.isFinite(Number(preset.payoffIntervalSeconds)) && Number(preset.payoffIntervalSeconds) > 0) {
    const gap = Number(preset.payoffIntervalSeconds);
    rules.push(
      `【每 ${gap} 秒有效节拍推进（蓄压/释放交替，拒绝名场面跑马灯）】每 ${gap} 秒内必须落地 1 个有效节拍：既可以是「有效蓄压」（加码羞辱、立赌约、提高筹码、围观拱火、信息差刺痛），也可以是「爽点释放」（局部反刺、预期违背破局、规则反杀、亮牌、阶梯变脸或反转微钩子）；砍掉寒暄、空镜、慢走背影等无效水戏，但必须保留“压—压—爆”的呼吸感，严禁每段硬塞无铺垫大招。`,
    );
    if (stage === "story" || stage === "plan" || stage === "storyboard") {
      rules.push(formatPayoffVarietyRule(payoffStyles, gap));
    }
  }
  if ((stage === "storyboard" || stage === "segment") && preset.characterModelingStandard) {
    rules.push(
      "【人物建模与精致颜值跨镜锁定】严格保持参考定妆图中对应角色的精致五官骨相、发丝层次、服饰材质与高颜值建模水准，特写/中近景必须人脸清晰立体耐看，严禁崩脸、五官漂移、低模塑料化或画质降级。",
    );
  }
  if (preset.allowBackgroundMusic === false) {
    rules.push(
      "【严禁背景音乐/配乐（仅保留必要对白与音效）】全程严禁任何背景音乐（BGM）、配乐、旋律、伴奏或乐器演奏；声音轨只保留必要的角色原声对白、呼吸情绪声与贴合画面的真实音效/环境音（SFX）。",
    );
  }
  const defaultBlock = `【内容制作标准（默认）：${preset.label}（推荐单段 ${preset.recommendedSegmentSeconds} 秒，上限 ${preset.maxRecommendedSegmentSeconds} 秒）】\n`
    + rules.map((r) => `- ${r}`).join("\n");
  if (!trimmedCustom) return defaultBlock;
  return `【外部自定义提示词（最高优先级，与默认标准冲突时以本段为准）】\n${trimmedCustom}\n\n${defaultBlock}`;
}

export function formatCharacterModelingBlock(formatPresetKey, formatOverrides = null) {
  const preset = resolveFormatPreset(formatPresetKey, formatOverrides);
  const std = String(preset.characterModelingStandard || "").trim();
  if (!std) return "";
  return [
    `【人物定妆与高精度建模颜值硬标准（${preset.label}）】`,
    `- ${std}`,
    "- 人物图是全剧跨镜头一致性与观众第一眼留存的核心锚点：必须做到主体清晰居中、光照均匀通透、五官与服饰细节经得起大特写检验；配角也需保持同等级精细建模与高辨识度，严禁敷衍建模或背景糊脸。",
  ].join("\n");
}

export function buildAudioConstraintBlock({ allowBackgroundMusic = false } = {}) {
  if (allowBackgroundMusic === true) return "";
  return "【声音轨硬约束（严禁任何音乐与配乐）】本段视频严禁生成任何背景音乐（BGM）、配乐、旋律、鼓点伴奏、乐器演奏或管弦/电子配乐（No background music, no BGM, no soundtrack, no musical score, no instruments）；声音轨只允许保留必要的角色原声对白与贴合画面动作的真实物理/环境音效（Dialogue and diegetic SFX/foley only）。";
}

const BURST_LIGHT_SHOT_RE = /(?<!无)(?<!没有)(?<!未)(?:雷光|闪电|雷电|炸亮|爆炸|爆发|金光|光柱|电光|火光|炫光|异象)/;
const LIGHTNING_SHOT_RE = /(?<!无)(?<!没有)(?<!未)(?:雷光|闪电|雷电|电光|紫光|雷霆|惊雷)/;
const EXPLICIT_NO_BURST_RE = /(?:无特效|无雷光|无发光|无电光|无光|没有光)/;
const STYLE_BURST_CLAUSE_TAIL_RE = /[+＋、，,]\s*[^+＋；;，,。]*?(?:雷光|闪电|雷电|爆点|爆炸|强光|火光)[^+＋；;，,。]*/g;
const STYLE_BURST_CLAUSE_HEAD_RE = /(?:^|[；;。]\s*)[^+＋；;，,。]*?(?:雷光|闪电|雷电|爆点|爆炸|强光|火光)[^+＋；;，,。]*?(?:[+＋、，,；;。]\s*|$)/g;
const STYLE_LIGHTNING_CLAUSE_TAIL_RE = /[+＋、，,]\s*[^+＋；;，,。]*?(?:雷光|闪电|雷电|电光)[^+＋；;，,。]*/g;
const STYLE_LIGHTNING_CLAUSE_HEAD_RE = /(?:^|[；;。]\s*)[^+＋；;，,。]*?(?:雷光|闪电|雷电|电光)[^+＋；;，,。]*?(?:[+＋、，,；;。]\s*|$)/g;

/** 判断单镜画面是否属于平静/未激活状态（不应被全局雷光/爆点风格词污染） */
export function isCalmNonBurstShot(shotText) {
  const txt = String(shotText || "");
  if (!txt) return false;
  if (EXPLICIT_NO_BURST_RE.test(txt)) return !/(?:骤然|炸亮|爆发|破防|猛然|轰然).{0,6}(?:金光|雷光|闪电|爆炸|光柱)/.test(txt);
  if (BURST_LIGHT_SHOT_RE.test(txt)) return false;
  return true;
}

/** 清理全局 style 中与当前镜头光效不符的爆点/雷光词，避免跨镜色温与无关紫电跳变 */
export function sanitizeStyleForNonBurstShot(style, shotText) {
  const raw = String(style || "").trim();
  if (!raw) return raw;
  const tidy = (s) => s
    .replace(/[+＋、，,]\s*(?=[；;。]|$)/g, "")
    .replace(/([；;。])\s*[；;。]+/g, "$1")
    .replace(/^\s*[+＋、，,；;。]+\s*/, "")
    .replace(/\s*[+＋、，,；;]+\s*$/, "")
    .replace(/\s+/g, " ")
    .trim();
  if (isCalmNonBurstShot(shotText)) {
    const cleaned = tidy(
      raw
        .replace(STYLE_BURST_CLAUSE_TAIL_RE, "")
        .replace(STYLE_BURST_CLAUSE_HEAD_RE, (m) => (m.startsWith("；") || m.startsWith(";") || m.startsWith("。") ? m[0] : "")),
    );
    return cleaned || raw;
  }
  // 含金光等非雷电爆发时，剥离全局风格中的雷光/闪电/电光词，防止串出无关紫电
  if (shotText && !LIGHTNING_SHOT_RE.test(String(shotText))) {
    const cleaned = tidy(
      raw
        .replace(STYLE_LIGHTNING_CLAUSE_TAIL_RE, "")
        .replace(STYLE_LIGHTNING_CLAUSE_HEAD_RE, (m) => (m.startsWith("；") || m.startsWith(";") || m.startsWith("。") ? m[0] : "")),
    );
    return cleaned || raw;
  }
  return raw;
}

const HOOK_SIGNAL_RE = /冲突|羞辱|退婚|巴掌|危机|爆发|骤变|血|雷|崩塌|剑|怒|嘲讽|冷笑|震惊|坠落|爆炸|异象|反杀|倒计时|破壳|苏醒|逼宫|抓|吼|刺|砸|撞|碎|死|跪|滚|亮牌|惊|诡异|巨影|失踪|警报|黑影|社死|反差/;
const CLIFFHANGER_SIGNAL_RE = /悬念|卡点|反转|真相|未完|黑影|突然|猛地|下一秒|竟然|原来|睁眼|亮出|锁定|危机|杀意|冷笑|来袭|倒计时|门开了|谁|余韵|细思极恐|推门|低语|断章|没想到|反锁|暗手|截胡/;
const PAYOFF_HOOK_SIGNAL_RE = /冲突|羞辱|退婚|巴掌|危机|爆发|骤变|血|雷|崩塌|剑|怒|嘲讽|冷笑|震惊|坠落|爆炸|异象|反杀|倒计时|破壳|苏醒|逼宫|抓|吼|刺|砸|撞|碎|死|跪|滚|亮牌|惊|悬念|卡点|反转|真相|未完|黑影|突然|猛地|下一秒|竟然|原来|睁眼|亮出|锁定|杀意|来袭|门开了|推门|低语|断章|打脸|掀桌|撕碎|爽点|高光|逆转|暴露|底牌|碾压|霸气|反击|拆穿|绝杀|董事长|宗主|首富|身份|压迫|赌约|筹码|加码|立誓|轻蔑|质疑|强撑|变脸|破防|拱火|试探|反问|逼近|异常|冷眼|嘲弄|起哄|死契|当众|代价|反差|愣住|脸色|嘴硬|挑衅|逼问|蓄压|回怼|压制|预期违背|反套路|卡Bug|漏洞|脑补|迪化|截胡|护短|撑腰|信息差|噎住|语塞|反锁|录音|将计就计|暗手|失声|没想到/;
const NARRATION_SIGNAL_RE = /旁白[：:]|画外音[：:]|纪录片式旁白|解说词|解说员|第三人称解说|旁白音|画外解说|配旁白|全片旁白/;
const NARRATOR_SPEAKER_RE = /^(?:旁白|画外旁白|画外音|解说|解说员|narrator|voiceover|vo)$/i;
const INNER_MODE_VALUE_RE = /^(?:inner_monologue|inner|monologue|os|thought|mind|内心|内心戏|内心独白|心声|心理活动)$/i;
const INNER_SPEAKER_MARKER_RE = /[（(\[【][^）)\]】]{0,28}(?:内心戏|内心独白|内心\s*OS|内心|心声|(?<![A-Za-z])OS(?![A-Za-z]))[^）)\]】]{0,28}[）)\]】]/i;
const INNER_LINE_PREFIX_RE = /^(?:[（(\[【][^）)\]】]{0,28}(?:内心戏|内心独白|内心\s*OS|内心|心声|(?<![A-Za-z])OS(?![A-Za-z]))[^）)\]】]{0,28}[）)\]】]\s*)+/i;
const MUSIC_NEGATION_RE = /(?:严禁|禁止|不要|不加|不含|无|拒绝|避免[^，。；\n]{0,8})(?:任何)?(?:(?:背景音乐|音乐|配乐|BGM|bgm|旋律|伴奏|插曲|乐器|管弦乐|交响乐)(?:[\/、与和及或（）()\s]+(?:背景音乐|音乐|配乐|BGM|bgm|旋律|伴奏|插曲|乐器|管弦乐|交响乐))*)/g;
const MUSIC_SIGNAL_RE = /背景音乐|BGM|bgm|配乐|插曲|伴奏|交响乐|管弦乐|钢琴曲|吉他配乐|鼓点配乐|燃向配乐|煽情配乐|电音配乐|音乐响起|音乐渐起|配乐响起|配乐起|BGM响起|响起[^，。；\n]{0,6}(?:音乐|旋律|配乐)/;
const SLOGAN_CLICHE_RE = /记住这(?:个)?名字|拿稳满级开局|满级开局|我是废物[？?]?|抢光女主资源|走上人生巅峰|我命由我不由天|莫欺少年穷|三十年河东/;
const DISPOSABLE_NPC_RE = /^(?:(?:路人|家长|旁人|围观|群众|男童|女孩|男孩|少年|大汉|妇人)(?:少年|男孩|女孩|群众|弟子|甲|乙|丙|丁|A|B|\d)?|.{1,6}(?:路人|甲|乙|丙|丁))$/;
const STAKES_OR_RULE_RE = /规矩|门槛|及格|淘汰|赶出|退婚|三年|废柴|废灵根|死罪|死局|死契|必死|会死|冻死|去死|找死|拼死|弄死|赌约|立赌|赌局|对赌|赔偿|赔礼|滚出去|滚下|滚蛋|逐出|不配|也配|配不配|资格|性命|一条命|保命|要命|筹码|代价|十岁|十二岁|契约|违约|下山|休书|家主|宗主|名额|禁令|禁地|年限|底线|条件|规则|标准|立誓/;

function cleanEntityToken(raw) {
  return String(raw || "")
    .replace(/\.(mp3|wav|m4a|flac|ogg|aac|png|jpg|jpeg|webp)$/i, "")
    .replace(/[（(][^）)]*[）)]/g, "")
    .replace(/[·・][^·・]*(?:定妆|四视图|三视图|设定页|设定图|未激活版|爆发版).*$/g, "")
    .replace(/角色参考音色|参考音色|角色定妆参考图|定妆参考图|定妆四视图设定页|四视图设定页|定妆照|四视图|设定页|设定图|定妆|参考图|三视图|音色|声纹|配音|参考/g, "")
    .replace(/[（()）【】\[\]\-—_·・:\s]/g, "")
    .trim()
    .toLowerCase();
}

export function matchSpeakerToIndexedRef(speaker, entries = []) {
  const target = cleanEntityToken(speaker);
  if (!target || !Array.isArray(entries) || !entries.length) return null;
  let best = null;
  for (let i = 0; i < entries.length; i++) {
    const entry = entries[i];
    const candidates = [
      entry?.name,
      entry?.speaker,
      entry?.label,
    ].map(cleanEntityToken).filter(Boolean);
    for (const cand of candidates) {
      if (cand === target) {
        return { index: i + 1, entry, matchType: "exact" };
      }
      if (!best && (cand.includes(target) || target.includes(cand))) {
        best = { index: i + 1, entry, matchType: "partial" };
      }
    }
  }
  return best;
}

export function normalizeDialogueEntries(rawDialogue, fallbackLines = [], fallbackSpeakers = []) {
  const entries = [];
  let parsed = rawDialogue;
  if (typeof rawDialogue === "string") {
    const trimmed = rawDialogue.trim();
    if (trimmed.startsWith("[") || trimmed.startsWith("{")) {
      try {
        parsed = JSON.parse(trimmed);
      } catch {
        parsed = trimmed.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
      }
    } else if (trimmed) {
      parsed = trimmed.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    } else {
      parsed = [];
    }
  }
  if (parsed && !Array.isArray(parsed) && typeof parsed === "object") {
    parsed = [parsed];
  }
  const list = Array.isArray(parsed) && parsed.length ? parsed : (Array.isArray(fallbackLines) ? fallbackLines : []);
  const singleSpeaker = Array.isArray(fallbackSpeakers) && fallbackSpeakers.length === 1
    ? String(fallbackSpeakers[0] || "").trim()
    : "";

  const fallbackSpeakerList = Array.isArray(fallbackSpeakers)
    ? fallbackSpeakers.map((s) => String(s || "").trim())
    : [];
  const canAlignByIndex = fallbackSpeakerList.length > 0 && fallbackSpeakerList.length === list.length;

  for (let idx = 0; idx < list.length; idx++) {
    const item = list[idx];
    const alignedSpeaker = canAlignByIndex ? fallbackSpeakerList[idx] : "";
    if (typeof item === "string") {
      const clean = item.trim();
      if (!clean) continue;
      let speaker = alignedSpeaker || singleSpeaker;
      let line = clean;
      let mode = "dialogue";
      const hasInnerPrefix = INNER_LINE_PREFIX_RE.test(clean);
      if (hasInnerPrefix) {
        mode = "inner_monologue";
        line = clean.replace(INNER_LINE_PREFIX_RE, "").trim();
      }
      const match = line.match(/^([^：:]{1,20})[：:]\s*(.+)$/);
      if (match) {
        speaker = match[1].trim();
        line = match[2].trim();
      }
      if (INNER_SPEAKER_MARKER_RE.test(speaker)) {
        mode = "inner_monologue";
        speaker = speaker.replace(INNER_SPEAKER_MARKER_RE, "").trim() || alignedSpeaker || singleSpeaker;
      }
      if (INNER_LINE_PREFIX_RE.test(line)) {
        mode = "inner_monologue";
        line = line.replace(INNER_LINE_PREFIX_RE, "").trim();
      }
      if (!line) continue;
      entries.push({ speaker, line, emotion: "", mode, voice_desc: "" });
    } else if (item && typeof item === "object") {
      let line = String(item.line ?? item.text ?? item.dialogue ?? "").trim();
      if (!line) continue;
      let speaker = String(item.speaker ?? item.role ?? item.character ?? (alignedSpeaker || singleSpeaker)).trim();
      const rawMode = String(item.mode ?? item.kind ?? item.type ?? "").trim();
      let mode = INNER_MODE_VALUE_RE.test(rawMode) ? "inner_monologue" : "dialogue";
      if (INNER_SPEAKER_MARKER_RE.test(speaker)) {
        mode = "inner_monologue";
        speaker = speaker.replace(INNER_SPEAKER_MARKER_RE, "").trim() || singleSpeaker;
      }
      if (INNER_LINE_PREFIX_RE.test(line)) {
        mode = "inner_monologue";
        line = line.replace(INNER_LINE_PREFIX_RE, "").trim();
      }
      const audioIndexRaw = Number(item.audio_index ?? item.audioIndex);
      entries.push({
        speaker,
        line,
        emotion: String(item.emotion ?? item.delivery ?? item.tone ?? "").trim(),
        mode,
        voice_desc: String(item.voice_desc ?? item.voiceDesc ?? item.timbre ?? "").trim(),
        ...(Number.isInteger(audioIndexRaw) && audioIndexRaw >= 1 ? { audio_index: audioIndexRaw } : {}),
      });
    }
  }
  return entries;
}

export function buildCharacterDialogueBlock({
  dialogueInput = null,
  plannedDialogueLines = [],
  plannedSpeakers = [],
  voiceRefEntries = [],
  characterRefEntries = [],
  allowNarration = false,
  allowInnerMonologue = true,
} = {}) {
  const blocks = [];
  const audioList = Array.isArray(voiceRefEntries) ? voiceRefEntries : [];
  const charList = Array.isArray(characterRefEntries) ? characterRefEntries : [];
  const rawEntries = normalizeDialogueEntries(dialogueInput, plannedDialogueLines, plannedSpeakers);
  const narrationViolations = [];
  const entries = [];

  for (const e of rawEntries) {
    if (!allowNarration && NARRATOR_SPEAKER_RE.test(e.speaker || "")) {
      narrationViolations.push(`已拦截第三人称旁白条目「${e.speaker}：${e.line}」（请改为角色原声对白或第一人称内心戏 mode="inner_monologue"）`);
      continue;
    }
    if (!allowInnerMonologue && e.mode === "inner_monologue") {
      entries.push({ ...e, mode: "dialogue" });
    } else {
      entries.push(e);
    }
  }

  if (audioList.length) {
    const audioLines = audioList.map((entry, idx) => `<Audio ${idx + 1}>：${entry.label}`);
    blocks.push(
      "【参考音色编号对照（严格按编号锁定对应角色声线，严禁跨镜头漂移或角色串音）】\n"
      + audioLines.join("\n"),
    );
  }

  const speakerBindings = [];
  const voiceAlignmentWarnings = [];
  const missingVoiceSpeakers = new Set();

  if (entries.length) {
    const formatted = entries.map((e, idx) => {
      const who = e.speaker || `画面内角色${idx + 1}`;
      let audioMatch = null;
      if (e.audio_index && e.audio_index <= audioList.length) {
        audioMatch = { index: e.audio_index, entry: audioList[e.audio_index - 1], matchType: "explicit" };
      } else {
        audioMatch = matchSpeakerToIndexedRef(e.speaker, audioList);
      }
      const picMatch = matchSpeakerToIndexedRef(e.speaker, charList);
      const audioTag = audioMatch ? `<Audio ${audioMatch.index}>` : null;
      const picTag = picMatch ? `<Picture ${picMatch.index}>` : null;

      speakerBindings.push({
        order: idx + 1,
        speaker: who,
        mode: e.mode,
        picture: picTag,
        audio: audioTag,
        ...(e.voice_desc ? { voiceDesc: e.voice_desc } : {}),
      });

      if (!audioTag && e.speaker && !missingVoiceSpeakers.has(e.speaker)) {
        missingVoiceSpeakers.add(e.speaker);
      }

      const bindingParts = [
        picTag ? `画面对应 ${picTag}` : "",
        audioTag ? `严格锁定 ${audioTag} 本人音色` : (e.voice_desc ? `固定声线：${e.voice_desc}` : ""),
        e.emotion ? `情绪：${e.emotion}` : "",
      ].filter(Boolean);

      if (e.mode === "inner_monologue") {
        const innerSpec = [
          ...bindingParts,
          "第一人称内心戏/心声（OS），必须使用该角色本人声线（轻近场私密感），说话期间该角色与画面中所有人物嘴唇完全闭合、不得张口对嘴型，通过眼神与微表情传达心理活动",
        ].join("；");
        return `${idx + 1}. 【内心戏/OS】${who}（${innerSpec}）：「${e.line}」`;
      }
      const spokenSpec = [
        ...bindingParts,
        "仅该角色张口原声说出、嘴型清晰同步，同一时刻画面中其余所有人物嘴唇必须完全闭合、严禁抢口型或替说",
      ].join("；");
      return `${idx + 1}. 【角色对白】${who}（${spokenSpec}）：「${e.line}」`;
    });

    if (missingVoiceSpeakers.size > 0) {
      const names = Array.from(missingVoiceSpeakers).join("、");
      if (audioList.length === 0) {
        voiceAlignmentWarnings.push(
          `本段有台词/内心戏角色（${names}）但未配置 voice_reference_audio，跨段音色可能漂移；建议在剧集或分段传入对应角色的参考音频。`,
        );
      } else {
        voiceAlignmentWarnings.push(
          `角色（${names}）未匹配到对应 <Audio N> 参考音色，请确保 voice_reference_audio 文件/资产名包含角色名或在 dialogue 中指定 audio_index。`,
        );
      }
    }
    const distinctSpeakers = new Set(entries.map((e) => e.speaker).filter(Boolean));
    const multiSpeakerRule = distinctSpeakers.size > 1
      ? "\n- 多角色轮流发声时严格按序号先后切换说话人与画面焦点，严禁多人同时张口叠声或互换声线。"
      : "";
    const hasInner = entries.some((e) => e.mode === "inner_monologue");
    const innerRule = hasInner
      ? "\n- 【内心戏（OS）与第三方旁白的严格区分】内心戏必须使用该角色本人第一人称声线（绝不可换成播音腔/第三方旁白音色），且画面中人物全程闭嘴。"
      : "";
    blocks.push(
      "【本段角色原声对白与表演纪律（严禁第三人称旁白/解说）】\n"
      + "（说话人绑定、音色锁定与口型防错位硬约束）\n"
      + formatted.join("\n")
      + (allowNarration
        ? "\n- 严格按上述角色编号与声线绑定执行，确保咬字清晰、说话人与口型一一对应。"
        : "\n- 对白必须由指定画面内角色直接张口原声说出，嘴型、呼吸与微表情严格同步；严禁将台词分配给错误角色，严禁改为第三人称上帝视角旁白或纪录片式解说。")
      + multiSpeakerRule
      + innerRule,
    );
  } else if (!allowNarration) {
    blocks.push(
      "【短剧原声纪律（严禁第三人称旁白解说）】本段保持真实戏剧现场声场与角色原生情绪呼吸表现，严禁生成第三人称画外音旁白或纪录片式解说。",
    );
  }

  return {
    entries,
    block: blocks.join("\n\n"),
    plainLines: entries.map((e) => {
      if (e.mode === "inner_monologue") {
        return e.speaker ? `${e.speaker}（内心）：${e.line}` : `（内心）${e.line}`;
      }
      return e.speaker ? `${e.speaker}：${e.line}` : e.line;
    }),
    speakerBindings,
    voiceAlignmentWarnings,
    narrationViolations,
  };
}
const DIALOGUE_PLACEHOLDER_RE = /^(?:无|无对白|无台词|无语音|暂无|留白|沉默|无声|none|n\/a|null|-+|—+)$/i;
const QUOTED_SPEECH_RE = /[「『“]([^」』”\r\n]+)[」』”]/g;
const NON_SPEAKER_LABEL_RE = /^(?:剧情概要|画面风格|画面内容|景别|运镜|机位|机位\/运镜|音效|声音|环境音|氛围|旁白|画外旁白|画外音|解说|解说员|注意|提示|要求|备注|说明|标题|片名|场景|地点|时间|人物|角色|道具|风格|节奏|情绪|动作|画面|镜号|转场|出画定格|入画衔接|戏剧功能|情绪曲线|运镜与动机|表演执导|声画与静默|第\s*\d+\s*[段拍幕集镜]|S\d+(?:-\d+)?)$/i;
const COLON_SPEAKER_LINE_RE = /^([^：:]{1,22})[：:]\s*(.+)$/;
const EMBEDDED_DIALOGUE_TAG_RE = /(?:^|[｜|；;\s])(?:台词|对白)[：:]\s*([^｜|\r\n]+)/g;

function isRealDialogueText(raw) {
  const clean = String(raw || "").trim();
  if (!clean) return false;
  const stripped = clean.replace(/[（(\[【][^）)\]】]*[）)\]】]/g, "").trim();
  if (!stripped) return false;
  return !DIALOGUE_PLACEHOLDER_RE.test(stripped);
}

/**
 * 将单段或单格的对白字段拆分为真实有效的台词句数组（过滤“无/无对白/N/A”等占位词）。
 */
export function extractDialogueUtterances(raw) {
  const items = [];
  if (Array.isArray(raw)) {
    for (const el of raw) {
      if (el && typeof el === "object") {
        items.push(...extractDialogueUtterances(el.line ?? el.text ?? el.dialogue ?? el.dialogue_or_vo ?? ""));
      } else {
        items.push(...extractDialogueUtterances(el));
      }
    }
    return items;
  }
  const text = String(raw || "").trim();
  if (!text || !isRealDialogueText(text)) return [];
  const lines = text.split(/\r?\n|\s+\/\s+/).map((s) => s.trim()).filter(Boolean);
  for (const line of lines) {
    if (!isRealDialogueText(line)) continue;
    const quoted = Array.from(line.matchAll(QUOTED_SPEECH_RE))
      .map((m) => String(m[1] || "").trim())
      .filter((s) => isRealDialogueText(s));
    if (quoted.length >= 2) {
      items.push(...quoted);
    } else {
      items.push(line);
    }
  }
  return items;
}

/**
 * 统计剧本正文（纯文本）中的对白句数与对白字符/行数占比，用于 create_story / review_story 阶段审计。
 */
export function measureStoryDialogueStats(storyText = "") {
  const rawLines = String(storyText || "").replace(/\r\n/g, "\n").split("\n");
  let totalLines = 0;
  let dialogueBearingLines = 0;
  let dialogueLineCount = 0;
  let totalChars = 0;
  let dialogueChars = 0;

  for (const rawLine of rawLines) {
    const line = rawLine.trim();
    if (!line) continue;
    if (/^#{1,6}\s+/.test(line)) continue;
    if (/^【[^】]+】$/.test(line)) continue;
    if (/^[-*_]{3,}$/.test(line)) continue;

    const lineCompactLen = line.replace(/\s+/g, "").length;
    if (!lineCompactLen) continue;
    totalLines += 1;
    totalChars += lineCompactLen;

    let lineDialogueChars = 0;
    let lineUtteranceCount = 0;

    // 1. 优先识别分镜简报里的「｜台词：...」
    const tagMatches = Array.from(line.matchAll(EMBEDDED_DIALOGUE_TAG_RE));
    if (tagMatches.length) {
      for (const m of tagMatches) {
        const utterances = extractDialogueUtterances(m[1]);
        for (const u of utterances) {
          const cleanU = u.replace(/^[^：:]{1,20}[：:]\s*/, "").replace(/\s+/g, "");
          if (cleanU) {
            lineDialogueChars += cleanU.length;
            lineUtteranceCount += 1;
          }
        }
      }
    }

    // 2. 识别整行「角色名（可选动作/内心OS）：台词」
    if (lineUtteranceCount === 0) {
      const strippedPrefix = line.replace(/^[-*•\d]+[.)、\s]+/, "").trim();
      const colonMatch = strippedPrefix.match(COLON_SPEAKER_LINE_RE);
      if (colonMatch) {
        const rawSpeaker = colonMatch[1].trim();
        const bareSpeaker = rawSpeaker.replace(/[（(\[【][^）)\]】]*[）)\]】]/g, "").trim();
        const payload = colonMatch[2].trim();
        if (bareSpeaker && !NON_SPEAKER_LABEL_RE.test(bareSpeaker) && isRealDialogueText(payload)) {
          const utterances = extractDialogueUtterances(payload);
          for (const u of utterances) {
            const cleanU = u.replace(/\s+/g, "");
            if (cleanU) {
              lineDialogueChars += cleanU.length;
              lineUtteranceCount += 1;
            }
          }
        }
      }
    }

    // 3. 回退识别正文内嵌成对引号对白（同行不重复计次）
    if (lineUtteranceCount === 0) {
      const quoted = Array.from(line.matchAll(QUOTED_SPEECH_RE))
        .map((m) => String(m[1] || "").trim())
        .filter((s) => isRealDialogueText(s));
      for (const q of quoted) {
        lineDialogueChars += q.replace(/\s+/g, "").length;
        lineUtteranceCount += 1;
      }
    }

    if (lineUtteranceCount > 0) {
      dialogueBearingLines += 1;
      dialogueLineCount += lineUtteranceCount;
      dialogueChars += Math.min(lineCompactLen, lineDialogueChars);
    }
  }

  return {
    totalLines,
    dialogueBearingLines,
    dialogueLineCount,
    totalChars,
    dialogueChars,
    dialogueCharRatio: totalChars > 0 ? Math.round((dialogueChars / totalChars) * 1000) / 1000 : 0,
    dialogueLineRatio: totalLines > 0 ? Math.round((dialogueBearingLines / totalLines) * 1000) / 1000 : 0,
  };
}

export function auditEpisodeContent({
  formatPreset,
  formatOverrides = null,
  storyText = "",
  planJson = null,
  boards = [],
  segments = {},
} = {}) {
  const preset = resolveFormatPreset(formatPreset, formatOverrides);
  const weights = preset.auditWeights || { openingHook: 25, pacing: 25, dialogueDensity: 25, cliffhanger: 25 };
  if (preset.neutral === true) {
    return {
      format: preset.key,
      formatLabel: preset.label,
      score: 100,
      level: "neutral_skipped",
      weights,
      ...(preset.appliedOverrides ? { appliedOverrides: preset.appliedOverrides } : {}),
      checks: [],
      warnings: [],
      recommendations: [],
      neutralSkipped: true,
    };
  }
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
    weight: weights.openingHook,
    passed: hasOpeningHook,
    detail: hasOpeningHook ? "首段包含明确冲突/异象/情绪钩子" : "首段偏平淡铺垫，缺少前 3 秒强冲突或视觉奇观钩子",
  });
  if (!hasOpeningHook) {
    score -= weights.openingHook;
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
      weight: weights.pacing,
      passed: pacingOk,
      detail: `平均单段 ${avgSec}s（${preset.label}建议 ≤ ${preset.maxRecommendedSegmentSeconds}s）`,
    });
    if (!pacingOk) {
      score -= weights.pacing;
      warnings.push(`单段平均时长 ${avgSec}s 偏长（${preset.label}建议 ${preset.recommendedSegmentSeconds}s 左右、上限 ${preset.maxRecommendedSegmentSeconds}s，每段 1–4 镜硬切），过长单段容易导致拖沓或漂移。`);
      recommendations.push(`将超过 ${preset.maxRecommendedSegmentSeconds}s 的段落拆分为多段，或控制在 ${preset.recommendedSegmentSeconds}s 内完成 1–4 个硬切镜头。`);
    }
  }

  // 3. 对白信息密度检查（覆盖分镜 boards、策划 planJson.beats、纯剧本 storyText 三阶段，避免盲区；按体裁动态要求）
  const minLinesPer10s = Number(preset.minDialogueLinesPer10s || 0);
  const minStoryRatio = Number(preset.minStoryDialogueRatio || 0);
  const planBeats = Array.isArray(planJson?.beats)
    ? planJson.beats
    : (Array.isArray(planJson?.segments) ? planJson.segments : []);

  if (boardList.length) {
    let boardsWithDialogue = 0;
    let totalDialogueLines = 0;
    let totalDurationSec = 0;
    let hasMeasurableLines = false;

    for (const b of boardList) {
      const durRaw = Number(b?.duration_sec || preset.recommendedSegmentSeconds);
      totalDurationSec += Number.isFinite(durRaw) && durRaw > 0 ? durRaw : preset.recommendedSegmentSeconds;

      const hasPanels = Array.isArray(b?.panels) && b.panels.length > 0;
      const hasDialogueLines = Array.isArray(b?.dialogue_lines) && b.dialogue_lines.length > 0;
      const hasDirectDialogue = b?.dialogue !== undefined && b?.dialogue !== null && String(b.dialogue).trim() !== "";
      const utterances = [];

      if (hasPanels) {
        hasMeasurableLines = true;
        for (const p of b.panels) {
          utterances.push(...extractDialogueUtterances(p?.dialogue ?? p?.line ?? ""));
        }
      }
      if (!utterances.length && hasDialogueLines) {
        hasMeasurableLines = true;
        utterances.push(...extractDialogueUtterances(b.dialogue_lines));
      }
      if (!utterances.length && hasDirectDialogue) {
        hasMeasurableLines = true;
        utterances.push(...extractDialogueUtterances(b.dialogue));
      }

      if (utterances.length > 0) {
        boardsWithDialogue += 1;
        totalDialogueLines += utterances.length;
      } else if (!hasPanels && !hasDialogueLines && !hasDirectDialogue && Array.isArray(b?.speakers) && b.speakers.some((s) => String(s || "").trim())) {
        // 仅当该 board 完全没有 panels / dialogue_lines / dialogue 字段时，才回退看 speakers
        boardsWithDialogue += 1;
      }
    }

    const ratio = boardsWithDialogue / boardList.length;
    const linesPer10s = totalDurationSec > 0
      ? Math.round(((totalDialogueLines / totalDurationSec) * 10) * 100) / 100
      : 0;
    const ratioOk = ratio >= preset.minDialogueRatio;
    const densityOk = !hasMeasurableLines || minLinesPer10s <= 0 || linesPer10s >= minLinesPer10s;
    const dialogueOk = ratioOk && densityOk;
    const densityDetail = hasMeasurableLines
      ? `，共 ${totalDialogueLines} 句 / ${Math.round(totalDurationSec)}s（${linesPer10s} 句/10s${minLinesPer10s > 0 ? `，标准 ≥ ${minLinesPer10s} 句/10s` : ""}）`
      : "";
    checks.push({
      dimension: "对白与情绪密度",
      weight: weights.dialogueDensity,
      passed: dialogueOk,
      detail: `${boardsWithDialogue}/${boardList.length} 段含对白（${Math.round(ratio * 100)}%，标准 ≥ ${Math.round(preset.minDialogueRatio * 100)}%）${densityDetail}`,
    });
    if (!dialogueOk) {
      score -= weights.dialogueDensity;
      const issues = [];
      if (!ratioOk) {
        issues.push(`含对白段占比仅 ${Math.round(ratio * 100)}%（标准 ≥ ${Math.round(preset.minDialogueRatio * 100)}%）`);
      }
      if (!densityOk) {
        issues.push(`台词密度仅 ${linesPer10s} 句/10s（标准 ≥ ${minLinesPer10s} 句/10s）`);
      }
      warnings.push(`对白密度不足：${issues.join("，")}，低于 ${preset.label} 对白主导标准。`);
      recommendations.push("为每 10–12 秒分段补足 2–4 句紧凑交锋台词或反差内心 OS，减少纯动作默片段落，并在 assemble_episode 开启 auto_subtitles。");
    }
  } else if (planBeats.length) {
    let beatsWithDialogue = 0;
    let totalDialogueLines = 0;
    let totalDurationSec = 0;
    for (const beat of planBeats) {
      const durRaw = Number(beat?.duration_sec ?? beat?.seconds ?? preset.recommendedSegmentSeconds);
      totalDurationSec += Number.isFinite(durRaw) && durRaw > 0 ? durRaw : preset.recommendedSegmentSeconds;
      const utterances = extractDialogueUtterances(
        beat?.dialogue_or_vo ?? beat?.dialogue ?? beat?.line ?? beat?.lines ?? "",
      );
      if (utterances.length > 0) {
        beatsWithDialogue += 1;
        totalDialogueLines += utterances.length;
      }
    }
    const ratio = beatsWithDialogue / planBeats.length;
    const linesPer10s = totalDurationSec > 0
      ? Math.round(((totalDialogueLines / totalDurationSec) * 10) * 100) / 100
      : 0;
    const ratioOk = ratio >= preset.minDialogueRatio;
    const densityOk = minLinesPer10s <= 0 || linesPer10s >= minLinesPer10s;
    const dialogueOk = ratioOk && densityOk;
    checks.push({
      dimension: "对白与情绪密度",
      weight: weights.dialogueDensity,
      passed: dialogueOk,
      detail: `${beatsWithDialogue}/${planBeats.length} 拍含对白（${Math.round(ratio * 100)}%，标准 ≥ ${Math.round(preset.minDialogueRatio * 100)}%），共 ${totalDialogueLines} 句 / ${Math.round(totalDurationSec)}s（${linesPer10s} 句/10s${minLinesPer10s > 0 ? `，标准 ≥ ${minLinesPer10s} 句/10s` : ""}）`,
    });
    if (!dialogueOk) {
      score -= weights.dialogueDensity;
      const issues = [];
      if (!ratioOk) {
        issues.push(`含对白节拍占比仅 ${Math.round(ratio * 100)}%（标准 ≥ ${Math.round(preset.minDialogueRatio * 100)}%）`);
      }
      if (!densityOk) {
        issues.push(`台词密度仅 ${linesPer10s} 句/10s（标准 ≥ ${minLinesPer10s} 句/10s）`);
      }
      warnings.push(`策划对白密度不足：${issues.join("，")}，低于 ${preset.label} 对白主导标准。`);
      recommendations.push("请改写策划节拍，将关键冲突改为角色当面交锋台词与第一人称 OS（每 10–12 秒 2–4 句），并在 dialogue_or_vo 逐字写全。");
    }
  } else if (minStoryRatio > 0 && String(storyText || "").trim()) {
    const stats = measureStoryDialogueStats(storyText);
    if (stats.totalChars >= 80) {
      const ratioOk = stats.dialogueCharRatio >= minStoryRatio || stats.dialogueLineRatio >= minStoryRatio;
      const countOk = stats.dialogueLineCount >= 2;
      const dialogueOk = ratioOk && countOk;
      checks.push({
        dimension: "对白与情绪密度",
        weight: weights.dialogueDensity,
        passed: dialogueOk,
        detail: `剧本识别出 ${stats.dialogueLineCount} 句对白（字符占比 ${Math.round(stats.dialogueCharRatio * 100)}%，含对白行占比 ${Math.round(stats.dialogueLineRatio * 100)}%，标准 ≥ ${Math.round(minStoryRatio * 100)}% 且 ≥ 2 句）`,
      });
      if (!dialogueOk) {
        score -= weights.dialogueDensity;
        warnings.push(`当前剧本对白过少（${stats.dialogueLineCount} 句，字符占比 ${Math.round(stats.dialogueCharRatio * 100)}% / 行占比 ${Math.round(stats.dialogueLineRatio * 100)}%），低于 ${preset.label} 标准（≥ ${Math.round(minStoryRatio * 100)}%）。`);
        recommendations.push("当前剧本对白过少，请改写为以角色对白交锋为主体（对白占比 ≥ 60%–70%）的对手戏剧本，使用「角色名（简短动作）：台词」推进核心冲突。");
      }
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
    weight: weights.cliffhanger,
    passed: hasCliffhanger,
    detail: hasCliffhanger ? "尾段包含悬念/反转/强定格卡点" : "尾段收束偏平，缺少追更强卡点",
  });
  if (!hasCliffhanger) {
    score -= weights.cliffhanger;
    warnings.push("结尾缺少强悬念/反转卡点，完播后追更动力弱。");
    recommendations.push("把最后一段结尾改成“新危机逼近 / 底牌刚露半角 / 狠话定格”的强卡点。");
  }

  // 5. 短剧禁旁白/解说腔检测（allowNarration=false 的体裁严禁配成纪录片解说，但允许第一人称内心戏 OS）
  if (preset.allowNarration === false) {
    const fullAuditText = [
      String(storyText || ""),
      planJson ? JSON.stringify(planJson) : "",
      ...boardList.map((b) => [
        b.summary || "",
        ...(Array.isArray(b.panels) ? b.panels.map((p) => `${p.visual || ""} ${p.dialogue || ""}`) : []),
      ].join(" ")),
    ].join("\n");
    const hasNarrationRisk = NARRATION_SIGNAL_RE.test(fullAuditText);
    checks.push({
      dimension: "角色原声对手戏（禁旁白腔）",
      weight: 20,
      passed: !hasNarrationRisk,
      detail: hasNarrationRisk
        ? "检测到旁白/画外音解说写法，不符合短剧角色原声对手戏标准"
        : "未见旁白/纪录片解说腔，符合角色直接对戏标准",
    });
    if (hasNarrationRisk) {
      score -= 20;
      warnings.push(`检测到旁白/第三人称解说写法（${preset.label}严禁拍成电影解说或纪录片旁白）。`);
      recommendations.push("删掉所有旁白/画外音解说，改为由画面内角色直接张口说第一人称台词，并在 run_segment 传入 dialogue 或由分镜台词驱动原生口型同步发声。");
    }
  }

  // 6. 短剧纯净声场检测（allowBackgroundMusic=false 时严禁出现背景音乐/配乐）
  if (preset.allowBackgroundMusic === false) {
    const fullAudioText = [
      String(storyText || ""),
      planJson ? JSON.stringify(planJson) : "",
      ...boardList.map((b) => [
        b.summary || "",
        b.sound_design || "",
        ...(Array.isArray(b.panels) ? b.panels.map((p) => `${p.visual || ""} ${p.dialogue || ""} ${p.sound || ""}`) : []),
      ].join(" ")),
    ].join("\n").replace(MUSIC_NEGATION_RE, "");
    const hasMusicRisk = MUSIC_SIGNAL_RE.test(fullAudioText);
    checks.push({
      dimension: "纯净声场（禁背景音乐/配乐）",
      weight: 15,
      passed: !hasMusicRisk,
      detail: hasMusicRisk
        ? "检测到背景音乐/BGM/配乐描述，不符合短剧工坊“仅保留必要对白与音效”标准"
        : "未见背景音乐/配乐描述，符合仅保留对白与音效标准",
    });
    if (hasMusicRisk) {
      score -= 15;
      warnings.push("检测到背景音乐/BGM/配乐写法（短剧工坊成片严禁携带音乐配乐，只保留必要对白与音效）。");
      recommendations.push("删掉所有 BGM/背景音乐/配乐/乐器旋律提示，只写必要的角色对白与真实动作/环境音效（SFX）。");
    }
  }

  // 7. 每 10 秒爽点与持续钩子密度检测（避免中段水戏/冗余铺垫）
  const maxPayoffGap = Number(preset.payoffIntervalSeconds);
  if (Number.isFinite(maxPayoffGap) && maxPayoffGap > 0 && boardList.length >= 2) {
    let cursor = 0;
    let lastPayoffEnd = 0;
    const deadWindows = [];
    for (const b of boardList) {
      const dur = Number(b?.duration_sec || preset.recommendedSegmentSeconds);
      const segDur = Number.isFinite(dur) && dur > 0 ? dur : preset.recommendedSegmentSeconds;
      const segStart = cursor;
      const segEnd = Math.round((cursor + segDur) * 10) / 10;
      const bText = [
        b?.beat_role || "",
        b?.summary || "",
        b?.cut_out || "",
        ...(Array.isArray(b?.panels) ? b.panels.map((p) => `${p?.visual || ""} ${p?.dialogue || ""}`) : []),
      ].join(" ");
      if (PAYOFF_HOOK_SIGNAL_RE.test(bText)) {
        if (segStart - lastPayoffEnd > maxPayoffGap) {
          deadWindows.push(`${Math.round(lastPayoffEnd)}s–${Math.round(segStart)}s`);
        }
        lastPayoffEnd = segEnd;
      }
      cursor = segEnd;
    }
    if (cursor > maxPayoffGap && cursor - lastPayoffEnd > maxPayoffGap) {
      deadWindows.push(`${Math.round(lastPayoffEnd)}s–${Math.round(cursor)}s`);
    }
    const payoffDense = deadWindows.length === 0;
    checks.push({
      dimension: `节拍推进与蓄压/爽点密度（每 ${maxPayoffGap}s）`,
      weight: 15,
      passed: payoffDense,
      detail: payoffDense
        ? `全集 ${Math.round(cursor)}s 内每 ${maxPayoffGap}s 均有有效蓄压、爽点或微钩子推进，无明显无效水戏空档`
        : `检测到超过 ${maxPayoffGap}s 无有效推进空档：${deadWindows.join("、")}`,
    });
    if (!payoffDense) {
      score -= 15;
      warnings.push(`中段存在超过 ${maxPayoffGap}s 的无推进空档（${deadWindows.join("、")}），存在无效水戏风险。`);
      recommendations.push(`砍掉空档区间的寒暄、走路背影或重复交代镜头，在每个 ${maxPayoffGap}s 窗口内补入至少 1 个有效蓄压（加码/立赌/拱火/信息差）或爽点/变脸/微钩子节拍。`);
    }
  }

  // 8. 空洞网文口号检测
  const fullDramaText = [
    String(storyText || ""),
    ...boardList.map((b) => [
      b?.summary || "",
      ...(Array.isArray(b?.panels) ? b.panels.map((p) => `${p?.visual || ""} ${p?.dialogue || ""}`) : []),
    ].join(" ")),
  ].join("\n");
  const sloganMatch = fullDramaText.match(SLOGAN_CLICHE_RE);
  const sloganOk = !sloganMatch;
  checks.push({
    dimension: "反空洞口号台词",
    weight: 10,
    passed: sloganOk,
    detail: sloganOk
      ? "未检测到空洞网文口号式台词"
      : `检测到空洞网文口号「${sloganMatch[0]}」，缺乏具体利益筹码或人设反差`,
  });
  if (!sloganOk) {
    score -= 10;
    warnings.push(`检测到空洞网文口号「${sloganMatch[0]}」：易让观众觉得悬浮塑料，建议改为具体赌注、利益筹码或反差金句。`);
    recommendations.push("删除空洞口号词，改写为直指具体死局/筹码的对手戏台词或毒舌反刺 OS。");
  }

  // 9. 一次性路人反派断链检测（至少 3 段时生效）
  if (boardList.length >= 3) {
    const firstBoard = boardList[0] || {};
    const firstSpeakers = Array.from(new Set([
      ...(Array.isArray(firstBoard.speakers) ? firstBoard.speakers : []),
      ...(Array.isArray(firstBoard.panels) ? firstBoard.panels.map((p) => p?.speaker) : []),
    ].map((s) => String(s || "").trim()).filter(Boolean)));
    const disposableFirst = firstSpeakers.filter((s) => DISPOSABLE_NPC_RE.test(s));
    if (disposableFirst.length) {
      const restText = boardList.slice(1).map((b) => [
        ...(Array.isArray(b?.speakers) ? b.speakers : []),
        b?.summary || "",
        b?.cut_out || "",
        ...(Array.isArray(b?.panels) ? b.panels.map((p) => `${p?.speaker || ""} ${p?.visual || ""}`) : []),
      ].join(" ")).join("\n");
      const vanished = disposableFirst.filter((name) => !restText.includes(name));
      const loopClosed = vanished.length === 0;
      checks.push({
        dimension: "冲突角色闭环（谁立靶子谁被打脸）",
        weight: 10,
        passed: loopClosed,
        detail: loopClosed
          ? "开场质疑/挑衅角色在后续分段有持续出场与反打闭环"
          : `开场一次性路人角色（${vanished.join("、")}）在后续分段彻底消失，缺少被打脸反打`,
      });
      if (!loopClosed) {
        score -= 10;
        warnings.push(`冲突断链：s01 挑衅角色「${vanished.join("、")}」在后续分段再未出现，导致立了靶子没打脸。`);
        recommendations.push("优先改用有名字/有定妆的常驻反派或执事出场挑衅，并在高潮反转后切回同一人的破防僵脸反打。");
      }
    }
  }

  // 10. 单段镜头过密检测（≥3 镜且平均 < 2.0s/镜）
  if (boardList.length >= 1) {
    const crowded = [];
    boardList.forEach((b, idx) => {
      const explicitCount = Number(b?.panel_count || 0);
      const pCount = explicitCount > 0 ? explicitCount : (Array.isArray(b?.panels) ? b.panels.length : 0);
      const dur = Number(b?.duration_sec || preset.recommendedSegmentSeconds);
      if (pCount >= 3 && Number.isFinite(dur) && dur > 0 && dur / pCount < 2.0) {
        const segId = b?.segment || `s${String(b?.sheet_index || idx + 1).padStart(2, "0")}`;
        crowded.push(`${segId}(${dur}s/${pCount}镜≈${(dur / pCount).toFixed(1)}s)`);
      }
    });
    const shotPaceOk = crowded.length === 0;
    if (!shotPaceOk) {
      checks.push({
        dimension: "单段镜头呼吸感",
        weight: 10,
        passed: false,
        detail: `以下分段平均每镜低于 2.0s，节奏过密易跳戏：${crowded.join("、")}`,
      });
      score -= 10;
      warnings.push(`单段镜头过密（${crowded.join("、")}），观众来不及看清表情与动作。`);
      recommendations.push("8–12 秒分段优先控制在 2–3 个清晰镜头（每镜 3–4 秒），或拆分为多段展开。");
    }
  }

  // 11. 中段静音零信息水段检测（仅对 ≥3 段且要求对白密度的体裁）
  if (boardList.length >= 3 && Number(preset.minDialogueRatio) >= 0.4) {
    const fillers = [];
    for (let i = 1; i < boardList.length - 1; i++) {
      const b = boardList[i] || {};
      const hasDlg = (Array.isArray(b.speakers) && b.speakers.some((s) => String(s || "").trim()))
        || (Array.isArray(b.panels) && b.panels.some((p) => String(p?.dialogue || "").trim().length > 0));
      const bText = [
        b.beat_role || "",
        b.summary || "",
        b.cut_out || "",
        ...(Array.isArray(b.panels) ? b.panels.map((p) => `${p?.visual || ""} ${p?.dialogue || ""}`) : []),
      ].join(" ");
      if (!hasDlg && !PAYOFF_HOOK_SIGNAL_RE.test(bText)) {
        fillers.push(b.segment || `s${String(b.sheet_index || i + 1).padStart(2, "0")}`);
      }
    }
    const noFiller = fillers.length === 0;
    checks.push({
      dimension: "禁止静音零信息水段",
      weight: 10,
      passed: noFiller,
      detail: noFiller
        ? "中段均携带对白/OS 或有效冲突推进信号"
        : `检测到零对白且无新冲突推进的过场水段：${fillers.join("、")}`,
    });
    if (!noFiller) {
      score -= 10;
      warnings.push(`检测到疑似注水过场段（${fillers.join("、")}）：整段无对白且无新冲突/信息增量。`);
      recommendations.push("合并纯走路/纯发光过场，或补入推进因果与立人设的短句台词/内心 OS。");
    }
  }

  // 12. 前两段规则参照系与赌注前置检测（≥3 段时生效）
  if (boardList.length >= 3) {
    const firstTwoText = [
      String(storyText || "").slice(0, 400),
      ...boardList.slice(0, 2).map((b) => [
        b?.beat_role || "",
        b?.summary || "",
        ...(Array.isArray(b?.panels) ? b.panels.map((p) => `${p?.visual || ""} ${p?.dialogue || ""}`) : []),
      ].join(" ")),
    ].join(" ");
    const hasStakesOrRule = STAKES_OR_RULE_RE.test(firstTwoText);
    checks.push({
      dimension: "前两段赌注与规则参照系",
      weight: 10,
      passed: hasStakesOrRule,
      detail: hasStakesOrRule
        ? "前两段已建立具体赌注/危机后果或规则门槛参照"
        : "前两段未见明确赌注/规则门槛/对比参照，后续反转易变成“悬空爽点”",
    });
    if (!hasStakesOrRule) {
      score -= 10;
      warnings.push("前两段缺少「赌注后果」或「规则门槛参照系」，观众可能看不懂高潮到底有多厉害。");
      recommendations.push("在 s01–s02 通过对手戏台词先立清规矩/门槛与失败代价，再掀底牌打脸。");
    }
  }

  score = Math.max(0, Math.min(100, Math.round(score)));
  const level = score >= 85 ? "commercial_ready" : score >= 65 ? "needs_polish" : "below_standard";
  return {
    format: preset.key,
    formatLabel: preset.label,
    score,
    level,
    weights,
    ...(preset.appliedOverrides ? { appliedOverrides: preset.appliedOverrides } : {}),
    checks,
    warnings,
    recommendations,
  };
}

export function assertContentGate(contentAudit, strictGate = false) {
  if (!strictGate || !contentAudit || contentAudit.level !== "below_standard") return;
  const failed = (contentAudit.checks || [])
    .filter((c) => !c.passed)
    .map((c) => `${c.dimension}（${c.detail}）`)
    .join("；");
  const fixes = (contentAudit.recommendations || []).join(" ");
  throw new Error(
    `内容质量门禁拦截（${contentAudit.formatLabel}，得分 ${contentAudit.score}/100，级别 below_standard）：未通过项：${failed || "综合质量不达标"}。整改建议：${fixes}`,
  );
}

/**
 * 从分集分镜（boards / segments.dialogue_lines）自动推导精准中文压屏字幕时间轴，
 * 按体裁预设与画幅自适应 position / fontSize / color / speakerPrefix，
 * 供 assemble_episode(auto_subtitles=true) 直接送入 ffmpeg drawtext 管线。
 */
export function deriveAutoOverlaysFromEpisode(episodeDoc, orderedSegmentIds = [], clipSpecs = [], options = {}) {
  const overlays = [];
  const segMap = episodeDoc?.segments || {};
  const preset = resolveFormatPreset(
    options.formatPreset || episodeDoc?.format_preset,
    options.formatOverrides || episodeDoc?.format_overrides || null,
  );
  const customSub = options.subtitleStyle && typeof options.subtitleStyle === "object" ? options.subtitleStyle : {};
  const isHorizontal = /16:9|4:3|widescreen/i.test(String(episodeDoc?.ratio || "")) && !/9:16|3:4|portrait/i.test(String(episodeDoc?.ratio || ""));
  const baseFontSize = preset.subtitleStyle?.fontSize ?? 40;
  const effectiveSubStyle = {
    position: customSub.position || preset.subtitleStyle?.position || "bottom",
    fontSize: Number.isFinite(Number(customSub.fontSize))
      ? Math.max(16, Math.min(96, Math.round(Number(customSub.fontSize))))
      : (isHorizontal && baseFontSize > 36 ? Math.round(baseFontSize * 0.85) : baseFontSize),
    color: customSub.color || preset.subtitleStyle?.color || "#FFFFFF",
    speakerPrefix: typeof customSub.speakerPrefix === "boolean"
      ? customSub.speakerPrefix
      : Boolean(preset.subtitleStyle?.speakerPrefix),
  };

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
        : Number(seg.qc?.probe?.durationSec || seg.qc?.durationSec || seg.target_seconds || board?.duration_sec || preset.recommendedSegmentSeconds);
    const lines = [];
    if (Array.isArray(seg.dialogue_entries) && seg.dialogue_entries.length) {
      for (const item of seg.dialogue_entries) {
        const clean = String(item?.line || "").trim();
        if (clean) {
          lines.push({
            text: clean,
            speaker: String(item?.speaker || "").trim(),
            mode: item?.mode === "inner_monologue" ? "inner_monologue" : "dialogue",
          });
        }
      }
    } else if (Array.isArray(seg.dialogue_lines) && seg.dialogue_lines.length) {
      for (const line of seg.dialogue_lines) {
        const clean = String(line || "").trim();
        if (!clean) continue;
        const isInner = INNER_SPEAKER_MARKER_RE.test(clean) || INNER_LINE_PREFIX_RE.test(clean);
        lines.push({ text: clean, speaker: "", mode: isInner ? "inner_monologue" : "dialogue" });
      }
    } else if (board && Array.isArray(board.panels)) {
      for (const p of board.panels) {
        const clean = String(p?.dialogue || "").trim();
        if (!clean) continue;
        const isInner = INNER_SPEAKER_MARKER_RE.test(clean) || INNER_LINE_PREFIX_RE.test(clean);
        lines.push({ text: clean, speaker: "", mode: isInner ? "inner_monologue" : "dialogue" });
      }
    }

    const speakers = Array.isArray(seg.speakers) && seg.speakers.length
      ? seg.speakers
      : (Array.isArray(board?.speakers) ? board.speakers : []);
    const singleSpeaker = speakers.length === 1 ? String(speakers[0] || "").trim() : "";

    if (lines.length) {
      const voiceLines = Array.isArray(seg.voice_lines) ? seg.voice_lines : [];
      const hasTimedVoiceLines = voiceLines.length === lines.length
        && voiceLines.every((vl) => vl && Number.isFinite(Number(vl.durationSec)) && Number(vl.durationSec) > 0);
      const trackGap = Number.isFinite(Number(seg.voice_track_gap_sec)) && Number(seg.voice_track_gap_sec) >= 0
        ? Math.min(2, Number(seg.voice_track_gap_sec))
        : 0;
      const segLeadIn = Math.max(0, Math.min(1.5, Number(seg.audioReceipt?.leadInSec ?? seg.voice_lead_in_sec ?? 0) || 0));
      const clipTrimStart = Number.isFinite(Number(clip.trimStart)) && Number(clip.trimStart) > 0 ? Number(clip.trimStart) : 0;
      const beatWindows = [];
      const rawBeatSources = Array.isArray(seg.beatTimeline) && seg.beatTimeline.length
        ? seg.beatTimeline
        : (Array.isArray(seg.panels) && seg.panels.length
          ? seg.panels
          : (Array.isArray(board?.panels) ? board.panels : []));
      let bCursor = 0;
      for (const bItem of rawBeatSources) {
        if (!bItem || typeof bItem !== "object") continue;
        const bDur = Number(bItem.durationSec ?? bItem.duration_sec);
        const bStartRaw = Number(bItem.startSec ?? bItem.start_sec);
        const bEndRaw = Number(bItem.endSec ?? bItem.end_sec);
        let bStart = null;
        let bEnd = null;
        if (Number.isFinite(bStartRaw) && Number.isFinite(bEndRaw) && bEndRaw > bStartRaw + 0.05) {
          bStart = bStartRaw;
          bEnd = bEndRaw;
          bCursor = bEnd;
        } else if (Number.isFinite(bDur) && bDur > 0.05) {
          bStart = Number.isFinite(bStartRaw) ? bStartRaw : bCursor;
          bEnd = bStart + bDur;
          bCursor = bEnd;
        }
        if (bStart !== null && bEnd !== null) {
          beatWindows.push({
            startSec: bStart,
            endSec: bEnd,
            text: String(bItem.dialogue || bItem.action || bItem.visual || "").trim(),
            hasDialogue: Boolean(String(bItem.dialogue || "").trim()),
          });
        }
      }
      const normalizeMatch = (s) => String(s || "").replace(/[\s，。！？；：、“”‘’"'（）()—….,!?;:]/g, "");
      const resolveHintWindow = (itemText, lineIdx) => {
        if (!beatWindows.length) return null;
        const normLine = normalizeMatch(itemText);
        let matched = null;
        if (normLine.length >= 2) {
          matched = beatWindows.find((bw) => {
            const normBw = normalizeMatch(bw.text);
            return normBw && (normBw.includes(normLine) || normLine.includes(normBw.slice(0, Math.min(normBw.length, 8))));
          }) || null;
        }
        if (!matched) {
          const dialogueBeats = beatWindows.filter((bw) => bw.hasDialogue);
          if (dialogueBeats.length === lines.length) matched = dialogueBeats[lineIdx];
        }
        if (!matched) return null;
        const relStart = Math.max(0, Math.round((matched.startSec - clipTrimStart) * 100) / 100);
        const relEnd = Math.min(clipDur, Math.round((matched.endSec - clipTrimStart) * 100) / 100);
        return relEnd > relStart + 0.1 ? { hintStartSec: relStart, hintEndSec: relEnd } : null;
      };
      const usableStart = segLeadIn > 0 ? Math.min(cursor + clipDur - 0.15, cursor + segLeadIn) : cursor;
      const usableDur = Math.max(0.2, cursor + clipDur - usableStart);
      const slot = Math.max(0.8, usableDur / lines.length);
      let lineCursor = usableStart;
      lines.forEach((item, lineIdx) => {
        let startSec;
        let endSec;
        if (hasTimedVoiceLines) {
          const lineDur = Number(voiceLines[lineIdx].durationSec);
          startSec = Math.round(lineCursor * 100) / 100;
          endSec = Math.round(Math.min(cursor + clipDur, lineCursor + lineDur) * 100) / 100;
          lineCursor = Math.min(cursor + clipDur, lineCursor + lineDur + trackGap);
        } else {
          startSec = Math.round((usableStart + lineIdx * slot) * 100) / 100;
          endSec = Math.round(Math.min(cursor + clipDur, usableStart + (lineIdx + 1) * slot - 0.05) * 100) / 100;
        }
        if (endSec > startSec + 0.1) {
          const isInner = item.mode === "inner_monologue";
          const spk = item.speaker || singleSpeaker;
          let text = item.text;
          if (isInner) {
            if (!/^[（(]/.test(text)) text = `（${text}）`;
          } else if (effectiveSubStyle.speakerPrefix && spk && !/[：:]/.test(text)) {
            text = `${spk}：${text}`;
          } else if (!effectiveSubStyle.speakerPrefix) {
            if (spk) {
              const escapedSpk = spk.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
              text = text.replace(new RegExp(`^${escapedSpk}\\s*[：:]\\s*`), "").trim();
            } else {
              text = text.replace(/^[^\s：:，。！？；、“”"‘’()（）]{1,12}[：:]\s*/, "").trim();
            }
          }
          const hint = hasTimedVoiceLines ? null : resolveHintWindow(item.text, lineIdx);
          overlays.push({
            type: isInner ? "inner_monologue" : "text",
            text,
            startSec,
            endSec,
            position: effectiveSubStyle.position,
            fontSize: effectiveSubStyle.fontSize,
            color: isInner ? "#D8ECFF" : effectiveSubStyle.color,
            segment: segId,
            autoSegmentSubtitle: true,
            ...(segLeadIn > 0 ? { leadInSec: segLeadIn } : {}),
            ...(hint || {}),
          });
        }
      });
    }
    cursor = Math.round((cursor + clipDur) * 100) / 100;
  });

  return overlays;
}
