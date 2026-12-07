import { workflowMediaRoles, validWorkflowMediaRole } from "../domain/workflowMediaRoles.js";
import { isMediaWorkflowType } from "../domain/workflowValues.js";
import { iterationCarrySchema } from "../domain/iterationCarry.js";
import { scenePricingSchema } from "../domain/scenePricing.js";
import { stepFallbackSchema } from "../domain/stepFallback.js";
import * as z from "zod/v4";
import { id, selection, stepInput, values } from "./schemas.js";

// Keep editor metadata and future package fields, while validating known fields.
// Replacements are whole scene/workflow documents, not ambiguous deep patches.
// One shared recursive JSON instance for every extensible value: a fresh z.json() per call site
// makes zod emit a separate near-identical $defs entry for each one, which inflated the scene
// tool schema (create_scene/update_scene_draft) to ~18KB each. Reusing one instance keeps the
// validation semantics identical and collapses those entries into a single $ref.
const jsonValue = z.json();
const extensible = <S extends z.ZodRawShape>(shape: S) => z.object(shape).catchall(jsonValue);
export const resourceId = id.regex(/^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/);
export const contentRevision = z.string().regex(/^[a-f0-9]{64}$/).describe("get_scene_draft或预设读取返回的内容revision，不是全工作区数字revision");
export const fieldType = z.enum(["text", "textarea", "number", "boolean", "select", "json", "image", "video", "audio", "image_list", "video_list", "audio_list"]);
export const mediaRole = z.enum(workflowMediaRoles).describe("仅兼容旧发布快照与历史草稿的素材用途标记，不再作为新配置项：新场景与编辑后的字段一律省略，分类含义写在输入名称里（人物资产/场景资产/道具资产/参考音色）。旧值原样保留：character人物、scene场景、prop道具只配image/image_list；voice_reference音色只配audio/audio_list；reference通用参考。它不是媒体类型，不改变权限、固定版本或执行行为");
export const objectArrayItemField = extensible({ key: id, label: z.string().min(1).max(200), type: z.enum(["text", "number", "boolean", "select"]), required: z.boolean(), minimum: z.number().finite().optional().describe("number类型的可选包含下限"), maximum: z.number().finite().optional().describe("number类型的可选包含上限"), placeholder: z.string().optional(), options: z.array(z.string()).max(1000).optional() })
  .refine(field => field.type === "number" || (field.minimum === undefined && field.maximum === undefined), { message: "最小值和最大值只适用于数字字段", path: ["minimum"] })
  .refine(field => field.minimum === undefined || field.maximum === undefined || field.minimum <= field.maximum, { message: "最小值不能大于最大值", path: ["maximum"] });
export const inputField = extensible({ mediaRole: mediaRole.optional(), key: id, label: z.string().optional(), type: fieldType, required: z.boolean().optional(), minimum: z.number().finite().optional().describe("number类型的可选包含下限"), maximum: z.number().finite().optional().describe("number类型的可选包含上限"), hidden: z.boolean().optional().describe("true时从网页创作/用户输入表单隐藏；字段仍保留在输入契约、草稿与流程执行中。隐藏的必填字段需要有效defaultValue；这是展示设置，不限制HTTP/MCP调用"), placeholder: z.string().optional(), options: z.array(z.string()).max(1000).optional(), optionPresetId: resourceId.optional(), inputMode: z.literal("object_array").optional().describe("将json字段作为可增删的对象数组表单填写；必须同时声明itemFields；数组最多100行"), itemFields: z.array(objectArrayItemField).max(50).optional().describe("对象数组每行字段；支持文本、数字、布尔和带选项的下拉框；key须唯一，必填字段需填写") , defaultValue: jsonValue.optional().describe("可选默认输入值；类型和select选项必须匹配。发布后作为创作表单预填，用户输入可覆盖；媒体默认值使用授权的固定素材引用") })
  .refine(field => validWorkflowMediaRole(field.mediaRole, field.type), { message: "素材用途与场景输入类型不兼容", path: ["mediaRole"] })
  .refine(field => field.type === "number" || isMediaWorkflowType(field.type) || (field.minimum === undefined && field.maximum === undefined), { message: "最小值和最大值只适用于数字字段或媒体数量上限", path: ["minimum"] })
  .refine(field => field.minimum === undefined || field.maximum === undefined || field.minimum <= field.maximum, { message: "最小值不能大于最大值", path: ["maximum"] })
  .refine(field => (field.inputMode === "object_array") === Array.isArray(field.itemFields), { message: "对象数组表单必须同时声明inputMode和itemFields", path: ["itemFields"] })
  .refine(field => !field.itemFields || (field.type === "json" && field.itemFields.length > 0 && new Set(field.itemFields.map(item => item.key)).size === field.itemFields.length), { message: "对象数组字段必须使用json类型，且至少声明一个不重复的子字段", path: ["itemFields"] })
  .refine(field => !field.itemFields?.some(item => item.type === "select" && !item.options?.length), { message: "对象数组下拉字段至少需要一个选项", path: ["itemFields"] });
