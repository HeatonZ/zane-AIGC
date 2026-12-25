import { describe, expect, test } from "bun:test";
import { isValidElement, type ComponentProps, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { episodeActionIdentity, groupEpisodesBySeries, latestPackageState, nextEpisodeNumber, withEpisodeIdentity } from "../lib/multiTurnLayout";
import { episodeStageBlockReason, MultiTurnWorkspace, readStatePath, segmentScopeValues } from "./MultiTurnWorkspace";

type WorkspaceProps = ComponentProps<typeof MultiTurnWorkspace>;
type SegmentFixture = NonNullable<WorkspaceProps["episodes"][string]["segments"]>[string];
type ButtonProps = { children?: ReactNode; onClick?: () => void };

const firstTake = { takeId: "fixture-take-1", status: "completed", packageRunId: "fixture-own-run" };
const secondTake = { takeId: "fixture-take-2", status: "completed", packageRunId: "fixture-own-other-run" };
const ignore = () => {};

function workspaceForSegment(segment: SegmentFixture, onSelectTake?: WorkspaceProps["onSelectTake"]) {
  return MultiTurnWorkspace({
    title: "样例工作台", episodes: { fixture: { segments: { s01: segment } } },
    selectedEpisode: "fixture", selectedSegment: "s01", creating: false, createGroups: [],
    inherited: [], busy: false, segmentStatus: segment.status, onSelectTake,
    onCreate: ignore, onCancelCreate: ignore, onNewEpisode: ignore,
    onSelectEpisode: ignore, onSelectSegment: ignore, onNewSegment: ignore, onSubmit: ignore,
  });
}

function findTextButton(node: ReactNode, label: string): ReactElement<ButtonProps> | undefined {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findTextButton(child, label);
      if (found) return found;
    }
  }
  if (!isValidElement<ButtonProps>(node)) return undefined;
  if (node.type === "button" && node.props.children === label) return node;
  return findTextButton(node.props.children, label);
}

describe("分段候选历史", () => {
  test("首条候选尚未采用也能进既有只读查看，不设为当前", () => {
    const actions: Array<[string, boolean]> = [];
    const segment = { status: "pending", activeTakeId: null, takes: [firstTake] };
    const page = workspaceForSegment(segment, (takeId, setCurrent) => { actions.push([takeId, setCurrent]); });
    const html = renderToStaticMarkup(page);
    expect(html).toContain('aria-label="历史版本"');
    expect(html).toContain("第 1 版");
    expect(html).not.toContain("当前采用");
    expect(html).toContain("待出片");
    expect(actions).toEqual([]);
    const view = findTextButton(page, "查看");
    expect(typeof view?.props.onClick).toBe("function");
    view?.props.onClick?.();
    expect(actions).toEqual([[firstTake.takeId, false]]);
    expect(segment.activeTakeId).toBeNull();
  });

  test("没有版本、唯一有效已采用版本和多版本沿用原展示", () => {
    const render = (segment: SegmentFixture) => renderToStaticMarkup(workspaceForSegment(segment));
    expect(render({ status: "pending", takes: [] })).not.toContain('aria-label="历史版本"');
    expect(render({ status: "completed", activeTakeId: firstTake.takeId, takes: [firstTake] })).not.toContain('aria-label="历史版本"');
    const history = render({ status: "completed", activeTakeId: firstTake.takeId, takes: [firstTake, secondTake] });
    expect(history).toContain('aria-label="历史版本"');
    expect(history).toContain("当前采用");
    expect(history).toContain("第 2 版");
  });

  test("失效采用标识不会遮住唯一候选，也不会标出当前采用", () => {
    const html = renderToStaticMarkup(workspaceForSegment({ status: "pending", activeTakeId: "missing-take", takes: [firstTake] }));
    expect(html).toContain('aria-label="历史版本"');
    expect(html).not.toContain("当前采用");
  });
});

describe("MultiTurnWorkspace helpers", () => {
  test("ledger revisions can only advance within the same key", () => {
    const stage = { key: "episode-state", revision: 7, value: { episodes: ["A #1"] } };
    const delayed = { key: "episode-state", revision: 6, value: { episodes: [] } };
    expect(latestPackageState(null, stage)).toBe(stage);
    expect(latestPackageState(stage, delayed)).toBe(stage);
    expect(latestPackageState(delayed, stage)).toBe(stage);
    const newlyOpenedLedger = { ...delayed, key: "another-ledger" };
    expect(latestPackageState(stage, newlyOpenedLedger)).toBe(newlyOpenedLedger);
  });
  test("automatic assembly needs all usable registered clips, explicit clip mode keeps the original gate", () => {
    const whole = { action: "assemble_episode", label: "整集合片", scope: "episode" as const, requiresCompletedSegment: true, inputFields: ["auto_subtitles"] };
    const done = { status: "completed", sceneRunId: "fixture-run" };
    const draft = { status: "draft" };
    expect(episodeStageBlockReason(whole, [])).toContain("先出片");
    expect(episodeStageBlockReason(whole, [done, draft, draft, draft])).toContain("1/4");
    expect(episodeStageBlockReason(whole, [done, { status: "completed" }])).toContain("1/2");
    expect(episodeStageBlockReason(whole, [done, done, done, done])).toBeUndefined();
    expect(episodeStageBlockReason({ ...whole, inputFields: ["clips"] }, [done, draft])).toBeUndefined();
    expect(episodeStageBlockReason({ ...whole, inputFields: ["auto_subtitles", "allow_partial"] }, [])).toContain("先出片");
    expect(episodeStageBlockReason({ ...whole, inputFields: ["auto_subtitles", "allow_partial"] }, [done, draft])).toBeUndefined();
    expect(episodeStageBlockReason({ ...whole, inputFields: ["auto_subtitles", "allow_partial"] }, [draft, draft])).toContain("至少 1 段");
  });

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
