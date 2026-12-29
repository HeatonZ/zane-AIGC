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
                mode: "storyboard_frame",
                frameCount: 1,
                visualVerified: false,
              },
              message: "已完成 1 张分镜出图",
            },
          },
        },
      },
      childRuns: [{ runId: "r-img-1", sceneId: "image_generation", status: "completed" }],
    });

    expect(view.title).toBe("深夜茶馆怪谈 · 第1篇 · f02 · 分镜出图");
    expect(view.subtitle).toContain("中式怪谈水墨");
    expect(view.subtitle).toContain("1 个子场景运行");
    expect(view.badges.some((b) => b.label === "分镜出图")).toBe(true);
    expect(view.badges.some((b) => b.label === "待看片验收" && b.tone === "warn")).toBe(true);
    expect(view.summaryFields.some((f) => f.label === "系列" && f.value === "深夜茶馆怪谈")).toBe(true);
    expect(view.sections.some((s) => s.title === "分镜画面描述")).toBe(true);
    expect(view.sections.some((s) => s.title === "执行回执摘要")).toBe(true);
  });

  test("projects generate_cover run with cover stage, ratio and cover URL", () => {
    const view = presentStoryAdminRun({
      run: {
        packageRunId: "pr-story-cover-1",
        packageId: "story_video",
        status: "completed",
        snapshot: {
          inputs: {
            action: "generate_cover",
            series: "深夜茶馆怪谈",
            episode_no: "1",
            cover_ratio: "3:4 (Portrait Standard)",
            cover_prompt: "雾夜茶馆青瓷碗特写",
          },
          result: {
            outputs: {
              takeId: "cover-01",
              cover: "/api/v1/self/runs/r-cover/outputs/cover.png",
              ratio: "3:4 (Portrait Standard)",
              receipt: {
                mode: "story_cover",
                visualVerified: false,
              },
              message: "已完成封面出图",
            },
          },
        },
      },
      childRuns: [{ runId: "r-cover", sceneId: "image_generation", status: "completed" }],
    });

    expect(view.title).toBe("深夜茶馆怪谈 · 第1篇 · 封面出图");
    expect(view.subtitle).toContain("封面制作");
    expect(view.badges.some((b) => b.label === "封面出图")).toBe(true);
    expect(view.summaryFields.some((f) => f.label === "画幅" && f.value === "3:4 (Portrait Standard)")).toBe(true);
    expect(view.sections.some((s) => s.title === "封面画面描述")).toBe(true);
    expect(view.sections.some((s) => s.title === "执行回执摘要")).toBe(true);
  });

  test("projects v3.5 writing actions with Chinese labels and 文案与设定 stage", () => {
    for (const [action, label] of [
      ["ideate_topics", "爆款选题"],
      ["write_story", "内置编剧"],
      ["adapt_source", "长文改编"],
      ["review_story", "剧情逻辑审稿"],
    ]) {
      const view = presentStoryAdminRun({
        run: {
          packageRunId: `pr-${action}`,
          packageId: "story_video",
          status: "completed",
          snapshot: {
            inputs: { action, series: "测试系列", episode_no: "1" },
            result: { outputs: { action, message: "ok" } },
          },
        },
      });
      expect(view.title).toContain(label);
      expect(view.subtitle).toContain("文案与设定");
      expect(view.badges.some((b) => b.label === label)).toBe(true);
    }
  });

  test("projects logicReview summary and detected defects in story audit section", () => {
    const view = presentStoryAdminRun({
      run: {
        packageRunId: "pr-review-detail",
        packageId: "story_video",
        status: "completed",
        snapshot: {
          inputs: { action: "review_story", series: "电瓶·巷口修车铺", episode_no: "1" },
          result: {
            outputs: {
              action: "review_story",
              logicReview: {
                skipped: false,
                passed: false,
                score: 38,
                blockerCount: 2,
                majorCount: 1,
                summary: "纯水泥不能通电且赌注未兑现",
                defects: [
                  { severity: "blocker", category: "physics_or_common_sense", detail: "纯水泥无法通电驱动" },
                  { severity: "blocker", category: "promise_payoff_mismatch", detail: "前赌十倍赔后只退原价" },
                ],
              },
              message: "审稿未通过",
            },
          },
        },
      },
    });
    const auditSec = view.sections.find((s) => s.title === "故事卖点与叙事质检");
    expect(auditSec).toBeTruthy();
    expect(auditSec.items.some((it) => it.label === "逻辑审稿" && it.value.includes("未通过"))).toBe(true);
    expect(auditSec.items.some((it) => it.label === "检出缺陷" && it.value.includes("纯水泥无法通电驱动"))).toBe(true);
  });
});
