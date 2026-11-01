import { createHmac } from "node:crypto";

export type HermesWakeResult =
  | { outcome: "accepted"; status: number; deliveryId: string }
  | { outcome: "retry"; status?: number; reason: "http" | "timeout" | "network" | "response" | "rejected" };

const MAX_TIMEOUT_MS = 30_000;
const MAX_RESPONSE_BYTES = 64 * 1024;

export interface HermesWakeOptions {
  url: string;
  secret: string;
  eventId: string;
  payload: unknown;
  timeoutMs: number;
  /** Certify that the endpoint is durable agent admission with no coalesce, script, deliver_only, or cron_job. */
  durableAgentDuplicate?: boolean;
}

/** Send a signed webhook event. Errors intentionally contain no URL, payload, or credential details. */
export async function sendHermesWake({
  url,
  secret,
  eventId,
  payload,
  timeoutMs,
  durableAgentDuplicate = false,
}: HermesWakeOptions): Promise<HermesWakeResult> {
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0 || !secret || !eventId) {
    return { outcome: "retry", reason: "network" };
  }

  let rawBody: string;
  try {
    rawBody = JSON.stringify(payload);
    if (rawBody === undefined) return { outcome: "retry", reason: "response" };
  } catch {
    return { outcome: "retry", reason: "response" };
  }

  const timestamp = Math.floor(Date.now() / 1000).toString();
  const signature = createHmac("sha256", secret).update(`${timestamp}.${rawBody}`, "utf8").digest("hex");
  const controller = new AbortController();
  const boundedTimeoutMs = Math.min(timeoutMs, MAX_TIMEOUT_MS);
  const timer = setTimeout(() => controller.abort(), boundedTimeoutMs);
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "X-Webhook-Timestamp": timestamp,
        "X-Webhook-Signature-V2": signature,
        "X-Request-ID": eventId,
      },
      body: rawBody,
      redirect: "error",
      signal: controller.signal,
    });
    let body: unknown;
    try {
      if (!response.body) return { outcome: "retry", status: response.status, reason: "response" };
      const reader = response.body.getReader();
      const chunks: Uint8Array[] = [];
      let totalBytes = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        totalBytes += value.byteLength;
        if (totalBytes > MAX_RESPONSE_BYTES) {
          await reader.cancel();
          return { outcome: "retry", status: response.status, reason: "response" };
        }
        chunks.push(value);
      }
      const responseText = new TextDecoder().decode(Buffer.concat(chunks.map(chunk => Buffer.from(chunk))));
      body = JSON.parse(responseText);
    } catch {
      return { outcome: "retry", status: response.status, reason: controller.signal.aborted ? "timeout" : "response" };
    }
    if (typeof body !== "object" || body === null || Array.isArray(body)) {
      return { outcome: "retry", status: response.status, reason: "response" };
    }
    const result = body as { status?: unknown; delivery_id?: unknown };
    const matchingId = result.delivery_id === eventId;
    const accepted = response.status === 202 && result.status === "accepted" && matchingId;
    const duplicate = durableAgentDuplicate && response.status === 200 && result.status === "duplicate" && matchingId;
    if (accepted || duplicate) return { outcome: "accepted", status: response.status, deliveryId: eventId };
    return { outcome: "retry", status: response.status, reason: "rejected" };
  } catch (error) {
    return { outcome: "retry", reason: error instanceof Error && error.name === "AbortError" ? "timeout" : "network" };
  } finally {
    clearTimeout(timer);
  }
}
