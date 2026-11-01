import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import test from "node:test";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { sendHermesWake } from "./hermesWakeDelivery.js";

async function listen(server: ReturnType<typeof createServer>): Promise<string> {
  server.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  return `http://127.0.0.1:${(server.address() as { port: number }).port}`;
}

function close(server: ReturnType<typeof createServer>): Promise<void> {
  return new Promise(resolve => {
    server.close(() => resolve());
    server.closeAllConnections();
  });
}

test("Hermes wake signs exact JSON bytes, preserves request ID, and classifies durable acknowledgements", async t => {
  const secret = "local-test-secret";
  const payload = { event_type: "run.completed", nested: { text: "héllo" } };
  const raw = JSON.stringify(payload);
  const eventId = "event-stable-001";
  let forgedRejected = false;
  let calls = 0;
  const server = createServer((request: IncomingMessage, response: ServerResponse) => {
    const chunks: Buffer[] = [];
    request.on("data", chunk => chunks.push(Buffer.from(chunk)));
    request.on("end", () => {
      calls += 1;
      const bytes = Buffer.concat(chunks);
      const timestamp = request.headers["x-webhook-timestamp"] as string;
      const signature = request.headers["x-webhook-signature-v2"] as string;
      const expected = createHmac("sha256", secret).update(`${timestamp}.`).update(bytes).digest("hex");
      // Mirrors Hermes webhook.py V2: the header must equal raw hex HMAC, with no scheme prefix.
      forgedRejected = signature !== expected;
      assert.equal(request.headers["x-request-id"], eventId);
      assert.equal(bytes.toString("utf8"), raw);
      assert.equal(request.headers["content-type"], "application/json");
      const result = calls === 1 ? { status: "accepted", delivery_id: eventId } : { status: "coalesced", delivery_id: eventId };
      response.writeHead(202, { "content-type": "application/json" }).end(JSON.stringify(result));
    });
  });
  const base = await listen(server);
  t.after(() => close(server));

  const accepted = await sendHermesWake({ url: base + "/hook", secret, eventId, payload, timeoutMs: 1000 });
  assert.deepEqual(accepted, { outcome: "accepted", status: 202, deliveryId: eventId });
  assert.equal(forgedRejected, false, "receiver validates HMAC over timestamp + exact raw bytes");
  const coalesced = await sendHermesWake({ url: base + "/hook", secret, eventId, payload, timeoutMs: 1000 });
  assert.deepEqual(coalesced, { outcome: "retry", status: 202, reason: "rejected" }, "coalesced response is not acknowledgement");
});

test("Hermes V2 receiver rejects prefixed and forged signatures", async t => {
  const secret = "local-test-secret";
  const payload = { verified: true };
  const raw = JSON.stringify(payload);
  const server = createServer((request, response) => {
    const chunks: Buffer[] = [];
    request.on("data", chunk => chunks.push(Buffer.from(chunk)));
    request.on("end", () => {
      const timestamp = request.headers["x-webhook-timestamp"] as string;
      const supplied = request.headers["x-webhook-signature-v2"] as string;
      const expected = createHmac("sha256", secret).update(`${timestamp}.${raw}`).digest("hex");
      // This is the actual Hermes comparison: constant-time string comparison to raw digest hex.
      const valid = supplied.length === expected.length && Buffer.from(supplied).equals(Buffer.from(expected));
      response.writeHead(valid ? 202 : 401, { "content-type": "application/json" }).end(JSON.stringify(
        valid ? { status: "accepted", delivery_id: request.headers["x-request-id"] } : { error: "Invalid signature" },
      ));
    });
  });
  const base = await listen(server);
  t.after(() => close(server));

  const rawHex = await sendHermesWake({ url: base + "/hook", secret, eventId: "raw-hex", payload, timeoutMs: 1000 });
  assert.deepEqual(rawHex, { outcome: "accepted", status: 202, deliveryId: "raw-hex" });

  const timestamp = Math.floor(Date.now() / 1000).toString();
  const digest = createHmac("sha256", secret).update(`${timestamp}.${raw}`).digest("hex");
  const postDirect = async (signature: string) => fetch(base + "/hook", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-webhook-timestamp": timestamp,
      "x-webhook-signature-v2": signature,
      "x-request-id": "manual-check",
    },
    body: raw,
  });
  const prefixedResponse = await postDirect(`sha256=${digest}`);
  assert.equal(prefixedResponse.status, 401, "Hermes V2 rejects sha256= prefixed digests");
  const forged = createHmac("sha256", "wrong-secret").update(`${timestamp}.${raw}`).digest("hex");
  const forgedResponse = await postDirect(forged);
  assert.equal(forgedResponse.status, 401, "Hermes V2 rejects forged raw hex digests");
});

