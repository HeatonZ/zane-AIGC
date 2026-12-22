import { describe, expect, test } from "bun:test";
import { presentStoryAdminRun } from "../lib/adminRuns.mjs";

describe("story_video adminRuns projection", () => {
  test("projects multi-stage produce_frame run with badges and receipt", () => {
    const view = presentStoryAdminRun({
      run: {
        packageRunId: "pr-story-1",
        packageId: "story_video",
        status: "completed",
        snapshot: {
          inputs: {
            action: "produce_frame",
            series: "深夜茶馆怪谈",
            episode_no: "1",
            frame_id: "f02",
            style_preset: "中式怪谈水墨",
            ratio: "9:16 (Portrait Widescreen)",
            frame_prompt: "掌柜低头看向石阶上的青瓷碗",
          },
          result: {
            outputs: {
              takeId: "take-02",
              receipt: {
                mode: "still_frame",
                frameCount: 1,
                visualVerified: false,
              },
              message: "已完成 1 张静帧出图",
            },
          },
        },
      },
      childRuns: [{ runId: "r-img-1", sceneId: "image_generation", status: "completed" }],
    });

    expect(view.title).toBe("深夜茶馆怪谈 · 第1篇 · f02 · 静帧出图");
    expect(view.subtitle).toContain("中式怪谈水墨");
    expect(view.subtitle).toContain("1 个子场景运行");
    expect(view.badges.some((b) => b.label === "静帧出图")).toBe(true);
    expect(view.badges.some((b) => b.label === "待看片验收" && b.tone === "warn")).toBe(true);
    expect(view.summaryFields.some((f) => f.label === "系列" && f.value === "深夜茶馆怪谈")).toBe(true);
    expect(view.sections.some((s) => s.title === "静帧画面描述")).toBe(true);
    expect(view.sections.some((s) => s.title === "执行回执摘要")).toBe(true);
  });
});
