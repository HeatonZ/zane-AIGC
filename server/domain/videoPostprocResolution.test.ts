import assert from "node:assert/strict";
import { test } from "node:test";
import { resolveVideoPostprocTarget, relayVsrTargetDimensions, VIDEO_POSTPROC_DEFAULT_SHORT_SIDE } from "./videoPostprocResolution.js";

test("RelayVSR 1080p target keeps portrait and landscape aspect ratios", () => {
  assert.equal(VIDEO_POSTPROC_DEFAULT_SHORT_SIDE, 1080);
  assert.deepEqual(relayVsrTargetDimensions(756, 1344, 1080), { width: 1080, height: 1920 });
  assert.deepEqual(relayVsrTargetDimensions(1344, 756, 1080), { width: 1920, height: 1080 });
  assert.deepEqual(relayVsrTargetDimensions(544, 964, 1080), { width: 1080, height: 1912 });
});

test("omitted output defaults to 1080p short side without downscaling a larger source", () => {
  assert.deepEqual(resolveVideoPostprocTarget(756, 1344), { width: 1080, height: 1920 });
  assert.deepEqual(resolveVideoPostprocTarget(1080, 1920), { width: 1080, height: 1920 });
  assert.deepEqual(resolveVideoPostprocTarget(2160, 3840), { width: 2160, height: 3840 });
});

test("explicit output is accepted only when RelayVSR can produce that exact aspect ratio", () => {
  assert.deepEqual(resolveVideoPostprocTarget(756, 1344, { width: 1080, height: 1920 }), { width: 1080, height: 1920 });
  assert.deepEqual(resolveVideoPostprocTarget(756, 1344, { width: 1512, height: 2688 }), { width: 1512, height: 2688 });
  assert.throws(
    () => resolveVideoPostprocTarget(756, 1344, { width: 1080, height: 1800 }),
    (error) => (error as { code?: string }).code === "VIDEO_POSTPROC_INPUT_INVALID",
  );
  assert.throws(
    () => resolveVideoPostprocTarget(756, 1344, { width: 720, height: 1280 }),
    (error) => (error as { code?: string }).code === "VIDEO_POSTPROC_INPUT_INVALID",
  );
});
