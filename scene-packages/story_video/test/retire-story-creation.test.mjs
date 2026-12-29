import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import path from "node:path";
import createPackage from "../index.mjs";

const RETIRED_ACTIONS = ["ideate_topics", "write_story", "adapt_source"];
const RETIRED_MESSAGE = "该能力已停用：剧情由调用方传入（create_story 的 story 参数），故事工坊只负责角色资产、出图、配音与合片。";
const STORY_REQUIRED_MESSAGE = "create_story 需要调用方传入 story（逐句旁白），工坊不再代写剧情。";
const AUTO_REVIEW_WARNING = "auto_story_review 已停用：语义审稿请显式调用 review_story。";

const STRONG_STORY = [
  "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
  "“今天不签字，以后生病别指望我花一分钱！”儿子把合同拍在桌上。",
  "亲戚们正要劝和，谁知儿媳突然冷笑，甩出一张二十万的所谓赡养账单。",
  "她逼着老周按手印，声称老周早年欠他们夫妻的装修钱还没还清。",
  "满桌人倒吸凉气，以为老周被逼到死角，却没想到老周反而笑了。",
  "“账单真巧，我也带了一本。”老周从布袋里掏出三张银行转账回执。",
  "原来三年前买房的首付三十万，全是老周偷偷垫的，还附着亲笔欠条。",
  "儿子脸色大变伸手要抢，话音刚落，门外走进来两位公证处工作人员。",
  "当众宣读公证遗嘱那一刻，儿子哑口无言，儿媳呆立原地脸涨得通红。",
  "满屋亲戚瞬间改口鼓掌，嚣张的小两口灰溜溜赔礼道歉搬出了老宅。",
  "老周端起茶杯立下规矩：养老靠手里有底牌，绝不拿晚年去赌良心。",
].join("\n");

const STRONG_BRIEF = {
  story_track: "silver_wisdom",
  hook_line: "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
  twist_or_insight: "老周亮出三十万垫资欠条和公证遗嘱，彻底揭穿儿子儿媳的算计。",
  payoff_line: "儿子当众傻眼哑口无言，小两口灰溜溜赔礼搬出老宅。",
  takeaway: "晚年体面靠手里有底牌，绝不拿养老去赌良心。",
};

function createMockFramework() {
  const sceneCalls = [];
  const storeMap = new Map();
  let seq = 0;

  return {
    sceneCalls,
    storeMap,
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
      list: () => [
        { key: "image" },
        { key: "music" },
        { key: "tts" },
        { key: "story_review" },
      ],
      async run({ scene, inputValues, title }) {
        seq += 1;
        const runId = `run-${scene}-${seq}`;
        sceneCalls.push({ scene, inputValues, title, runId });
        if (scene === "image") {
          return {
            runId,
            status: "completed",
            outputs: [
              { key: "result", type: "image_list", value: [`/api/v1/self/runs/${runId}/media/out-${seq}.png`] },
            ],
          };
        }
        if (scene === "story_review") {
          return {
            runId,
            status: "completed",
            outputs: [
              {
                key: "review",
                type: "json",
                value: { review: { passed: true, score: 92, summary: "逻辑自洽", defects: [] } },
              },
            ],
          };
        }
        throw new Error(`unexpected scene ${scene}`);
      },
    },
  };
}

async function captureRejection(promise) {
  try {
    await promise;
    return null;
  } catch (err) {
    return err;
  }
}

