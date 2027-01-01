/** Browser-safe capability catalog contract and pure UI config helpers (zero Node/Zod deps). */
export type CapabilityValue = string | number | boolean | null | CapabilityValue[] | { [key: string]: CapabilityValue };
export type CapabilityStepKind = "comfyui" | "manual" | "control" | "capability";
export type CapabilityPortType = "text" | "number" | "boolean" | "json" | "image_list" | "video_list" | "audio_list";

export interface CapabilityPort {
  key: string;
  label: string;
  type: CapabilityPortType;
  required?: boolean;
  description?: string;
  valueSchema?: Record<string, CapabilityValue>;
}

export interface CapabilityConfigField {
  key: string;
  label: string;
  type: "text" | "textarea" | "number" | "boolean" | "select" | "json" | "reference";
  valueSchema?: Record<string, CapabilityValue>;
  path?: string;
  required?: boolean;
  defaultValue?: CapabilityValue;
  options?: string[];
  placeholder?: string;
  description?: string;
}

export interface CapabilityUsage {
  whenToUse: string;
  compatibilityOnly?: boolean;
}

export const CAPABILITY_SELECTION_POLICY = { sceneDifferences: "configuration-first", sceneSpecificLogic: "core.code" } as const;

export interface CapabilityDefinition {
  id: string;
  version: string;
  label: string;
  description: string;
  category: string;
  usage?: CapabilityUsage;
  legacy: { kind: CapabilityStepKind; adapter?: string };
  inputs: CapabilityPort[];
  outputs: CapabilityPort[];
  config: CapabilityConfigField[];
  editor: {
    inputs: "bindings" | "ports";
    outputs: "bindings" | "ports";
    editablePorts?: boolean;
    editableInputs?: boolean;
    editableOutputs?: boolean;
    bindings?: boolean;
    prompt?: boolean;
    condition?: boolean;
    bindingTypes?: Array<{ direction: "input" | "output"; nodeType: string; property: string; type: CapabilityPortType }>;
  };
  dependencyMode?: "declared" | "all-prior";
  result: { renderer: "auto" | "text" | "json" | "media" };
}

export function capabilityUsage(definition: CapabilityDefinition): CapabilityUsage {
  return definition.usage ?? { whenToUse: "此扩展尚未声明适用范围；仅在确认基础步骤与 core.code 自定义代码无法满足需求后选用。" };
}

export interface CapabilityCatalogPage {
  schemaVersion: 1;
  revision: string;
  selectionPolicy: typeof CAPABILITY_SELECTION_POLICY;
  capabilities: CapabilityDefinition[];
  hasMore: boolean;
  nextCursor?: string;
  compatibilityUsage?: Array<{ capabilityId: string; draftScenes: number; publishedScenes: number; nextAction: string }>;
}

export interface CapabilityStepIdentity {
  kind: string;
  capabilityId?: string;
  capabilityVersion?: string;
  comfyui?: { adapter?: string };
}

export function capabilityForStep(step: CapabilityStepIdentity, catalog: readonly CapabilityDefinition[]) {
  if (step.capabilityId) return catalog.find((item) => item.id === step.capabilityId);
  return catalog.find((item) => item.legacy.kind === step.kind && item.legacy.adapter === (step.kind === "comfyui" ? step.comfyui?.adapter : undefined));
}

export function readCapabilityConfig(step: object, field: CapabilityConfigField): unknown {
  const parts = field.path?.split(".") ?? ["capabilityConfig", field.key];
  let value: unknown = step;
  for (const part of parts) value = value && typeof value === "object" ? (value as Record<string, unknown>)[part] : undefined;
  return value === undefined ? field.defaultValue : value;
}

export function writeCapabilityConfig<T extends object>(step: T, field: CapabilityConfigField, value: unknown): T {
  const result = structuredClone(step) as Record<string, unknown>;
  const parts = field.path?.split(".") ?? ["capabilityConfig", field.key];
  let target = result;
  for (const part of parts.slice(0, -1)) {
    const current = target[part];
    target[part] = current && typeof current === "object" && !Array.isArray(current) ? { ...current } : {};
    target = target[part] as Record<string, unknown>;
  }
  if (value === undefined) delete target[parts.at(-1)!];
  else target[parts.at(-1)!] = value;
  return result as T;
}

export function capabilityConfigErrors(step: object, definition: CapabilityDefinition): string[] {
  return definition.config.flatMap((field) => {
    const value = readCapabilityConfig(step, field);
    const empty = value === undefined || value === null || value === "";
    if (empty) return field.required ? [field.label + "不能为空"] : [];
    const valid = field.type === "number" ? typeof value === "number" && Number.isFinite(value)
      : field.type === "boolean" ? typeof value === "boolean"
      : field.type === "json" ? typeof value === "object"
      : typeof value === "string";
    if (!valid) return [field.label + "的数据类型不匹配"];
    if (field.type === "select" && !field.options?.includes(String(value))) return [field.label + "的选项无效"];
    return [];
  });
}

const multipartImagesValueSchema: Record<string, CapabilityValue> = {
  type: "array",
  maxItems: 16,
  items: {
    type: "object",
    properties: {
      inputKey: { type: "string", pattern: "^[A-Za-z][A-Za-z0-9_]*$" },
      fieldName: { type: "string", pattern: "^[A-Za-z][A-Za-z0-9_.\\[\\]-]{0,127}$" },
    },
    required: ["inputKey", "fieldName"],
    additionalProperties: false,
  },
};

const responseImagesValueSchema: Record<string, CapabilityValue> = {
  type: "object",
  properties: {
    path: { type: "string", minLength: 1, maxLength: 512, default: "data" },
    base64Field: { type: "string", pattern: "^[A-Za-z][A-Za-z0-9_]*$", default: "b64_json" },
    expectedCount: { type: "integer", minimum: 1, maximum: 16 },
  },
  additionalProperties: false,
};

const comfyOutputMediaCountsValueSchema: Record<string, CapabilityValue> = {
  type: "object",
  propertyNames: { type: "string", pattern: "^[a-zA-Z][a-zA-Z0-9_]{0,63}$" },
  additionalProperties: { type: "integer", minimum: 0, maximum: 144 },
  maxProperties: 64,
};

const ports = { inputs: "ports", outputs: "ports", editablePorts: true } as const;
const bindings = { inputs: "bindings", outputs: "bindings", bindings: true } as const;

