import { createHmac } from "node:crypto";

export type WebhookDeliveryResult =
  | { outcome: "accepted"; status: number; deliveryId: string }
  | { outcome: "retry"; status?: number; reason: "http" | "timeout" | "network" | "response" | "rejected" };

const MAX_TIMEOUT_MS = 30_000;
const MAX_RESPONSE_BYTES = 64 * 1024;

export interface WebhookDeliveryOptions {
  url: string;
  secret: string;
  eventId: string;
  payload: unknown;
  timeoutMs: number;
  durableAgentDuplicate?: boolean;
}

export async function sendWebhookDelivery({
  url,
  secret,
  eventId,
  payload,
  timeoutMs,
  durableAgentDuplicate = false,
}: WebhookDeliveryOptions): Promise<WebhookDeliveryResult> {
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0 || !secret || !eventId) return { outcome: "retry", reason: "network" };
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
  const timer = setTimeout(() => controller.abort(), Math.min(timeoutMs, MAX_TIMEOUT_MS));
  try {
    const response = await fetch(url, { method: "POST", headers: { "content-type": "application/json", "X-Webhook-Timestamp": timestamp, "X-Webhook-Signature-V2": signature, "X-Request-ID": eventId }, body: rawBody, redirect: "error", signal: controller.signal });
    if (!response.body) return { outcome: "retry", status: response.status, reason: "response" };
    const reader = response.body.getReader();
    const chunks: Uint8Array[] = [];
    let totalBytes = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      totalBytes += value.byteLength;
      if (totalBytes > MAX_RESPONSE_BYTES) { await reader.cancel(); return { outcome: "retry", status: response.status, reason: "response" }; }
      chunks.push(value);
    }
    const body = JSON.parse(new TextDecoder().decode(Buffer.concat(chunks.map(chunk => Buffer.from(chunk))))) as { status?: unknown; delivery_id?: unknown };
    if (!body || typeof body !== "object" || Array.isArray(body)) return { outcome: "retry", status: response.status, reason: "response" };
    const matchingId = body.delivery_id === eventId;
    const accepted = response.status === 202 && body.status === "accepted" && matchingId;
    const duplicate = durableAgentDuplicate && response.status === 200 && body.status === "duplicate" && matchingId;
    return accepted || duplicate ? { outcome: "accepted", status: response.status, deliveryId: eventId } : { outcome: "retry", status: response.status, reason: "rejected" };
  } catch (error) {
    return { outcome: "retry", reason: error instanceof Error && error.name === "AbortError" ? "timeout" : "network" };
  } finally {
    clearTimeout(timer);
  }
}
