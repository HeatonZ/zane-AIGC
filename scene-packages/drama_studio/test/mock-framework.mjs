/**
 * 内存版 AIGC 工作台 SDK Mock，用于离线单测（支持 store 乐观锁 409 冲突模拟）。
 */
const KV_KEY_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$/;
export function createMockFramework(sceneHandlers = {}) {
  const storeMap = new Map();
  const sceneCalls = [];
  const savedAssets = [];
  const exportPlans = [];
  const logs = [];
  let conflictOnceKey = null;
  let seq = 0;

  const framework = {
    scenes: {
      list: () => Object.keys(sceneHandlers).map(key => ({ key })),
      async run({ scene, inputValues, title }) {
        sceneCalls.push({ scene, inputValues: structuredClone(inputValues), title });
        const handler = sceneHandlers[scene];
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
    localExport: {
      async writePlan(plan) {
        exportPlans.push(structuredClone(plan));
        return { url: `/api/v1/self/packages/drama_studio/runs/export-${++seq}/export`, segments: plan.segments?.length || 0 };
      },
    },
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
    injectConflictOnce(key) {
      conflictOnceKey = key;
    },
  };
}
