import { describe, expect, test } from "bun:test";
import { evaluateStoryCraft } from "../lib/narrative.mjs";

describe("story_video v3.9.0 — engineering-only oral-delivery audit (no creative-writing policing)", () => {
  test("never emits WEAK_HOOK, LOW_CONCRETE_DETAIL, AI_CLICHE_DETECTED or MISSING_STORY_BRIEF on any prose style", () => {
    const proseSamples = [
      "大家你看看我，我看看你，谁也没先开口。",
      "深秋细雨蒙蒙的江南老街上，老修表匠点亮暖黄的灯光，静静修表，岁月静好。",
      "大伙儿一块儿坐着闲聊，谁也不肯先表态。",
    ];
    for (const story of proseSamples) {
      const audit = evaluateStoryCraft({ story, storyTrack: "modern_fable" });
      expect(audit.passed).toBe(true);
      const codes = audit.issues.map((it) => it.code);
      expect(codes).not.toContain("WEAK_HOOK");
      expect(codes).not.toContain("LOW_CONCRETE_DETAIL");
      expect(codes).not.toContain("AI_CLICHE_DETECTED");
      expect(codes).not.toContain("MISSING_STORY_BRIEF");
      expect(codes).not.toContain("SOFT_SCENIC_OPENER");
    }
  });

  test("flags empty story as blocking error while keeping pacing/TTS issues non-blocking warnings", () => {
    const empty = evaluateStoryCraft({ story: "   " });
    expect(empty.passed).toBe(false);
    expect(empty.issues.map((it) => it.code)).toContain("EMPTY_STORY");

    const scriptColon = evaluateStoryCraft({
      story: "陈叔：「今天不签字？」\n儿媳：「不签！」\n老周没说话。",
      frameCount: 3,
    });
    expect(scriptColon.passed).toBe(true);
    const colonIssue = scriptColon.issues.find((it) => it.code === "SCRIPT_COLON_DIALOGUE");
    expect(colonIssue).toBeTruthy();
    expect(colonIssue.severity).toBe("warn");
  });
});
