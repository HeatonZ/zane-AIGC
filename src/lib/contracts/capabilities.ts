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
  usage: { whenToUse: "MiniMax H3 的本地图片、文生视频、参考图视频和首尾帧视频生成；使用管理员配置的 Tela CLI、模型和可选 LoRA。" },
  label: "Tela H3",
  description: "通过本机 tela.exe render CLI 生成一个 PNG 或 MP4。模型和角色 LoRA 由管理员在系统设置中选择。参考图按输入顺序传给 Tela。audio_input 是一条外部强制音轨，配合 forced 使用；audio_reference 是声线/说话人参考，作为 --ref 传入。运行计入 ComfyUI GPU 池，预检不生成媒体。",
  category: "模型", legacy: { kind: "capability" },
  inputs: [
    { key: "prompt", label: "提示词", type: "text" },
    { key: "shots", label: "分镜", type: "json", description: "可选；多镜头 storyboard，数组项包含 prompt 和 seconds；与 prompt 互斥。" },
    { key: "prompt_neg", label: "负面提示词", type: "text" },
    { key: "seed", label: "Seed", type: "number" },
    { key: "size", label: "尺寸", type: "text" },
    { key: "frames", label: "帧数", type: "number" },
    { key: "audio", label: "音频", type: "text" },
    { key: "references", label: "参考图", type: "image_list" },
    { key: "guide", label: "引导视频", type: "video_list" },
    { key: "audio_input", label: "强制音轨", type: "audio_list" },
    { key: "audio_reference", label: "参考音频（<Audio 1>）", type: "audio_list", description: "Ref2VA 音频参考，最多一项；作为 --ref 传入，提示词需写 <Audio 1>。与强制音轨 audio_input 不同。" },
    { key: "first_frame", label: "首帧", type: "image_list" },
    { key: "last_frame", label: "尾帧", type: "image_list" },
  ],
  outputs: [{ key: "result", label: "结果", type: "video_list" }],
  config: [
    { key: "role", label: "生成角色", type: "select", required: true, options: ["fl2va", "ref2va", "image"], defaultValue: "fl2va" },
    { key: "sampler", label: "采样器", type: "select", options: ["lcm", "euler", "piflow"] },
    { key: "steps", label: "步数", type: "number" },
    { key: "cfg", label: "CFG", type: "number" },
    { key: "shift", label: "Shift", type: "text" },
    { key: "spark", label: "Spark", type: "boolean" },
    { key: "stepCache", label: "Step Cache", type: "select", options: ["off", "reuse", "tea", "taylor"] },
    { key: "stepCacheThreshold", label: "Step Cache 阈值", type: "number" },
    { key: "windowFrames", label: "窗口帧数", type: "number" },
    { key: "windowOverlap", label: "窗口重叠", type: "number" },
    { key: "windowBlend", label: "窗口混合", type: "select", options: ["auto", "average", "pin"] },
    { key: "refTokens", label: "参考 Token", type: "select", options: ["full", "codec", "pcrg"] },
    { key: "refCache", label: "DnA 参考缓存", type: "select", options: ["off", "auto", "dna"], description: "仅 Ref2VA；auto 由 Tela 决定是否启用 DnA 参考 KV 缓存。" },
    { key: "attnQuant", label: "注意力量化", type: "select", options: ["fp8", "fp4"], description: "仅视频角色；fp4 需要 RTX 50 系 Blackwell（sm_120+），会有精度取舍。" },
    { key: "referenceMegapixels", label: "参考图上限（MP）", type: "number", defaultValue: 1, description: "范围 0.05–4，默认 1 MP；按原比例缩小每张参考图，不放大，引导视频不受影响。显式设置可调整。" },
    { key: "vramBudget", label: "显存预算", type: "select", options: ["auto", "6gb", "8gb", "12gb", "16gb"] },
    { key: "knots", label: "Sigma 节点", type: "json", description: "可选，从 1 严格递减到 0，例如 [1,0.8,0.4,0]；步数如有设置，须等于节点数减一。", valueSchema: { type: "array", minItems: 2, maxItems: 201, items: { type: "number", minimum: 0, maximum: 1 } } },
  ],
  editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableOutputs: true, editableInputs: true },
  result: { renderer: "media" },
};

export const builtinCapabilities: CapabilityDefinition[] = [
  {
    id: "core.qwen_tts", version: "1",
    usage: { whenToUse: "不依赖 ComfyUI 的本机 Qwen3-TTS 文本转语音、声音设计或参考音频克隆；使用管理员配置的独立 Python runner。" },
    label: "Qwen3-TTS",
    description: "通过服务端配置的本机 Python runner 执行 Qwen3-TTS，输入文本和可选当前运行参考音频，输出一个已归档 WAV 音频。配置和预检不调用模型，只有运行时执行。",
    category: "模型", legacy: { kind: "capability" },
    inputs: [
      { key: "text", label: "文本", type: "text", required: true },
      { key: "mode", label: "生成模式", type: "text", description: "auto / custom_voice / voice_design / voice_clone；auto 时参考音频优先，其次声音描述，最后预设声线。" },
      { key: "voice_description", label: "声音描述", type: "text", description: "voice_design 的声音特征与表达描述；auto 模式下非空即选择声音设计。" },
      { key: "reference_audio", label: "参考音频", type: "audio_list", description: "voice_clone 必填，最多一项；只能引用当前运行已归档音频。" },
      { key: "reference_text", label: "参考文本", type: "text" },
      { key: "voice", label: "音色", type: "text" },
    ],
    outputs: [{ key: "audio", label: "生成音频", type: "audio_list" }],
    config: [
      { key: "mode", label: "模式", type: "select", required: true, defaultValue: "custom_voice", options: ["custom_voice", "voice_design", "voice_clone"] },
      { key: "model", label: "模型标识（可选）", type: "text", placeholder: "Qwen/Qwen3-TTS-12Hz-1.7B-Base" },
      { key: "language", label: "语言", type: "text", placeholder: "Chinese" },
      { key: "instruct", label: "风格指令", type: "textarea", description: "传给 CustomVoice 或 VoiceDesign 的风格/表达指令。" },
      { key: "seed", label: "种子", type: "number", description: "可选；传给官方生成参数 seed。" },
      { key: "topK", label: "采样 Top K", type: "number", valueSchema: { type: "integer", minimum: 1, maximum: 100 }, description: "可选；覆盖模型默认 top_k。" },
      { key: "topP", label: "采样 Top P", type: "number", valueSchema: { type: "number", minimum: 0.01, maximum: 1 }, description: "可选；覆盖模型默认 top_p。" },
      { key: "temperature", label: "采样温度", type: "number", valueSchema: { type: "number", minimum: 0.1, maximum: 2 }, description: "可选；覆盖模型默认 temperature。" },
      { key: "repetitionPenalty", label: "重复惩罚", type: "number", valueSchema: { type: "number", minimum: 1, maximum: 2 }, description: "可选；覆盖模型默认 repetition_penalty。" },
      { key: "maxNewTokens", label: "生成上限", type: "number", valueSchema: { type: "integer", minimum: 256, maximum: 8192 }, description: "可选；覆盖模型默认 max_new_tokens。" },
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
  telaCapability,
];
