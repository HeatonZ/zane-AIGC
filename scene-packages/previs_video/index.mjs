/**
 * 3D 灰模预演基础场景包：
 * 输入结构化 previs_video v1 规格（spec），前置校验时间轴/角色引用后，
 * 调用绑定执行场景 `previs_video_render`（core.blender），返回 MP4、1fps 自检拼接图、
 * 各镜首帧、referenceMapping 与分镜摘要。
 */

const ASPECT_RATIOS = new Set(["9:16", "16:9", "1:1"]);
const ENV_PRESETS = new Set(["corridor", "open_ground", "courtyard", "street", "room", "stage"]);
const ACTOR_COLORS = new Set(["white", "blue", "red", "yellow"]);
const ACTOR_ACTIONS = new Set(["idle", "walk", "run", "confront", "draw_weapon", "strike", "fall", "turn"]);
const FRAMINGS = new Set(["wide", "medium", "close_up", "ots", "low_angle", "high_angle"]);
const CAMERA_MOVES = new Set(["static", "dolly_in", "dolly_out", "orbit_left", "orbit_right", "pan", "track"]);

function parseSpecInput(raw) {
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    return raw;
  }
  if (typeof raw === "string" && raw.trim()) {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed;
      }
    } catch (err) {
      throw new Error(`spec 不是有效的 JSON 对象：${err instanceof Error ? err.message : String(err)}`);
    }
  }
  throw new Error("spec 必须为非空 JSON 对象");
}

function validateSpec(spec, log) {
  const aspectRatio = String(spec.aspectRatio || "").trim();
  if (!ASPECT_RATIOS.has(aspectRatio)) {
    throw new Error(`aspectRatio 不支持：${aspectRatio || "(空)"}，仅支持 9:16 / 16:9 / 1:1`);
  }

  const durationSec = Number(spec.durationSec);
  if (!Number.isFinite(durationSec) || durationSec < 1 || durationSec > 15) {
    throw new Error(`durationSec 必须位于 1 到 15 秒之间（当前：${spec.durationSec}）`);
  }

  const fps = spec.fps == null ? 24 : Number(spec.fps);
  if (!Number.isInteger(fps) || fps < 12 || fps > 30) {
    throw new Error(`fps 必须为 12 到 30 之间的整数（当前：${spec.fps}）`);
  }

  const env = spec.environment;
  if (!env || typeof env !== "object" || Array.isArray(env)) {
    throw new Error("environment 必须为对象");
  }
  const preset = String(env.preset || "").trim();
  if (!ENV_PRESETS.has(preset)) {
    throw new Error(`environment.preset 不支持：${preset || "(空)"}`);
  }

  const actors = spec.actors;
  if (!Array.isArray(actors) || actors.length < 1 || actors.length > 4) {
    throw new Error("actors 必须包含 1 到 4 个角色");
  }
  const actorIds = new Set();
  const seenColors = new Set();
  const duplicateColors = new Set();
  for (let i = 0; i < actors.length; i++) {
    const actor = actors[i];
    if (!actor || typeof actor !== "object" || Array.isArray(actor)) {
      throw new Error(`actors[${i}] 必须为对象`);
    }
    const id = String(actor.id || "").trim();
    if (!id) throw new Error(`actors[${i}].id 不能为空`);
    if (actorIds.has(id)) throw new Error(`actors[].id 重复：${id}`);
    actorIds.add(id);

    const color = String(actor.color || "").trim();
    if (!ACTOR_COLORS.has(color)) {
      throw new Error(`actors[${i}].color 不支持：${color || "(空)"}`);
    }
    if (seenColors.has(color)) duplicateColors.add(color);
    seenColors.add(color);

    const action = String(actor.action || "idle").trim();
    if (!ACTOR_ACTIONS.has(action)) {
      throw new Error(`actors[${i}].action 不支持：${action}`);
    }
  }
  if (duplicateColors.size > 0) {
    log("warn", "同屏存在重复角色颜色，建议为不同角色分配不同颜色以提高 AI 视频模型区分度", {
      duplicateColors: [...duplicateColors],
    });
  }

  const shots = spec.shots;
  if (!Array.isArray(shots) || shots.length < 1 || shots.length > 4) {
    throw new Error("shots 必须包含 1 到 4 个镜头");
  }
  let prevEnd = 0;
  const shotsSummary = [];
  for (let i = 0; i < shots.length; i++) {
    const shot = shots[i];
    if (!shot || typeof shot !== "object" || Array.isArray(shot)) {
      throw new Error(`shots[${i}] 必须为对象`);
    }
    const startSec = Number(shot.startSec);
    const endSec = Number(shot.endSec);
    if (!Number.isFinite(startSec) || !Number.isFinite(endSec) || endSec <= startSec) {
      throw new Error(`shots[${i}] 的 startSec/endSec 无效（endSec 必须大于 startSec）`);
    }
    if (Math.abs(startSec - prevEnd) > 1e-3) {
      throw new Error(`shots[${i}] 时间轴必须首尾连续衔接（期望 startSec=${prevEnd}，实际 ${startSec}）`);
    }
    prevEnd = endSec;

    const framing = String(shot.framing || "").trim();
    if (!FRAMINGS.has(framing)) {
      throw new Error(`shots[${i}].framing 不支持：${framing || "(空)"}`);
    }
    const cameraMove = String(shot.cameraMove || "").trim();
    if (!CAMERA_MOVES.has(cameraMove)) {
      throw new Error(`shots[${i}].cameraMove 不支持：${cameraMove || "(空)"}`);
    }
    const targetActorId = String(shot.targetActorId || "").trim();
    if (!actorIds.has(targetActorId)) {
      throw new Error(`shots[${i}].targetActorId 未在 actors 中声明：${targetActorId || "(空)"}`);
    }
    const secondaryActorId = shot.secondaryActorId == null ? "" : String(shot.secondaryActorId).trim();
    if (secondaryActorId && !actorIds.has(secondaryActorId)) {
      throw new Error(`shots[${i}].secondaryActorId 未在 actors 中声明：${secondaryActorId}`);
    }
    if (framing === "ots" && !secondaryActorId) {
      throw new Error(`shots[${i}] 为 ots 过肩镜头时必须提供 secondaryActorId`);
    }
    shotsSummary.push({
      index: i + 1,
      rangeSec: [startSec, endSec],
      framing,
      move: cameraMove,
      targetActorId,
      ...(secondaryActorId ? { secondaryActorId } : {}),
    });
  }
  if (Math.abs(prevEnd - durationSec) > 1e-3) {
    throw new Error(`shots 末镜 endSec（${prevEnd}）必须等于 durationSec（${durationSec}）`);
  }

  return { aspectRatio, durationSec, fps, preset, actorCount: actors.length, shotsSummary };
}

