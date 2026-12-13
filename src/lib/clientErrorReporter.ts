/**
 * Browser-side global error hooks that feed the authenticated client log endpoint.
 *
 * Identity is never sent by the browser: the server binds the record to its own
 * session principal. Only coarse diagnostic fields are collected — no URL,
 * filename, stack, request/response body or token.
 */
export interface ClientLogEvent {
  level: "error" | "warn";
  event: string;
  fields: Record<string, string | number | boolean>;
}

/** The subset of `window` this module needs, kept injectable for tests. */
export interface ReporterTarget {
  addEventListener(type: "error", listener: (event: ErrorEvent) => void): void;
  addEventListener(type: "unhandledrejection", listener: (event: PromiseRejectionEvent) => void): void;
  removeEventListener(type: "error", listener: (event: ErrorEvent) => void): void;
  removeEventListener(type: "unhandledrejection", listener: (event: PromiseRejectionEvent) => void): void;
}

export interface ClientErrorReporterOptions {
  target?: ReporterTarget;
  flushIntervalMs?: number;
  minSendIntervalMs?: number;
  batchSize?: number;
  queueLimit?: number;
  now?: () => number;
  fetchImpl?: typeof fetch;
}

const ENDPOINT = "/api/v1/client/logs";
const MAX_MESSAGE_CHARS = 160;
const MAX_NAME_CHARS = 40;
const SECRET_ASSIGNMENT = /\b([\w.-]*(?:token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key|session|dsn|prompt|body|content|conversation)[\w.-]*\s*[=:]\s*)[^\s,;]+/gi;

/** Client-side first pass; the server redacts again before anything is stored. */
export function scrubClientMessage(raw: string): string {
  const cleaned = raw
    .replace(/\b(?:https?|postgres(?:ql)?|mysql|redis|amqp):\/\/[^\s"'<>]+/gi, "[REDACTED_URL]")
    .replace(/\bBearer\s+[A-Za-z0-9._~+/=-]+/gi, "Bearer [REDACTED]")
    .replace(/\b[A-Za-z]:\\[^\s"'<>|]+/g, "[REDACTED_PATH]")
    .replace(/\/(?:home|Users|var|etc|opt|srv|root|tmp|mnt|Volumes)\/[^\s"']+/g, "[REDACTED_PATH]")
    .replace(SECRET_ASSIGNMENT, "$1[REDACTED]");
  return cleaned.length > MAX_MESSAGE_CHARS ? `${cleaned.slice(0, MAX_MESSAGE_CHARS)}…` : cleaned;
}

function errorName(reason: unknown): string {
  if (reason instanceof Error && typeof reason.name === "string") return reason.name.slice(0, MAX_NAME_CHARS);
  return "Error";
}

function errorMessage(reason: unknown): string {
  if (reason instanceof Error && typeof reason.message === "string") return scrubClientMessage(reason.message);
  return "";
}

/**
 * Install bounded global error reporting. Returns a disposer that removes the
 * listeners and drops any queued event; calling it twice is harmless.
 */
export function installClientErrorReporter(options: ClientErrorReporterOptions = {}): () => void {
  const target = options.target ?? (typeof window === "undefined" ? undefined : window as unknown as ReporterTarget);
  if (!target) return () => undefined;

  const flushIntervalMs = Math.max(1, options.flushIntervalMs ?? 8_000);
  const minSendIntervalMs = Math.max(0, options.minSendIntervalMs ?? 10_000);
  const batchSize = Math.max(1, Math.min(20, options.batchSize ?? 5));
  const queueLimit = Math.max(1, Math.min(64, options.queueLimit ?? 24));
  const now = options.now ?? (() => Date.now());
  const fetchImpl = options.fetchImpl ?? globalThis.fetch.bind(globalThis);

  const queue: ClientLogEvent[] = [];
  let timer: ReturnType<typeof setTimeout> | null = null;
  let lastSentAt = Number.NEGATIVE_INFINITY;
  let disposed = false;

  const schedule = (delayMs: number) => {
    if (disposed || timer !== null) return;
    timer = setTimeout(() => {
      timer = null;
      void flush();
    }, delayMs);
  };

  const enqueue = (event: ClientLogEvent) => {
    if (disposed) return;
    if (queue.length >= queueLimit) queue.shift();
    queue.push(event);
    schedule(flushIntervalMs);
  };

  async function flush(): Promise<void> {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (disposed || queue.length === 0) return;
    const wait = minSendIntervalMs - (now() - lastSentAt);
    if (wait > 0) {
      schedule(wait);
      return;
    }
    const events = queue.splice(0, batchSize);
    lastSentAt = now();
    try {
      await fetchImpl(ENDPOINT, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ events }),
      });
    } catch {
      // Reporting must never surface as a new page error.
    }
    if (queue.length > 0) schedule(flushIntervalMs);
  }

  const onError = (event: ErrorEvent) => {
    enqueue({
      level: "error",
      event: "client.window_error",
      fields: { name: errorName(event.error), message: scrubClientMessage(typeof event.message === "string" ? event.message : "") },
    });
  };

  const onRejection = (event: PromiseRejectionEvent) => {
    const reason = event.reason;
    if (reason instanceof Error) {
      enqueue({
        level: "error",
        event: "client.unhandled_rejection",
        fields: { name: errorName(reason), message: errorMessage(reason) },
      });
      return;
    }
    // Never call toString() on an untrusted rejection value.
    enqueue({ level: "error", event: "client.unhandled_rejection", fields: { reasonType: typeof reason } });
  };

  target.addEventListener("error", onError);
  target.addEventListener("unhandledrejection", onRejection);

  return () => {
    if (disposed) return;
    disposed = true;
    target.removeEventListener("error", onError);
    target.removeEventListener("unhandledrejection", onRejection);
    if (timer !== null) clearTimeout(timer);
    timer = null;
    queue.length = 0;
  };
}
