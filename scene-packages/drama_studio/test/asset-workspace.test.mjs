import assert from "node:assert/strict";
import test from "node:test";
import {
  episodeStoreKey as backendEpisodeStoreKey,
  seriesStoreKey as backendSeriesStoreKey,
} from "../lib/state.mjs";
import {
  buildEpisodeAssetWorkspace,
  episodeStoreKey as uiEpisodeStoreKey,
  resolveAssetMediaUrl,
  seriesStoreKey as uiSeriesStoreKey,
} from "../admin-ui/asset-model.mjs";

test("admin-ui 哈希分片键与后端 state.mjs 字节一致", () => {
  assert.equal(uiSeriesStoreKey("穿书恶毒女配推文片"), backendSeriesStoreKey("穿书恶毒女配推文片"));
  assert.equal(uiEpisodeStoreKey("穿书恶毒女配推文片", "1"), backendEpisodeStoreKey("穿书恶毒女配推文片", "1"));
  assert.equal(uiEpisodeStoreKey("穿书恶毒女配推文片", 1), backendEpisodeStoreKey("穿书恶毒女配推文片", 1));
});

test("resolveAssetMediaUrl 正确处理 previewUrl、self runs 路径与 assetId 回退", () => {
  assert.equal(
    resolveAssetMediaUrl("/api/v1/self/runs/run-1/media/clip.mp4"),
    "/api/v1/runs/run-1/media/clip.mp4",
  );
  assert.equal(
    resolveAssetMediaUrl({ assetId: "abc123", assetVersion: 2 }),
    "/api/v1/assets/abc123/versions/2/media",
  );
  assert.equal(
    resolveAssetMediaUrl({ ref: { previewUrl: "/api/v1/assets/x1/versions/1/media" } }),
    "/api/v1/assets/x1/versions/1/media",
  );
});