function collectMediaUrls(value) {
  if (!value) return [];
  if (typeof value === "string") return [value];
  if (Array.isArray(value)) return value.flatMap(collectMediaUrls);
  if (typeof value === "object") {
    if (typeof value.url === "string" && value.url) return [value.url];
    if (Array.isArray(value.items)) return value.items.flatMap(collectMediaUrls);
  }
  return [];
}

function findOutput(outputs, key) {
  if (!Array.isArray(outputs)) return undefined;
  return outputs.find((item) => item && item.key === key);
}

export default function createPackage(framework) {
  return {
    async run({ inputs, log, runId }) {
      const spec = parseSpecInput(inputs?.spec);
      const summary = validateSpec(spec, log);
      const slot = typeof inputs?.slot === "string" ? inputs.slot.trim() : "";
      const customTitle = typeof inputs?.title === "string" ? inputs.title.trim() : "";
      const title =
        customTitle ||
        `3D预演_${summary.preset}_${summary.durationSec}s_${summary.shotsSummary.length}镜`;

      log("info", "3D灰模预演渲染开始", {
        aspectRatio: summary.aspectRatio,
        durationSec: summary.durationSec,
        fps: summary.fps,
        preset: summary.preset,
        actorCount: summary.actorCount,
        shotCount: summary.shotsSummary.length,
      });

      const sceneInputs = {
        spec,
        ...(slot ? { slot } : {}),
      };
      const finished = await framework.scenes.run({
        inputValues: sceneInputs,
        title: title.slice(0, 60),
      });
      log("info", "已取得预演渲染终态", { sceneRunId: finished.runId, status: finished.status });
      if (finished.status !== "completed") {
        throw new Error(`3D 预演渲染未完成：${finished.error || finished.status}`);
      }

      const outputs = finished.outputs || [];
      const videoUrls = collectMediaUrls(findOutput(outputs, "video")?.value);
      if (!videoUrls.length) {
        throw new Error("3D 预演渲染完成但未找到已归档的视频文件");
      }
      const contactSheetUrls = collectMediaUrls(findOutput(outputs, "contactSheet")?.value);
      const keyframeUrls = collectMediaUrls(findOutput(outputs, "keyframes")?.value);

      const rawMapping = findOutput(outputs, "referenceMapping")?.value;
      const referenceMapping = typeof rawMapping === "string" ? rawMapping : "";

      const rawMeta = findOutput(outputs, "meta")?.value;
      let meta = {};
      if (rawMeta && typeof rawMeta === "object" && !Array.isArray(rawMeta)) {
        meta = rawMeta;
      } else if (typeof rawMeta === "string" && rawMeta.trim()) {
        try {
          meta = JSON.parse(rawMeta);
        } catch {
          meta = {};
        }
      }

      const shotsSummary = Array.isArray(meta.shotsSummary) ? meta.shotsSummary : summary.shotsSummary;
      log("info", "3D灰模预演渲染完成", {
        sceneRunId: finished.runId,
        videoUrl: videoUrls[0],
        keyframeCount: keyframeUrls.length,
        hasContactSheet: contactSheetUrls.length > 0,
      });

      return {
        outputs: {
          videoUrl: videoUrls[0],
          contactSheetUrl: contactSheetUrls[0] || "",
          keyframeUrls,
          referenceMapping,
          shotsSummary,
          sceneRunId: finished.runId,
          packageRunId: runId,
        },
      };
    },
  };
}
