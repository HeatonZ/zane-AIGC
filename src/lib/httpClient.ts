/**
 * Single unified HTTP transport for both admin studio (`api.ts`) and user access (`accessApi.ts`).
 * Owns `currentActorId`, `credentials: "same-origin"`, `401 zane-auth-required`,
 * `429 Retry-After`, `X-Request-ID`, HTML-404 `routeUnavailable`, and bounded timeouts.
 */

export interface HttpClientErrorMeta {
  routeUnavailable?: boolean;
  requestId?: string;
  retryAfterSeconds?: number;
}

export class HttpClientError extends Error {
  public readonly requestId?: string;
  public readonly retryAfterSeconds?: number;
  public readonly routeUnavailable: boolean;

  constructor(
    message: string,
    public readonly status: number,
    public readonly code = "",
    routeOrRequestIdOrMeta?: boolean | string | HttpClientErrorMeta,
    retryAfterSeconds?: number,
  ) {
    super(message);
    if (typeof routeOrRequestIdOrMeta === "boolean") {
      this.routeUnavailable = routeOrRequestIdOrMeta;
    } else if (typeof routeOrRequestIdOrMeta === "string") {
      this.requestId = routeOrRequestIdOrMeta;
      this.retryAfterSeconds = retryAfterSeconds;
      this.routeUnavailable = false;
    } else if (routeOrRequestIdOrMeta && typeof routeOrRequestIdOrMeta === "object") {
      this.routeUnavailable = Boolean(routeOrRequestIdOrMeta.routeUnavailable);
      this.requestId = routeOrRequestIdOrMeta.requestId;
      this.retryAfterSeconds = routeOrRequestIdOrMeta.retryAfterSeconds;
    } else {
      this.routeUnavailable = false;
      this.retryAfterSeconds = retryAfterSeconds;
    }
  }
}

export { HttpClientError as ApiError, HttpClientError as AccessApiError };

export let currentActorId = "";
export function setCurrentActor(id: string) {
  currentActorId = id;
}

function toHeaderRecord(raw: HeadersInit | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  if (!raw) return out;
  if (typeof Headers !== "undefined" && raw instanceof Headers) {
    raw.forEach((v, k) => { out[k] = v; });
    return out;
  }
  if (Array.isArray(raw)) {
    for (const [k, v] of raw) out[k] = v;
    return out;
  }
  for (const [k, v] of Object.entries(raw)) {
    if (v !== undefined) out[k] = String(v);
  }
  return out;
}

function hasHeader(headers: Record<string, string>, name: string): boolean {
  const lower = name.toLowerCase();
  return Object.keys(headers).some((k) => k.toLowerCase() === lower);
}

export interface RequestJsonOptions extends RequestInit {
  actorId?: string;
  timeoutMs?: number;
  transportErrorMode?: "rethrow" | "unknown";
  emptyBodyMode?: "allow-empty" | "require-json";
  fallbackErrorFormat?: "admin" | "access";
}

