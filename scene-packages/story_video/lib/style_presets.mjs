/**
 * 静帧故事视频风格预设库与生图防呆约束（P1）。
 * 统一约束静帧画风、负向限制、说书人旁白语气、景别节奏与文字道具符号化保底。
 */

export const DEFAULT_IMAGE_STYLE = "电影级叙事分镜质感，真实光影冷暖与明暗随剧情场景自然变化，丰富前中后景纵深层次与生活质感，构图张力克制细腻，画面无文字";
export const DEFAULT_VOICE_INSTRUCT =
  "第三人称说书人讲故事，节奏利落有张力，吐字干脆清晰，冲突和反转前微顿蓄力、亮底牌时加重语气，不拖沓不播音腔";

export const SYMBOLIC_PROP_GUARD =
  "文字道具符号化保底：招牌、信件、账本、印章、屏幕等易乱码载体改用无字图标、纯色徽记或虚化处理，严禁出现清晰中文/数字文字";

export const STORYBOARD_CINEMATOGRAPHY_GUARD =
  "单格全画幅电影级分镜关键帧，严禁多格拼图、分屏白边、漫画框线、文字气泡或水印；画面须有明确前景/中景/背景纵深层次、主光与轮廓光分离、戏剧明暗对比与真实透视张力，拒绝平光正面摆拍与扁平插画感";

export const VOX_SINGLE_FRAME_GUARD =
  "单幅竖屏完整画面，严禁多格拼图、分屏边框、文字气泡、水印或乱码文字；关键实物证据尽量落在画面中下部（竖向50%至72%）且避开最底端25%字幕区";

const ANTI_FLAT_NEGATIVE = "扁平正光、证件照式呆板构图、无景深贴图背景";

