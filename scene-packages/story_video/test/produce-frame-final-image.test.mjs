import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";

function createImageFramework(imageOutputsByCall) {
  const storeMap = new Map();
  let seq = 0;
  return {
    log() {},
    store: {
      async get(key) {
        const entry = storeMap.get(key);
        return entry ? { value: structuredClone(entry.value), revision: entry.revision } : null;
      },
      async set(key, value, opts = {}) {
        const existing = storeMap.get(key);
        const curRev = existing?.revision ?? 0;
        if (opts.expectedRevision !== undefined && opts.expectedRevision !== curRev) {
          throw new Error(`409 CONFLICT: ${key}`);
        }
        const nextRev = curRev + 1;
        storeMap.set(key, { value: structuredClone(value), revision: nextRev });
        return { revision: nextRev };
      },
    },
    scenes: {
      list: () => [{ key: "image" }],
      async run({ scene }) {
        seq += 1;
        if (scene !== "image") throw new Error(`unexpected scene ${scene}`);
        return {
          runId: `img-run-${seq}`,
          status: "completed",
          outputs: imageOutputsByCall[Math.min(seq - 1, imageOutputsByCall.length - 1)],
        };
      },
    },
  };
}

function imageStepOutputs({ raw, cropped }) {
  const out = [
    { key: "images", stepId: "gpt_edit", type: "image_list", value: [raw] },
    { key: "images", stepId: "result", type: "image_list", value: [raw] },
  ];
  if (cropped) {
    out.push({ key: "images", stepId: "crop916", type: "image_list", value: [cropped] });
    out.push({ key: "images", stepId: "final_result", type: "image_list", value: [cropped] });
  } else {
    out.push({ key: "images", stepId: "final_result", type: "image_list", value: [raw] });
  }
  return out;
}

function produceOne(pkg, series, frameId = "f01") {
  return pkg.run({
    action: "produce_frame",
    inputs: { series, episode_no: "1", frame_id: frameId, frame_prompt: `静帧画面 ${frameId}` },
  });
}

describe("produce_frame final image selection", () => {
  test("saves final_result cropped image rather than the leading raw result image", async () => {
    const raw = "/api/v1/self/runs/r1/media/raw-768.png";
    const cropped = "/api/v1/self/runs/r1/media/crop-941.png";
    const fw = createImageFramework([imageStepOutputs({ raw, cropped })]);
    const pkg = createPackage(fw);

    const res = await produceOne(pkg, "裁切校验");
    expect(res.outputs.image).toBe(cropped);
    expect(res.outputs.produced[0].image).toBe(cropped);

    const sel = await pkg.run({
      action: "select_frame_take",
      inputs: { series: "裁切校验", episode_no: "1", frame_id: "f01", take_id: res.outputs.takeId },
    });
    expect(sel.outputs.image).toBe(cropped);
  });

  test("preserves scene skip_crop semantics when final_result returns the uncropped source", async () => {
    const raw = "/api/v1/self/runs/r2/media/raw-keep.png";
    const fw = createImageFramework([imageStepOutputs({ raw, cropped: null })]);
    const pkg = createPackage(fw);

    const res = await produceOne(pkg, "跳裁校验");
    expect(res.outputs.image).toBe(raw);
  });

  test("falls back to legacy media[0] when final_result step is not exposed", async () => {
    const legacy = "/api/v1/self/runs/r3/media/legacy.png";
    const fw = createImageFramework([[{ key: "result", type: "image_list", value: [legacy] }]]);
    const pkg = createPackage(fw);

    const res = await produceOne(pkg, "兼容校验");
    expect(res.outputs.image).toBe(legacy);
  });

  test("keeps previously recorded takes selectable without regression", async () => {
    const legacyRaw = "/api/v1/self/runs/old/media/old-take.png";
    const firstCropped = "/api/v1/self/runs/r4/media/take1-crop.png";
    const secondCropped = "/api/v1/self/runs/r5/media/take2-crop.png";
    const fw = createImageFramework([
      [{ key: "result", type: "image_list", value: [legacyRaw] }],
      imageStepOutputs({ raw: "raw-ignored", cropped: firstCropped }),
      imageStepOutputs({ raw: "raw-ignored-2", cropped: secondCropped }),
    ]);
    const pkg = createPackage(fw);

    const oldTake = await produceOne(pkg, "旧账本");
    const t1 = await produceOne(pkg, "旧账本");
    const t2 = await produceOne(pkg, "旧账本");
    expect(t1.outputs.image).toBe(firstCropped);
    expect(t2.outputs.image).toBe(secondCropped);

    const selOld = await pkg.run({
      action: "select_frame_take",
      inputs: { series: "旧账本", episode_no: "1", frame_id: "f01", take_id: oldTake.outputs.takeId },
    });
    expect(selOld.outputs.image).toBe(legacyRaw);
  });
});
