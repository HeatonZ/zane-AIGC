import assert from "node:assert/strict";
import test from "node:test";
import { presentDramaAdminRun } from "../lib/adminRuns.mjs";

test("drama_studio 自注册投影函数正确生成标题、标签与回执摘要", () => {
  const view = presentDramaAdminRun({
    run: {
      packageRunId: "pr-drama-1",
      packageId: "drama_studio",
      status: "completed",
      snapshot: {
        inputs: {
          action: "run_segment",
          series: "九霄剑尊",
          episode_no: "1",
          segment: "s02",
          ratio: "9:16 (Portrait Widescreen)",
          mp: "0.98",
          brief: "主角拔剑劈开雷云",
        },
        result: {
          episodeId: "ep-1",
          takeId: "take-02",
          receipt: {
            mode: "video_i2v",
            targetSeconds: 12,
            fileCount: 3,
            visualVerified: false,
          },
        },
      },
    },
    childRuns: [{ runId: "r-1", sceneId: "video", status: "completed" }],
  });
  assert.equal(view.title, "九霄剑尊 · 第1集 · s02 · 分段出片");
  assert.match(view.subtitle, /1 个子场景运行/);
  assert.ok(view.badges.some((b) => b.label === "分段出片"));
  assert.ok(view.badges.some((b) => b.label === "待看片验收" && b.tone === "warn"));
  assert.ok(view.summaryFields.some((f) => f.label === "剧名" && f.value === "九霄剑尊"));
  assert.ok(view.sections.some((s) => s.title === "本段拍摄简报" && s.kind === "text"));
  assert.ok(view.sections.some((s) => s.title === "执行回执摘要" && s.kind === "kv"));
});

test("已下线的创作入口仍按历史动作标签展示老 run", () => {
  const historical = [
    ["ideate_topics", "爆款选题"],
    ["create_story", "故事创作"],
    ["adapt_long_text", "长文改编"],
    ["design_short_video", "节奏润色（可选）"],
  ];
  for (const [action, label] of historical) {
    const view = presentDramaAdminRun({
      run: {
        packageRunId: `old-${action}`,
        packageId: "drama_studio",
        status: "completed",
        snapshot: { inputs: { action, series: "历史剧" } },
      },
    });
    assert.ok(view.badges.some((badge) => badge.label === label));
    assert.ok(view.summaryFields.some((field) => field.label === "动作" && field.value === `${label} (${action})`));
  }
});
