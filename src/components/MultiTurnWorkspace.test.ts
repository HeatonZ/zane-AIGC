import { describe, expect, test } from "bun:test";
import { readStatePath, segmentScopeValues } from "./MultiTurnWorkspace";

describe("MultiTurnWorkspace helpers", () => {
  test("readStatePath resolves nested dot paths and handles missing branches", () => {
    const episode = {
      stages: { plan: true, assets: false, storyboard: true, merged: false },
      mergedAt: null,
    };
    expect(readStatePath(episode, "stages.plan")).toBe(true);
    expect(readStatePath(episode, "stages.assets")).toBe(false);
    expect(readStatePath(episode, "stages.missing")).toBeUndefined();
    expect(readStatePath(episode, "mergedAt")).toBeNull();
    expect(readStatePath(undefined, "stages.plan")).toBeUndefined();
    expect(readStatePath(episode, undefined)).toBeUndefined();
  });

  test("segmentScopeValues isolates segment fields and clears key when creating a new segment", () => {
    const defaults = { segment: "", brief: "", target_seconds: 12, ratio: "9:16" };
    const segmentFields = ["segment", "brief", "target_seconds"];

    expect(segmentScopeValues({ defaults, segmentFields, keyField: "segment" })).toEqual({
      segment: "",
      brief: "",
      target_seconds: 12,
    });

    expect(segmentScopeValues({
      defaults,
      segmentFields,
      keyField: "segment",
      record: { segment: "s01", brief: "开场镜头", target_seconds: 8, series: "不应带入" },
    })).toEqual({
      segment: "s01",
      brief: "开场镜头",
      target_seconds: 8,
    });
  });
});