const telaCapability: CapabilityDefinition = {
  id: "core.tela", version: "1",
  usage: { whenToUse: "MiniMax H3 的本地图片、文生视频、参考图视频、首尾帧视频生成，以及 RelayVSR x2 独立视频超分（role=upscale，静态独占 GPU 锁与算力护栏）；使用管理员配置的常驻 Tela serve、模型和可选 LoRA。" },
  label: "Tela H3",
  description: "通过本机受管 tela serve 执行图片/视频生成（fl2va/ref2va/image）或 RelayVSR x2 视频超分（upscale）；不提供 one-shot CLI 或 shots/storyboard 分镜。静态独占 GPU 锁，超分模式内置源/目标分辨率、时长与帧数算力护栏。",
  category: "模型", legacy: { kind: "capability" },
  inputs: [
    { key: "prompt", label: "提示词", type: "text" },
    { key: "prompt_neg", label: "负面提示词", type: "text" },
    { key: "seed", label: "Seed", type: "number" },
    { key: "size", label: "尺寸", type: "text" },
    { key: "frames", label: "帧数", type: "number" },
    { key: "audio", label: "音频", type: "text" },
    { key: "references", label: "参考图", type: "image_list" },
    { key: "guide", label: "引导视频", type: "video_list" },
    { key: "audio_input", label: "强制音轨", type: "audio_list" },
    { key: "audio_reference", label: "参考音频（<Audio 1..N>）", type: "audio_list", description: "Ref2VA 音频参考，最多 16 项；按顺序作为 --ref 传入，提示词写 <Audio 1>、<Audio 2>…（仅配合 generate 模式，与强制音轨 audio_input 不同）。" },
    { key: "first_frame", label: "首帧", type: "image_list" },
    { key: "last_frame", label: "尾帧", type: "image_list" },
    { key: "video", label: "输入视频（upscale 模式）", type: "video_list" },
    { key: "target_width", label: "目标宽度（upscale 模式可选）", type: "number" },
    { key: "target_height", label: "目标高度（upscale 模式可选）", type: "number" },
    { key: "keep_audio", label: "保留原音轨（upscale 模式）", type: "boolean" },
  ],
  outputs: [{ key: "result", label: "结果", type: "video_list" }],
  config: [
    { key: "role", label: "生成角色", type: "select", required: true, options: ["fl2va", "ref2va", "image", "upscale"], defaultValue: "fl2va" },
    { key: "sampler", label: "采样器", type: "select", options: ["lcm", "euler", "piflow"] },
    { key: "steps", label: "步数", type: "number" },
    { key: "cfg", label: "CFG", type: "number" },
    { key: "shift", label: "Shift", type: "text" },
    { key: "spark", label: "Spark", type: "boolean" },
    { key: "sparkReblockReuse", label: "Spark 分块复用", type: "boolean", description: "需 Tela >=0.5.20 且配合 Spark；复用稀疏注意力分块以提速。" },
    { key: "spectral", label: "Spectral 粗到细扩散", type: "text", description: "需 Tela >=0.5.23；支持 off / on / on:delta:min_scale / fixed:schedule（如 fixed:0.65@0,1.0@2）。" },
    { key: "latentUpscaler", label: "潜空间二采（SelfLift）", type: "text", description: "需 Tela >=0.5.20；映射 --latent-upscaler（如 h3_upscaler_lms_v0.1_fp32.safetensors:4+2:x2 或 :denoise=0.2），与 spectral 互斥。" },
    { key: "swigluQuant", label: "SwiGLU 量化", type: "boolean", description: "开启或关闭 SwiGLU 量化算子（映射 --swiglu-quant on/off）。" },
    { key: "cudaGraph", label: "CUDA Graph", type: "select", options: ["auto", "on", "off"], description: "CUDA Graph 执行模式（映射 --cuda-graph）。" },
    { key: "refinerResidency", label: "Refiner 常驻位置", type: "select", options: ["auto", "host"], description: "H3 专用；host 将约 1.5 GiB refiner 放进主机内存以腾出显存（随 serve 启动生效）。" },
    { key: "crf", label: "输出 CRF", type: "number", description: "H.264 压缩质量（0–51，0 无损，默认 16）；超分底片建议 10–12。" },
    { key: "stepCacheThreshold", label: "Step Cache 阈值", type: "number" },
    { key: "windowFrames", label: "窗口帧数", type: "number" },
    { key: "windowOverlap", label: "窗口重叠", type: "number" },
    { key: "windowBlend", label: "窗口混合", type: "select", options: ["auto", "average", "pin"] },
    { key: "refTokens", label: "参考 Token", type: "select", options: ["full", "codec", "pcrg"] },
    { key: "refCache", label: "DnA 参考缓存", type: "select", options: ["off", "auto", "dna"], description: "仅 Ref2VA；auto 由 Tela 决定是否启用 DnA 参考 KV 缓存。" },
    { key: "attnQuant", label: "注意力量化", type: "select", options: ["fp8", "fp4"], description: "仅视频角色；fp4 需要 RTX 50 系 Blackwell（sm_120+），会有精度取舍。" },
    { key: "referenceMegapixels", label: "参考图上限（MP）", type: "number", defaultValue: 1, description: "范围 0.05–4，默认 1 MP；按原比例缩小每张参考图，不放大，引导视频不受影响。显式设置可调整。" },
    { key: "vramBudget", label: "显存预算", type: "select", options: ["auto", "6gb", "8gb", "12gb", "14gb", "16gb"] },
    { key: "knots", label: "Sigma 节点", type: "json", description: "可选，从 1 严格递减到 0，例如 [1,0.8,0.4,0]；步数如有设置，须等于节点数减一。", valueSchema: { type: "array", minItems: 2, maxItems: 201, items: { type: "number", minimum: 0, maximum: 1 } } },
    { key: "maxSourcePixels", label: "超分源像素上限（GPU 护栏）", type: "number", defaultValue: 2100000, description: "仅 role=upscale：源视频单帧像素上限（默认 2100000 ≈ 1080p，上限 8300000），超过直接拒绝以防爆显存。" },
    { key: "maxTargetPixels", label: "超分目标像素上限（GPU 护栏）", type: "number", defaultValue: 8300000, description: "仅 role=upscale：超分目标单帧像素上限（默认 8300000 ≈ 4K，上限 33177600），超过直接拒绝。" },
    { key: "maxDurationSeconds", label: "超分最大时长（秒，GPU 护栏）", type: "number", defaultValue: 180, description: "仅 role=upscale：单次超分允许的源视频最长时长（默认 180 秒，上限 1800 秒）。" },
    { key: "maxFrames", label: "超分最大总帧数（GPU 护栏）", type: "number", defaultValue: 5400, description: "仅 role=upscale：单次超分允许的源视频最大总帧数（默认 5400 帧，上限 54000 帧）。" },
  ],
  editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableOutputs: true, editableInputs: true },
  result: { renderer: "media" },
};

