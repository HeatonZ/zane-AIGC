import { generateAssets as performGenerateAssets } from "./assets.mjs";
import { runSegment as performRunSegment } from "./produce.mjs";
import { episodeLabel, safeId } from "../state.mjs";

const DEFAULT_BATCH_SIZE = 4;
const MAX_BATCH_SIZE = 6;
const BATCH_CONTROL_FIELDS = new Set(["shots", "batch_size", "cursor", "prepare_assets"]);

function parseShots(raw) {
  if (Array.isArray(raw)) return raw;
  if (typeof raw === "string" && raw.trim()) {
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch {
      throw new Error(
        "shots 必须是 JSON 数组：格式 [{segment, brief?, beats?, dialogue?, storyboard_image?, target_seconds?, ...produce_segment 输入}]",
      );
    }
    if (Array.isArray(parsed)) return parsed;
  }
  throw new Error(
    "shots 不能为空：请传入非空数组，格式 [{segment, brief?, beats?, dialogue?, storyboard_image?, target_seconds?, ...produce_segment 输入}]",
  );
}

function normalizeShots(raw) {
  const shots = parseShots(raw);
  if (!shots.length) {
    throw new Error("shots 不能为空：至少传入一个镜头");
  }
  const seen = new Set();
  return shots.map((shot, index) => {
    if (!shot || typeof shot !== "object" || Array.isArray(shot)) {
      throw new Error(`shots[${index}] 必须是对象`);
    }
    const segment = String(shot.segment ?? "").trim();
    if (!segment) {
      throw new Error(`shots[${index}] 缺少 segment`);
    }
    if (seen.has(segment)) {
      throw new Error(`shots 中 segment 重复：${segment}`);
    }
    seen.add(segment);
    return { ...shot, segment };
  });
}

function resolveBatchSize(raw) {
  if (raw === undefined || raw === null || raw === "") return DEFAULT_BATCH_SIZE;
  const value = Math.floor(Number(raw));
  if (!Number.isFinite(value)) return DEFAULT_BATCH_SIZE;
  return Math.min(MAX_BATCH_SIZE, Math.max(1, value));
}

function resolveCursor(raw, total) {
  if (raw === undefined || raw === null || raw === "") return 0;
  const value = Math.floor(Number(raw));
  if (!Number.isFinite(value) || value < 0) return 0;
  return Math.min(value, total);
}

function batchGlobalInputs(inputs) {
  const globalInputs = {};
  for (const [key, value] of Object.entries(inputs || {})) {
    if (!BATCH_CONTROL_FIELDS.has(key)) globalInputs[key] = value;
  }
  return globalInputs;
}

function shotInputs(globalInputs, shot, { series, episodeNo }) {
  const perShot = {};
  for (const [key, value] of Object.entries(shot)) {
    if (!BATCH_CONTROL_FIELDS.has(key)) perShot[key] = value;
  }
  return {
    ...globalInputs,
    ...perShot,
    series,
    episode_no: episodeNo,
    segment: shot.segment,
  };
}

function buildNextActionHint({
  series,
  episodeNo,
  nextCursor,
  total,
  batchSize,
  completedCount,
  failedSegments,
}) {
  const failedNote = failedSegments.length
    ? ` 失败镜 ${failedSegments.join("、")} 可单独调用 produce_segment(series="${series}", episode_no="${episodeNo}", segment="...") 重试，不影响后续批次。`
    : "";
  if (nextCursor < total) {
    return `本批已处理到第 ${nextCursor}/${total} 镜（完成 ${completedCount}，失败 ${failedSegments.length}）。请继续调用 render_episode，传 cursor=${nextCursor}、batch_size=${batchSize} 处理下一批。${failedNote}`;
  }
  if (failedSegments.length) {
    return `全部 ${total} 镜已处理完，其中 ${failedSegments.length} 镜失败（${failedSegments.join("、")}）；请用 produce_segment 逐镜重试。`;
  }
  return `全部 ${total} 镜已处理完，无失败；可继续 review_segment 审片或 assemble_episode 合片。`;
}

export async function renderEpisodeBatch(
  { framework, inputs = {}, log, runId, signal },
  deps = {},
) {
  const runSegment = deps.runSegment || performRunSegment;
  const generateAssets = deps.generateAssets || performGenerateAssets;
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const shots = normalizeShots(inputs.shots);
  const batchSize = resolveBatchSize(inputs.batch_size);
  const cursor = resolveCursor(inputs.cursor, shots.length);
  const to = Math.min(shots.length, cursor + batchSize);
  const globalInputs = batchGlobalInputs(inputs);

  if (inputs.prepare_assets === true) {
    try {
      await generateAssets({
        framework,
        inputs: { ...globalInputs, series, episode_no: episodeNo },
        log,
      });
    } catch (error) {
      throw new Error("prepare_assets 定妆失败：" + (error?.message ?? error));
    }
  }

  const completed = [];
  const failed = [];
  log?.("info", "批量出片开始", {
    series,
    episodeNo,
    total: shots.length,
    from: cursor,
    to,
    batchSize,
  });

  for (let index = cursor; index < to; index += 1) {
    const shot = shots[index];
    const segment = shot.segment;
    try {
      const result = await runSegment({
        framework,
        inputs: shotInputs(globalInputs, shot, { series, episodeNo }),
        log,
        runId,
        signal,
      });
      const payload = result?.outputs && typeof result.outputs === "object" ? result.outputs : {};
      completed.push({
        segment,
        takeId: payload.takeId ?? null,
        packageRunId: payload.packageRunId ?? runId ?? null,
        sceneRunId: payload.sceneRunId ?? null,
      });
      log?.("info", "批量出片单镜完成", { segment, index });
    } catch (error) {
      const message = String(error?.message ?? error);
      failed.push({ segment, status: "failed", error: message });
      log?.("warn", "批量出片单镜失败，继续下一镜", { segment, index, error: message });
    }
  }

  const nextCursor = to;
  const remaining = Math.max(0, shots.length - nextCursor);
  const failedSegments = failed.map((item) => item.segment);
  return {
    outputs: {
      action: "render_episode",
      series,
      episode: episodeLabel(series, episodeNo),
      batch: {
        from: cursor,
        cursor,
        to,
        total: shots.length,
        batchSize,
      },
      completed,
      failed: failed.map(({ segment, error }) => ({ segment, error })),
      nextCursor,
      remaining,
      nextActionHint: buildNextActionHint({
        series,
        episodeNo,
        nextCursor,
        total: shots.length,
        batchSize,
        completedCount: completed.length,
        failedSegments,
      }),
    },
  };
}
