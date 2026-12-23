import { describe, expect, test } from "bun:test";
import { episodeActionIdentity, groupEpisodesBySeries, nextEpisodeNumber, withEpisodeIdentity } from "../lib/multiTurnLayout";
import { readStatePath, segmentScopeValues } from "./MultiTurnWorkspace";

describe("MultiTurnWorkspace helpers", () => {
  test("legacy summary restores only the selected series' own episode identity", () => {
    expect(withEpisodeIdentity("A #B #02", { series: "A #B" }).episode_no).toBe("02");
    expect(withEpisodeIdentity("A #2", { series: "B" }).episode_no).toBeUndefined();
    expect(withEpisodeIdentity("A #2", { series: "A", episode_no: "3" }).episode_no).toBe("3");
    expect(() => episodeActionIdentity("A #2", { series: "A", episode_no: "3" }, ["series", "episode_no"])).toThrow("未提交");
    expect(() => episodeActionIdentity("A #2", { series: "B" }, ["series", "episode_no"])).toThrow("未提交");
  });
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
  test("groupEpisodesBySeries groups series and episodes and computes nextEpisodeNumber", () => {
    const groups = groupEpisodesBySeries(
      {
        新剧A: { series: "新剧A", series_bible: "世界观 A" },
        旧剧B: { series: "旧剧B", series_bible: "世界观 B" },
      },
      {
        "旧剧B #2": { series: "旧剧B", episode_no: "2" },
        "旧剧B #1": { series: "旧剧B", episode_no: "1" },
        "历史剧C #1": { series: "历史剧C", episode_no: "1" },
      },
    );
    expect(groups.map(g => g.series)).toEqual(["新剧A", "旧剧B", "历史剧C"]);
    expect(groups[0].episodes).toEqual([]);
    expect(nextEpisodeNumber(groups[0].episodes)).toBe("1");
    expect(groups[1].episodes.map(e => e.episodeNo)).toEqual(["1", "2"]);
    expect(nextEpisodeNumber(groups[1].episodes)).toBe("3");
    expect(groups[2].episodes.map(e => e.episodeNo)).toEqual(["1"]);
  });
});