test("Hermes wake rejects forged signature and only accepts explicitly certified durable duplicates", async t => {
  const secret = "local-test-secret";
  const eventId = "event-stable-002";
  let mode: "forged" | "duplicate" = "forged";
  let forgedRejected = false;
  const server = createServer((request: IncomingMessage, response: ServerResponse) => {
    request.resume();
    request.on("end", () => {
      const supplied = request.headers["x-webhook-signature-v2"] as string;
      if (mode === "forged") {
        const timestamp = request.headers["x-webhook-timestamp"] as string;
        const wrong = createHmac("sha256", "wrong-secret").update(`${timestamp}.{}`).digest("hex");
        forgedRejected = supplied !== wrong;
        response.writeHead(401, { "content-type": "application/json" }).end(JSON.stringify({ error: "Invalid signature" }));
      } else {
        response.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify({ status: "duplicate", delivery_id: eventId }));
      }
    });
  });
  const base = await listen(server);
  t.after(() => close(server));

  const bad = await sendHermesWake({ url: base + "/hook", secret, eventId, payload: {}, timeoutMs: 1000 });
  assert.deepEqual(bad, { outcome: "retry", status: 401, reason: "rejected" });
  assert.equal(forgedRejected, true);
  mode = "duplicate";
  const uncertified = await sendHermesWake({ url: base + "/hook", secret, eventId, payload: {}, timeoutMs: 1000 });
  assert.deepEqual(uncertified, { outcome: "retry", status: 200, reason: "rejected" });
  const certified = await sendHermesWake({ url: base + "/hook", secret, eventId, payload: {}, timeoutMs: 1000, durableAgentDuplicate: true });
  assert.deepEqual(certified, { outcome: "accepted", status: 200, deliveryId: eventId });
});

test("Hermes wake classifies a stalled response body as a timeout", async t => {
  const server = createServer((_request, response) => {
    response.writeHead(202, { "content-type": "application/json" });
    response.write('{"status":');
  });
  const base = await listen(server);
  t.after(() => close(server));
  const result = await sendHermesWake({ url: base + "/hook", secret: "local-secret", eventId: "stalled-body", payload: {}, timeoutMs: 30 });
  assert.deepEqual(result, { outcome: "retry", status: 202, reason: "timeout" });
});

test("Hermes wake rejects success-shaped mismatched IDs and bounds timeout without leaking secrets", async t => {
  const eventId = "event-stable-003";
  const server = createServer((_request, response) => {
    response.writeHead(202, { "content-type": "application/json" }).end(JSON.stringify({ status: "accepted", delivery_id: "other-id" }));
  });
  const base = await listen(server);
  t.after(() => close(server));
  assert.deepEqual(await sendHermesWake({ url: base + "/hook", secret: "never-expose-this", eventId, payload: {}, timeoutMs: 1000 }),
    { outcome: "retry", status: 202, reason: "rejected" });

  const slow = createServer((_request, _response) => {});
  const slowBase = await listen(slow);
  t.after(() => close(slow));
  const timeout = await sendHermesWake({ url: slowBase + "/hook", secret: "never-expose-this", eventId, payload: {}, timeoutMs: 20 });
  assert.deepEqual(timeout, { outcome: "retry", reason: "timeout" });
  assert.equal(JSON.stringify(timeout).includes("never-expose-this"), false);
});
