import { describe, expect, test } from "bun:test";
import { runBoundScene } from "../lib/sdk.mjs";

describe("story_video sdk runBoundScene error.code propagation", () => {
  test("attaches finished.errorCode to thrown Error.code and keeps cause text", async () => {
    const cause = "媒体验证失败 message: 第3张参考图模糊且人物崩坏";
    const mockFw = {
      scenes: {
        list: () => [{ key: "image" }],
        run: async () => ({
          runId: "child-fail-1",
          status: "failed",
          error: cause,
          errorCode: "TELA_MEDIA_UNVERIFIED",
          outputs: [],
        }),
      },
    };

    let caught = null;
    try {
      await runBoundScene(mockFw, { scene: "image", inputValues: { prompt: "x" }, title: "t" });
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(Error);
    expect(caught.code).toBe("TELA_MEDIA_UNVERIFIED");
    expect(caught.message).toContain("image");
    expect(caught.message).toContain("第3张参考图模糊且人物崩坏");
    expect(caught.message).toContain("message:");
  });

  test("leaves code unset when errorCode missing (legacy child scene) and preserves message", async () => {
    const mockFw = {
      scenes: {
        list: () => [{ key: "story_writer" }],
        run: async () => ({
          runId: "child-fail-2",
          status: "failed",
          error: "门禁未过：缺少第2段",
          outputs: [],
        }),
      },
    };

    let caught = null;
    try {
      await runBoundScene(mockFw, { scene: "story_writer", inputValues: {} });
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(Error);
    expect("code" in caught).toBe(false);
    expect(caught.message).toContain("门禁未过：缺少第2段");
  });

  test("completed run still returns outputs unchanged", async () => {
    const mockFw = {
      scenes: {
        list: () => [{ key: "image" }],
        run: async () => ({
          runId: "ok-1",
          status: "completed",
          outputs: [{ key: "images", type: "image_list", value: ["/media/a.png"] }],
        }),
      },
    };
    const res = await runBoundScene(mockFw, { scene: "image", inputValues: {}, expectType: "image_list" });
    expect(res.runId).toBe("ok-1");
    expect(res.media).toEqual(["/media/a.png"]);
    expect(res.get("images")).toEqual(["/media/a.png"]);
  });
});