const execution = extensible({ mode: z.enum(["once", "for_each"]).optional(), sourceRef: z.string().optional(), onError: z.enum(["continue", "stop"]).optional().describe("单项失败的处理：continue 继续剩余项，只要还有成功项，步骤以 completed_with_errors 结束并继续下游——媒体列表输出只包含成功项，非媒体数组输出中失败项为 null；全部失败或启用 carry 时仍整步失败/停止"), maxConcurrency: z.int().min(1).max(32).optional(), maxConcurrencyRef: z.string().max(200).optional().describe("并发引用：指向本场景已声明的 number 输入（如 input.concurrency），运行时取该值作为本步骤 for_each 的并发；与 maxConcurrency 互斥，仅 mode=for_each 且未启用 carry 时有效。留空表示不限制（取32，再受 ComfyUI 全局并发预算与任务级并发上限约束）；填0、负数、小数或超过32在执行前直接拒绝，不静默回退为串行。省略时按 maxConcurrency 或串行1执行"), reviewAfterItems: z.int().min(1).max(1000).optional().describe("仅 mode=for_each：第 N 项完成后暂停等待人工确认（调度屏障——不派发第 N 项及其后的项，因此确认时恰好完成 N 项，并发不会越过该点）。approve 后复用已完成项继续剩余项且不再在该点暂停；redo 重做截至该点的这一段并再次暂停；N 不小于遍历项数时不会触发并在步骤上记录 warning。与步骤结尾的 review.enabled 独立，可同时配置；确认说明沿用 review.instruction"), itemRetries: z.int().min(0).max(3).optional().describe("仅 mode=for_each：单项瞬时上游故障的重试次数（0–3，省略=0=只执行一次，与历史一致）。只重试 408/429/5xx、网络中断、请求超时、上游断流导致的输出解析失败；鉴权/参数/schema/业务4xx/取消不重试。重试会再次调用模型并可能计费"), itemRetryDelaySeconds: z.int().min(0).max(60).optional().describe("仅 mode=for_each 且 itemRetries>0：首次重试等待秒数（0–60，默认5，指数退避、上限60）；等待期间取消立即中断"), carry: iterationCarrySchema.optional().describe("仅步骤级for_each可用；启用后串行且失败停止；显式maxConcurrency必须1、onError必须stop；普通遍历不变") });
const legacyExecution = execution.extend({ carry: z.never().optional() });
const port = extensible({ key: id, label: z.string().optional(), description: z.string().optional(), type: fieldType });
const binding = extensible({ mediaRole: mediaRole.optional(), key: id, label: z.string().optional(), direction: z.enum(["input", "output"]), nodeId: id.describe("当前workflowFile中的真实节点ID；切换工作流必须重核对，双采长文JSON为201而非196"), property: id.describe("真实输入/输出端口；长文shot_json绑定String，整镜JSON序列化为text；物理素材绑定只接合并后的image_list/audio_list/video_list；H3引用iteration.item.references.images/audios绑定ref_images/ref_audios，人物/场景/道具分类不是新端口，只写在输入名称里"), type: fieldType, options: z.array(z.string()).optional(), required: z.boolean().optional(), sourceRef: z.string().optional(), valueSource: z.enum(["literal", "reference"]).optional(), literalValue: z.string().optional(), selection: selection.optional(), sourceInputFormat: extensible({ type: fieldType, required: z.boolean().optional(), options: z.array(z.string()).optional(), optionPresetId: resourceId.optional() }).optional() }).refine(binding => validWorkflowMediaRole(binding.mediaRole, binding.type, binding.direction), { message: "素材用途与ComfyUI绑定类型/方向不兼容", path: ["mediaRole"] });
const conditionExpression = extensible({ match: z.enum(["all", "any"]).describe("全部满足或任一满足"), rules: z.array(extensible({ id, leftRef: z.string(), operator: id, valueSource: z.enum(["literal", "reference"]), rightValue: z.string().optional(), rightRef: z.string().optional() })).max(200) });
const step = extensible({
  id: resourceId, name: z.string().min(1).max(200), kind: id,
  capabilityId: id.optional(), capabilityVersion: id.optional(), capabilityConfig: values.optional(), 
  promptTemplate: z.string().describe("基础步骤提示词模板；AI套图逐张计划包含稳定唯一ID与完整设计brief（包括所需文字/图形/版式），旧版data.zip只校验数量/结构并关联媒体bundle与AIXG完整成图提示词（仅兼容已发布快照，新场景用core.code）；ComfyUI直接生成完整图片，收集并交付模型原始结果，不配置add_text、layout或后置文案排版。样张与成图使用通用review，剩余图片使用for_each，不新增电商适配器。图生图writer输出text edit_brief，aixg模板引用该输出而非原始想法，明确改动/保持与真实图片编号，输出text prompt再绑定ComfyUI正向端口；不在提示词中调用生成工具").optional(), inputs: z.array(stepInput).max(200).optional(), outputs: z.array(port).max(200).optional(), execution: execution.optional(),
  comfyui: extensible({ workflowFile: z.string().describe("已安装ComfyUI工作流路径；文本视频Zane/video_双采.json，长文整镜JSON用Zane/video_双采_json.json；配置不等于发布或生成"), bindings: z.array(binding).max(1000).optional(), adapter: z.string().optional(), h3LongVideo: extensible({ planRef: z.string(), promptRowsRef: z.string(), referenceImagesRef: z.string(), materialNoteRef: z.string().optional() }).optional() }).optional(),
  control: conditionExpression.extend({ type: z.literal("condition") }).optional(),
  review: extensible({ enabled: z.boolean(), instruction: z.string().optional() }).optional(),
  runCondition: extensible({ conditionStepId: resourceId, expectedResult: z.boolean() }).optional(),
  fallback: stepFallbackSchema.optional().describe("通用单次步骤回退：匹配明确错误且条件成立时，保留主步骤failed与fallbackStepId，按顺序执行目标步骤。目标自身开始条件仅控制常规入口，回退路径直接进入目标。结果从目标输出读取。取消、输入错误、配置错误或上游结果未知时停止。"),
  startCondition: conditionExpression.optional().describe("通用开始条件：规则不满足时步骤跳过，其输出按null参与下游引用；不新增条件节点。左值/右值引用input或前序step输出，运算符equals/not_equals/greater_than/greater_or_equal/less_than/less_or_equal/contains/not_contains/is_empty/is_not_empty；valueSource=reference时比较两个引用。旧control条件步骤与runCondition仍兼容已发布快照。"),
});
export const sceneDocument = extensible({ id: resourceId, title: z.string().min(1).max(200).describe("场景展示标题；目录取草稿，创作与版本列表取对应发布快照。独立于workflow.name，改名不自动发布或改写历史"), shortTitle: z.string().optional(), summary: z.string().optional(), description: z.string().optional(), cover: z.string().optional(), coverPosition: z.string().optional(), accent: z.enum(["green", "coral"]).optional(), stages: z.array(z.string()).optional(), pricing: scenePricingSchema.optional().describe("可选积分定价（发布快照固化）：base 为每次运行基础分；steps 按步骤 ID 定价，unit=per_call 按调用计、unit=per_item 按成功项计。只能给会调用外部服务的步骤（comfyui（不含纯拼接）/ core.http_request / core.llm）定价；逐项来源是前序步骤输出时必须给 maxItems 作为预估上限。提交时按上限预扣、终态按成功产出结算，差额退还且永不补扣。省略表示该场景不收费。") });
export const workflowDocument = extensible({ id: id.optional(), sceneId: resourceId.optional(), name: z.string().describe("独立流程配置名，可与场景标题不同；不能作为场景展示标题。改scene.title不会自动改此字段或历史运行workflowName").optional(), inputs: z.array(inputField).max(200), steps: z.array(step).max(100), outputs: z.array(port.extend({ sourceRef: z.string().min(1), selection: selection.optional() })).max(200), execution: legacyExecution.optional() });
export const optionPreset = extensible({ id: resourceId, name: z.string().min(1).max(200), options: z.array(z.string()).max(1000), revision: z.never().optional().describe("只读派生字段，不可写入预设"), usedBySceneIds: z.never().optional().describe("只读引用关系，不可写入预设") });
export const createScene = z.object({ scene: sceneDocument, workflow: workflowDocument, optionPresets: z.array(optionPreset).max(200).optional() }).strict();
export const updateSceneDraft = z.object({ revision: contentRevision, scene: sceneDocument.optional(), workflow: workflowDocument.optional(), optionPresets: z.array(optionPreset).max(200).optional() }).strict();
export const revisionRequest = z.object({ revision: contentRevision }).strict();
export const publishScene = revisionRequest.extend({ publicationId: z.uuid().describe("调用前保存的UUID，将成为发布versionId；响应丢失先读同一versionId对账") }).strict();
export const restoreSceneDraft = revisionRequest.extend({ versionId: id }).strict();
export const saveOptionPreset = z.object({ preset: optionPreset, revision: contentRevision.optional().describe("新建时省略；修改现有预设必须使用读取到的revision") }).strict();
export const sceneQuery = z.object({ limit: z.int().min(1).max(200).default(50), cursor: z.string().max(4096).optional() }).strict();
export type SceneQuery = z.output<typeof sceneQuery>;

export const presetQuery = z.object({ q: z.string().optional(), limit: z.coerce.number().int().min(1).max(100).default(20), cursor: z.string().optional() }).strict();
export type SceneCreate = z.output<typeof createScene>;
export type SceneUpdate = z.output<typeof updateSceneDraft>;

export const outputQuery = z.object({ textOffset: z.coerce.number().int().nonnegative().default(0), textLimit: z.coerce.number().int().min(1).max(32768).optional(), outputKey: id.optional(), cursor: z.string().max(4096).optional(), limit: z.coerce.number().int().min(1).max(100).default(20), valueOffset: z.coerce.number().int().nonnegative().default(0), valueLimit: z.coerce.number().int().min(1).max(200).default(20), includeValues: z.boolean().default(true), maxValueBytes: z.coerce.number().int().min(1024).max(262144).default(32768) }).strict();
export const stepResultQuery = outputQuery.extend({ itemIndex: z.coerce.number().int().nonnegative().optional() }).strict();
export type ResultQuery = z.output<typeof stepResultQuery>;