export const builtinCapabilities: CapabilityDefinition[] = [
  {
    id: "core.music", version: "1",
    usage: { whenToUse: "不依赖 ComfyUI 的本机 audio.cpp (ACE-Step 1.5) 纯音乐/配乐生成；按次拉起 CLI，执行前自动释放其他 GPU 显存缓存，退出即回收全部显存。" },
    label: "ACE-Step 音乐生成",
    description: "通过本机 audio.cpp CLI 运行 ACE-Step 1.5 生成纯音乐或歌曲，输出已归档 48kHz 立体声 WAV 音频。默认纯音乐模式（不带人声），与 Tela/audio.cpp TTS 共用独占 GPU 锁。",
    category: "模型", legacy: { kind: "capability" },
    inputs: [
      { key: "prompt", label: "音乐提示词", type: "text", required: true, description: "曲风、乐器、情绪与编曲描述（建议英文，如 cinematic soft piano and strings soundtrack, emotional）。" },
      { key: "duration_seconds", label: "时长（秒）", type: "number", description: "可选，范围 5–600 秒；留空按步骤或全局默认时长。" },
      { key: "lyrics", label: "歌词（可选）", type: "text", description: "纯音乐请留空；填歌词时将按带人声歌曲生成。" },
      { key: "seed", label: "随机种子", type: "number" },
      { key: "bpm", label: "节拍 BPM", type: "number", description: "可选，30–300。" },
      { key: "keyscale", label: "调式", type: "text", description: "可选，例如 C major / A minor。" },
      { key: "negative_prompt", label: "负向提示词", type: "text" },
      { key: "reference_audio", label: "参考音频（可选）", type: "audio_list", description: "最多一项，用于音色/风格参考；仅限当前运行已归档音频。" },
    ],
    outputs: [{ key: "audio", label: "生成音频", type: "audio_list" }],
    config: [
      { key: "instrumental", label: "纯音乐模式（无人声）", type: "boolean", defaultValue: true, description: "开启且未传歌词时自动传入 [Instrumental]，避免生成人声。" },
      { key: "durationSeconds", label: "默认时长（秒）", type: "number", valueSchema: { type: "number", minimum: 5, maximum: 600 }, description: "5–600 秒，可被步骤输入 duration_seconds 覆盖。" },
      { key: "steps", label: "去噪步数", type: "number", valueSchema: { type: "integer", minimum: 1, maximum: 100 }, description: "Turbo 权重上限 8 步，默认跟随系统设置。" },
      { key: "seed", label: "默认种子", type: "number", valueSchema: { type: "integer", minimum: 0, maximum: 4294967295 } },
      { key: "bpm", label: "默认 BPM", type: "number", valueSchema: { type: "integer", minimum: 30, maximum: 300 } },
      { key: "keyscale", label: "默认调式", type: "text", placeholder: "例如 C major / A minor" },
      { key: "negativePrompt", label: "默认负向提示词", type: "text" },
      { key: "language", label: "语言代码", type: "text", placeholder: "例如 en / zh" },
      { key: "enableThinking", label: "启用编曲规划（Thinking）", type: "boolean", defaultValue: true },
      { key: "guidanceScale", label: "CFG 引导强度", type: "number" },
      { key: "shift", label: "扩散 Shift", type: "number" },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: false },
    result: { renderer: "media" },
  },
  {
    id: "core.audiocpp_tts", version: "1",
    usage: { whenToUse: "本机 audio.cpp TTS（VoxCPM2 / Ming3 / Qwen3-TTS 声音设计）语音设计、语音克隆或默认合成；family 推荐 auto；使用独占 GPU 锁。" },
    label: "audio.cpp TTS",
    description: "通过本机 audio.cpp CLI 执行 voice_design、custom_voice 或单条参考音克隆，输出已归档 WAV。配置 qwen3TtsModelPath 后 voice_design 走 Qwen3-TTS（24kHz，--instruct + 固定 seed），voice_clone / custom_voice 仍是 VoxCPM2。VoxCPM2 原生 48kHz，支持内联括号 voice_design、可控克隆与 ultimate_clone；voice_id 仅 Ming3 IP 白名单支持（US_Emma/US_James/UK_George/UK_Charlotte）。",
    category: "模型", legacy: { kind: "capability" },
    inputs: [
      { key: "text", label: "文本", type: "text", required: true },
      { key: "mode", label: "生成模式", type: "text", description: "auto / voice_clone / voice_design / custom_voice；缺省 auto。" },
      { key: "reference_audio", label: "参考音频", type: "audio_list", description: "voice_clone 恰好一条参考音频。" },
      { key: "reference_text", label: "参考台词", type: "text", description: "可选克隆参考文本；VoxCPM2 无 emotion/instruct 时触发 ultimate_clone，Ming3 上限 120 字。" },
      { key: "voice_description", label: "声音描述", type: "text", description: "voice_design 优先使用；否则使用 instruct。" },
      { key: "instruct", label: "声音指令", type: "text" },
      { key: "emotion", label: "情绪提示", type: "text", description: "可选情绪控制（VoxCPM2 可控克隆或 Ming3 emotion 模板）。" },
      { key: "voice_id", label: "内置音色 ID", type: "text", description: "仅 Ming3 IP 模板白名单：US_Emma/US_James/UK_George/UK_Charlotte；VoxCPM2 不支持 voice_id。" },
      { key: "seed", label: "随机种子", type: "number", description: "可选整数 0–4294967295。" },
    ],
    outputs: [{ key: "audio", label: "生成语音", type: "audio_list" }],
    config: [
      { key: "family", label: "模型家族", type: "select", required: true, options: ["auto", "voxcpm2", "ming3_tts", "qwen3_tts"], defaultValue: "auto" },
      { key: "language", label: "语言代码", type: "text", defaultValue: "zh" },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: false },
    result: { renderer: "media" },
  },
  {
    id: "core.audiocpp_asr", version: "1",
    usage: { whenToUse: "本机 audio.cpp 语音转写与音频理解（推荐 ming3_audio，替代远程网关 ASR）；family 可选配置，使用独占 GPU 锁。" },
    label: "audio.cpp 音频分析 / ASR",
    description: "通过本机 audio.cpp CLI 执行 --task asr，支持音频或视频抽音轨后的对白转写与原生音频理解（如 ming3_audio 配合 prompt 分析情绪/BGM/杂音）。",
    category: "模型", legacy: { kind: "capability" },
    inputs: [
      { key: "audio", label: "输入音频", type: "audio_list", description: "与 video 二选一，恰好一条本次运行已归档音频。" },
      { key: "video", label: "输入视频", type: "video_list", description: "与 audio 二选一，自动提取音轨后分析/转写。" },
      { key: "prompt", label: "音频理解提示词（可选）", type: "text", description: "留空做默认 ASR 转写；填写时透传 --request-option prompt=...（如 ming3_audio 听辨情绪/BGM/杂音）。" },
      { key: "language", label: "语言代码（可选）", type: "text", description: "可选覆盖语言（如 zh / en）；ming3_audio 留空自动识别。" },
    ],
    outputs: [
      { key: "text", label: "转写/分析文本", type: "text" },
      { key: "transcript", label: "转写片段", type: "json" },
    ],
    config: [
      { key: "family", label: "模型家族（可选）", type: "text", placeholder: "留空使用系统设置 defaultFamily（推荐 ming3_audio）" },
      { key: "language", label: "语言代码（可选）", type: "text", placeholder: "留空自动识别（ming3_audio）或填 zh/en" },
      { key: "prompt", label: "默认音频理解提示词（可选）", type: "text", placeholder: "留空默认做 ASR 转写" },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: false },
    result: { renderer: "text" },
  },
  {
    id: "core.video_interpolate", version: "1",
    usage: { whenToUse: "本机 RIFE 视频补帧（可选裁掉开头帧、默认保留原音轨）；原生独占 GPU 锁，纳入全局 GPU 步骤并发限制并在执行前自动释放 Tela/ComfyUI 显存，无需 core.code 自定义代码。" },
    label: "视频补帧 (RIFE)",
    description: "通过本机 RIFE 对已归档视频执行帧率插值补帧（保持原分辨率、可选裁头帧与保留原音轨）。属于 GPU 密集计算步骤：使用原生独占 GPU 锁，纳入全局 GPU 并发上限并在执行前强制释放 Tela 与 ComfyUI 显存。",
    category: "模型", legacy: { kind: "capability" },
    inputs: [
      { key: "video", label: "输入视频", type: "video_list", required: true, description: "恰好一条当前运行或授权来源运行的已归档视频。" },
      { key: "target_fps", label: "目标帧率（fps）", type: "number", description: "1–120 的整数，留空使用步骤默认目标帧率（默认 30）。" },
      { key: "trim_frames", label: "裁掉开头帧数", type: "number", description: "可选，0–4096 的整数，留空使用步骤默认值（默认 0）。" },
      { key: "keep_audio", label: "保留原音轨", type: "boolean", description: "可选，默认 true。" },
    ],
    outputs: [
      { key: "interpolated", label: "补帧视频", type: "video_list" },
    ],
    config: [
      { key: "targetFps", label: "默认目标帧率（fps）", type: "number", defaultValue: 30, valueSchema: { type: "integer", minimum: 1, maximum: 120 }, description: "1–120 的整数，步骤输入 target_fps 留空时生效。" },
      { key: "trimStartFrames", label: "默认裁头帧数", type: "number", defaultValue: 0, valueSchema: { type: "integer", minimum: 0, maximum: 4096 }, description: "0–4096 的整数，步骤输入 trim_frames 留空时生效。" },
      { key: "keepAudio", label: "默认保留原音轨", type: "boolean", defaultValue: true },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: false },
    result: { renderer: "media" },
  },
  {
    id: "core.blender", version: "1",
    usage: { whenToUse: "使用本机无头 Blender Workbench 引擎按结构化镜头与走位 JSON 快速渲染 3D 多色灰模预演视频，用于复杂运镜/切镜预演或作为下游 Ref2VA 运动参考。" },
    label: "Blender 白模预演",
    description: "通过本机无头 Blender Workbench 按结构化 JSON 渲染 3D 多色灰模预演视频、镜头首帧与 1fps 自检拼图，不占用 Tela/TTS 独占 GPU 显存锁。",
    category: "工具", legacy: { kind: "capability" },
    inputs: [
      { key: "spec", label: "预演规格 (JSON)", type: "json", required: true, description: "包含 aspectRatio、durationSec、fps、environment、actors、shots 的结构化预演规格。" },
      { key: "slot", label: "归档槽位（可选）", type: "text", description: "可选归档标识；省略时按 spec 哈希自动生成。" },
    ],
    outputs: [
      { key: "video", label: "预演视频", type: "video_list" },
      { key: "contactSheet", label: "1fps 自检拼图", type: "image_list" },
      { key: "keyframes", label: "镜头首帧", type: "image_list" },
      { key: "referenceMapping", label: "Ref2VA 映射提示词", type: "text" },
      { key: "meta", label: "渲染元数据", type: "json" },
    ],
    config: [
      { key: "renderEngine", label: "渲染引擎", type: "text", defaultValue: "WORKBENCH", description: "v1 固定使用 WORKBENCH 灰模引擎。" },
      { key: "generateContactSheet", label: "生成 1fps 拼图", type: "boolean", defaultValue: true },
      { key: "timeoutSeconds", label: "渲染超时（秒）", type: "number", valueSchema: { type: "integer", minimum: 10, maximum: 180 }, description: "10–180 秒，留空跟随系统设置。" },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: false },
    result: { renderer: "media" },
  },
  {
    id: "core.comfyui", version: "1",
    usage: { whenToUse: "常规图片、视频或音频生成；选择工作流并绑定节点，批量生成复用步骤级逐项执行。" },
    label: "ComfyUI",
    description: "执行 ComfyUI 工作流，只绑定普通图片/音频/视频列表；上游把已授权媒体输入直接绑定为物理媒体列表，旧业务分类合并仅兼容旧快照。旧同端口分类绑定保持按顺序追加兼容，不新增分类端口。",
    category: "模型", legacy: { kind: "comfyui" }, inputs: [], outputs: [],
    config: [{ key: "outputMediaCounts", label: "媒体输出准确数量（可选）", type: "json", valueSchema: comfyOutputMediaCountsValueSchema, description: "按已声明输出key约束每次/逐项执行的媒体数量，例如{images:1}；0..144，最多64个输出。省略不改变旧流程，不截断/补齐。" }],
    editor: bindings, result: { renderer: "auto" },
  },
  {
    id: "core.http_request", version: "2",
    usage: { whenToUse: "调用公网 HTTP/HTTPS 第三方 JSON API，传入文本/JSON并读取 JSON/文本响应；例如提交生图任务或查询任务状态。本机 ComfyUI 工作流优先使用 core.comfyui；异步轮询和音视频附件用 core.code 或通用逐项执行组合。" },
    label: "第三方接口请求",
    description: "向固定公网 HTTP/HTTPS 地址发送JSON或multipart请求，输出状态码、JSON/文本响应及可选图片列表；multipart图片按声明映射读取当前运行的已授权图片——本运行归档副本，或本运行内已上传/上游产出的ComfyUI图片附件（后者无运行内归档副本，按配置的ComfyUI地址取回原字节）；显式开启multipartLocalFiles后还可读取管理员本地导出根目录内的真实文件（真实路径包含性校验，拒绝越界与符号链接逃逸）。默认只发一次、不跟随重定向，可显式配置0–5次重试只补偿网络失败、超时和HTTP 408/429/500/502/503/504/524。",
    category: "接口", legacy: { kind: "capability" }, inputs: [],
    outputs: [
      { key: "response", label: "响应内容", type: "json", required: false, description: "JSON响应为原生值；非JSON响应为文本；空响应为null。只关心图片的场景可以不声明此输出。" },
      { key: "status", label: "HTTP状态码", type: "number", required: false, description: "HTTP状态码；只关心图片的场景可以不声明此输出。" },
      { key: "images", label: "返回图片", type: "image_list", required: false, description: "启用responseImages时解码并归档PNG/JPEG/WebP；无映射不产生该输出。生图场景建议只声明此输出。" },
    ],
    config: [
      { key: "url", label: "第三方接口地址", type: "text", required: true, placeholder: "https://api.example.com/v1/images/generations" },
      { key: "method", label: "请求方法", type: "select", defaultValue: "POST", options: ["GET", "POST", "PUT", "PATCH", "DELETE"] },
      { key: "headers", label: "附加请求头", type: "json", defaultValue: {}, valueSchema: { type: "object", additionalProperties: { type: "string" } } },
      { key: "apiKeyEnv", label: "API密钥环境变量名", type: "text", placeholder: "IMAGE_API_KEY" },
      { key: "apiKeyHeader", label: "密钥请求头", type: "text", defaultValue: "Authorization" },
      { key: "apiKeyPrefix", label: "密钥前缀", type: "text", defaultValue: "Bearer " },
      { key: "bodyFormat", label: "正文格式", type: "select", defaultValue: "json", options: ["json", "multipart"] },
      { key: "multipartImages", label: "图片上传映射", type: "json", valueSchema: multipartImagesValueSchema },
      { key: "multipartLocalFiles", label: "允许读取本地受控根目录图片", type: "boolean", defaultValue: false },
      { key: "responseImages", label: "图片响应映射", type: "json", valueSchema: responseImagesValueSchema },
      { key: "bodyTemplate", label: "JSON请求正文", type: "json", valueSchema: { type: ["object", "array"], description: "JSON值中的{{输入key}}引用声明的步骤输入；单独占位符保留原类型。" }, placeholder: "{\n  \"prompt\": \"{{prompt}}\"\n}" },
      { key: "timeoutSeconds", label: "请求超时（秒）", type: "number", defaultValue: 120 },
      { key: "retries", label: "重试次数", type: "number", defaultValue: 0 },
      { key: "retryDelaySeconds", label: "重试间隔（秒）", type: "number", defaultValue: 2 },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: false },
    result: { renderer: "json" },
  },
  {
    id: "core.mcp_tool", version: "1",
    usage: { whenToUse: "调用管理员在「集成连接 → MCP 服务」中配置的 Streamable HTTP MCP 工具，例如本机 Magpie 的 generate_image（图片）。" },
    label: "MCP 工具调用",
    description: "把系统配置的 MCP 服务工具作为流程步骤执行。",
    category: "接口", legacy: { kind: "capability" }, inputs: [],
    outputs: [
      { key: "result", label: "结构化结果", type: "json", required: false },
      { key: "text", label: "文本结果", type: "text", required: false },
      { key: "images", label: "图片结果", type: "image_list", required: false },
      { key: "task", label: "异步任务", type: "json", required: false },
    ],
    config: [
      { key: "connectionId", label: "MCP 服务", type: "text", required: true, placeholder: "magpie-image" },
      { key: "toolName", label: "工具名", type: "text", required: true, placeholder: "generate_image" },
      { key: "arguments", label: "工具参数（JSON 模板）", type: "json", defaultValue: {}, placeholder: "{\n  \"prompt\": \"{{prompt}}\",\n  \"n\": 1\n}" },
      { key: "referenceImages", label: "参考图片映射", type: "json", defaultValue: [], valueSchema: { type: "array", items: { type: "object", required: ["inputKey", "argument"], properties: { inputKey: { type: "string" }, argument: { type: "string" }, mode: { type: "string", enum: ["data_url", "url", "path"] }, maxItems: { type: "integer", minimum: 1, maximum: 16 } }, additionalProperties: false } } },
      { key: "asyncMode", label: "异步任务处理", type: "select", defaultValue: "auto", options: ["auto", "none"] },
      { key: "taskResultTool", label: "任务结果工具", type: "text", defaultValue: "generation_result" },
      { key: "taskIdArgument", label: "任务ID参数名", type: "text", defaultValue: "id" },
      { key: "taskIdPath", label: "任务ID字段路径（可选）", type: "text", placeholder: "data.id" },
      { key: "resultPath", label: "结果字段路径（可选）", type: "text", placeholder: "data" },
      { key: "textPath", label: "文本字段路径（可选）", type: "text", placeholder: "message" },
      { key: "imagePaths", label: "图片URL字段路径", type: "json", defaultValue: [] },
      { key: "imageHosts", label: "额外图片主机白名单", type: "json", defaultValue: [] },
      { key: "connectionRevision", label: "连接版本（可选）", type: "number" },
      { key: "pollIntervalSeconds", label: "轮询间隔（秒）", type: "number", defaultValue: 2 },
      { key: "pollTimeoutSeconds", label: "轮询超时（秒）", type: "number", defaultValue: 600 },
      { key: "onTaskUnavailable", label: "任务结果不可用时", type: "select", defaultValue: "fail", options: ["fail", "regenerate"] },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: false },
    result: { renderer: "auto" },
  },
  {
    id: "core.manual", version: "1",
    usage: { compatibilityOnly: true, whenToUse: "仅兼容已有发布快照与历史运行；新场景使用core.code自定义代码处理数据：声明输入/输出端口，在沙箱中返回需要传递或变换的值。" },
    label: "数据传递（旧版兼容）",
    description: "旧版数据传递步骤：把已填写的步骤输入按同名输出传递，不调用外部服务。新场景使用自定义代码。",
    category: "数据", legacy: { kind: "manual" }, inputs: [], outputs: [], config: [], editor: ports, result: { renderer: "auto" },
  },
  {
    id: "core.condition", version: "1",
    usage: { compatibilityOnly: true, whenToUse: "仅兼容已有发布快照与历史运行；新场景不再新增条件判断步骤：每个步骤都支持通用开始条件startCondition。" },
    label: "条件判断（旧版兼容）",
    description: "旧版专用条件步骤：比较输入或前序结果输出布尔，再由其他步骤的runCondition引用。新场景请改用任意步骤上的开始条件startCondition。",
    category: "控制", legacy: { kind: "control" }, inputs: [], outputs: [{ key: "result", label: "判断结果", type: "boolean" }], config: [],
    editor: { inputs: "ports", outputs: "ports", condition: true }, result: { renderer: "json" },
  },
  {
    id: "comfyui.h3_long_video", version: "1",
    usage: { compatibilityOnly: true, whenToUse: "仅兼容已有 H3 长视频发布快照与历史运行；新场景不再新增专用步骤。" },
    label: "H3 长视频", description: "按计划与提示词表适配 H3 视频工作流。",
    category: "视频", legacy: { kind: "comfyui", adapter: "h3_long_video" },
    inputs: [], outputs: [{ key: "applied_prompts", label: "已应用提示词", type: "json" }],
    config: [
      { key: "planRef", path: "comfyui.h3LongVideo.planRef", label: "分镜计划", type: "reference", required: true },
      { key: "promptRowsRef", path: "comfyui.h3LongVideo.promptRowsRef", label: "提示词表", type: "reference", required: true },
      { key: "referenceImagesRef", path: "comfyui.h3LongVideo.referenceImagesRef", label: "参考图片", type: "reference", required: true },
      { key: "materialNoteRef", path: "comfyui.h3LongVideo.materialNoteRef", label: "素材说明", type: "reference" },
    ],
    editor: { ...bindings, bindingTypes: [{ direction: "output", nodeType: "VHS_VideoCombine", property: "Filenames", type: "video_list" }] },
    result: { renderer: "auto" },
  },
  {
    id: "comfyui.commerce_pack", version: "1",
    usage: { compatibilityOnly: true, whenToUse: "仅兼容已有电商图包快照和图包下载协议；新场景不再依赖此整包执行器。" },
    label: "电商图包（旧版兼容）", description: "仅兼容旧图包流程和清单协议；排版已复用基础图片能力，新场景使用基础组合。",
    category: "图片", legacy: { kind: "comfyui", adapter: "commerce_pack" },
    inputs: [], outputs: [{ key: "commerce_manifest", label: "图包清单", type: "json" }], config: [],
    editor: { ...bindings, inputs: "ports" }, result: { renderer: "auto" },
  },
  {
    id: "comfyui.long_text_video", version: "1",
    usage: { compatibilityOnly: true, whenToUse: "仅兼容已有长文视频发布快照与历史运行；新场景不再新增此适配步骤。" },
    label: "H3 原生有声适配", description: "保留旧 long_text_video 标识；适配 H3 帧数、六段提示词与原生声音规则。",
    category: "视频", legacy: { kind: "comfyui", adapter: "long_text_video" },
    inputs: [], outputs: [{ key: "applied_shot", label: "已应用镜头", type: "json" }], config: [],
    editor: { ...bindings, inputs: "ports", outputs: "ports", editablePorts: true }, result: { renderer: "auto" },
  },
  {
    id: "media.video_concat", version: "1",
    usage: { compatibilityOnly: true, whenToUse: "仅兼容已有发布快照与历史运行；新场景不再新增本地拼接步骤。" },
    label: "本地视频拼接（旧版兼容）", description: "本机 FFmpeg 按顺序拼接片段，保留原生声音，不调用生成服务。",
    category: "视频", legacy: { kind: "comfyui", adapter: "video_concat" },
    inputs: [], outputs: [], config: [], editor: ports, result: { renderer: "media" },
  },

  {
    id: "core.llm", version: "1",
    usage: { whenToUse: "需要独立 system 指令（例如把某个 PE/增强器的系统提示词直接交给大模型）、需要把一段技能文本（例如 core.code 读出的 SKILL.md 正文或场景文本输入）作为系统指令传入、并可能同时传入多张参考图的大模型调用；输出可选原始文本或按声明端口返回结构化 JSON。只做一次模型调用，不生成媒体；图像生成仍用 core.comfyui。" },
    label: "大模型调用", category: "模型",
    description: "调用大模型，把「系统指令」作为独立 system 消息、把「提示词模板 + 步骤输入」作为 user 消息发送；声明为 image_list/video_list 的输入会作为多模态附件一并发送，使用有界抽帧、压缩与内联大小预算。系统指令可来自 capabilityConfig.systemPrompt 和 capabilityConfig.skillRef 引用的技能文本，按固定文本在前、技能文本在后拼接；技能文本按引用原样读取，不剥 frontmatter、不裁剪、不改写，引用无效或指向媒体时明确失败。输出模式支持严格 JSON 与原文 text。请求使用「集成连接 → 直连模型提供商」注册表中的 providerId 和可选 model，按 OpenAI Chat 或 Anthropic 协议直接请求。密钥优先使用 SQLite 中的已保存密钥，读接口只返回掩码；密钥不进入场景配置、运行记录、发布快照、日志或导出。直连允许本机/内网地址。请求可能计费且不自动重试；配置、校验、预检与查询模型不调用模型。",
    dependencyMode: "declared", legacy: { kind: "capability" },
    inputs: [], outputs: [],
    config: [
      { key: "systemPrompt", label: "系统指令（system）", type: "textarea", description: "作为独立 system 消息发送，用于承载角色设定、输出规范等长期约束（例如从旧 PE 节点迁移过来的系统提示词）。留空则不发送 system 消息。与「提示词模板」分开：系统指令放这里，本次任务的具体要求放提示词模板。Anthropic 协议下它作为顶层 system 字段发送（不是 messages 条目）。" },
      { key: "skillRef", label: "技能文本引用（可选）", type: "reference", placeholder: "例如 step.load_skill.outputs.text", description: "把一段已有文本作为系统指令正文，最典型的用法是用 core.code 的 fileAccess 读出 SKILL.md 等技能文件、再在这里引用它的 text 输出；也可以引用本步骤的文本输入。写法与提示词模板里的引用一致：input.<本步骤输入key>、step.<步骤id>.outputs.<输出key>，可带 JSON 路径（如 [0].text）；多个引用用换行或逗号分隔，按填写顺序用空行拼接。内容原样发送：不剥 frontmatter、不裁剪、不改写，需要处理请在 core.code 里先做。引用不存在或指向媒体时在发出请求前明确失败；解析结果为空时继续执行，但会在步骤警告里记录，避免悄悄丢掉技能正文。与上面的固定系统指令同时填写时，固定文本在前、技能文本在后。" },
      { key: "outputMode", label: "输出模式", type: "select", defaultValue: "json", options: ["json", "text"], description: "json：要求模型返回一个 JSON 对象，字段与下方输出端口一一对应；OpenAI 兼容协议自动附带 response_format（不支持时自动降级），并自动剥离 Markdown 代码围栏与提取顶层 JSON 对象。text：把模型回复原文作为唯一 text 输出返回，适合「提示词正文」这类不需要结构化的场景；此时必须只声明一个 text 输出端口。" },
      { key: "jsonSchema", label: "JSON Schema（可选）", type: "json", description: "可选（仅 outputMode=json 生效）。填写标准 JSON Schema 对象或 {name, strict, schema}，OpenAI 兼容协议下自动使用 response_format: json_schema 强约束返回结构；若网关不支持则自动降级为 json_object。" },
      { key: "maxTokens", label: "最大输出 Token（可选）", type: "number", placeholder: "留空用模型默认（Anthropic 默认 4096）", description: "可选（1–200000 的整数）。长 JSON 或多页分镜输出被截断时可调大此值。" },
      { key: "retries", label: "重试次数", type: "number", defaultValue: 0, description: "临时失败后的额外请求次数，0–2 的整数，默认 0。支持重试 HTTP 408/429/500/502/503/504/524、text 模式空白回复，以及 json 模式下的格式解析或字段不匹配（带纠错提示重发；max_tokens 截断不重试）。鉴权、其他 4xx、网络故障与超时不重试。重试共用本步骤超时预算。" },
      { key: "providerId", label: "直连提供商", type: "text", placeholder: "留空则用保留的默认提供商", description: "填写 list_direct_llm_providers 返回的 providerId（稳定 ID）。留空表示保留的默认提供商：1.5.39 单例或环境默认值 ZANE_DIRECT_LLM_BASE_URL/ZANE_DIRECT_LLM_API_KEY_ENV/ZANE_DIRECT_LLM_MODEL。" },
      { key: "model", label: "直连模型（可选）", type: "text", placeholder: "留空则用提供商的第一个模型", description: "覆盖该提供商的模型名；留空时用提供商 models 列表的第一个。提供商没有模型且这里也为空时，执行前明确失败，不会猜一个默认模型。" },
      { key: "maxImageMegapixels", label: "图片附件最大像素（MP）", type: "number", placeholder: "留空默认长边 ≤ 2048px", description: "可选（0.05–16）。按原比例把发给大模型的图片附件缩放到不超过该总像素（如 0.5 表示 ≤ 0.5MP），不影响下游生图/生视频节点使用的原图；留空保持默认长边 ≤ 2048px。" },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: true, prompt: true },
    result: { renderer: "auto" },
  },

  {
    id: "core.code", version: "1", usage: { whenToUse: "新场景的数据传递、模板拼装、条件控制、媒体选择/排序/合并、按文件名读取批次目录（fileAccess）后计算生成计划、或结构化计算；本地沙箱执行，不调用模型或外部服务。场景特有的编排用自定义代码表达，不新增专用步骤。" }, label: "自定义代码", category: "数据",
    description: "在隔离沙箱中执行本地 JavaScript：按声明的输入端口读取数据，return 返回各输出端口的值；媒体端口（image_list/video_list/audio_list）按 filename 从本步骤输入中选择、排序或合并媒体；普通代码不产生新媒体文件，声明 videoPostprocess/imageProcess 时由宿主按 plan 代写视频/图片媒体。沙箱自身不读写文件、不联网、不调用模型，仅做数据变换与控制；沙箱不向用户代码暴露宿主对象，无法逃逸到宿主进程、文件系统或子进程；死循环和超内存会被强制终止。两个可选开关都由宿主在沙箱之外代为执行，且都以管理员配置的同一个本地根目录为唯一边界：localExport 只提交导出计划后由宿主写入；fileAccess 只允许按相对路径 zane.fs.list/zane.fs.stat 读取该根目录内的文件名与元数据，并用 zane.fs.readText 读取文本内容。不配置时既不写也不读任何文件。",
    dependencyMode: "declared", legacy: { kind: "capability" }, inputs: [], outputs: [],
    config: [
      { key: "videoPostprocess", label: "视频后处理（RIFE 补帧 / Tela RelayVSR 超分）", type: "json", description: '声明 {"type":"video_postprocess","version":2}，由宿主按 plan.mode 执行：both（默认，RIFE 补帧 + RelayVSR x2 超分）、interpolate（仅 RIFE 补帧，填 interpolated）或 upscale（仅 Tela 0.5.19 原生 RelayVSR x2 超分，填 upscaled）。输入 video，代码返回 plan，宿主填写对应视频输出端口。旧 version:1 RelayVSR 计划保持停用。与 imageProcess 互斥。' },
      { key: "imageProcess", label: "图片后处理（居中裁切/归一）", type: "json", valueSchema: { type: "object", properties: { type: { type: "string" }, version: { type: "integer" } }, required: ["type", "version"], additionalProperties: false }, description: '声明 {"type":"image_process","version":1}，由宿主按 plan 执行纯像素图片处理。输入 images，代码只返回 plan，宿主填写 images 输出；支持 operation:image_crop、strategy（默认 strict：旧严格契约；subject_first：主体优先 opt-in）、targetWidth/targetHeight、ratioTolerance（默认 0.005）、anchor（默认 0.5/0.5；strict 显式指定时按其窗口严格校验，省略时可在原图内移动裁切窗口以完整包含 protectBox；subject_first 把 anchor 当偏好，必要时夹到可含主体的合法窗口）、可选 protectBox（归一化 x/y/width/height）与 skipIfAspectMatches（默认 true）。strict 在主体可容纳时保留完整主体，目标比例窗口确实无法容纳或显式 anchor 窗口越出主体时失败 IMAGE_CROP_SUBJECT_CLIPPED。subject_first 按整数像素边界完整包含 protectBox，优先裁出目标比例下的最大窗口；目标比例不可达时先取最接近目标比例的整数比例，再取该比例下的最大面积，输出真实裁切尺寸、不缩放不补边，结果媒体项记录实际 width/height。两种策略比例命中时都原样归档、不重编码；strict 未命中时裁切后 LANCZOS 缩放。不调用模型、不重绘、不叠加水印文字黑边；gpu_mode=none，不占 GPU 池。与 videoPostprocess 互斥。' },
      { key: "code", label: "代码", type: "textarea", required: true, placeholder: "// 读取声明的输入，返回各输出端口的值\nconst total = (inputs.items ?? []).length;\nreturn { count: total, summary: \"共 \" + total + \" 项\" };", description: "以 async function 体书写：顶层 return 返回结果对象，键对应下方输出端口；inputs 为声明的输入端口集合。沙箱内只有 JavaScript 内置对象、console 与（仅在开启 fileAccess 时）只读的 zane.fs，没有文件、网络、进程、定时器和 Node 模块；上下文不暴露宿主函数对象，用户代码无法经 constructor/原型链逃逸到宿主进程（因此也不能读写宿主文件或执行命令），eval 与 new Function 不可用；媒体输入以只读 [{filename}] 投影进入（可判断数量/顺序/文件名，不暴露路径、URL 与二进制）；媒体输出端口返回文件名数组（字符串或 {filename}），按顺序选择本步骤输入里的媒体，可重复、可重排，引用不存在的文件或类型不符会明确失败；console 输出仅用于失败排查，不计入输出。" },
      { key: "timeoutMs", label: "执行超时（毫秒）", type: "number", defaultValue: 5000, description: "单次执行 200–60000 毫秒；同步死循环和异步失控都会被强制终止并记为失败。" },
      { key: "localExport", label: "本地导出（可选）", type: "json", description: "可选。形如 {enabled:true,planKey:\"plan\",onConflict:\"overwrite\"}：代码返回 {items:[{source,target}]} 计划，真正写盘由宿主在沙箱之外完成，沙箱仍无文件系统访问。target 可用相对路径（相对管理员在「集成连接 → 本地导出」配置的根目录，未配置则整步失败 LOCAL_EXPORT_DISABLED），归一化后必须仍在根目录内，越界报 LOCAL_EXPORT_OUTSIDE_ROOT；source 必须是本步骤声明输入里真实存在的媒体文件名。planKey 指定承载计划的输出端口，省略时要求恰好一个 json 候选端口。onConflict 默认 overwrite（重跑取最新），可选 skip/fail。步骤声明 local_export(json) 输出端口时记录逐项 bytes/sha256/status（由宿主填写，用户代码不必返回）。配置、校验与预检都不写文件，仅提交执行时落盘，不调用模型、不计费。source 既可以是本运行/来源运行归档里的媒体，也可以是本运行内刚由 ComfyUI 生成、尚未归档的媒体（归档发生在流程末尾，此时宿主按配置的 comfyuiBaseUrl 取回该产物）。" },
      { key: "fileAccess", label: "本地文件读取（可选）", type: "json", description: "可选。形如 {enabled:true}：开启后沙箱内出现只读对象 zane.fs，可 zane.fs.list(相对路径) 列出目录、zane.fs.stat(相对路径) 查看文件元数据、zane.fs.readText(相对路径) 读取文本内容；路径相对管理员配置的同一个本地导出根目录，未配置根目录则整步失败 FILE_ACCESS_DISABLED，越界报 FILE_OUTSIDE_ROOT。list/stat 只返回文件名、绝对路径（根内）、类型与字节数；readText 返回 UTF-8 文本（用于从动作/提示词这类多行文本里挑一行），单次上限 1 MB、超出报 FILE_TOO_LARGE。读取不写入、不删除、不重命名，读到的文本不会被执行或解析。目录最多 500 项，超出报 FILE_LIST_TOO_LARGE；每次调用都是宿主的真实读取，沙箱自身仍然没有文件系统、网络与进程访问。关闭（默认）时 zane 不存在，代码里的任何文件读取都会失败。" },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: true }, result: { renderer: "auto" },
  },
  {
    id: "core.scene", version: "1",
    usage: { whenToUse: "把已发布的其他场景作为单个步骤复用（例如统一复用生图场景或后处理场景）；默认自动跟踪目标场景最新已发布版本，也可手动钉住固定版本号。在当前父运行内直接内联执行，媒体零拷贝，内置循环引用检测与最大嵌套深度限制。" },
    label: "嵌套场景", category: "流程",
    description: "在当前运行内直接内联执行另一个已发布场景：按子场景的输入契约传入参数（未传项自动回填子场景 defaultValue），输出按子场景最终 outputs 投影返回。默认跟踪目标场景最新已发布版，也可以指定固定版本号；拒绝调用未发布场景、循环引用或超过最大嵌套深度（5 层）。",
    dependencyMode: "declared", legacy: { kind: "capability" }, inputs: [], outputs: [],
    config: [
      { key: "sceneId", label: "目标场景 ID", type: "text", required: true, placeholder: "image_generation", description: "要调用的子场景 ID；该场景必须至少发布过一个版本。" },
      { key: "version", label: "固定版本号（可选）", type: "number", placeholder: "留空则自动跟踪最新已发布版", description: "可选正整数；留空时每次执行自动使用目标场景的最新已发布版本，填写后钉住指定历史发布版本。" },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: true }, result: { renderer: "auto" },
  },
  telaCapability,
];