describe("story_video v3.8.0 — retired built-in story creation", () => {
  test("ideate_topics / write_story / adapt_source reject with STORY_CREATION_RETIRED without running child scenes", async () => {
    for (const action of RETIRED_ACTIONS) {
      const fw = createMockFramework();
      const pkg = createPackage(fw);
      const err = await captureRejection(pkg.run({
        action,
        inputs: { series: "停用动作测试", episode_no: "1", idea: "测试选题", source_text: "原始长文" },
      }));
      expect(err, action).toBeInstanceOf(Error);
      expect(err.code, action).toBe("STORY_CREATION_RETIRED");
      expect(err.message, action).toBe(RETIRED_MESSAGE);
      expect(fw.sceneCalls, action).toHaveLength(0);
    }
  });

  test("create_story requires a non-blank caller-supplied story", async () => {
    for (const story of [undefined, "", "   \n\t "]) {
      const fw = createMockFramework();
      const pkg = createPackage(fw);
      const inputs = { series: "必填校验", episode_no: "1" };
      if (story !== undefined) inputs.story = story;
      const err = await captureRejection(pkg.run({ action: "create_story", inputs }));
      expect(err).toBeInstanceOf(Error);
      expect(err.code).toBe("STORY_REQUIRED");
      expect(err.message).toBe(STORY_REQUIRED_MESSAGE);
      expect(fw.sceneCalls).toHaveLength(0);
      expect(fw.storeMap.size).toBe(0);
    }
  });

  test("create_story with only series + story + image_prompts succeeds, warns on failed narrative audit, and reports packageVersion", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const res = await pkg.run({
      action: "create_story",
      inputs: {
        series: "外部剧情测试",
        episode_no: "1",
        story: "深秋细雨蒙蒙的江南老街上，老修表匠点亮暖黄的灯光，静静修表，岁月静好。",
        image_prompts: "雨夜江南老街修表铺全景\n老修表匠坐在暖黄灯下修表",
      },
    });
    expect(res.outputs.action).toBe("create_story");
    expect(res.outputs.storyId).toBeTruthy();
    expect(res.outputs.lineCount).toBeGreaterThan(0);
    expect(res.outputs.frameCount).toBeGreaterThan(0);
    expect(res.outputs.narrativeAudit).toBeTruthy();
    expect(res.outputs.narrativeAudit.passed).toBe(false);
    expect(Array.isArray(res.outputs.warnings)).toBe(true);
    expect(res.outputs.warnings.some((w) => w.includes("叙事质检未通过") && /\d+ 条改进建议/.test(w))).toBe(true);
    const manifest = JSON.parse(fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"));
    expect(res.outputs.packageVersion).toBe(manifest.zaneScenePackage.version);
    expect(res.outputs.packageVersion).toBe("3.8.2");
    expect(fw.sceneCalls).toHaveLength(0);
  });

  test("update_story with only image_prompts succeeds and preserves existing takes", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    await pkg.run({
      action: "create_story",
      inputs: {
        series: "更新保留选片",
        episode_no: "1",
        story: "第一句故事。第二句故事。",
        image_prompts: "画面一\n画面二",
      },
    });
    await pkg.run({
      action: "produce_frame",
      inputs: { series: "更新保留选片", episode_no: "1", frame_id: "f01" },
    });

    const res = await pkg.run({
      action: "update_story",
      inputs: { series: "更新保留选片", episode_no: "1", image_prompts: "更新后的甲镜头\n更新后的乙镜头" },
    });
    expect(res.outputs.action).toBe("update_story");
    expect(Array.isArray(res.outputs.warnings)).toBe(true);

    const { storyStoreKey } = await import("../lib/state.mjs");
    const doc = fw.storeMap.get(storyStoreKey("更新保留选片", "1")).value;
    expect(doc.frames).toHaveLength(2);
    expect(doc.frames[0].prompt).toContain("更新后的甲镜头");
    expect(doc.frames[1].prompt).toContain("更新后的乙镜头");
    expect(doc.frames[0].takes).toHaveLength(1);
    expect(doc.frames[0].takes[0].takeId).toBe("take-01");
    expect(doc.frames[0].selectedTakeId).not.toBeNull();
  });

  test("auto_story_review=true warns and never creates a story_review child run", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const created = await pkg.run({
      action: "create_story",
      inputs: {
        series: "自动审稿停用",
        episode_no: "1",
        story: STRONG_STORY,
        ...STRONG_BRIEF,
        auto_story_review: true,
      },
    });
    expect(fw.sceneCalls).toHaveLength(0);
    expect(created.outputs.warnings).toContain(AUTO_REVIEW_WARNING);

    const updated = await pkg.run({
      action: "update_story",
      inputs: {
        series: "自动审稿停用",
        episode_no: "1",
        auto_story_review: true,
        image_prompts: "画面一\n画面二",
      },
    });
    expect(fw.sceneCalls).toHaveLength(0);
    expect(updated.outputs.warnings).toContain(AUTO_REVIEW_WARNING);
  });

  test("review_story still invokes story_review exactly once", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    await pkg.run({
      action: "create_story",
      inputs: {
        series: "显式复审",
        episode_no: "1",
        story: STRONG_STORY,
        ...STRONG_BRIEF,
      },
    });
    expect(fw.sceneCalls).toHaveLength(0);

    const res = await pkg.run({
      action: "review_story",
      inputs: { series: "显式复审", episode_no: "1" },
    });
    expect(res.outputs.action).toBe("review_story");
    expect(fw.sceneCalls.filter((c) => c.scene === "story_review")).toHaveLength(1);
  });

  test("v3.8.2 manifest keeps retired MCP actions routable for admission and marks them for tools/list omission", () => {
    const pkgJson = JSON.parse(fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"));
    const spec = pkgJson.zaneScenePackage;
    expect(spec.version).toBe("3.8.2");
    for (const text of [spec.summary, spec.description]) {
      expect(text).not.toMatch(/内置编剧|topic_ideation|story_creation|long_text_adaptation|story_logic_review/);
    }
    expect(spec.summary).toContain("已停用");
    expect(spec.mcp.description).toContain("已停用");
    expect(spec.mcp.description).toContain("调用方传入");
    expect(spec.mcp.description).not.toContain("内置编剧");

    const actionOptions = spec.inputs.find((i) => i.key === "action").options;
    for (const action of RETIRED_ACTIONS) {
      expect(actionOptions).toContain(action);
      const entry = spec.mcp.actions.find((a) => a.action === action);
      expect(entry, action).toBeTruthy();
      expect(entry.retired, action).toBe(true);
      expect(entry.description.startsWith("【已停用】"), action).toBe(true);
      expect(entry.billable, action).toBe(false);
    }
    expect(spec.mcp.actions.find((a) => a.action === "review_story").billable).toBe(true);
    const executorKeys = spec.executors.map((e) => e.key);
    for (const key of ["story_review", "image", "music", "tts"]) {
      expect(executorKeys).toContain(key);
    }
    for (const removed of ["topic", "story_writer", "adapt"]) {
      expect(executorKeys).not.toContain(removed);
    }
  });
});
