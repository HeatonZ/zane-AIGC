import * as z from "zod/v4";

/**
 * 运行事件通知 Webhook：管理员配置一个目标地址，工作台把选中的运行事件聚合后转发过去。
 *
 * 这不是运行状态机的一部分：投递在内存里异步进行，失败只影响通知本身，绝不阻塞或改变
 * 运行、审核、结算与归档。地址通常带 token（Discord/Slack/飞书等），因此读接口只回掩码，
 * 明文只在保存与投递时使用，不进入日志、运行记录或发布快照。
 */

export const NOTIFICATION_WEBHOOK_ID = "notification-webhook";
export const NOTIFICATION_WEBHOOK_FORMAT = "zane-studio.notification-webhook/v1";
export const NOTIFICATION_WEBHOOK_FORMATS = ["discord", "slack", "feishu", "generic"] as const;
export type NotificationWebhookFormat = (typeof NOTIFICATION_WEBHOOK_FORMATS)[number];

/** 可转发的事件白名单：只放业务上值得打扰人的节点，内部 checkpoint 与逐项 started 不在此列。 */
export const NOTIFICATION_EVENT_TYPES = [
  "run.queued",
  "run.started",
  "run.waiting",
  "run.completed",
  "run.failed",
  "run.cancelled",
  "run.stale",
  "step.failed",
  "step.completed_with_errors",
  "review.approve",
  "review.redo",
] as const;
export type NotificationEventType = (typeof NOTIFICATION_EVENT_TYPES)[number];
export const DEFAULT_NOTIFICATION_EVENTS: NotificationEventType[] = ["run.waiting", "run.completed", "run.failed", "run.cancelled", "run.stale"];

export const MIN_NOTIFICATION_AGGREGATE_SECONDS = 5;
export const MAX_NOTIFICATION_AGGREGATE_SECONDS = 300;
export const MAX_NOTIFICATION_PENDING_EVENTS = 200;
export const NOTIFICATION_EVENTS_PER_MESSAGE = 10;
export const NOTIFICATION_MESSAGE_CHARS = 1900;
export const MAX_NOTIFICATION_URL_LENGTH = 2048;

const eventTypeSchema = z.enum(NOTIFICATION_EVENT_TYPES);

export const notificationWebhookQuery = z.object({}).strict();

/** 更新是部分更新：url 三态（省略=保持、空串=清除、非空=替换），events 给出即完整替换。 */
export const updateNotificationWebhook = z.object({
  revision: z.int().nonnegative().describe("读取配置的当前 revision，未保存时为 0；409 或响应丢失后先重新读取，不自动重放"),
  enabled: z.boolean().optional().describe("是否启用转发；启用要求已有地址且至少选择 1 个事件"),
  url: z.string().max(MAX_NOTIFICATION_URL_LENGTH).optional().describe("Webhook 地址（通常含 token）。省略=保持已保存地址，空串=清除，非空=替换。明文存本机 SQLite，读接口只回掩码与末4位"),
  webhookFormat: z.enum(NOTIFICATION_WEBHOOK_FORMATS).optional().describe("discord=发送 {content, allowed_mentions} 消息；generic=发送 {source,text,events[]} JSON"),
  events: z.array(eventTypeSchema).max(NOTIFICATION_EVENT_TYPES.length).optional().describe("要转发的事件类型，给出即完整替换；按固定白名单顺序去重保存"),
  aggregateSeconds: z.int().min(MIN_NOTIFICATION_AGGREGATE_SECONDS).max(MAX_NOTIFICATION_AGGREGATE_SECONDS).optional().describe("聚合窗口秒数：窗口内的事件合并成一条消息，避免刷屏与触发平台限流"),
}).strict();

