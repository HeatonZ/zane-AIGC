import assert from "node:assert/strict";
import test from "node:test";
import { readLlmImageSource } from "./llmMedia.js";

test("通用图片源接受 data URL，并限制 100 MB 原图预算", async () => {
  const readComfy = async () => { throw new Error("not used"); };
  const source = await readLlmImageSource("data:image/png;base64,iVBORw0KGgo=", { sourceLimitBytes: 100, readComfy });
  assert.equal(source.kind, "bytes");
  if (source.kind === "bytes") assert.deepEqual(source.bytes, Buffer.from("iVBORw0KGgo=", "base64"));
  await assert.rejects(
    () => readLlmImageSource("data:image/png;base64," + Buffer.alloc(101).toString("base64"), { sourceLimitBytes: 100, readComfy }),
    /超过 100 MB 限制/,
  );
});
