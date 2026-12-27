/**
 * 静帧故事视频风格预设库与生图防呆约束（P1）。
 * 统一约束静帧画风、负向限制、说书人旁白语气、景别节奏与文字道具符号化保底。
 */

export const DEFAULT_IMAGE_STYLE = "电影感插画，光影冷暖与明暗随剧情场景自然变化，色彩通透有生活质感，细腻构图，画面无文字";
export const DEFAULT_VOICE_INSTRUCT =
  "第三人称说书人讲故事，节奏利落有张力，吐字干脆清晰，冲突和反转前微顿蓄力、亮底牌时加重语气，不拖沓不播音腔";

export const SYMBOLIC_PROP_GUARD =
  "文字道具符号化保底：招牌、信件、账本、印章、屏幕等易乱码载体改用无字图标、纯色徽记或虚化处理，严禁出现清晰中文/数字文字";

export const STORY_STYLE_PRESETS = {
  "电影感叙事插画": {
    label: "电影感叙事插画",
    imageStyle: "电影感插画，光影冷暖与明暗随剧情场景自然变化，色彩通透有生活质感，细腻构图，丰富景深层次，画面无文字",
    styleNegative: "阴森发灰、死黑暗角、青灰滤镜、惨白无血色、低清模糊、畸形手指、水印字幕、文字招牌、廉价贴图",
    voiceInstruct: DEFAULT_VOICE_INSTRUCT,
    bgmCaption: "温暖克制的叙事电影纯音乐，轻钢琴与柔和弦乐铺底，不压人声",
    cameraRhythm: ["建立环境全景", "人物中近景动作", "情绪特写细节", "转折对比中景", "余韵远景收束"],
    subtitleColor: "white_outline",
  },
  "中式怪谈水墨": {
    label: "中式怪谈水墨",
    imageStyle: "新中式工笔水墨电影感，幽暗青灰与微弱烛火暖光对比，宣纸肌理，神秘氛围，画面无文字",
    styleNegative: "现代塑料感、高饱和霓虹、水印、清晰印章文字、畸形五官",
    voiceInstruct: "第三人称说书人压低声线讲中式志怪故事，语速舒缓有停顿，幽微克制，句尾轻收留悬念",
    bgmCaption: "幽远克制的中式怪谈纯音乐，稀疏古琴与低沉箫声，留白多不抢人声",
    cameraRhythm: ["幽暗环境远景", "门窗阴影窥视中景", "异象细节特写", "人物警觉反打近景", "雾霭深处定格远景"],
    subtitleColor: "yellow_outline",
  },
  "温情绘本电影感": {
    label: "温情绘本电影感",
    imageStyle: "手绘电影感绘本插画，暖黄午后日光，细腻笔触与柔焦氛围，治愈质感，画面无文字",
    styleNegative: "冷硬赛博感、锐利恐怖阴影、水印字幕、扭曲肢体",
    voiceInstruct: "第三人称说书人温暖轻柔地讲述人间温情故事，语气温厚亲切，自然停顿，不煽情不播音腔",
    bgmCaption: "温暖治愈的木吉他与轻钢琴纯音乐，舒缓流畅，情绪温柔克制",
    cameraRhythm: ["温暖生活全景", "人物互动中景", "手部/物品温情特写", "微表情近景", "暖光背影远景"],
    subtitleColor: "white_outline",
  },
  "历史评书厚涂": {
    label: "历史评书厚涂",
    imageStyle: "史诗历史油画厚涂风格，戏剧性侧逆光，庄重苍茫质感，服装器物考究，画面无文字",
    styleNegative: "现代服饰、二次元大眼萌系、乱码牌匾文字、廉价平涂",
    voiceInstruct: "第三人称说书人沉厚苍凉地讲历史典故，吐字清晰有力，节奏稳健抑扬有度，绝不浮夸",
    bgmCaption: "沉郁大气的东方历史叙事纯音乐，低音大提琴配稀疏琵琶，厚重克制",
    cameraRhythm: ["宏大时代全景", "人物群像中景", "器物/眼神微距特写", "对峙张力中近景", "历史苍茫远景"],
    subtitleColor: "yellow_outline",
  },
  "冷峻悬疑纪实": {
    label: "冷峻悬疑纪实",
    imageStyle: "电影级冷峻写实摄影风，青蓝阴影与冷白硬光，雨夜反光，高对比胶片颗粒，画面无文字",
    styleNegative: "明亮糖果色、卡通二次元、乱码路牌文字、失真透视",
    voiceInstruct: "第三人称说书人冷静克制地叙述悬疑事件，语速平稳略偏慢，关键细节前微停顿",
    bgmCaption: "低沉克制的悬疑氛围纯音乐，极简低频脉冲与轻钢琴点缀，紧张不喧闹",
    cameraRhythm: ["冷清现场广角", "线索细节特写", "人物侧影中景", "眼神紧绷近景", "未解暗角远景"],
    subtitleColor: "white_outline",
  },
  "都市情感胶片": {
    label: "都市情感胶片",
    imageStyle: "35mm 都市电影胶片质感，光影冷暖随剧情时段自然变化（白昼通透明亮、夜戏温暖层次），自然真实人物神态，浅景深，画面无文字",
    styleNegative: "阴森发灰、死黑暗角、青灰滤镜、过度磨皮网红脸、夸张霓虹招牌乱码字、畸形手部",
    voiceInstruct: "第三人称说书人像深夜老友般娓娓讲述都市情感故事，松弛自然、带轻微呼吸感",
    bgmCaption: "深夜都市爵士钢琴与柔和电吉他纯音乐，松弛微醺、不压人声",
    cameraRhythm: ["城市生活环境远景", "人物互动中景", "关键物件细节特写", "情绪克制近景", "余韵光影远景"],
    subtitleColor: "white_outline",
  },
  "年代写实电影": {
    label: "年代写实电影",
    imageStyle: "中国当代与年代写实生活电影摄影质感，35mm自然胶片颗粒，真实自然光影与明暗冷暖随剧情场景变化，肤色自然有烟火气，人物朴实自然克制，画面无文字",
    styleNegative: "阴森发灰、死黑暗角、青灰滤镜、惨白无血色、过度磨皮网红脸、二次元动漫感、浮夸霓虹、乱码文字招牌、畸形手指",
    voiceInstruct: "第三人称说书人沉稳接地气地讲述人间现实故事，吐字清晰、语速舒缓稳重，关键转折处略作停顿，句尾有分量，不播音腔",
    bgmCaption: "克制温厚的现实主义叙事纯音乐，轻钢琴配低音大提琴，情感沉稳豁达，纯器乐不压人声",
    cameraRhythm: ["真实生活环境全景", "普通家庭中景互动", "关键物件手部特写", "情绪克制中近景", "暖阳余韵收束中景"],
    subtitleColor: "yellow_outline",
  },
  "自由发挥（自定义）": null,
};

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
  symbolicPropMode = false,
  shotIndex = 0,
  totalShots = 1,
} = {}) {
  const preset = resolveStylePreset(stylePreset);
  const styleText = resolveEffectiveStyle({ stylePreset, imageStyle, styleLock });
  const negativeText = resolveEffectiveNegative({ stylePreset, styleNegative });
  const base = String(basePrompt || "").trim();
  const framing = pickFramingCue(preset, shotIndex, totalShots);

  const parts = [];
  if (hasCharacterRef) {
    parts.push("以参考图为唯一人物与画风基准，严格保持同一主角的五官、发型、服装与绘画笔触一致，光影冷暖与明暗随当前剧情场景自然变化，不要照搬参考图的构图、背景或固定暗色调。");
  } else if (hasAnchorRef) {
    parts.push("以参考图为绘画媒介与笔触基准，严格保持一致的画面材质与人物风格，光影冷暖与明暗随当前剧情场景自然变化，不要照搬参考图的构图、背景或固定暗色调。");
  }

  let body = base;
  const hasExplicitFraming = /^(?:大?远景|全景|中近景|中景|近景|特写|微距|过肩|广角|俯拍|仰拍|低机位|高机位|收尾)/.test(body);
  if (framing && !hasExplicitFraming && !body.includes(framing)) {
    body = `景别节奏：${framing}；${body}`;
  }
  if (!body.includes(styleText)) {
    const cleanBody = styleText.includes("画面无文字")
      ? body.replace(/[，,\s]*画面无文字\s*$/, "")
      : body;
    body = `${cleanBody}，统一画风：${styleText}`;
  }
  parts.push(body);

  if (symbolicPropMode) {
    parts.push(`；${SYMBOLIC_PROP_GUARD}`);
  }
  if (negativeText) {
    parts.push(`；画面规避：${negativeText}`);
  }
  return parts.join("");
}