export const STORY_STYLE_PRESETS = {
  "电影级叙事分镜": {
    label: "电影级叙事分镜",
    imageStyle: DEFAULT_IMAGE_STYLE,
    styleNegative: "阴森发灰、死黑暗角、青灰滤镜、惨白无血色、低清模糊、畸形手指、水印字幕、文字招牌、廉价贴图",
    cinematography: "电影级主光与轮廓光分离，前中后景清晰纵深层次，主体与背景明暗反差自然",
    voiceInstruct: DEFAULT_VOICE_INSTRUCT,
    bgmCaption: "温暖克制的叙事电影纯音乐，轻钢琴与柔和弦乐铺底，不压人声",
    cameraRhythm: ["建立环境全景", "人物中近景动作", "情绪特写细节", "转折对比中景", "余韵远景收束"],
    subtitleColor: "white_outline",
  },
  "电影感叙事插画": {
    label: "电影感叙事插画",
    imageStyle: "电影感插画，光影冷暖与明暗随剧情场景自然变化，色彩通透有生活质感，细腻构图，丰富景深层次，画面无文字",
    styleNegative: "阴森发灰、死黑暗角、青灰滤镜、惨白无血色、低清模糊、畸形手指、水印字幕、文字招牌、廉价贴图",
    cinematography: "自然侧光与环境反光分层，前中后景透视清晰，主体与背景明暗分离",
    voiceInstruct: DEFAULT_VOICE_INSTRUCT,
    bgmCaption: "温暖克制的叙事电影纯音乐，轻钢琴与柔和弦乐铺底，不压人声",
    cameraRhythm: ["建立环境全景", "人物中近景动作", "情绪特写细节", "转折对比中景", "余韵远景收束"],
    subtitleColor: "white_outline",
  },
  "中式怪谈水墨": {
    label: "中式怪谈水墨",
    imageStyle: "新中式工笔水墨电影感，幽暗青灰与微弱烛火暖光对比，宣纸肌理，神秘氛围，画面无文字",
    styleNegative: "现代塑料感、高饱和霓虹、水印、清晰印章文字、畸形五官",
    cinematography: "摇曳烛火局光与冷雾逆光交错，门棂/帘幕前景遮挡营造窥视纵深",
    voiceInstruct: "第三人称说书人压低声线讲中式志怪故事，语速舒缓有停顿，幽微克制，句尾轻收留悬念",
    bgmCaption: "幽远克制的中式怪谈纯音乐，稀疏古琴与低沉箫声，留白多不抢人声",
    cameraRhythm: ["幽暗环境远景", "门窗阴影窥视中景", "异象细节特写", "人物警觉反打近景", "雾霭深处定格远景"],
    subtitleColor: "yellow_outline",
  },
  "温情绘本电影感": {
    label: "温情绘本电影感",
    imageStyle: "手绘电影感绘本插画，暖黄午后日光，细腻笔触与柔焦氛围，治愈质感，画面无文字",
    styleNegative: "冷硬赛博感、锐利恐怖阴影、水印字幕、扭曲肢体",
    cinematography: "斜射午后暖阳与柔和轮廓光，前景虚化物件带出生活呼吸感",
    voiceInstruct: "第三人称说书人温暖轻柔地讲述人间温情故事，语气温厚亲切，自然停顿，不煽情不播音腔",
    bgmCaption: "温暖治愈的木吉他与轻钢琴纯音乐，舒缓流畅，情绪温柔克制",
    cameraRhythm: ["温暖生活全景", "人物互动中景", "手部/物品温情特写", "微表情近景", "暖光背影远景"],
    subtitleColor: "white_outline",
  },
  "历史评书厚涂": {
    label: "历史评书厚涂",
    imageStyle: "史诗历史油画厚涂风格，戏剧性侧逆光，庄重苍茫质感，服装器物考究，画面无文字",
    styleNegative: "现代服饰、二次元大眼萌系、乱码牌匾文字、廉价平涂",
    cinematography: "强侧逆光勾勒甲胄与衣褶轮廓，低机位仰拍强化历史厚重与空间纵深",
    voiceInstruct: "第三人称说书人沉厚苍凉地讲历史典故，吐字清晰有力，节奏稳健抑扬有度，绝不浮夸",
    bgmCaption: "沉郁大气的东方历史叙事纯音乐，低音大提琴配稀疏琵琶，厚重克制",
    cameraRhythm: ["宏大时代全景", "人物群像中景", "器物/眼神微距特写", "对峙张力中近景", "历史苍茫远景"],
    subtitleColor: "yellow_outline",
  },
  "冷峻悬疑纪实": {
    label: "冷峻悬疑纪实",
    imageStyle: "电影级冷峻写实摄影风，青蓝阴影与冷白硬光，雨夜反光，高对比胶片颗粒，画面无文字",
    styleNegative: "明亮糖果色、卡通二次元、乱码路牌文字、失真透视",
    cinematography: "高反差硬侧光切割人物面庞，湿润地面反射与浅景深聚焦线索细节",
    voiceInstruct: "第三人称说书人冷静克制地叙述悬疑事件，语速平稳略偏慢，关键细节前微停顿",
    bgmCaption: "低沉克制的悬疑氛围纯音乐，极简低频脉冲与轻钢琴点缀，紧张不喧闹",
    cameraRhythm: ["冷清现场广角", "线索细节特写", "人物侧影中景", "眼神紧绷近景", "未解暗角远景"],
    subtitleColor: "white_outline",
  },
  "都市情感胶片": {
    label: "都市情感胶片",
    imageStyle: "35mm 都市电影胶片质感，光影冷暖随剧情时段自然变化（白昼通透明亮、夜戏温暖层次），自然真实人物神态，浅景深，画面无文字",
    styleNegative: "阴森发灰、死黑暗角、青灰滤镜、过度磨皮网红脸、夸张霓虹招牌乱码字、畸形手部",
    cinematography: "35mm 浅景深与玻璃/窗框前景构图，自然冷暖色温过渡突出情绪层次",
    voiceInstruct: "第三人称说书人像深夜老友般娓娓讲述都市情感故事，松弛自然、带轻微呼吸感",
    bgmCaption: "深夜都市爵士钢琴与柔和电吉他纯音乐，松弛微醺、不压人声",
    cameraRhythm: ["城市生活环境远景", "人物互动中景", "关键物件细节特写", "情绪克制近景", "余韵光影远景"],
    subtitleColor: "white_outline",
  },
  "年代写实电影": {
    label: "年代写实电影",
    imageStyle: "中国当代与年代写实生活电影摄影质感，35mm自然胶片颗粒，真实自然光影与明暗冷暖随剧情场景变化，肤色自然有烟火气，人物朴实自然克制，画面无文字",
    styleNegative: "阴森发灰、死黑暗角、青灰滤镜、惨白无血色、过度磨皮网红脸、二次元动漫感、浮夸霓虹、乱码文字招牌、畸形手指",
    cinematography: "生活化自然采光与室内外明暗反差，门框/桌角前景带入真实空间纵深",
    voiceInstruct: "第三人称说书人沉稳接地气地讲述人间现实故事，吐字清晰、语速舒缓稳重，关键转折处略作停顿，句尾有分量，不播音腔",
    bgmCaption: "克制温厚的现实主义叙事纯音乐，轻钢琴配低音大提琴，情感沉稳豁达，纯器乐不压人声",
    cameraRhythm: ["真实生活环境全景", "普通家庭中景互动", "关键物件手部特写", "情绪克制中近景", "暖阳余韵收束中景"],
    subtitleColor: "yellow_outline",
  },
  "Vox报刊拼贴": {
    label: "Vox报刊拼贴",
    styleFamily: "vox_collage",
    skipCinemaGuard: true,
    defaultExportBackend: "vox",
    bgmSidechain: true,
    imageStyle: "Vox风格编辑报刊纸片拼贴，单一纯色平涂纸底配手撕白纸边人物/道具剪影、半调印刷网点、半透明和纸胶带、克制层次投影，构图干净留白充足，画面无文字",
    styleNegative: "乱码文字、AI英文假字、水印字幕、畸形手指、二次元动漫感、过度磨皮网红脸、密集噪点花纹、多格分屏",
    cinematography: "报刊编辑视觉层级，前中后纸层错落叠加、软投影清晰区分主体与底纸，关键证据集中在中下部安全区",
    voiceInstruct: "普通话克制纪实解说腔，45至55岁低中音男声，气息沉稳、句尾自然下沉，像权威调查栏目解说，不要评书腔、不要拖腔、不要朗诵腔",
    bgmCaption: "editorial documentary investigative background music, soft marimba pulse, warm upright bass, light felt piano, subtle tension building, instrumental only, no vocals",
    cameraRhythm: ["纸层建立主视觉", "证物局部拆解特写", "人物与关键证据对照", "数据与结构切换", "剪贴簿总览收束"],
    subtitleColor: "yellow_outline",
  },
  "Vox纪实摄影拼贴": {
    label: "Vox纪实摄影拼贴",
    styleFamily: "vox_photo_collage",
    skipCinemaGuard: true,
    defaultExportBackend: "vox",
    bgmSidechain: true,
    imageStyle: "纪实摄影连续调电影定帧质感，真实镜头景深与自然暗部层次，单一动机光源（夜灯/日光/台灯随剧情变化），仅以单一朱红细节作证据点缀（≤3%），少量档案纸条边角衬托，画面无文字",
    styleNegative: "满屏纸纹网点、放射光芒背景、夸张海报贴纸、乱码文字、水印字幕、畸形手指、廉价高饱和滤镜、多格分屏",
    cinematography: "连续调纪实摄影景深与单一动机光源，主体清楚、暗部通透、证据物件轮廓锐利",
    voiceInstruct: "普通话克制纪实解说腔，45至55岁低中音男声，气息沉稳、句尾自然下沉，客观冷静有分量，不要评书腔、不要拖腔、不要朗诵腔",
    bgmCaption: "minimalist documentary underscore, muted cello, warm felt piano, restrained rhythmic pulse, calm investigative mood, instrumental only, no vocals",
    cameraRhythm: ["纪实环境建立镜头", "证据细节微距特写", "人物冷静反打近景", "关键机制对照镜头", "克制余韵定帧收束"],
    subtitleColor: "yellow_outline",
  },
  "Vox档案拆局": {
    label: "Vox档案拆局",
    styleFamily: "vox_editorial",
    skipCinemaGuard: true,
    defaultExportBackend: "vox",
    bgmSidechain: true,
    imageStyle: "编辑部档案拆解视觉风格，米黄/深蓝/墨黑低饱和纸媒背景，清晰几何结构与实物切图对比，克制朱红与亮黄双色标注层次，大量可读留白，画面无文字",
    styleNegative: "乱码中文、假数字图表、水印字幕、畸形手指、杂乱发光霓虹、拥挤背景、多格分屏",
    cinematography: "编辑部信息图秩序感，主体居中或三分位清晰摆放，证据细节干净可读",
    voiceInstruct: "普通话克制纪实解说腔，45至55岁低中音男声，咬字清楚节奏稳健，像深度新闻拆解栏目，不要评书腔、不要拖腔、不要朗诵腔",
    bgmCaption: "modern explainer journalism music, crisp pizzicato strings, soft synth pulse, clean analytical rhythm, subtle piano chords, instrumental only, no vocals",
    cameraRhythm: ["档案立题主视觉", "关键物件基准特写", "对比验证画面", "机制逻辑拆解", "结论档案封存收束"],
    subtitleColor: "yellow_outline",
  },
  "自由发挥（自定义）": null,
};

