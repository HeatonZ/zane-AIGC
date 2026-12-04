import { randomUUID } from "node:crypto";
import type { RunOutboxItem, RunOutboxStatus, RunSubscription, RunSubscriptionEventStatus, RunSubscriptionKind, RunSubscriptionRequest } from "../storage/sqliteStore.js";
import { sendWebhookDelivery, type WebhookDeliveryResult } from "./webhookDelivery.js";

export interface RunSubscriptionStore {
  createRunSubscription(input: RunSubscriptionRequest): { subscription: RunSubscription; created: boolean };
  getRunSubscription(id: string, ownerUserId: string): RunSubscription | undefined;
  listRunSubscriptionsByRun(runId: string, ownerUserId: string): RunSubscription[];
  cancelRunSubscription(id: string, ownerUserId: string, expectedRevision: number): RunSubscription;
  claimRunOutbox(limit?: number, now?: string, leaseMs?: number): RunOutboxItem[];
  listRunOutbox(subscriptionId: string): RunOutboxItem[];
  recordRunOutboxAttempt(id: string, claimToken: string, result: { outcome: "retry"; error: string; nextAt: string } | { outcome: "accepted" } | { outcome: "failed"; error: string }, now?: string): RunOutboxItem;
}

/** Route configuration is supplied by trusted server composition, indexed only by verified identity. */
export interface RunSubscriptionRoute {
  url: string;
  secret: string;
  timeoutMs: number;
  durableAgentDuplicate?: boolean;
}
export type RunSubscriptionRouteConfig = Readonly<Record<string, RunSubscriptionRoute | readonly RunSubscriptionRoute[] | undefined>>;

export interface VerifiedRunIdentity { userId?: string; authenticated?: boolean }
export interface CreateRunSubscriptionInput {
  identity: VerifiedRunIdentity;
  projectDirectory: string;
  runKind: RunSubscriptionKind;
  runId: string;
  statuses: RunSubscriptionEventStatus[];
  context?: Record<string, unknown>;
  id?: string;
}

export interface RunSubscriptionDeliveryEvent {
  outboxId: string; eventStatus: string; status: RunOutboxStatus; attempts: number;
  createdAt: string; nextAt: string; acceptedAt?: string; lastError?: string;
}
/** 投递状态只给有界摘要：计数、最近一次成功/重试时间与错误码；不含 URL、secret、请求体或堆栈。 */
export interface RunSubscriptionDelivery {
  total: number; pending: number; claimed: number; accepted: number; failed: number; cancelled: number;
  attempts: number; lastAcceptedAt?: string; nextRetryAt?: string; lastError?: string;
  events: RunSubscriptionDeliveryEvent[]; hasMore: boolean;
}

export interface RunSubscriptionServiceOptions {
  store: RunSubscriptionStore;
  routes: RunSubscriptionRouteConfig;
  send?: typeof sendWebhookDelivery;
  now?: () => Date;
  maxAttempts?: number;
  baseRetryMs?: number;
  maxRetryMs?: number;
  leaseMs?: number;
  timeoutMs?: number;
}

export class RunSubscriptionService {
  private readonly send: typeof sendWebhookDelivery;
  private readonly now: () => Date;
  private readonly maxAttempts: number;
  private readonly baseRetryMs: number;
  private readonly maxRetryMs: number;
  private readonly leaseMs: number;
  private readonly timeoutMs: number;

  constructor(private readonly options: RunSubscriptionServiceOptions) {
    this.send = options.send ?? sendWebhookDelivery;
    this.now = options.now ?? (() => new Date());
    this.maxAttempts = boundedInteger(options.maxAttempts, 8, 1, 100);
    this.baseRetryMs = boundedInteger(options.baseRetryMs, 1_000, 100, 3_600_000);
    this.maxRetryMs = boundedInteger(options.maxRetryMs, 60_000, this.baseRetryMs, 3_600_000);
    this.leaseMs = boundedInteger(options.leaseMs, 60_000, 1_000, 3_600_000);
    this.timeoutMs = boundedInteger(options.timeoutMs, 10_000, 1, 30_000);
  }

  create(input: CreateRunSubscriptionInput) {
    const userId = verifiedUser(input.identity);
    this.routeFor(userId);
    // Client supplied URL/secret fields are never copied; only whitelisted fields enter the service contract.
    const request: RunSubscriptionRequest = {
      id: input.id ?? randomUUID(), ownerUserId: userId, projectDirectory: input.projectDirectory,
      runKind: input.runKind, runId: input.runId, statuses: input.statuses,
      ...(input.context ? { context: input.context } : {}),
    };
    return this.options.store.createRunSubscription(request);
  }

  get(identity: VerifiedRunIdentity, id: string) {
    return this.options.store.getRunSubscription(id, verifiedUser(identity));
  }

