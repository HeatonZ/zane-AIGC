/**
 * 内存版 AIGC 工作台 SDK Mock，用于离线单测（支持 store 乐观锁 409 冲突模拟）。
 * 默认具备与真实宿主一致的 voice 与 segment-audio prepare/mix 契约；测试可覆盖单条契约。
 */
const KV_KEY_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$/;
export function createMockFramework(sceneHandlers = {}) {
  const storeMap = new Map();
  const sceneCalls = [];
  const savedAssets = [];
  const exportPlans = [];
  const logs = [];
  const audioTickets = new Map();
  let conflictOnceKey = null;
  let seq = 0;
  const defaultVoice = async ({ runId }) => ({
    runId,
    status: "completed",
    outputs: [{ key: "audio", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/dialogue.wav`] }],
  });
  const defaultWritePlan = async (plan) => {
    if (plan.kind === "segment-audio" && plan.phase === "prepare") {
      const ticket = (++seq).toString(16).padStart(32, "0");
      const tracks = Array.isArray(plan.tracks) ? plan.tracks : [];
      const fingerprint = tracks.length ? `mock-fingerprint-${ticket}` : null;
      audioTickets.set(ticket, { fingerprint, tracks, duration: plan.targetDurationSec });
      return { ticket, ref: tracks.length ? { assetId: `mock-audio-${ticket}`, assetVersion: 1 } : null,
        audioReceipt: { ticket, packageRunId: "mock-parent", sources: tracks, afterDurationSec: 0,
          atempoFactor: 1, dialogueFingerprint: fingerprint } };
    }
    if (plan.kind === "segment-audio" && plan.phase === "mix") {
      const stored = audioTickets.get(plan.ticket);
      if (!stored) throw new Error("OBJECT_NOT_FOUND: 本次音轨票据不存在");
      const file = `/api/v1/self/assets/mock-mixed-${plan.ticket}/versions/1/media`;
      // 真宿主从 mixed 主片抽帧；旧质检夹具仍经同一 video-keyframes 边界执行。
      const kf = await framework.localExport.writePlan({ kind: "video-keyframes", file,
        runId: plan.clips[0].runId, title: plan.title, expectedSeconds: stored.duration });
      const duration = kf?.qc?.probe?.durationSec ?? kf?.durationSec ?? stored.duration;
      const derived = Object.fromEntries(["frames", "lastFrame", "contactSheet", "openingSheet", "qc"]
        .filter(key => kf?.[key] !== undefined).map(key => [key, kf[key]]));
      return { ...derived, file,
        ref: { assetId: `mock-mixed-${plan.ticket}`, assetVersion: 1 }, ticket: plan.ticket,
        audioReceipt: { ticket: plan.ticket, rawAudioStreamCount: 0,
          mixedAudioStreamCount: stored.tracks.length ? 1 : 0, dialogueFingerprint: stored.fingerprint,
          sources: stored.tracks, durationSec: duration, mixFilter: "mock", h3Children: plan.clips },
        qc: derived.qc ?? { probe: { durationSec: duration, hasAudio: stored.tracks.length > 0 } } };
    }
    if (plan.kind === "segment-audio" && plan.phase === "probe") {
      const tracks = Array.isArray(plan.tracks) ? plan.tracks : [];
      const gap = Number.isFinite(Number(plan.trackGapSec)) ? Number(plan.trackGapSec) : 0;
      const probedTracks = tracks.map((t, idx) => ({
        ...t,
        durationSec: 2.1,
        sha256: `mock-sha-${idx}`,
        model: "mock-audiocpp",
      }));
      const total = probedTracks.reduce((sum, t) => sum + t.durationSec, 0) + gap * Math.max(0, probedTracks.length - 1);
      return { tracks: probedTracks, totalDurationSec: Math.round(total * 1000000) / 1000000, trackGapSec: gap, count: probedTracks.length };
    }
    if (plan.kind === "animatic-video") {
      const shots = Array.isArray(plan.shots) ? plan.shots : [];
      let cursor = 0;
      const summaries = shots.map((shot) => {
        const dur = Number.isFinite(Number(shot.durationSec)) && Number(shot.durationSec) > 0
          ? Number(shot.durationSec)
          : (Array.isArray(shot.audios) && shot.audios.length ? shot.audios.length * 2.1 + (plan.padSec ?? 0.4) : (plan.defaultSilentSec ?? 3.0));
        const start = cursor;
        cursor += dur;
        return {
          segment: shot.segment,
          startSec: Math.round(start * 1000) / 1000,
          endSec: Math.round(cursor * 1000) / 1000,
          durationSec: Math.round(dur * 1000) / 1000,
          audioCount: Array.isArray(shot.audios) ? shot.audios.length : 0,
          subtitleCount: Array.isArray(shot.subtitles) ? shot.subtitles.length : 0,
        };
      });
      const url = `/api/v1/self/packages/drama_studio/runs/export-${++seq}/export?file=animatic.mp4`;
      return {
        url,
        file: url,
        ref: { assetId: `mock-animatic-${seq}`, assetVersion: 1, previewUrl: url },
        durationSec: Math.round(cursor * 1000) / 1000,
        shotCount: summaries.length,
        subtitleCount: summaries.reduce((sum, s) => sum + s.subtitleCount, 0),
        shots: summaries,
        cues: [],
      };
    }
    if (plan.kind === "segment-audio" && plan.phase === "cleanup") {
      return { cleaned: true, ticket: plan.ticket };
    }
    if (plan.kind === "video-keyframes") return {};
    return { url: `/api/v1/self/packages/drama_studio/runs/export-${++seq}/export`, segments: plan.segments?.length || 0 };
  };
  const writePlan = async plan => {
    exportPlans.push(structuredClone(plan));
    return defaultWritePlan(plan);
  };
  const localExport = { writePlan };
  const handlers = { voice: defaultVoice, ...sceneHandlers };
  const framework = {
    scenes: {
      list: () => Object.keys(handlers).map(key => ({ key })),
      async run({ scene, inputValues, title }) {
        sceneCalls.push({ scene, inputValues: structuredClone(inputValues), title });
        const handler = handlers[scene];
        if (!handler) throw new Error("未配置 mock 场景：" + scene);
        const runId = `scene-run-${++seq}`;
        return handler({ scene, inputValues, title, runId });
      },
    },
    assets: {
      async save(nameOrInput, mediaValue) {
        const assetId = `asset-${++seq}`;
        const record = { assetId, nameOrInput, mediaValue, url: `/assets/${assetId}.png` };
        savedAssets.push(record);
        return { assetId, assetVersion: 1, url: record.url };
      },
    },
    store: {
      async get(key) {
        const k = String(key);
        if (!KV_KEY_RE.test(k)) throw new Error("INVALID_STORE_KEY: " + k);
        const entry = storeMap.get(k);
        if (!entry) return null;
        return { key: k, revision: entry.revision, value: structuredClone(entry.value) };
      },
      async set(key, value, options = {}) {
        const k = String(key);
        if (!KV_KEY_RE.test(k)) throw new Error("INVALID_STORE_KEY: " + k);
        const current = storeMap.get(k);
        const currentRev = current ? current.revision : 0;
        if (conflictOnceKey === k) {
          conflictOnceKey = null;
          storeMap.set(k, { revision: currentRev + 1, value: structuredClone(current ? current.value : {}) });
          throw new Error("409 CONFLICT: 工程账已被修改");
        }
        if (options.expectedRevision !== undefined && options.expectedRevision !== currentRev) {
          throw new Error("409 CONFLICT: expectedRevision 不匹配");
        }
        storeMap.set(k, { revision: currentRev + 1, value: structuredClone(value) });
        return { key: k, revision: currentRev + 1 };
      },
    },
    localExport,
    fileAccess: {
      list: async () => [],
      stat: async () => null,
      readText: async () => "",
    },
    log(level, message, meta) {
      logs.push({ level, message, meta });
    },
  };

  return {
    framework,
    storeMap,
    sceneCalls,
    savedAssets,
    exportPlans,
    logs,
    hostWritePlan: writePlan,
    injectConflictOnce(key) {
      conflictOnceKey = key;
    },
  };
}