export function isVoxStylePreset(stylePreset = "", imageStyle = "", styleLock = "") {
  const preset = resolveStylePreset(stylePreset);
  if (preset?.skipCinemaGuard) return true;
  const combined = `${String(stylePreset || "")} ${String(imageStyle || "")} ${String(styleLock || "")}`;
  return /\bvox\b|纸片拼贴|报刊拼贴|纪实摄影拼贴|档案拆局/i.test(combined);
}

export function isDefaultOrPresetStyle(styleText) {
  const clean = String(styleText || "").trim();
  if (!clean || clean === DEFAULT_IMAGE_STYLE) return true;
  for (const preset of Object.values(STORY_STYLE_PRESETS)) {
    if (preset && preset.imageStyle === clean) return true;
  }
  return false;
}

export function isDefaultOrPresetVoiceInstruct(text) {
  const clean = String(text || "").trim();
  if (!clean || clean === DEFAULT_VOICE_INSTRUCT) return true;
  for (const preset of Object.values(STORY_STYLE_PRESETS)) {
    if (preset && preset.voiceInstruct === clean) return true;
  }
  return false;
}

export function resolveStylePreset(presetName) {
  const key = String(presetName || "").trim();
  if (!key || !Object.prototype.hasOwnProperty.call(STORY_STYLE_PRESETS, key)) return null;
  return STORY_STYLE_PRESETS[key];
}