  /** 订阅 + 该订阅 outbox 的有界派发摘要；订阅不存在或不属于本人时返回 undefined。 */
  detail(identity: VerifiedRunIdentity, id: string): { subscription: RunSubscription; delivery: RunSubscriptionDelivery } | undefined {
    const subscription = this.options.store.getRunSubscription(id, verifiedUser(identity));
    if (!subscription) return undefined;
    return { subscription, delivery: deliverySummary(this.options.store.listRunOutbox(subscription.id)) };
  }

  /** 本人名下某次运行的全部订阅（含已取消）与各自派发摘要；唤醒后据此确认通知来源，未订阅过返回空数组。 */
  listForRun(identity: VerifiedRunIdentity, runId: string): { runId: string; subscriptions: Array<RunSubscription & { delivery: RunSubscriptionDelivery }> } {
    const userId = verifiedUser(identity);
    return {
      runId,
      subscriptions: this.options.store.listRunSubscriptionsByRun(runId, userId).map(subscription => ({
        ...subscription, delivery: deliverySummary(this.options.store.listRunOutbox(subscription.id)),
      })),
    };
  }

  cancel(identity: VerifiedRunIdentity, id: string, expectedRevision: number) {
    return this.options.store.cancelRunSubscription(id, verifiedUser(identity), expectedRevision);
  }

  /** Claim and deliver one batch. Store claim tokens and leases guard every durable result. */
  async dispatch(limit = 20): Promise<{ claimed: number; accepted: number; retried: number; failed: number; stale: number }> {
    const claims = this.options.store.claimRunOutbox(limit, this.now().toISOString(), this.leaseMs);
    const counts = { claimed: claims.length, accepted: 0, retried: 0, failed: 0, stale: 0 };
    await Promise.all(claims.map(async item => {
      const ownerUserId = this.ownerForClaim(item);
      const subscription = ownerUserId ? this.options.store.getRunSubscription(item.subscriptionId, ownerUserId) : undefined;
      if (!subscription || subscription.status !== "active") {
        // Cancellation normally atomically clears claims; an absent/ambiguous owner is never dispatched.
        if (item.attempts >= this.maxAttempts) {
          try { await this.recordFailure(item, "identity_unavailable", true); counts.failed += 1; }
          catch { counts.stale += 1; }
        } else {
          try {
            const now = this.now();
            this.options.store.recordRunOutboxAttempt(item.outboxId, requiredToken(item), { outcome: "retry", error: "identity_unavailable", nextAt: new Date(now.getTime() + Math.min(this.maxRetryMs, this.baseRetryMs * 2 ** Math.min(item.attempts - 1, 20))).toISOString() }, now.toISOString());
            counts.retried += 1;
          } catch { counts.stale += 1; }
        }
        return;
      }
      let route: RunSubscriptionRoute;
      try { route = this.routeFor(subscription.ownerUserId); }
      catch {
        if (item.attempts >= this.maxAttempts) await this.recordFailure(item, "route_unavailable", true);
        else {
          const now = this.now();
          this.options.store.recordRunOutboxAttempt(item.outboxId, requiredToken(item), { outcome: "retry", error: "route_unavailable", nextAt: new Date(now.getTime() + Math.min(this.maxRetryMs, this.baseRetryMs * 2 ** Math.min(item.attempts - 1, 20))).toISOString() }, now.toISOString());
        }
        counts.failed += item.attempts >= this.maxAttempts ? 1 : 0;
        counts.retried += item.attempts >= this.maxAttempts ? 0 : 1;
        return;
      }
      const payload = {
        event_type: "agent.run",
        context: {
          runId: item.runId, runKind: item.runKind, status: item.eventStatus,
          session: "new", instruction: "Start a new session. Reread this same runId through the authenticated workbench API before acting; do not rely on prior session context.",
          transitionId: item.transitionIdentity, outboxId: item.outboxId,
          subscriptionId: item.subscriptionId, projectDirectory: item.projectDirectory,
          context: subscription.context,
        },
      };
      let result: WebhookDeliveryResult;
      try {
        result = await this.send({
          url: route.url, secret: route.secret, eventId: item.outboxId, payload,
          timeoutMs: Math.min(route.timeoutMs, this.timeoutMs), durableAgentDuplicate: route.durableAgentDuplicate === true,
        });
      } catch {
        result = { outcome: "retry", reason: "network" };
      }
      const now = this.now();
      if (result.outcome === "accepted") {
        this.options.store.recordRunOutboxAttempt(item.outboxId, requiredToken(item), { outcome: "accepted" }, now.toISOString());
        counts.accepted += 1;
      } else if (item.attempts >= this.maxAttempts) {
        await this.recordFailure(item, `delivery_${result.reason}`, true, now);
        counts.failed += 1;
      } else {
        const delay = Math.min(this.maxRetryMs, this.baseRetryMs * 2 ** Math.min(item.attempts - 1, 20));
        const error = safeDeliveryError(result);
        this.options.store.recordRunOutboxAttempt(item.outboxId, requiredToken(item), { outcome: "retry", error, nextAt: new Date(now.getTime() + delay).toISOString() }, now.toISOString());
        counts.retried += 1;
      }
    }));
    return counts;
  }