export async function requestJson<T>(path: string, options: RequestJsonOptions = {}): Promise<T> {
  const {
    actorId,
    timeoutMs,
    transportErrorMode = "rethrow",
    emptyBodyMode = "allow-empty",
    fallbackErrorFormat = "admin",
    ...init
  } = options;

  const method = (init.method ?? "GET").toUpperCase();
  const bodyless = method === "GET" || method === "HEAD" || init.body === undefined || init.body === null;
  const isBinaryBody = (typeof File !== "undefined" && init.body instanceof File)
    || (typeof Blob !== "undefined" && init.body instanceof Blob);

  const headers = toHeaderRecord(init.headers);
  if (!bodyless && !isBinaryBody && !hasHeader(headers, "content-type")) {
    headers["Content-Type"] = "application/json";
  }
  const effectiveActor = actorId !== undefined ? actorId : currentActorId;
  if (effectiveActor && !hasHeader(headers, "x-zane-actor")) {
    headers["X-Zane-Actor"] = effectiveActor;
  }

  const signal = init.signal ?? (
    timeoutMs !== undefined && typeof AbortSignal !== "undefined" && "timeout" in AbortSignal
      ? AbortSignal.timeout(timeoutMs)
      : undefined
  );

  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      ...(signal ? { signal } : {}),
      credentials: init.credentials ?? "same-origin",
      headers,
    });
  } catch (error) {
    if (error instanceof DOMException && (error.name === "TimeoutError" || error.name === "AbortError") && !init.signal && timeoutMs !== undefined) {
      throw new HttpClientError(
        `请求超时（${Math.round(timeoutMs / 1000)} 秒）；服务可能仍在处理，请刷新后核对再重试`,
        0,
        "REQUEST_TIMEOUT",
      );
    }
    if (transportErrorMode === "unknown") {
      throw new HttpClientError(
        "请求回执未取得。写入可能已完成，请按原ID读取对账，不要重复提交。",
        0,
        "RESPONSE_UNKNOWN",
      );
    }
    throw error;
  }

  const contentType = response.headers.get("content-type") ?? "";

  if (!response.ok) {
    if (response.status === 401 && !init.signal?.aborted && typeof window !== "undefined") {
      window.dispatchEvent(new Event("zane-auth-required"));
    }
    let data: { error?: string; code?: string; requestId?: string } | null = null;
    if (emptyBodyMode === "require-json" || contentType.includes("application/json")) {
      data = await response.json().catch(() => null) as { error?: string; code?: string; requestId?: string } | null;
    } else {
      await response.text().catch(() => "");
    }
    const retryRaw = Number(response.headers.get("Retry-After"));
    const retryAfterSeconds = response.status === 429 && retryRaw > 0 && Number.isFinite(retryRaw) ? retryRaw : undefined;
    const requestId = response.headers.get("X-Request-ID") ?? data?.requestId;
    const baseMessage = data?.error ?? (fallbackErrorFormat === "access" ? `请求失败 ${response.status}` : `请求失败（${response.status}）`);
    const message = baseMessage
      + (retryAfterSeconds !== undefined ? `（请在${Math.ceil(retryAfterSeconds)}秒后重试）` : "")
      + (response.status >= 500 && requestId ? `（请求ID：${requestId}）` : "");
    const routeUnavailable = response.status === 404 && !contentType.includes("application/json");
    throw new HttpClientError(message, response.status, data?.code ?? "", {
      routeUnavailable,
      requestId,
      retryAfterSeconds,
    });
  }

  if (emptyBodyMode === "require-json") {
    const data = await response.json().catch(() => undefined);
    if (data === undefined) {
      throw new HttpClientError("成功响应无法读取。写入可能已完成，请按原ID对账，不要重复提交。", 0, "RESPONSE_UNKNOWN");
    }
    return data as T;
  }

  if (response.status === 204 || response.status === 205) return undefined as T;
  const text = await response.text();
  if (!text.trim()) return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new HttpClientError("服务返回了无法解析的响应；请确认后台版本与地址", response.status, "INVALID_API_RESPONSE");
  }
}

export async function requestRaw(path: string, options: RequestJsonOptions = {}): Promise<Response> {
  const { actorId, timeoutMs, ...init } = options;
  const headers = toHeaderRecord(init.headers);
  const effectiveActor = actorId !== undefined ? actorId : currentActorId;
  if (effectiveActor && !hasHeader(headers, "x-zane-actor")) {
    headers["X-Zane-Actor"] = effectiveActor;
  }
  const signal = init.signal ?? (
    timeoutMs !== undefined && typeof AbortSignal !== "undefined" && "timeout" in AbortSignal
      ? AbortSignal.timeout(timeoutMs)
      : undefined
  );
  return fetch(path, {
    ...init,
    ...(signal ? { signal } : {}),
    credentials: init.credentials ?? "same-origin",
    headers,
  });
}

export async function requestBlob(path: string, actorId = currentActorId, signal?: AbortSignal): Promise<Blob> {
  const headers: Record<string, string> = {};
  if (actorId) headers["X-Zane-Actor"] = actorId;
  let response: Response;
  try {
    response = await fetch(path, { headers, credentials: "same-origin", ...(signal ? { signal } : {}) });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new HttpClientError("图片读取请求未能连接到工作台", 0, "MEDIA_REQUEST_FAILED");
  }
  if (!response.ok) {
    if (response.status === 401 && !signal?.aborted && typeof window !== "undefined") {
      window.dispatchEvent(new Event("zane-auth-required"));
    }
    const contentType = response.headers.get("content-type") ?? "";
    const data = contentType.includes("application/json")
      ? await response.json().catch(() => undefined) as { error?: string; code?: string; requestId?: string } | undefined
      : undefined;
    throw new HttpClientError(
      data?.error ?? `图片读取失败（${response.status}）`,
      response.status,
      data?.code ?? "",
      response.headers.get("X-Request-ID") ?? data?.requestId,
    );
  }
  return response.blob();
}