export function resolveEffectiveStyle({ stylePreset = "", imageStyle = "", styleLock = "" } = {}) {
  const preset = resolveStylePreset(stylePreset);
  const custom = String(imageStyle || "").trim();
  const lock = String(styleLock || "").trim();
  const effectiveCustom = (preset && custom === DEFAULT_IMAGE_STYLE && preset.imageStyle !== DEFAULT_IMAGE_STYLE)
    ? ""
    : custom;
  const base = effectiveCustom || preset?.imageStyle || DEFAULT_IMAGE_STYLE;
  if (lock && !base.includes(lock)) {
    return `${base}，画风硬锁定：${lock}`;
  }
  return base;
}

export function resolveEffectiveVoiceInstruct({ stylePreset = "", voiceInstruct = "" } = {}) {
  const custom = String(voiceInstruct || "").trim();
  const preset = resolveStylePreset(stylePreset);
  if (custom && !(preset && custom === DEFAULT_VOICE_INSTRUCT && preset.voiceInstruct !== DEFAULT_VOICE_INSTRUCT)) {
    return custom;
  }
  return preset?.voiceInstruct || custom || DEFAULT_VOICE_INSTRUCT;
}



export const AUDIOCPP_VOICE_DESCRIPTIONS = [
  "普通话男声，温和自然，音色清亮，语速平稳",
  "普通话男声，中年感，温厚沉稳，带轻微沙哑",
  "普通话女声，温柔明亮，亲切自然，吐字清楚",
  "普通话女声，年轻清甜，轻快灵动，表达细腻",
  "普通话男声，年轻清朗，语气克制，吐字清晰",
  "普通话男声，成熟低沉，语速舒缓，叙述沉稳",
  "普通话男声，年轻有朝气，声音清晰有力",
  "普通话女声，日系柔和气质，语调轻柔自然",
  "普通话女声，清澈柔和，节奏舒缓，表达细腻",
];
export const DEFAULT_AUDIOCPP_VOICE_DESCRIPTION = AUDIOCPP_VOICE_DESCRIPTIONS[0];