  private ownerForClaim(item: RunOutboxItem): string | undefined {
    // Owner is deliberately not duplicated in outbox; resolve against trusted configured owners by subscription.
    const owners = Object.keys(this.options.routes).filter(owner => this.options.store.getRunSubscription(item.subscriptionId, owner));
    return owners.length === 1 ? owners[0] : undefined;
  }

  private routeFor(userId: string): RunSubscriptionRoute {
    const configured = this.options.routes[userId];
    if (!configured || Array.isArray(configured)) throw new Error("SUBSCRIPTION_ROUTE_UNAVAILABLE");
    const route = configured as RunSubscriptionRoute;
    let parsed: URL;
    try { parsed = new URL(route.url); } catch { throw new Error("SUBSCRIPTION_ROUTE_UNAVAILABLE"); }
    if ((parsed.protocol !== "https:" && parsed.hostname !== "127.0.0.1" && parsed.hostname !== "localhost" && parsed.hostname !== "[::1]") || !route.secret || !Number.isFinite(route.timeoutMs) || route.timeoutMs <= 0) throw new Error("SUBSCRIPTION_ROUTE_UNAVAILABLE");
    return route;
  }

  private async recordFailure(item: RunOutboxItem, error: string, terminal: boolean, now = this.now()) {
    this.options.store.recordRunOutboxAttempt(item.outboxId, requiredToken(item), terminal
      ? { outcome: "failed", error }
      : { outcome: "retry", error, nextAt: now.toISOString() }, now.toISOString());
  }
}

function verifiedUser(identity: VerifiedRunIdentity): string {
  if (!identity || identity.authenticated !== true || typeof identity.userId !== "string" || !identity.userId.trim()) throw new Error("SUBSCRIPTION_IDENTITY_REQUIRED");
  return identity.userId;
}
function requiredToken(item: RunOutboxItem): string {
  if (!item.claimToken) throw new Error("OUTBOX_CLAIM_TOKEN_REQUIRED");
  return item.claimToken;
}
function boundedInteger(value: number | undefined, fallback: number, min: number, max: number): number {
  if (value === undefined) return fallback;
  if (!Number.isFinite(value)) return fallback;
  return Math.max(min, Math.min(max, Math.trunc(value)));
}
function safeDeliveryError(result: Extract<WebhookDeliveryResult, { outcome: "retry" }>): string {
  return `delivery_${result.reason}${result.status === undefined ? "" : `_http_${Math.max(100, Math.min(599, Math.trunc(result.status)))}`}`;
}
const DELIVERY_EVENT_LIMIT = 20;
const DELIVERY_ERROR_LIMIT = 160;
function boundedError(value: string | undefined): string | undefined {
  return value ? value.slice(0, DELIVERY_ERROR_LIMIT) : undefined;
}
/**
 * 投递摘要只聚合 outbox 元数据：按状态计数、累计尝试次数、最近成功时间、最早待重试时间与最后错误码。
 * 事件明细最多保留最近 DELIVERY_EVENT_LIMIT 条，超出用 hasMore 明确标记，不静默截断。
 */
function deliverySummary(items: RunOutboxItem[]): RunSubscriptionDelivery {
  const counts: Record<RunOutboxStatus, number> = { pending: 0, claimed: 0, accepted: 0, failed: 0, cancelled: 0 };
  let attempts = 0; let lastAcceptedAt: string | undefined; let nextRetryAt: string | undefined; let lastError: string | undefined;
  for (const item of items) {
    counts[item.status] += 1;
    attempts += item.attempts;
    if (item.status === "accepted" && item.acceptedAt && (!lastAcceptedAt || item.acceptedAt > lastAcceptedAt)) lastAcceptedAt = item.acceptedAt;
    if ((item.status === "pending" || item.status === "claimed") && (!nextRetryAt || item.nextAt < nextRetryAt)) nextRetryAt = item.nextAt;
    const error = boundedError(item.lastError);
    if (error) lastError = error;
  }
  const recent = items.slice(-DELIVERY_EVENT_LIMIT);
  return {
    total: items.length, ...counts, attempts,
    ...(lastAcceptedAt ? { lastAcceptedAt } : {}), ...(nextRetryAt ? { nextRetryAt } : {}), ...(lastError ? { lastError } : {}),
    events: recent.map(item => {
      const error = boundedError(item.lastError);
      return { outboxId: item.outboxId, eventStatus: item.eventStatus, status: item.status, attempts: item.attempts, createdAt: item.createdAt, nextAt: item.nextAt, ...(item.acceptedAt ? { acceptedAt: item.acceptedAt } : {}), ...(error ? { lastError: error } : {}) };
    }),
    hasMore: items.length > recent.length,
  };
}