export const notificationWebhookSettingsSchema = z.object({
  format: z.literal(NOTIFICATION_WEBHOOK_FORMAT),
  id: z.literal(NOTIFICATION_WEBHOOK_ID),
  revision: z.int().nonnegative(),
  enabled: z.boolean(),
  configured: z.boolean().describe("是否已保存地址；false 时启用会明确失败"),
  hasUrl: z.boolean(),
  urlMasked: z.string().describe("掩码后的地址：保留协议与主机，路径最后一段与查询值只留末4位；永不返回明文"),
  webhookFormat: z.enum(NOTIFICATION_WEBHOOK_FORMATS),
  events: z.array(eventTypeSchema),
  supportedEvents: z.array(eventTypeSchema),
  formats: z.array(z.object({
    id: z.enum(NOTIFICATION_WEBHOOK_FORMATS),
    label: z.string(),
    maxChars: z.int().positive(),
  }).strict()).describe("可用目标平台适配器；每个平台的载荷结构与单条正文上限不同"),
  aggregateSeconds: z.int().min(MIN_NOTIFICATION_AGGREGATE_SECONDS).max(MAX_NOTIFICATION_AGGREGATE_SECONDS),
  scope: z.literal("system"),
  limits: z.object({
    eventsPerMessage: z.int().positive(),
    minAggregateSeconds: z.int().positive(),
    maxAggregateSeconds: z.int().positive(),
    maxPendingEvents: z.int().positive(),
    messageChars: z.int().positive(),
  }).strict(),
  delivery: z.object({
    pendingEvents: z.int().nonnegative(),
    deliveredMessages: z.int().nonnegative(),
    deliveredEvents: z.int().nonnegative(),
    failedMessages: z.int().nonnegative(),
    droppedEvents: z.int().nonnegative(),
    lastAttemptAt: z.string().optional(),
    lastSuccessAt: z.string().optional(),
    lastError: z.string().optional(),
  }).strict(),
  storageNotice: z.string(),
  nextAction: z.enum(["update_with_revision", "test_notification_webhook"]),
}).strict();
export type NotificationWebhookSettings = z.infer<typeof notificationWebhookSettingsSchema>;

export const notificationWebhookTestResultSchema = z.object({
  format: z.literal(NOTIFICATION_WEBHOOK_FORMAT),
  id: z.literal(NOTIFICATION_WEBHOOK_ID),
  attempted: z.boolean(),
  sent: z.boolean(),
  status: z.int().nonnegative().describe("目标返回的 HTTP 状态；0 表示网络失败或超时"),
  urlMasked: z.string(),
  attemptedAt: z.string(),
  error: z.string().optional().describe("失败原因摘要（已脱敏、已截断）；成功时省略"),
  nextAction: z.enum(["update_with_revision", "get_notification_webhook"]),
}).strict();
export type NotificationWebhookTestResult = z.infer<typeof notificationWebhookTestResultSchema>;

export interface NotificationEvent {
  type: string;
  at: string;
  runId: string;
  sceneId: string;
  status: string;
  runTitle?: string;
  workflowName?: string;
  stepId?: string;
  stepName?: string;
  itemIndex?: number;
  error?: string;
}

/** 地址是秘密：只校验形状，不做网络探测；允许 http（本机/内网接收端）与查询串（部分平台把 token 放这里）。 */
export function normalizeNotificationWebhookUrl(value: unknown): string {
  if (typeof value !== "string") throw new Error("Webhook 地址必须是字符串");
  const text = value.trim();
  if (!text) return "";
  if (text.length > MAX_NOTIFICATION_URL_LENGTH) throw new Error(`Webhook 地址过长，最多 ${MAX_NOTIFICATION_URL_LENGTH} 个字符`);
  if (/[\0\r\n\t]/.test(text)) throw new Error("Webhook 地址不能包含控制字符");
  let parsed: URL;
  try { parsed = new URL(text); } catch { throw new Error("Webhook 地址必须是完整的 http(s) 地址"); }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") throw new Error("Webhook 地址只支持 http 或 https");
  if (parsed.username || parsed.password) throw new Error("Webhook 地址不能内嵌用户名或密码；请把 token 放在路径或查询串里");
  if (parsed.hash) throw new Error("Webhook 地址不能带片段（#）");
  return text;
}

function tail(value: string) {
  return value.length <= 4 ? value : value.slice(-4);
}

/** 读接口唯一可见的地址形态：主机与结构用于核对「配的是哪个目标」，token 段只留末4位。
 *  短段（≤4 字符）不截断也不加省略号——它本身没有秘密，加了反而让人误以为地址被改写。 */
export function maskNotificationWebhookUrl(value: string): string {
  if (!value) return "";
  try {
    const parsed = new URL(value);
    const segments = parsed.pathname.split("/").filter(Boolean);
    if (segments.length) {
      const last = segments[segments.length - 1]!;
      segments[segments.length - 1] = last.length <= 4 ? last : "…" + tail(last);
    }
    const query = [...parsed.searchParams.keys()].map(key => key + "=…").join("&");
    return parsed.origin + (segments.length ? "/" + segments.join("/") : "") + (query ? "?" + query : "");
  } catch {
    return "…";
  }
}