const LEGACY_VOICE_DESCRIPTIONS = {
  dylan: AUDIOCPP_VOICE_DESCRIPTIONS[0],
  uncle_fu: AUDIOCPP_VOICE_DESCRIPTIONS[1],
  vivian: AUDIOCPP_VOICE_DESCRIPTIONS[2],
  serena: AUDIOCPP_VOICE_DESCRIPTIONS[3],
  eric: AUDIOCPP_VOICE_DESCRIPTIONS[4],
  ryan: AUDIOCPP_VOICE_DESCRIPTIONS[5],
  aiden: AUDIOCPP_VOICE_DESCRIPTIONS[6],
  ono_anna: AUDIOCPP_VOICE_DESCRIPTIONS[7],
  sohee: AUDIOCPP_VOICE_DESCRIPTIONS[8],
};

export function resolveAudioCppVoiceInstruct({ voice = "", stylePreset = "", voiceInstruct = "" } = {}) {
  const selected = String(voice || "").trim();
  const voiceDescription = LEGACY_VOICE_DESCRIPTIONS[selected]
    || (AUDIOCPP_VOICE_DESCRIPTIONS.includes(selected) ? selected : DEFAULT_AUDIOCPP_VOICE_DESCRIPTION);
  const styleInstruction = resolveEffectiveVoiceInstruct({ stylePreset, voiceInstruct });
  return [voiceDescription, styleInstruction].filter(Boolean).join("；");
}

export function resolveAudioCppCloneInstruct({ stylePreset = "", voiceInstruct = "", hasReferenceText = false } = {}) {
  const custom = String(voiceInstruct || "").trim();
  if (hasReferenceText) {
    // When a transcript is provided, omit default/preset style text so VoxCPM2
    // activates high-fidelity ultimate_clone unless the caller explicitly overrode instruct.
    return custom && !isDefaultOrPresetVoiceInstruct(custom) ? custom : "";
  }
  // Never append the speaker-persona description in voice_clone mode: it conflicts
  // with the reference audio's timbre.
  return resolveEffectiveVoiceInstruct({ stylePreset, voiceInstruct });
}

export function resolveEffectiveNegative({ stylePreset = "", styleNegative = "" } = {}) {
  const custom = String(styleNegative || "").trim();
  const preset = resolveStylePreset(stylePreset);
  if (custom && preset?.styleNegative && !custom.includes(preset.styleNegative)) {
    return `${custom}，${preset.styleNegative}`;
  }
  return custom || preset?.styleNegative || "";
}

export function pickFramingCue(preset, shotIndex, totalShots) {
  if (!preset || !Array.isArray(preset.cameraRhythm) || !preset.cameraRhythm.length) return "";
  if (totalShots <= 1) return preset.cameraRhythm[0];
  const idx = Math.min(
    preset.cameraRhythm.length - 1,
    Math.floor((shotIndex / Math.max(1, totalShots - 1)) * (preset.cameraRhythm.length - 1)),
  );
  return preset.cameraRhythm[idx] || "";
}

