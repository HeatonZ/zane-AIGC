import { expect, test } from "bun:test";
import { h3NoneParameterCode, parameterCodeFixture } from "../examples/scenes/h3-none-publication.mjs";

test("publication fixture executes parameter builder with none and exact frame grid", () => {
  const evaluate = new Function("inputs", parameterCodeFixture);
  for (const time of [3, 5, 10, 30]) {
    const result = evaluate({ prompt: "桌上木块的无声近景", time, ratio: "16:9", mp: .4 });
    expect(result.audio).toBe("none");
    expect(result.frames).toBe(5 + Math.ceil((Math.ceil(time * 24) - 5) / 17) * 17);
    expect(JSON.parse(result.request).total_seconds).toBe(time);
  }
  expect(() => evaluate({ prompt: "test", time: 3, ratio: "16:9", mp: .4, audio_references: ["voice.wav"] })).toThrow("H3_NATIVE_AUDIO_FORBIDDEN");
});

test("publication fixture refuses parameter source drift", () => {
  expect(() => h3NoneParameterCode("return {};")).toThrow("UNRECOGNIZED_PARAMETERS");
});
