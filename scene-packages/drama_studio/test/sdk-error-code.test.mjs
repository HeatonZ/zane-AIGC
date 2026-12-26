import { describe, expect, test } from "bun:test";
import { runBoundScene } from "../lib/sdk.mjs";

describe("drama_studio sdk runBoundScene error.code propagation", () => {
  test("attaches finished.errorCode to thrown Error.code and keeps cause text", async () => {
    const cause = "生图失败 message: 参考图尺寸不符合要求 code_detail=SIZE_MISMATCH";
    const mockFw = {
      scenes: {
        list: () => [{ key: "image" }],
        run: async () => ({
          runId: "ds-child-fail-1",
          status: "failed",
          error: cause,
          errorCode: "IMAGE_INPUT_INVALID",
          outputs: [],
        }),
      },
    };

    let caught = null;
    try {
      await runBoundScene(mockFw, { scene: "image", inputValues: { prompt: "x" } });
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(Error);
    expect(caught.code).toBe("IMAGE_INPUT_INVALID");
    expect(caught.message).toContain("image");
    expect(caught.message).toContain("参考图尺寸不符合要求 code_detail=SIZE_MISMATCH");
  });

  test("leaves code unset when errorCode missing and preserves status fallback", async () => {
    const mockFw = {
      scenes: {
        run: async () => ({
          runId: "ds-child-fail-2",
          status: "cancelled",
          error: null,
          outputs: [],
        }),
      },
    };

    let caught = null;
    try {
      await runBoundScene(mockFw, { scene: "video", inputValues: {} });
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(Error);
    expect("code" in caught).toBe(false);
    expect(caught.message).toBe("工作台场景「video」执行失败：cancelled");
  });

  test("completed run still returns outputs and extracted texts unchanged", async () => {
    const mockFw = {
      scenes: {
        run: async () => ({
          runId: "ds-ok-1",
          status: "completed",
          outputs: [{ key: "story", type: "text", value: "正文内容" }],
        }),
      },
    };
    const res = await runBoundScene(mockFw, { scene: "writer", inputValues: {} });
    expect(res.runId).toBe("ds-ok-1");
    expect(res.texts).toEqual([{ key: "story", text: "正文内容" }]);
    expect(res.get("story")).toBe("正文内容");
  });
});