export function composeShotPrompt({
  basePrompt,
  imageStyle,
  stylePreset = "",
  styleLock = "",
  styleNegative = "",
  hasCharacterRef = false,
  hasAnchorRef = false,
  hasSceneRef = false,
  hasPropRef = false,
  hasPrevFrameRef = false,
  prevFrameSummary = "",
  storyboard = null,
  symbolicPropMode = false,
  shotIndex = 0,
  totalShots = 1,
} = {}) {
  const preset = resolveStylePreset(stylePreset);
  const styleText = resolveEffectiveStyle({ stylePreset, imageStyle, styleLock });
  const negativeText = resolveEffectiveNegative({ stylePreset, styleNegative });
  const base = String(basePrompt || "").trim();
  const framing = pickFramingCue(preset, shotIndex, totalShots);
  const sb = storyboard && typeof storyboard === "object" ? storyboard : {};
  const sbShotType = String(sb.shotType || "").trim();
  const sbCameraAngle = String(sb.cameraAngle || "").trim();
  const sbLighting = String(sb.lighting || "").trim();
  const sbDepthLayers = String(sb.depthLayers || "").trim();
  const sbAction = String(sb.action || "").trim();
  const sbCharNames = Array.isArray(sb.characterNames) ? sb.characterNames.filter(Boolean) : [];
  const sbSceneName = String(sb.sceneName || "").trim();
  const sbPropNames = Array.isArray(sb.propNames) ? sb.propNames.filter(Boolean) : [];

  const parts = [];
  if (hasPrevFrameRef) {
    const prevHint = String(prevFrameSummary || "").trim().slice(0, 80);
    parts.push(
      `【跨镜视觉连续性硬锁】第 1 张参考图为紧邻上一镜画面${prevHint ? `（${prevHint}）` : ""}：延续上一镜的昼夜天色、环境氛围、角色服装与关键道具几何结构，仅按本镜机位自然切景。`,
    );
  }
  if (hasCharacterRef) {
    parts.push("以参考图为唯一人物与画风基准，严格保持同一主角的五官、发型、服装与绘画笔触一致，光影冷暖与明暗随当前剧情场景自然变化，不要照搬参考图的构图、背景或固定暗色调。");
  } else if (hasAnchorRef) {
    parts.push("以参考图为绘画媒介与笔触基准，严格保持一致的画面材质与人物风格，光影冷暖与明暗随当前剧情场景自然变化，不要照搬参考图的构图、背景或固定暗色调。");
  }
  if (hasSceneRef && sbSceneName) {
    parts.push(`场景空间严格锚定「${sbSceneName}」参考图的建筑结构与环境材质。`);
  }
  if (hasPropRef) {
    parts.push("关键道具须严格保持参考图中的轮廓比例、材质纹理与核心特征，禁止变形或凭空增减细节。");
  }

  let body = base;
  const hasExplicitFraming = /^(?:大?远景|全景|中近景|中景|近景|特写|微距|过肩|广角|俯拍|仰拍|低机位|高机位|收尾)/.test(body);
  if (!sbShotType && framing && !hasExplicitFraming && !body.includes(framing)) {
    body = `景别节奏：${framing}；${body}`;
  }

  const directorCues = [];
  if (sbShotType) directorCues.push(`景别：${sbShotType}`);
  if (sbCameraAngle) directorCues.push(`机位与构图：${sbCameraAngle}`);
  const effectiveLighting = sbLighting || preset?.cinematography || "";
  if (effectiveLighting) directorCues.push(`光影与明暗：${effectiveLighting}`);
  if (sbDepthLayers) directorCues.push(`纵深分层：${sbDepthLayers}`);
  if (sbAction) directorCues.push(`微表情与动作：${sbAction}`);
  const entityParts = [];
  if (sbCharNames.length) entityParts.push(`角色[${sbCharNames.join("、")}]`);
  if (sbSceneName) entityParts.push(`场景[${sbSceneName}]`);
  if (sbPropNames.length) entityParts.push(`道具[${sbPropNames.join("、")}]`);
  if (entityParts.length) directorCues.push(`锁定实体：${entityParts.join(" / ")}`);

  if (directorCues.length) {
    body = `${directorCues.join("；")}；${body}`;
  }

  if (!body.includes(styleText)) {
    const cleanBody = styleText.includes("画面无文字")
      ? body.replace(/[，,\s]*画面无文字\s*$/, "")
      : body;
    body = `${cleanBody}，统一画风：${styleText}`;
  }
  const useVoxGuard = isVoxStylePreset(stylePreset, styleText, styleLock);
  parts.push(body);
  parts.push(`；${useVoxGuard ? VOX_SINGLE_FRAME_GUARD : STORYBOARD_CINEMATOGRAPHY_GUARD}`);

  if (symbolicPropMode) {
    parts.push(`；${SYMBOLIC_PROP_GUARD}`);
  }
  const mergedNegative = useVoxGuard
    ? negativeText
    : (negativeText
      ? (negativeText.includes(ANTI_FLAT_NEGATIVE) ? negativeText : `${negativeText}，${ANTI_FLAT_NEGATIVE}`)
      : ANTI_FLAT_NEGATIVE);
  if (mergedNegative) {
    parts.push(`；画面规避：${mergedNegative}`);
  }
  return parts.join("");
}
