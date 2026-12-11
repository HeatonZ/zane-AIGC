import assert from "node:assert/strict";
import { test } from "node:test";
import {
  parseVideoPostprocDeclaration,
  parseVideoPostprocPlan,
  VIDEO_POSTPROC_CONTRACT,
  videoPostprocReadinessSchema,
  videoPostprocSettingsUpdateSchema,
} from "./videoPostprocContracts.js";

function errorCode(run: () => unknown) {
  try {
    run();
  } catch (error) {
    return (error as { code?: string }).code;
  }
  return undefined;
}

test("video postprocess declaration is exact and versioned", () => {
  assert.deepEqual(parseVideoPostprocDeclaration({ type: "video_postprocess", version: 1 }), { type: "video_postprocess", version: 1 });
  assert.deepEqual(parseVideoPostprocDeclaration({ type: "video_postprocess", version: 2 }), { type: "video_postprocess", version: 2 });
  for (const value of [undefined, null, {}, { type: "video_postprocess" }, { type: "video_postprocess", version: 3 }, { type: "video_postprocess", version: 1, extra: true }]) {
    assert.equal(errorCode(() => parseVideoPostprocDeclaration(value)), "INVALID_CODE_CONFIG");
  }
});

test("video postprocess plan normalizes defaults and fixed source", () => {
  assert.deepEqual(
    parseVideoPostprocPlan({
      schemaVersion: 1,
      operation: "video_postprocess",
      source: "video",
      targetFps: 30,
    }),
    {
      schemaVersion: 1,
      operation: "video_postprocess",
      source: "video",
      trimStartFrames: 0,
      targetFps: 30,
    },
  );
  assert.deepEqual(
    parseVideoPostprocPlan({
      schemaVersion: 1,
      operation: "video_postprocess",
      source: "video",
      trimStartFrames: 2,
      targetFps: 60,
      output: { width: 1080, height: 1920, keepAudio: true },
    }).output,
    { width: 1080, height: 1920, keepAudio: true },
  );
});

test("video postprocess v2 uses the same bounded scene parameters", () => {
  assert.deepEqual(
    parseVideoPostprocPlan({
      schemaVersion: 2,
      operation: "video_postprocess",
      source: "video",
      trimStartFrames: 2,
      targetFps: 60,
      output: { width: 1080, height: 1920 },
    }),
    {
      schemaVersion: 2,
      operation: "video_postprocess",
      source: "video",
      trimStartFrames: 2,
      targetFps: 60,
      output: { width: 1080, height: 1920, keepAudio: true },
    },
  );
});

test("video postprocess settings update rejects removed SeedVR2 fields", () => {
  const base = {
    revision: 0,
    enabled: true,
    pythonPath: "C:/python/python.exe",
    runnerPath: "C:/runner/video_postproc_runner.py",
    rifeRoot: "C:/rife",
    rifeModelPath: "C:/rife/flownet.pkl",
    ffprobePath: "C:/ffmpeg/ffprobe.exe",
    timeoutSeconds: 3600,
  };
  assert.deepEqual(videoPostprocSettingsUpdateSchema.parse(base), base);
  for (const field of ["seedvr2CliPath", "modelPath", "seedvr2BatchSize"]) {
    const legacy = { ...base, [field]: field === "seedvr2BatchSize" ? 1 : "C:/legacy" };
    assert.equal(videoPostprocSettingsUpdateSchema.safeParse(legacy).success, false, field);
  }
});

test("legacy saved postproc settings are an explicit Task 3 service responsibility", { skip: "Task 3 owns the VideoPostprocService.read() regression assertion" }, () => {
  assert.fail("Add the legacy-field read assertion to server/services/videoPostprocService.test.ts");
});

test("video postprocess contract advertises only Tela RelayVSR x2", () => {
  assert.deepEqual(VIDEO_POSTPROC_CONTRACT.models, {
    selector: "relayvsr:x2",
    policy: "Tela 0.5.19 native RelayVSR only",
  });
  assert.match(VIDEO_POSTPROC_CONTRACT.blocker, /version 1 RelayVSR/);
});

test("saved postproc settings drop removed SeedVR2 fields when parsed", { skip: "Task 3 owns legacy-field tolerance through VideoPostprocService.read()" }, () => {
  assert.fail("Add the legacy-field read assertion to server/services/videoPostprocService.test.ts");
});

test("video postprocess readiness accepts RelayVSR and Tela flags", () => {
  const readiness = {
    revision: 1,
    configured: true,
    enabled: true,
    ready: true,
    pythonExists: true,
    runnerExists: true,
    rifeFilesExist: true,
    ffprobeExists: true,
    relayVsr: {
      ditFound: true,
      vaeFound: true,
      executableExists: true,
      versionSupported: true,
    },
    checks: [],
  };
  const parsed = videoPostprocReadinessSchema.parse(readiness);
  assert.deepEqual(parsed.relayVsr, {
    ditFound: true,
    vaeFound: true,
    executableExists: true,
    versionSupported: true,
  });
  for (const field of ["ditFound", "vaeFound", "executableExists", "versionSupported"]) {
    assert.equal(
      videoPostprocReadinessSchema.safeParse({
        ...readiness,
        relayVsr: { ...readiness.relayVsr, [field]: undefined },
      }).success,
      false,
      field,
    );
  }
});

test("video postprocess plan rejects paths, URLs, extra fields, and unbounded values", () => {
  const base = { schemaVersion: 1, operation: "video_postprocess", source: "video", targetFps: 30 } as Record<string, unknown>;
  const invalid = [
    { ...base, source: "other" },
    { ...base, path: "C:/secret.mp4" },
    { ...base, url: "https://example.test/video.mp4" },
    { ...base, executable: "python.exe" },
    { ...base, modelPath: "D:/models" },
    { ...base, trimStartFrames: -1 },
    { ...base, trimStartFrames: 1.5 },
    { ...base, targetFps: 0 },
    { ...base, targetFps: 121 },
    { ...base, targetFps: Number.NaN },
    { ...base, output: { width: 63, height: 1920 } },
    { ...base, output: { width: 1080, height: 7681 } },
    { ...base, output: { width: 1081, height: 1920 } },
    { ...base, output: { width: 1080, height: 1920, path: "C:/secret.mp4" } },
  ];
  for (const value of invalid) assert.equal(errorCode(() => parseVideoPostprocPlan(value)), "INVALID_CODE_OUTPUT", JSON.stringify(value));
  assert.equal(
    errorCode(() => parseVideoPostprocPlan({ ...base, schemaVersion: 2, modelPath: "D:/seedvr2" })),
    "INVALID_CODE_OUTPUT",
  );
});