test("buildEpisodeAssetWorkspace 按五大资产分区聚合、核对僵尸 running 并分离历史流水", () => {
  const seriesDoc = {
    series: "穿书恶毒女配推文片",
    ratio: "16:9 (Widescreen)",
    character_assets: [
      {
        assetId: "char-xiao",
        assetName: "穿书恶毒女配推文片-玄冥宗太上长老·萧毅墨",
        previewUrl: "/api/v1/assets/char-xiao/versions/1/media",
        assetVersion: 1,
        voiceRef: {
          assetId: "voice-xiao",
          assetName: "萧毅墨音色",
          previewUrl: "/api/v1/assets/voice-xiao/versions/1/media",
          assetVersion: 1,
        },
      },
    ],
    scene_assets: [
      { assetId: "sc-plaza", assetName: "穿书恶毒女配推文片-玄冥宗测灵广场", assetVersion: 1 },
    ],
    prop_assets: [
      { assetId: "pr-orb", assetName: "穿书恶毒女配推文片-测灵球", assetVersion: 1 },
    ],
  };

  const episodeDoc = {
    series: "穿书恶毒女配推文片",
    episode_no: 1,
    createdAt: "2026-12-24T10:00:00.000Z",
    character_assets_override: true,
    character_assets: [
      { assetId: "char-tang", assetName: "穿书恶毒女配推文片-唐欣妍（5岁）", assetVersion: 1 },
    ],
    scene_assets: [
      { assetId: "sc-plaza", assetName: "穿书恶毒女配推文片-玄冥宗测灵广场", assetVersion: 1 },
    ],
    prop_assets: [],
    mergedFile: null,
    segments: {
      s10: {
        segment: "s10",
        status: "draft",
        storyboard_image: { assetId: "sb-10", assetVersion: 1 },
        dialogue_lines: ["测试第十段"],
      },
      s01: {
        segment: "s01",
        status: "completed",
        activeTakeId: "take-2",
        storyboard_image: { assetId: "sb-01", assetVersion: 1 },
        panel_count: 3,
        target_seconds: 8,
        speakers: ["唐欣妍"],
        dialogue_lines: ["抢？名额我还不用抢。"],
        takes: [
          { takeId: "take-1", status: "completed", files: ["/api/v1/self/runs/r1/media/v1.mp4"], at: "2026-12-24T11:00:00.000Z" },
          {
            takeId: "take-2",
            status: "completed",
            files: ["/api/v1/self/runs/r2/media/v2.mp4"],
            at: "2026-12-24T11:10:00.000Z",
            qc: { passed: true, warnings: [], probe: { width: 1344, height: 768, fps: 24, durationSec: 8, hasAudio: true } },
          },
        ],
      },
      s03: {
        segment: "s03",
        status: "running",
        packageRunId: "run-s03-cancelled",
        activeTakeId: "take-s03-running",
        storyboard_image: { assetId: "sb-03", assetVersion: 1 },
        takes: [
          { takeId: "take-s03-ok", status: "completed", files: ["/api/v1/self/runs/r3/media/ok.mp4"], at: "2026-12-24T11:05:00.000Z" },
          { takeId: "take-s03-running", status: "running", packageRunId: "run-s03-cancelled", files: [], at: "2026-12-24T11:20:00.000Z" },
        ],
      },
    },
  };

  const runs = [
    { packageRunId: "old-pre-rebuild", status: "completed", createdAt: "2026-12-23T12:00:00.000Z" },
    {
      packageRunId: "run-s03-cancelled",
      status: "failed",
      createdAt: "2026-12-24T11:20:00.000Z",
      snapshot: { error: { code: "PACKAGE_RUN_CANCELLED", message: "用户要求先停，传参不对" } },
    },
  ];

  const ws = buildEpisodeAssetWorkspace({
    seriesDoc,
    episodeDoc,
    runs,
    series: "穿书恶毒女配推文片",
    episodeNo: "1",
  });

  // 1. 角色与音色：合并全剧 + 本集覆盖，正确去前缀与音色统计
  assert.equal(ws.characters.length, 2);
  assert.equal(ws.boundVoiceCount, 1);
  assert.equal(ws.characterAssetsOverride, true);
  assert.equal(ws.characters[0].displayName, "玄冥宗太上长老·萧毅墨");
  assert.equal(ws.characters[0].scope, "series");
  assert.equal(ws.characters[1].displayName, "唐欣妍（5岁）");
  assert.equal(ws.characters[1].scope, "episode");

  // 2. 场景与道具：同 assetId 去重并标为 both
  assert.equal(ws.scenes.length, 1);
  assert.equal(ws.scenes[0].scope, "both");
  assert.equal(ws.props.length, 1);
  assert.equal(ws.props[0].displayName, "测灵球");

  // 3. 分镜与视频自然排序（s01 -> s03 -> s10）
  assert.deepEqual(ws.storyboards.map((s) => s.segment), ["s01", "s03", "s10"]);
  assert.deepEqual(ws.videos.map((v) => v.segment), ["s01", "s03", "s10"]);

  // 4. s01 选中当前采纳 take-2 并解析 QC
  const s01 = ws.videos[0];
  assert.equal(s01.effectiveStatus, "completed");
  assert.equal(s01.activeVideoUrl, "/api/v1/runs/r2/media/v2.mp4");
  assert.equal(s01.totalTakeCount, 2);
  assert.equal(s01.qc.resolution, "1344×768");
  assert.equal(s01.qc.hasAudio, true);

  // 5. s03 僵尸 running 被实时 runs 核对为 stale_running，并提供 fallbackTake
  const s03 = ws.videos[1];
  assert.equal(s03.effectiveStatus, "stale_running");
  assert.match(s03.staleReason, /传参不对/);
  assert.equal(s03.fallbackTake?.takeId, "take-s03-ok");
  assert.equal(s03.activeVideoUrl, "/api/v1/runs/r3/media/ok.mp4");

  // 6. 真实进度与缺失段计算
  assert.equal(ws.progress.totalSegments, 3);
  assert.equal(ws.progress.storyboardCount, 3);
  assert.equal(ws.progress.completedCount, 1);
  assert.equal(ws.progress.staleRunningCount, 1);
  assert.equal(ws.progress.draftCount, 1);
  assert.equal(ws.progress.pct, 43); // 20% sb + 23.33% vid
  assert.deepEqual(ws.mergedEpisode.missingSegments, ["s03", "s10"]);

  // 7. 删集重建前的历史流水被正确分离
  assert.equal(ws.currentRuns.length, 1);
  assert.equal(ws.archivedRuns.length, 1);
  assert.equal(ws.archivedRuns[0].packageRunId, "old-pre-rebuild");

  // 8. 新增字段透传（供讲戏重拍弹窗与 4 阶段流程条使用）
  assert.ok(Array.isArray(s01.panels));
  assert.equal(s01.directorReview, null);
  assert.equal(ws.mergedEpisode.canAssemble, true);
});