/** 白名单内的去重与固定顺序：客户端顺序不影响保存结果，也不会把未知事件写进去。 */
export function normalizeNotificationEvents(value: readonly string[]): NotificationEventType[] {
  const selected = new Set(value);
  return NOTIFICATION_EVENT_TYPES.filter(type => selected.has(type));
}

export function isNotificationEventType(value: string): value is NotificationEventType {
  return (NOTIFICATION_EVENT_TYPES as readonly string[]).includes(value);
}

export const NOTIFICATION_WEBHOOK_STORAGE_NOTICE = "Webhook 地址通常包含平台 token，以明文保存在本机 SQLite（production_documents.settings.notification-webhook）；读接口只返回掩码与末4位，明文不进日志、运行记录、运行输入、发布快照或导出清单。请自行保护数据目录与备份。";

/** Machine contract for the run-event notification webhook; mirrored into the AI OpenAPI as x-notification-webhook. */
export const NOTIFICATION_WEBHOOK_CONTRACT = {
  version: "2",
  scope: "系统单例设置 notification-webhook；仅管理员，普通用户入口不提供",
  events: {
    whitelist: [...NOTIFICATION_EVENT_TYPES],
    default: [...DEFAULT_NOTIFICATION_EVENTS],
    filtering: "只转发已保存 events 里的事件；run.checkpoint、step.started、step.item.* 与内部事件永不转发",
    ordering: "按产生顺序入队；给出 events 时按固定白名单顺序去重保存",
  },
  aggregate: {
    window: "aggregateSeconds 5–300（默认 30）；窗口内事件合并为一条消息",
    eventsPerMessage: NOTIFICATION_EVENTS_PER_MESSAGE,
    messageChars: NOTIFICATION_MESSAGE_CHARS,
    perFormat: "实际上限 = min(全局上限, 平台上限)：discord 1900、slack 2900、feishu 3500、generic 1900",
    truncation: "正文超限时明确追加 …（已截断），不静默丢弃",
    pendingLimit: MAX_NOTIFICATION_PENDING_EVENTS,
    pendingOverflow: "超出上限丢弃最旧事件并计入 delivery.droppedEvents",
  },
  adapters: {
    layer: "聚合层只产出统一文本与事件数组；平台差异（载荷结构、提及策略、正文上限）集中在 domain/notificationFormats.ts",
    discord: "{content, allowed_mentions:{parse:[]}}；@everyone/@here 不会被触发",
    slack: "{text, unfurl_links:false, unfurl_media:false}；Slack Incoming Webhook 形状",
    feishu: "{msg_type:\"text\", content:{text}}；飞书/Lark 自定义机器人形状",
    generic: "{source:\"zane-workbench\", text, events: NotificationEvent[]}；自建接收端可拿结构化事件",
  },
  delivery: {
    mode: "旁路：observe 同步入队且无 I/O，发送异步；不影响运行、审核、结算与归档",
    retries: "单条消息最多 2 次尝试；仅网络失败、超时、429 与 5xx 重试，其它 4xx 不重试",
    rateLimit: "429 时按 Retry-After 头（秒）或响应体 retry_after（秒，可为小数）退避，上限 5 秒",
    failure: "失败批不重排队；本轮剩余事件丢弃并计入 failedMessages/droppedEvents，lastError 记录脱敏摘要",
    durability: "内存队列；进程重启后未发送事件丢失，不落库、不建旁路数据库",
    shutdown: "停机时最多等待 3 秒做一次尽力投递",
  },
  security: {
    urlStorage: "明文存本机 SQLite（产品明确选择）",
    urlRead: "读接口只返回 urlMasked：保留协议与主机，路径末段与查询值只留末4位",
    urlWrite: "三态：省略=保持、空串=清除、非空=替换；启用要求已有地址且至少 1 个事件",
    redaction: "出站正文对运行错误做 redactErrorText；日志里的 url 同为掩码",
    externalReach: "只有 test_notification_webhook 立即出网；保存/启用/读取都不发送",
  },
  sideEffects: {
    read: "none",
    update: "只改配置；不发送、不调用模型、不计费",
    test: "向已保存地址发送固定测试消息，沿用投递重试策略，不改变配置",
  },
  errors: ["INVALID_NOTIFICATION_WEBHOOK_REQUEST", "RESOURCE_REVISION_CONFLICT", "NOTIFICATION_WEBHOOK_NOT_CONFIGURED", "ADMIN_REQUIRED"],
} as const;
