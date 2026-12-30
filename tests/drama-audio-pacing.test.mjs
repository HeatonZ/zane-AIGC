import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { toCompactAssetRef } from "../scene-packages/drama_studio/lib/state_assets.mjs";
import { dialogueVoiceBindings, recommendedSecondsForAudio } from "../scene-packages/drama_studio/lib/segment_audio.mjs";
import { deriveAutoOverlaysFromEpisode } from "../scene-packages/drama_studio/lib/format_standards.mjs";
import { readFileSync } from "node:fs";

describe("drama_studio audio & pacing upgrades", () => {
  test("recommendedSecondsForAudio accounts for leadInSec pre-roll", () => {
    const r = recommendedSecondsForAudio(2.5, { padSec: 0.35, leadInSec: 0.25 });
    assert.equal(r.requiredSeconds, 3.1);
    assert.ok(r.frameDurationSec >= 3.1);
  });

  test("deriveAutoOverlaysFromEpisode offsets subtitle start by leadInSec", () => {
    const overlays = deriveAutoOverlaysFromEpisode(
      {
        segments: {
          s01: {
            dialogue_entries: [{ speaker: "阿棠", line: "把手放上去。", mode: "dialogue" }],
            voice_lines: [{ durationSec: 1.9 }],
            voice_lead_in_sec: 0.25,
          },
        },
      },
      ["s01"],
      [{ durationSec: 2.5 }],
      { subtitleStyle: { speakerPrefix: false } },
    );
    assert.equal(overlays[0].startSec, 0.25);
    assert.equal(overlays[0].endSec, 2.15);
    assert.equal(overlays[0].leadInSec, 0.25);
  });

  test("toCompactAssetRef preserves and clears voiceSampleText", () => {
    const withSample = toCompactAssetRef(
      { assetId: "char1", assetName: "阿棠" },
      "阿棠",
      { field: "character_assets", seriesName: "测试", voiceSampleText: "把手放上去，报名字。这件事没有回头路。" },
    );
    assert.equal(withSample.voiceSampleText, "把手放上去，报名字。这件事没有回头路。");

    const preserved = toCompactAssetRef(withSample, "阿棠", { field: "character_assets", seriesName: "测试" });
    assert.equal(preserved.voiceSampleText, "把手放上去，报名字。这件事没有回头路。");

    const cleared = toCompactAssetRef(withSample, "阿棠", { voiceSampleText: "" });
    assert.equal("voiceSampleText" in cleared, false);
  });

  test("dialogueVoiceBindings propagates referenceText from character voice entry", () => {
    const bindings = dialogueVoiceBindings(
      [{ speaker: "阿棠", line: "把手放上去。" }],
      [{ name: "阿棠", ref: { assetId: "v1", voiceSampleText: "参考台词超过二十四个字用于克隆对齐。" } }],
    );
    assert.equal(bindings[0].mode, "voice_clone");
    assert.equal(bindings[0].referenceText, "参考台词超过二十四个字用于克隆对齐。");
  });

  test("deriveAutoOverlaysFromEpisode tags segment and autoSegmentSubtitle", () => {
    const overlays = deriveAutoOverlaysFromEpisode(
      {
        segments: {
          s01: {
            dialogue_entries: [{ speaker: "阿棠", line: "把手放上去。", mode: "dialogue" }],
            voice_lines: [{ durationSec: 1.9 }],
          },
          s03: {
            dialogue_entries: [{ speaker: "阿棠", line: "那道疤是我留的。", mode: "inner_monologue" }],
            voice_lines: [{ durationSec: 2.2 }],
          },
        },
      },
      ["s01", "s03"],
      [{ durationSec: 2.1 }, { durationSec: 2.4 }],
      { subtitleStyle: { speakerPrefix: false } },
    );
    assert.equal(overlays.length, 2);
    assert.equal(overlays[0].segment, "s01");
    assert.equal(overlays[0].autoSegmentSubtitle, true);
    assert.equal(overlays[1].segment, "s03");
    assert.equal(overlays[1].type, "inner_monologue");
    assert.equal(overlays[1].autoSegmentSubtitle, true);
  });

  test("assets.mjs builds rich >=24-char sample lines and voice_batch forwards reference_text", () => {
    const assetsSrc = readFileSync("scene-packages/drama_studio/lib/actions/assets.mjs", "utf8");
    assert.match(assetsSrc, /const continuation = "这件事没有回头路，现在轮到你把话说清楚。"/);
    assert.match(assetsSrc, /voiceSampleText:\s*plan\.text/);

    const vbSrc = readFileSync("scene-packages/drama_studio/lib/actions/voice_batch.mjs", "utf8");
    assert.match(vbSrc, /reference_text:\s*referenceText/);
    assert.match(vbSrc, /inputValues\?\.reference_text \?\? null/);
    assert.match(vbSrc, /instruct:\s*actingInstruct/);
    assert.match(vbSrc, /inputValues\?\.instruct \?\? null/);
    assert.match(vbSrc, /rec\.voice_speech_end_sec\s*=\s*data\.voice_speech_end_sec/);

    const saSrc = readFileSync("scene-packages/drama_studio/lib/segment_audio.mjs", "utf8");
    assert.match(saSrc, /instruct:\s*actingInstruct/);

    const asmSrc = readFileSync("scene-packages/drama_studio/lib/actions/assemble.mjs", "utf8");
    assert.match(asmSrc, /autoTrimSpeechTail/);
    assert.match(asmSrc, /isPureInnerMonologueSegment\(seg\)\s*\?\s*0\.15\s*:\s*0/);
    assert.match(asmSrc, /item\.tail_pad_sec \?\? item\.tailPadSec/);
    assert.match(asmSrc, /isLastClip \? Math\.max\(voiceTailPadSec, 0\.65\) : voiceTailPadSec/);
    assert.match(asmSrc, /roomTone/);
    assert.match(asmSrc, /quiet_room/);
  });
});
