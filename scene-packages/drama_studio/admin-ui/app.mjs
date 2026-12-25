/**
 * 短剧工坊独立管理端 UI（100% 由 drama_studio 场景包自行维护，与管理端宿主代码解耦）。
 * 以分片状态账本（episode-state / series_<hash> / ep_<hash>）为真相源，
 * 按「角色与音色 / 场景 / 道具 / 分镜 / 视频与合片 / 运行流水」组织审片与资产管理。
 */

import {
  buildEpisodeAssetWorkspace,
  episodeStoreKey,
  seriesStoreKey,
  toAdminMediaUrl,
} from "./asset-model.mjs";

const PACKAGE_ID = new URLSearchParams(window.location.search).get("packageId") || "drama_studio";

const STAGES = [
  { key: "ideate", num: "01", label: "剧本与设定", actions: new Set(["create_series", "update_series", "delete_series", "ideate_topics", "create_story", "adapt_source", "adapt_long_text", "create_episode", "update_episode", "delete_episode", "design_plan", "design_short_video", "review_story", "audit_story"]) },
  { key: "assets", num: "02", label: "视觉定妆", actions: new Set(["generate_assets", "design_visual_assets", "manage_assets"]) },
  { key: "storyboard", num: "03", label: "分镜拆段", actions: new Set(["generate_storyboard"]) },
  { key: "produce", num: "04", label: "出片与合片", actions: new Set(["run_segment", "produce_segment", "review_segment", "select_take", "upscale_segment", "rebuild_episode", "assemble_episode"]) },
];

const ACTION_LABELS = {
  create_series: "建剧",
  update_series: "更新剧集设定",
  delete_series: "删除剧集",
  ideate_topics: "爆款选题",
  create_story: "故事创作",
  adapt_source: "长文改编",
  adapt_long_text: "长文改编",
  create_episode: "建集",
  update_episode: "更新分集",
  delete_episode: "删除分集",
  design_plan: "节奏润色（可选）",
  design_short_video: "节奏润色（可选）",
  review_story: "剧情审查",
  audit_story: "剧情审查",
  generate_assets: "视觉定妆",
  design_visual_assets: "视觉定妆",
  manage_assets: "资产库管理",
  generate_storyboard: "分镜设计",
  inspect_episode: "全景检查",
  reset_stale_segments: "清理卡死状态",
  run_segment: "分段出片",
  produce_segment: "分段出片",
  review_segment: "视频审查",
  select_take: "多版选片",
  upscale_segment: "超分增强",
  rebuild_episode: "整集拼片",
  assemble_episode: "整集拼片",
};

const STATUS_LABELS = {
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  draft: "待出片",
  stale_running: "已取消待同步",
};

const SCOPE_LABELS = {
  series: "全剧资产",
  episode: "本集覆盖",
  both: "全剧 + 本集",
};

const ASSET_TYPE_MAP = {
  characters: "character",
  scenes: "scene",
  props: "prop",
};

const state = {
  runs: [],
  nextCursor: null,
  hasMore: false,
  loading: false,
  view: "board", // "board" | "timeline"
  seriesFilter: "all",
  ownerFilter: "all",
  statusFilter: "all",
  search: "",
  showDeleted: false,
  stateLoaded: false,
  summaryDoc: null,
  activeSeriesSet: new Set(),
  activeEpisodeSet: new Set(),
  episodeSummaryByKey: new Map(), // `${series}::${epNo}` -> summary ep object
  seriesDocs: new Map(), // series -> { loaded, loading, doc }
  episodeDocs: new Map(), // `${series}::${epNo}` -> { loaded, loading, doc }
  selectedEpisodeKey: null,
  activeAssetTab: "videos", // "videos" | "storyboards" | "characters" | "scenes" | "props" | "runs"
  videoStatusFilter: "all", // "all" | "completed" | "running" | "stale_running" | "draft" | "failed"
  storyboardFilter: "all", // "all" | "ready" | "missing"
  includeArchivedRuns: false,
  busyAction: "",
  toastMessage: "",
  drawerMode: null, // "run" | "takes" | null
  drawerRunId: null,
  drawerDetail: null,
  drawerLoading: false,
  drawerSegmentKey: null,
  confirmSeries: null,
  confirmCount: 0,
  deletingSeries: false,
  retakeModal: null, // { series, episodeNo, segment, notes, inheritPrev }
};

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function classifyOwner(ownerUserId) {
  const raw = typeof ownerUserId === "string" ? ownerUserId.trim() : "";
  if (raw.startsWith("card:")) {
    const shortId = raw.slice(5, 13);
    return { kind: "card", label: "卡券", badge: shortId ? `卡券 · ${shortId}` : "卡券", full: raw };
  }
  if (!raw || raw === "local-owner") {
    return { kind: "owner", label: "管理员", badge: "管理员", full: raw || "local-owner" };
  }
  return { kind: "user", label: "用户", badge: `用户 · ${raw.slice(0, 8)}`, full: raw };
}

function renderOwnerPill(ownerKind, ownerBadge, ownerFull) {
  if (ownerKind === "card") {
    return `<span class="pill pill-card" title="${esc(ownerFull)}">${esc(ownerBadge)}</span>`;
  }
  if (ownerKind === "user") {
    return `<span class="pill pill-user" title="${esc(ownerFull)}">${esc(ownerBadge)}</span>`;
  }
  return "";
}

function isVideoUrl(url) {
  return /\.(mp4|webm|mov)(\?|$)/i.test(url || "");
}

function isImageUrl(url) {
  return /\.(png|jpe?g|webp|gif)(\?|$)/i.test(url || "");
}

function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(d);
}

function formatDuration(startIso, endIso, status) {
  if (status === "running") return "执行中";
  if (!startIso || !endIso) return "—";
  const ms = new Date(endIso).getTime() - new Date(startIso).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "—";
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}

function showError(msg) {
  const errEl = document.getElementById("error-banner");
  if (!errEl) return;
  if (!msg) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
    return;
  }
  errEl.textContent = msg;
  errEl.classList.remove("hidden");
}

function extractRunMeta(run) {
  const snap = run.snapshot || {};
  const inputs = snap.inputs || {};
  const rawResult = snap.result || {};
  const outputs = rawResult && typeof rawResult === "object" && rawResult.outputs ? rawResult.outputs : rawResult;
  const action = String(inputs.action || outputs?.action || "run_segment");
  const series = String(inputs.series || inputs.series_id || outputs?.series || "未命名剧集").trim() || "未命名剧集";
  const epRaw = inputs.episode_no ?? inputs.episode ?? outputs?.episode_no ?? outputs?.episodeNo;
  const episodeNo = epRaw !== undefined && epRaw !== null && String(epRaw).trim() !== "" ? String(epRaw).trim() : "";
  const segmentKey = String(inputs.segment || inputs.segment_key || inputs.segment_id || outputs?.segment || outputs?.segmentKey || outputs?.segment_key || "").trim();
  const stageObj = STAGES.find((s) => s.actions.has(action)) || STAGES[STAGES.length - 1];

  const videos = [];
  const images = [];
  const seen = new Set();
  const pushMedia = (rawUrl, label, kindHint) => {
    const url = toAdminMediaUrl(rawUrl);
    if (!url || seen.has(url)) return;
    seen.add(url);
    if (kindHint === "video" || isVideoUrl(url)) {
      videos.push({ url, label });
    } else if (kindHint === "image" || isImageUrl(url)) {
      images.push({ url, label });
    }
  };

  if (Array.isArray(outputs?.result)) {
    outputs.result.forEach((u, idx) => {
      if (typeof u === "string") pushMedia(u, segmentKey || (action.includes("episode") ? "整集合片" : `成片 #${idx + 1}`));
    });
  }
  if (typeof outputs?.videoUrl === "string") pushMedia(outputs.videoUrl, segmentKey || "成片视频", "video");
  if (typeof outputs?.video === "string") pushMedia(outputs.video, segmentKey || "成片视频", "video");
  if (typeof outputs?.contactSheet === "string") pushMedia(outputs.contactSheet, `${segmentKey || "分段"} 联系表`, "image");
  if (Array.isArray(outputs?.previewFrames)) {
    outputs.previewFrames.forEach((u, i) => {
      if (typeof u === "string") pushMedia(u, `${segmentKey || "分段"} 关键帧 ${i + 1}`, "image");
    });
  }
  if (Array.isArray(outputs?.boards)) {
    outputs.boards.forEach((b, i) => {
      const img = b?.image || b?.imageUrl || b?.url;
      if (typeof img === "string") pushMedia(img, `分镜板 #${i + 1}`, "image");
    });
  }
  let addedStructuredImages = false;
  if (Array.isArray(outputs?.assets) && outputs.assets.length > 0) {
    outputs.assets.forEach((a, i) => {
      const img = a?.ref?.previewUrl || a?.url || a?.image || a?.imageUrl;
      if (typeof img === "string") {
        pushMedia(img, a?.name || a?.ref?.assetName || `定妆图 #${i + 1}`, "image");
        addedStructuredImages = true;
      }
    });
  }
  if (Array.isArray(outputs?.savedImages) && outputs.savedImages.length > 0) {
    outputs.savedImages.forEach((item, i) => {
      const img = typeof item === "string" ? item : (item?.previewUrl || item?.url || item?.image);
      const lbl = typeof item === "object" && item ? (item.assetName || item.name || item.label) : "";
      if (typeof img === "string") {
        pushMedia(img, lbl || `分镜图 #${i + 1}`, "image");
        addedStructuredImages = true;
      }
    });
  }
  if (!addedStructuredImages && Array.isArray(outputs?.images)) {
    outputs.images.forEach((item, i) => {
      const img = typeof item === "string" ? item : (item?.url || item?.image || item?.imageUrl || item?.previewUrl);
      const lbl = typeof item === "object" && item ? (item.assetName || item.name || item.label || item.title) : "";
      if (typeof img === "string") pushMedia(img, lbl || (action === "generate_storyboard" ? `分镜图 #${i + 1}` : `视觉图 #${i + 1}`), "image");
    });
  }
  if (outputs?.characterSheets && typeof outputs.characterSheets === "object") {
    Object.entries(outputs.characterSheets).forEach(([name, val]) => {
      const img = typeof val === "string" ? val : val?.image || val?.url;
      if (typeof img === "string") pushMedia(img, `角色定妆 · ${name}`, "image");
    });
  }

  const ownerInfo = classifyOwner(run.ownerUserId);

  return {
    run,
    ownerUserId: ownerInfo.full,
    ownerKind: ownerInfo.kind,
    ownerLabel: ownerInfo.label,
    ownerBadge: ownerInfo.badge,
    action,
    actionLabel: ACTION_LABELS[action] || action,
    stageKey: stageObj.key,
    stageLabel: stageObj.label,
    series,
    episodeNo,
    episodeKey: JSON.stringify([ownerInfo.full, series, episodeNo]),
    episodeTitle: episodeNo ? `第 ${episodeNo} 集` : "剧集资产与设定",
    segmentKey,
    errorMessage: snap.error?.message || snap.error?.code || "",
    videos,
    images,
  };
}

function isDeletedMeta(m) {
  if (m.ownerKind !== "owner") return false;
  if (m.run?.status === "running") return false;
  if (!state.stateLoaded) return false;
  if (!m.series || m.series === "未命名剧集") return false;
  if (!state.activeSeriesSet.has(m.series)) return true;
  if (m.episodeNo && !state.activeEpisodeSet.has(`${m.series}::${m.episodeNo}`)) return true;
  return false;
}

function getAllMetas() {
  return state.runs.map((run) => {
    const m = extractRunMeta(run);
    m.isDeleted = isDeletedMeta(m);
    return m;
  });
}

function getFilteredMetas(allMetas, { ignoreSeriesFilter = false } = {}) {
  const q = state.search.trim().toLowerCase();
  return allMetas.filter((m) => {
    if (!state.showDeleted && m.isDeleted) return false;
    if (state.ownerFilter !== "all" && m.ownerKind !== state.ownerFilter) return false;
    if (!ignoreSeriesFilter && state.seriesFilter !== "all" && m.series !== state.seriesFilter) return false;
    if (state.statusFilter !== "all" && m.run.status !== state.statusFilter) return false;
    if (!q) return true;
    return (
      m.series.toLowerCase().includes(q) ||
      m.episodeTitle.toLowerCase().includes(q) ||
      m.segmentKey.toLowerCase().includes(q) ||
      m.actionLabel.toLowerCase().includes(q) ||
      m.action.toLowerCase().includes(q) ||
      m.ownerUserId.toLowerCase().includes(q) ||
      m.ownerLabel.toLowerCase().includes(q) ||
      m.run.packageRunId.toLowerCase().includes(q)
    );
  });
}

function computeSidebarEpisodeProgress(ep) {
  const epCacheKey = ep.episodeNo ? `${ep.series}::${ep.episodeNo}` : "";
  const epEntry = epCacheKey ? state.episodeDocs.get(epCacheKey) : null;
  if (ep.ownerKind === "owner" && epEntry?.doc) {
    const ws = buildEpisodeAssetWorkspace({
      seriesDoc: state.seriesDocs.get(ep.series)?.doc || null,
      episodeDoc: epEntry.doc,
      runs: ep.metas.map((m) => m.run),
      series: ep.series,
      episodeNo: ep.episodeNo,
    });
    return {
      pct: ws.progress.pct,
      label: ws.progress.totalSegments
        ? `${ws.progress.completedCount}/${ws.progress.totalSegments} 段${ws.progress.merged ? " · 已合片" : ""}`
        : `${ws.characters.length + ws.scenes.length + ws.props.length} 项资产`,
      staleCount: ws.progress.staleRunningCount,
    };
  }
  const summaryEp = ep.ownerKind === "owner" && epCacheKey ? state.episodeSummaryByKey.get(epCacheKey) : null;
  if (summaryEp && typeof summaryEp === "object") {
    const segTotal = Number(summaryEp.segmentCount || (summaryEp.segments ? Object.keys(summaryEp.segments).length : 0) || 0);
    const segDone = Number(summaryEp.completedSegments || 0);
    if (segTotal > 0) {
      const merged = Boolean(summaryEp.mergedFile || summaryEp.mergedAt);
      const pct = Math.min(100, Math.round((segDone / segTotal) * 90 + (merged ? 10 : 0)));
      return {
        pct,
        label: `${segDone}/${segTotal} 段${merged ? " · 已合片" : ""}`,
        staleCount: 0,
      };
    }
  }
  const pct = Math.min(100, Math.round((ep.completedStages.size / STAGES.length) * 100));
  return {
    pct,
    label: `成片 ${ep.videoCount} · 视觉 ${ep.imageCount}`,
    staleCount: 0,
  };
}

function groupBySeriesAndEpisode(metas) {
  const seriesMap = new Map();
  for (const m of metas) {
    const groupKey = JSON.stringify([m.ownerUserId, m.series]);
    if (!seriesMap.has(groupKey)) {
      seriesMap.set(groupKey, { series: m.series, ownerUserId: m.ownerUserId, ownerKind: m.ownerKind, episodes: new Map(), latestAt: m.run.createdAt });
    }
    const s = seriesMap.get(groupKey);
    if (m.run.createdAt > s.latestAt) s.latestAt = m.run.createdAt;
    if (!s.episodes.has(m.episodeKey)) {
      s.episodes.set(m.episodeKey, {
        key: m.episodeKey,
        ownerUserId: m.ownerUserId,
        ownerKind: m.ownerKind,
        series: m.series,
        episodeNo: m.episodeNo,
        title: m.episodeTitle,
        isDeleted: Boolean(m.isDeleted),
        metas: [],
        videoUrls: new Set(),
        imageUrls: new Set(),
        videoCount: 0,
        imageCount: 0,
        runningCount: 0,
        failedCount: 0,
        completedStages: new Set(),
        latestAt: m.run.createdAt,
      });
    }
    const ep = s.episodes.get(m.episodeKey);
    ep.metas.push(m);
    if (!m.isDeleted) ep.isDeleted = false;
    for (const v of m.videos) ep.videoUrls.add(v.url);
    for (const img of m.images) ep.imageUrls.add(img.url);
    ep.videoCount = ep.videoUrls.size;
    ep.imageCount = ep.imageUrls.size;
    if (m.run.status === "completed") ep.completedStages.add(m.stageKey);
    if (m.run.status === "running") ep.runningCount += 1;
    if (m.run.status === "failed") ep.failedCount += 1;
    if (m.run.createdAt > ep.latestAt) ep.latestAt = m.run.createdAt;
  }
  return Array.from(seriesMap.values()).map((s) => ({
    series: s.series,
    ownerUserId: s.ownerUserId,
    ownerKind: s.ownerKind,
    latestAt: s.latestAt,
    episodes: Array.from(s.episodes.values()).sort((a, b) => {
      if (!a.episodeNo && b.episodeNo) return 1;
      if (a.episodeNo && !b.episodeNo) return -1;
      const na = Number(a.episodeNo);
      const nb = Number(b.episodeNo);
      if (Number.isFinite(na) && Number.isFinite(nb) && na !== nb) return nb - na;
      return b.latestAt.localeCompare(a.latestAt);
    }),
  }));
}

async function fetchStateShard(key) {
  const res = await fetch(
    `/api/v1/self/packages/${encodeURIComponent(PACKAGE_ID)}/state?key=${encodeURIComponent(key)}`,
    { credentials: "same-origin" },
  );
  if (!res.ok) return null;
  const data = await res.json();
  return data?.value && typeof data.value === "object" ? data.value : null;
}

async function ensureShardsLoadedForEpisode(ep, { force = false } = {}) {
  if (!ep || ep.ownerKind !== "owner" || !ep.series || ep.series === "未命名剧集") return;
  const seriesName = ep.series;
  const epNo = ep.episodeNo;
  const tasks = [];

  const curSeries = state.seriesDocs.get(seriesName);
  if (force || (!curSeries?.loaded && !curSeries?.loading)) {
    state.seriesDocs.set(seriesName, { loaded: false, loading: true, doc: curSeries?.doc || null });
    tasks.push(
      fetchStateShard(seriesStoreKey(seriesName))
        .then((doc) => {
          state.seriesDocs.set(seriesName, { loaded: true, loading: false, doc });
        })
        .catch(() => {
          state.seriesDocs.set(seriesName, { loaded: true, loading: false, doc: null });
        }),
    );
  }

  if (epNo) {
    const epCacheKey = `${seriesName}::${epNo}`;
    const curEp = state.episodeDocs.get(epCacheKey);
    if (force || (!curEp?.loaded && !curEp?.loading)) {
      state.episodeDocs.set(epCacheKey, { loaded: false, loading: true, doc: curEp?.doc || null });
      tasks.push(
        fetchStateShard(episodeStoreKey(seriesName, epNo))
          .then((doc) => {
            state.episodeDocs.set(epCacheKey, { loaded: true, loading: false, doc });
          })
          .catch(() => {
            state.episodeDocs.set(epCacheKey, { loaded: true, loading: false, doc: null });
          }),
      );
    }
  }

  if (tasks.length) {
    await Promise.all(tasks);
    renderMain();
    if (state.drawerMode === "takes") renderDrawer();
  }
}

async function runPackageAction(inputs, label, { asyncWait = false } = {}) {
  if (state.busyAction) return;
  state.busyAction = label || inputs.action || "处理中";
  showError("");
  renderMain();
  if (state.drawerMode === "takes") renderDrawer();
  try {
    const startRes = await fetch(
      `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs`,
      {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ inputs, ...(asyncWait ? { asyncMode: true } : {}) }),
      },
    );
    if (!startRes.ok) {
      const txt = await startRes.text().catch(() => "");
      throw new Error(txt || `HTTP ${startRes.status}`);
    }
    const accepted = await startRes.json();
    const runId = accepted?.packageRunId;
    if (!runId) throw new Error("未返回任务编号");
    if (asyncWait && accepted?.status === "running") {
      state.toastMessage = `${label}已提交后台执行（${runId.slice(0, 8)}），稍后自动刷新`;
      setTimeout(() => {
        if (state.toastMessage && state.toastMessage.includes(runId.slice(0, 8))) {
          state.toastMessage = "";
          renderMain();
        }
      }, 6000);
      await refreshAll({ forceShards: true });
      return;
    }
    let finalDetail = accepted;
    for (let i = 0; i < 60; i += 1) {
      if (finalDetail?.status && finalDetail.status !== "running") break;
      await new Promise((r) => setTimeout(r, 400));
      const pollRes = await fetch(
        `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs/${encodeURIComponent(runId)}`,
        { credentials: "same-origin" },
      );
      if (pollRes.ok) finalDetail = await pollRes.json();
    }
    if (finalDetail?.status === "failed" || finalDetail?.status === "cancelled") {
      throw new Error(finalDetail?.errorMessage || finalDetail?.error?.message || `任务状态：${finalDetail.status}`);
    }
    state.toastMessage = `${label}已完成`;
    setTimeout(() => {
      if (state.toastMessage === `${label}已完成`) {
        state.toastMessage = "";
        renderMain();
      }
    }, 3500);
    await refreshAll({ forceShards: true });
  } catch (err) {
    showError(`${label}失败：${err instanceof Error ? err.message : String(err)}`);
  } finally {
    state.busyAction = "";
    renderMain();
    if (state.drawerMode === "takes") renderDrawer();
  }
}

function getActiveEpisodeFromMetas(metas) {
  const groups = groupBySeriesAndEpisode(metas);
  const allEpisodes = groups.flatMap((g) => g.episodes);
  if (!allEpisodes.length) return { groups, activeEp: null };
  if (!state.selectedEpisodeKey || !allEpisodes.some((e) => e.key === state.selectedEpisodeKey)) {
    state.selectedEpisodeKey = allEpisodes[0].key;
    state.activeAssetTab = allEpisodes[0].episodeNo ? "videos" : "characters";
    state.videoStatusFilter = "all";
    state.storyboardFilter = "all";
  }
  const activeEp = allEpisodes.find((e) => e.key === state.selectedEpisodeKey) || allEpisodes[0];
  return { groups, activeEp };
}

function getActiveWorkspace(activeEp) {
  if (!activeEp || activeEp.ownerKind !== "owner") return null;
  const seriesEntry = state.seriesDocs.get(activeEp.series);
  const epEntry = activeEp.episodeNo ? state.episodeDocs.get(`${activeEp.series}::${activeEp.episodeNo}`) : null;
  if (!seriesEntry?.loaded && !epEntry?.loaded) return null;
  if (!seriesEntry?.doc && !epEntry?.doc) return null;
  return buildEpisodeAssetWorkspace({
    seriesDoc: seriesEntry?.doc || null,
    episodeDoc: epEntry?.doc || null,
    runs: activeEp.metas.map((m) => m.run),
    series: activeEp.series,
    episodeNo: activeEp.episodeNo,
  });
}

function renderKpis(metas) {
  const el = document.getElementById("kpi-strip");
  const seriesCount = new Set(metas.map((m) => JSON.stringify([m.ownerUserId, m.series]))).size;
  const epCount = new Set(metas.filter((m) => m.episodeNo).map((m) => m.episodeKey)).size;
  const runningCount = metas.filter((m) => m.run.status === "running").length;
  const failedCount = metas.filter((m) => m.run.status === "failed").length;
  el.innerHTML = `
    <span class="kpi-pill">剧集 <strong>${seriesCount}</strong></span>
    <span class="kpi-pill">分集 <strong>${epCount}</strong></span>
    <span class="kpi-pill is-running">运行中 <strong>${runningCount}</strong></span>
    <span class="kpi-pill is-failed">失败 <strong>${failedCount}</strong></span>
  `;
}

function renderAssetEntityGrid(items, { kind, series, episodeNo, emptyText, isCharacter = false }) {
  if (!items.length) {
    return `<div class="empty-state">${esc(emptyText)}</div>`;
  }
  const assetType = ASSET_TYPE_MAP[kind] || "character";
  return `
    <div class="asset-entity-grid">
      ${items
        .map((item) => {
          const scopeLabel = SCOPE_LABELS[item.scope] || item.scope;
          const scopeCls = item.scope === "series" ? "pill-completed" : item.scope === "episode" ? "pill-warn" : "pill-running";
          const canPromote = item.scope === "episode" && Boolean(item.assetId || item.mediaUrl);
          const removeScope = item.scope === "episode" ? "episode" : "series";
          return `
          <article class="asset-entity-card">
            <div class="asset-thumb-wrap" ${item.mediaUrl ? `data-lightbox-url="${esc(item.mediaUrl)}" data-lightbox-cap="${esc(`${item.displayName} · ${scopeLabel}`)}"` : ""}>
              ${item.mediaUrl
                ? `<img loading="lazy" src="${esc(item.mediaUrl)}" alt="${esc(item.displayName)}" />`
                : `<div class="asset-thumb-empty">暂无预览图</div>`}
              <span class="pill ${scopeCls} asset-scope-badge">${esc(scopeLabel)}</span>
            </div>
            <div class="asset-card-body">
              <div class="asset-card-title" title="${esc(item.rawName)}">${esc(item.displayName)}</div>
              <div class="asset-card-meta">
                ${item.assetVersion ? `<span>v${esc(item.assetVersion)}</span>` : ""}
                ${item.versionCount > 1 ? `<span>共 ${item.versionCount} 版</span>` : ""}
                ${isCharacter ? (item.voiceUrl ? `<span class="pill pill-completed">已锁音色</span>` : `<span class="pill pill-muted">未锁音色</span>`) : ""}
              </div>
              ${isCharacter && item.voiceUrl ? `
                <div class="voice-strip">
                  <div class="voice-label">${esc(item.voiceName || "绑定音色")}${item.voiceNote ? ` · ${esc(item.voiceNote)}` : ""}</div>
                  <audio controls preload="none" src="${esc(item.voiceUrl)}"></audio>
                </div>` : ""}
              <div class="asset-card-actions">
                ${canPromote ? `<button type="button" class="btn btn-sm btn-accent" data-promote-asset="${esc(JSON.stringify({ series, assetType, ref: item.ref, name: item.displayName }))}" ${state.busyAction ? "disabled" : ""}>升为全剧资产</button>` : ""}
                <button type="button" class="btn btn-sm" data-remove-asset="${esc(JSON.stringify({ series, episodeNo, assetType, scope: removeScope, assetId: item.assetId, name: item.rawName }))}" ${state.busyAction ? "disabled" : ""}>移除</button>
              </div>
            </div>
          </article>`;
        })
        .join("")}
    </div>`;
}

function renderCharactersTab(ws) {
  const overrideNotice = ws.characterAssetsOverride
    ? `<div class="info-banner warn">本集启用了<strong>角色资产覆盖</strong>（仅使用本集挂接的角色，未自动继承全剧角色）。建议把通用主角点「升为全剧资产」，避免跨集断档。</div>`
    : "";
  const voiceBankHtml = ws.voiceBank.length
    ? `
      <div class="sub-block">
        <div class="section-head">
          <h4>独立音色参考库</h4>
          <span class="section-count">${ws.voiceBank.length} 条</span>
        </div>
        <div class="voice-bank-grid">
          ${ws.voiceBank
            .map(
              (v) => `
            <div class="voice-bank-card">
              <div class="asset-card-title">${esc(v.displayName)}</div>
              ${v.mediaUrl ? `<audio controls preload="none" src="${esc(v.mediaUrl)}"></audio>` : `<div class="ledger-sub">无音频预览</div>`}
            </div>`,
            )
            .join("")}
        </div>
      </div>`
    : "";
  return `
    <section class="stage-card">
      <div class="section-head">
        <h3>角色与音色资产库</h3>
        <span class="section-count">共 ${ws.characters.length} 个角色 · 已锁音色 ${ws.boundVoiceCount}/${ws.characters.length}</span>
      </div>
      ${overrideNotice}
      ${renderAssetEntityGrid(ws.characters, {
        kind: "characters",
        series: ws.series,
        episodeNo: ws.episodeNo,
        emptyText: "当前剧集/分集尚未登记角色定妆资产。",
        isCharacter: true,
      })}
      ${voiceBankHtml}
    </section>`;
}

function renderSimpleAssetTab(ws, { kind, title, items, emptyText }) {
  return `
    <section class="stage-card">
      <div class="section-head">
        <h3>${esc(title)}</h3>
        <span class="section-count">共 ${items.length} 项生效资产</span>
      </div>
      ${renderAssetEntityGrid(items, {
        kind,
        series: ws.series,
        episodeNo: ws.episodeNo,
        emptyText,
      })}
    </section>`;
}

function renderStoryboardsTab(ws) {
  const readyCount = ws.progress.storyboardCount;
  const totalCount = ws.progress.totalSegments;
  const filtered = ws.storyboards.filter((sb) => {
    if (state.storyboardFilter === "ready") return sb.hasStoryboard;
    if (state.storyboardFilter === "missing") return !sb.hasStoryboard;
    return true;
  });

  return `
    <section class="stage-card">
      <div class="section-head">
        <h3>分镜台（按段位排序）</h3>
        <div class="chip-row">
          <button type="button" class="filter-chip ${state.storyboardFilter === "all" ? "active" : ""}" data-sb-filter="all">全部 (${totalCount})</button>
          <button type="button" class="filter-chip ${state.storyboardFilter === "ready" ? "active" : ""}" data-sb-filter="ready">已有分镜 (${readyCount})</button>
          <button type="button" class="filter-chip ${state.storyboardFilter === "missing" ? "active" : ""}" data-sb-filter="missing">缺分镜 (${totalCount - readyCount})</button>
        </div>
      </div>
      ${!filtered.length
        ? `<div class="empty-state">当前筛选下没有分镜分段。</div>`
        : `
        <div class="storyboard-grid">
          ${filtered
            .map((sb) => {
              const imgUrl = sb.storyboardUrl || sb.keyframeUrl;
              const metaBits = [
                sb.panelCount ? `${sb.panelCount} 格` : "",
                sb.targetSeconds ? `${sb.targetSeconds}s` : "",
                sb.speakers.length ? sb.speakers.join(" / ") : "",
              ].filter(Boolean);
              return `
              <article class="sb-card">
                <div class="sb-card-head">
                  <span class="seg-badge">${esc(sb.segment)}</span>
                  <span class="pill pill-${esc(sb.effectiveStatus)}">${esc(STATUS_LABELS[sb.effectiveStatus] || sb.effectiveStatus)}</span>
                </div>
                <div class="sb-thumb-wrap" ${imgUrl ? `data-lightbox-url="${esc(imgUrl)}" data-lightbox-cap="${esc(`${sb.segment} 分镜图`)}"` : ""}>
                  ${imgUrl
                    ? `<img loading="lazy" src="${esc(imgUrl)}" alt="${esc(sb.segment)} 分镜" />`
                    : `<div class="asset-thumb-empty">尚未生成分镜图</div>`}
                </div>
                <div class="sb-card-body">
                  ${metaBits.length ? `<div class="sb-meta">${esc(metaBits.join(" · "))}</div>` : ""}
                  ${sb.assetManifest ? `<div class="sb-meta">${esc([
                    sb.assetManifest.cast?.length ? `角色:${sb.assetManifest.cast.join("/")}` : "",
                    sb.assetManifest.location?.length ? `场景:${sb.assetManifest.location.join("/")}` : "",
                    sb.assetManifest.props?.length ? `道具:${sb.assetManifest.props.join("/")}` : "道具:无",
                  ].filter(Boolean).join(" · "))}</div>` : ""}
                  ${sb.dialogueLines.length
                    ? `<div class="sb-dialogue" title="${esc(sb.dialogueLines.join("\n"))}">${esc(sb.dialogueLines.slice(0, 2).join(" / "))}</div>`
                    : sb.brief
                      ? `<div class="sb-dialogue" title="${esc(sb.brief)}">${esc(sb.brief.slice(0, 80))}</div>`
                      : `<div class="ledger-sub">无台词/拍摄简报</div>`}
                  <div class="asset-card-actions">
                    <button type="button" class="btn btn-sm" data-redraw-storyboard="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo, segment: sb.segment }))}" ${state.busyAction ? "disabled" : ""}>重绘分镜</button>
                    <button type="button" class="btn btn-sm btn-accent" data-open-retake="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo, segment: sb.segment, notes: sb.directorReview?.director_notes || "" }))}" ${state.busyAction ? "disabled" : ""}>出这一段</button>
                  </div>
                </div>
              </article>`;
            })
            .join("")}
        </div>`}
    </section>`;
}

function renderVideosTab(ws) {
  const m = ws.mergedEpisode;
  const p = ws.progress;
  const missingPreview = m.missingSegments.slice(0, 12).join("、") + (m.missingSegments.length > 12 ? ` 等共 ${m.missingSegments.length} 段` : "");

  const mergedHeroHtml = `
    <section class="stage-card merged-hero">
      <div class="section-head">
        <div>
          <h3>整集合片位</h3>
          <div class="ledger-sub">
            ${m.mergedFile
              ? `已合成 ${m.mergedSegments.length || m.readyCount} 段 · 更新于 ${esc(formatTime(m.mergedAt))}`
              : `当前版本尚未合片 · 已完成 ${m.readyCount}/${m.totalCount} 段${m.missingSegments.length ? ` · 未完成：${esc(missingPreview)}` : ""}`}
          </div>
        </div>
        <div style="display:flex;gap:8px;align-items:center">
          ${ws.episodeNo ? `<button type="button" class="btn btn-accent" data-assemble-episode="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo, allowPartial: m.missingSegments.length > 0, readyCount: m.readyCount, totalCount: m.totalCount }))}" ${(!m.canAssemble || state.busyAction) ? "disabled" : ""}>${m.mergedFile ? "重新合成整集" : (m.missingSegments.length > 0 ? `预览粗剪（已出 ${m.readyCount}/${m.totalCount} 段）` : "合成整集")}</button>` : ""}
        </div>
      </div>
      ${m.mergedFile
        ? `<div class="merged-video-wrap"><video controls preload="metadata" playsinline src="${esc(m.mergedFile)}"></video></div>`
        : ""}
    </section>`;

  const staleSegs = ws.videos.filter((v) => v.effectiveStatus === "stale_running");
  const staleBannerHtml = staleSegs.length
    ? `<div class="info-banner warn" style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
        <span>检测到 <strong>${staleSegs.length} 个分段</strong>（${esc(staleSegs.map((s) => s.segment).join("、"))}）在分集账本里仍标记为“运行中”，但对应底层任务已取消或失败。</span>
        <button type="button" class="btn btn-sm btn-accent" data-reset-stale="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo }))}" ${state.busyAction ? "disabled" : ""}>一键清理全部卡死状态</button>
      </div>`
    : "";

  const filteredVideos = ws.videos.filter((v) => {
    if (state.videoStatusFilter === "all") return true;
    return v.effectiveStatus === state.videoStatusFilter;
  });

  const filterChips = [
    { key: "all", label: `全部 (${p.totalSegments})` },
    { key: "completed", label: `已完成 (${p.completedCount})` },
    { key: "running", label: `运行中 (${p.runningCount})` },
    ...(p.staleRunningCount ? [{ key: "stale_running", label: `状态待同步 (${p.staleRunningCount})` }] : []),
    { key: "draft", label: `待出片 (${p.draftCount})` },
    ...(p.failedCount ? [{ key: "failed", label: `失败 (${p.failedCount})` }] : []),
  ];

  return `
    ${mergedHeroHtml}
    <section class="stage-card">
      <div class="section-head">
        <h3>分段视频矩阵（每段仅主显当前采纳版）</h3>
        <div class="chip-row">
          ${filterChips
            .map((c) => `<button type="button" class="filter-chip ${state.videoStatusFilter === c.key ? "active" : ""}" data-video-filter="${c.key}">${esc(c.label)}</button>`)
            .join("")}
        </div>
      </div>
      ${staleBannerHtml}
      ${!filteredVideos.length
        ? `<div class="empty-state">当前筛选下没有分段视频。</div>`
        : `
        <div class="video-grid">
          ${filteredVideos
            .map((v) => {
              const qcBits = v.qc
                ? [v.qc.resolution, v.qc.durationSec, v.qc.fps, v.qc.hasAudio ? "有音轨" : "无音轨"].filter(Boolean)
                : [];
              return `
              <article class="media-card ${v.effectiveStatus === "stale_running" ? "is-stale" : ""}">
                <div class="media-viewport">
                  ${v.activeVideoUrl
                    ? `<video controls preload="metadata" playsinline src="${esc(v.activeVideoUrl)}"></video>`
                    : v.storyboardUrl
                      ? `<img loading="lazy" src="${esc(v.storyboardUrl)}" alt="${esc(v.segment)} 分镜占位" class="media-placeholder-img" data-lightbox-url="${esc(v.storyboardUrl)}" data-lightbox-cap="${esc(`${v.segment} 分镜图`)}" />`
                      : `<div class="asset-thumb-empty">${esc(STATUS_LABELS[v.effectiveStatus] || "待出片")}</div>`}
                </div>
                <div class="media-card-body">
                  <div class="media-card-top">
                    <span class="media-card-title"><span class="seg-badge">${esc(v.segment)}</span>${v.totalTakeCount ? ` <span class="ledger-sub">${v.totalTakeCount} 版</span>` : ""}</span>
                    <span class="pill pill-${esc(v.effectiveStatus)}">${esc(STATUS_LABELS[v.effectiveStatus] || v.effectiveStatus)}</span>
                    ${v.productionRoute === "first_frame_refs" ? `<span class="pill pill-accent">${v.panelSplitMode === "per_panel" ? "逐格首帧" : "首帧+参考"}</span>` : ""}
                    ${v.reviewStatus === "passed" ? `<span class="pill pill-completed">已审通过</span>` : (v.reviewStatus === "retake" ? `<span class="pill pill-failed">待重拍</span>` : (v.effectiveStatus === "completed" ? `<span class="pill pill-running">待审片</span>` : ""))}
                  </div>
                  ${qcBits.length ? `<div class="qc-line">${esc(qcBits.join(" · "))}${v.qc && v.qc.warningCount ? ` · <span class="qc-warn">${v.qc.warningCount} 告警</span>` : ""}</div>` : ""}
                  ${v.effectiveStatus === "stale_running" && v.staleReason ? `<div class="stale-reason" title="${esc(v.staleReason)}">原任务已停：${esc(v.staleReason.slice(0, 48))}</div>` : ""}
                  ${v.directorReview?.pendingRetake && v.directorReview?.director_notes ? `<div class="review-note-pill" title="${esc(v.directorReview.director_notes)}">待生效讲戏：${esc(v.directorReview.director_notes.slice(0, 48))}</div>` : ""}
                  ${v.dialogueLines.length ? `<div class="sb-dialogue" title="${esc(v.dialogueLines.join("\n"))}">${esc(v.dialogueLines[0])}</div>` : ""}
                  <div class="asset-card-actions">
                    <button type="button" class="btn btn-sm btn-accent" data-open-retake="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo, segment: v.segment, notes: v.directorReview?.director_notes || "" }))}" ${state.busyAction ? "disabled" : ""}>${v.effectiveStatus === "completed" ? "讲戏重拍" : "出这一段"}</button>
                    ${v.storyboardUrl ? `<button type="button" class="btn btn-sm" data-lightbox-url="${esc(v.storyboardUrl)}" data-lightbox-cap="${esc(`${v.segment} 分镜图`)}">对照分镜</button>` : ""}
                    ${v.totalTakeCount > 1 ? `<button type="button" class="btn btn-sm" data-open-takes="${esc(v.segment)}">选片 (${v.totalTakeCount})</button>` : ""}
                    ${v.effectiveStatus === "stale_running" && v.fallbackTake ? `<button type="button" class="btn btn-sm" data-select-take="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo, segment: v.segment, takeId: v.fallbackTake.takeId }))}" ${state.busyAction ? "disabled" : ""}>恢复上一版</button>` : ""}
                    ${(v.effectiveStatus === "stale_running" || v.effectiveStatus === "running") ? `<button type="button" class="btn btn-sm" data-reset-stale="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo, segment: v.segment }))}" ${state.busyAction ? "disabled" : ""}>重置状态</button>` : ""}
                    ${v.openingSheetUrl ? `<button type="button" class="btn btn-sm" data-lightbox-url="${esc(v.openingSheetUrl)}" data-lightbox-cap="${esc(`${v.segment} 开场3秒密集帧(4fps)`)}">开场帧</button>` : ""}
                    ${v.contactSheetUrl ? `<button type="button" class="btn btn-sm" data-lightbox-url="${esc(v.contactSheetUrl)}" data-lightbox-cap="${esc(`${v.segment} 联系表`)}">联系表</button>` : ""}
                    ${v.packageRunId ? `<button type="button" class="btn btn-sm" data-open-run="${esc(v.packageRunId)}">详情</button>` : ""}
                  </div>
                </div>
              </article>`;
            })
            .join("")}
        </div>`}
    </section>`;
}

function renderRunsTab(activeEp, ws) {
  const archivedCount = ws ? ws.archivedRuns.length : 0;
  const visibleRunIds = ws && !state.includeArchivedRuns
    ? new Set(ws.currentRuns.map((r) => r.packageRunId))
    : null;
  const scopedMetas = visibleRunIds
    ? activeEp.metas.filter((m) => visibleRunIds.has(m.run.packageRunId))
    : activeEp.metas;

  return `
    <section class="stage-card">
      <div class="section-head">
        <div>
          <h3>运行流水与排障</h3>
          <div class="ledger-sub">${ws && !state.includeArchivedRuns && archivedCount ? `已自动折叠删集重建前的 ${archivedCount} 条历史记录` : `共 ${scopedMetas.length} 条运行记录`}</div>
        </div>
        <div style="display:flex;align-items:center;gap:8px">
          ${archivedCount ? `
            <label class="toggle-chip">
              <input type="checkbox" id="include-archived-runs-toggle" ${state.includeArchivedRuns ? "checked" : ""} />
              <span>含重建前历史 (+${archivedCount})</span>
            </label>` : ""}
        </div>
      </div>
      <div class="ledger-list">
        ${scopedMetas
          .map(
            (m) => `
          <div class="ledger-row" data-open-run="${esc(m.run.packageRunId)}">
            <span class="pill pill-${esc(m.run.status)}">${esc(STATUS_LABELS[m.run.status] || m.run.status)}</span>
            <div>
              <div class="ledger-title">${esc(m.actionLabel)}${m.segmentKey ? ` · ${esc(m.segmentKey)}` : ""}</div>
              <div class="ledger-sub">${esc(m.stageLabel)} · ${esc(m.run.packageRunId)}</div>
            </div>
            <div class="ledger-err">${esc(m.errorMessage || (m.videos.length ? `产出 ${m.videos.length} 段视频` : m.images.length ? `产出 ${m.images.length} 张图` : "—"))}</div>
            <div class="ledger-time">${esc(formatTime(m.run.createdAt))}</div>
            <button type="button" class="btn btn-sm" data-open-run="${esc(m.run.packageRunId)}">详情</button>
          </div>`,
          )
          .join("")}
      </div>
    </section>`;
}

function renderFallbackRunsStage(activeEp) {
  const videoCards = [];
  const imageCards = [];
  const seenVideos = new Set();
  const seenImages = new Set();
  for (const m of activeEp.metas) {
    for (const v of m.videos) {
      if (seenVideos.has(v.url)) continue;
      seenVideos.add(v.url);
      videoCards.push({ ...v, meta: m });
    }
    for (const img of m.images) {
      if (seenImages.has(img.url)) continue;
      seenImages.add(img.url);
      imageCards.push({ ...img, meta: m });
    }
  }
  const notice = activeEp.ownerKind !== "owner"
    ? `<div class="info-banner">该分集归属外部${esc(activeEp.ownerLabel)}，管理员看板按运行记录聚合展示；如需查看分段或执行操作，请点上方「管理这集」。</div>`
    : `<div class="info-banner">正在加载本集资产账本，或该分集尚未生成结构化账本档案，当前按运行记录展示。</div>`;

  return `
    ${notice}
    ${videoCards.length ? `
      <section class="stage-card">
        <div class="section-head">
          <h3>成片与分段视频</h3>
          <span class="section-count">${videoCards.length} 条</span>
        </div>
        <div class="video-grid">
          ${videoCards
            .map(
              (vc) => `
            <article class="media-card">
              <div class="media-viewport"><video controls preload="metadata" playsinline src="${esc(vc.url)}"></video></div>
              <div class="media-card-body">
                <div class="media-card-top">
                  <span class="media-card-title">${esc(vc.meta.segmentKey ? `${vc.meta.segmentKey} · ${vc.meta.actionLabel}` : vc.label)}</span>
                  <span class="pill pill-${esc(vc.meta.run.status)}">${esc(STATUS_LABELS[vc.meta.run.status] || vc.meta.run.status)}</span>
                </div>
                <div class="media-card-meta">${esc(formatTime(vc.meta.run.createdAt))}</div>
                <button type="button" class="btn btn-sm" data-open-run="${esc(vc.meta.run.packageRunId)}">查看详情</button>
              </div>
            </article>`,
            )
            .join("")}
        </div>
      </section>` : ""}
    ${imageCards.length ? `
      <section class="stage-card">
        <div class="section-head">
          <h3>视觉素材画廊</h3>
          <span class="section-count">${imageCards.length} 张</span>
        </div>
        <div class="image-grid">
          ${imageCards
            .map(
              (ic) => `
            <figure class="image-card" style="margin:0" data-lightbox-url="${esc(ic.url)}" data-lightbox-cap="${esc(`${ic.label} · ${ic.meta.actionLabel}`)}">
              <img loading="lazy" src="${esc(ic.url)}" alt="${esc(ic.label)}" />
              <figcaption class="image-card-cap"><span>${esc(ic.label)}</span><span>${esc(ic.meta.actionLabel)}</span></figcaption>
            </figure>`,
            )
            .join("")}
        </div>
      </section>` : ""}
    ${renderRunsTab(activeEp, null)}`;
}

function hasActiveFilters() {
  return Boolean(
    state.search.trim() ||
    state.seriesFilter !== "all" ||
    state.ownerFilter !== "all" ||
    state.statusFilter !== "all",
  );
}

function renderEmptyRunsState(totalRunCount) {
  if (totalRunCount > 0 && hasActiveFilters()) {
    const q = state.search.trim();
    const detail = q
      ? `当前搜索词：「${esc(q)}」，已加载记录总计 ${totalRunCount} 条，未命中匹配结果。`
      : `当前筛选条件下未命中匹配结果（已加载记录总计 ${totalRunCount} 条）。`;
    return `<div class="empty-state"><div>${detail}</div><div class="empty-state-actions"><button type="button" class="btn btn-primary" data-clear-filters="1">清空筛选</button></div></div>`;
  }
  return `<div class="empty-state">暂无匹配的短剧工坊任务记录。</div>`;
}

function renderBoard(metas) {
  const { groups, activeEp } = getActiveEpisodeFromMetas(metas);
  if (!activeEp) {
    return renderEmptyRunsState(state.runs.length);
  }

  // Trigger lazy shard fetch for selected local-owner episode
  void ensureShardsLoadedForEpisode(activeEp);

  const sidebarHtml = groups
    .map((g) => {
      const isSeriesDeleted = g.episodes.every((ep) => ep.isDeleted);
      const hasCard = g.episodes.some((ep) => ep.metas.some((m) => m.ownerKind === "card"));
      const hasUser = g.episodes.some((ep) => ep.metas.some((m) => m.ownerKind === "user"));
      const hasOwner = g.episodes.some((ep) => ep.metas.some((m) => m.ownerKind === "owner"));
      const canDelete = !isSeriesDeleted && hasOwner && g.series !== "未命名剧集";
      return `
      <div>
        <div class="series-group-title">
          <span title="${esc(g.series)}">${esc(g.series)}</span>
          <div class="series-group-actions">
            ${hasCard ? `<span class="pill pill-card">卡券</span>` : hasUser ? `<span class="pill pill-user">用户</span>` : ""}
            <span>${g.episodes.length} 项</span>
            ${canDelete ? `<button type="button" class="series-delete-btn" data-delete-series="${esc(g.series)}" data-delete-count="${g.episodes.length}" title="软删除剧集">删除</button>` : ""}
          </div>
        </div>
        <div class="episode-list">
          ${g.episodes
            .map((ep) => {
              const prog = computeSidebarEpisodeProgress(ep);
              const active = ep.key === activeEp.key ? "active" : "";
              return `
              <button type="button" class="episode-card ${active}" data-episode-key="${esc(ep.key)}">
                <div class="episode-card-top">
                  <span>${esc(ep.title)}${ep.isDeleted ? ` <span class="pill pill-deleted">已删除</span>` : ""}</span>
                  ${ep.runningCount ? `<span class="pill pill-running">${ep.runningCount} 运行中</span>` : prog.staleCount ? `<span class="pill pill-warn">${prog.staleCount} 待同步</span>` : `<span class="pill pill-completed">${prog.pct}%</span>`}
                </div>
                <div class="episode-card-meta">
                  <span>${esc(prog.label)}</span>
                  <span>${esc(formatTime(ep.latestAt))}</span>
                </div>
                <div class="mini-bar"><span style="width:${prog.pct}%"></span></div>
              </button>`;
            })
            .join("")}
        </div>
      </div>`;
    })
    .join("");

  const ws = getActiveWorkspace(activeEp);
  let stageBodyHtml = "";

  if (ws) {
    const p = ws.progress;
    const tabs = [
      ...(activeEp.episodeNo ? [{ key: "videos", label: "视频与合片", count: `${p.completedCount}/${p.totalSegments}` }] : []),
      ...(activeEp.episodeNo ? [{ key: "storyboards", label: "分镜台", count: `${p.storyboardCount}/${p.totalSegments}` }] : []),
      { key: "characters", label: "角色与音色", count: `${ws.characters.length}` },
      { key: "scenes", label: "场景库", count: `${ws.scenes.length}` },
      { key: "props", label: "道具库", count: `${ws.props.length}` },
      { key: "runs", label: "运行流水", count: `${ws.currentRuns.length}` },
    ];
    if (!tabs.some((t) => t.key === state.activeAssetTab)) {
      state.activeAssetTab = tabs[0].key;
    }

    let tabContentHtml = "";
    if (state.activeAssetTab === "videos") tabContentHtml = renderVideosTab(ws);
    else if (state.activeAssetTab === "storyboards") tabContentHtml = renderStoryboardsTab(ws);
    else if (state.activeAssetTab === "characters") tabContentHtml = renderCharactersTab(ws);
    else if (state.activeAssetTab === "scenes") tabContentHtml = renderSimpleAssetTab(ws, { kind: "scenes", title: "场景资产库", items: ws.scenes, emptyText: "尚未登记场景设定资产。" });
    else if (state.activeAssetTab === "props") tabContentHtml = renderSimpleAssetTab(ws, { kind: "props", title: "道具资产库", items: ws.props, emptyText: "尚未登记道具设定资产。" });
    else tabContentHtml = renderRunsTab(activeEp, ws);

    const missingVoices = ws.characters.filter((c) => !c.voiceUrl).length;
    const staleCount = ws.progress.staleRunningCount || 0;
    const pipelineStripHtml = activeEp.episodeNo
      ? `
        <div class="pipeline-strip">
          <div class="pipeline-step ${ws.script ? "is-done" : ""}">
            <span class="p-step-num">1</span>
            <div>
              <div class="p-step-title">剧本与设定</div>
              <div class="p-step-sub">${ws.script ? `${ws.script.length} 字` : "待补剧本"}</div>
            </div>
          </div>
          <div class="pipeline-step ${(ws.characters.length || ws.scenes.length) ? (missingVoices ? "is-warn" : "is-done") : ""}">
            <span class="p-step-num">2</span>
            <div>
              <div class="p-step-title">视觉定妆与音色</div>
              <div class="p-step-sub">角色 ${ws.characters.length} · 音色 ${ws.boundVoiceCount}/${ws.characters.length}</div>
            </div>
            ${missingVoices ? `<button type="button" class="btn btn-sm" data-backfill-voices="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo }))}" ${state.busyAction ? "disabled" : ""}>补音色</button>` : ""}
          </div>
          <div class="pipeline-step ${(p.totalSegments > 0 && p.storyboardCount === p.totalSegments) ? "is-done" : (p.storyboardCount > 0 ? "is-warn" : "")}">
            <span class="p-step-num">3</span>
            <div>
              <div class="p-step-title">分镜拆段</div>
              <div class="p-step-sub">${p.storyboardCount}/${p.totalSegments} 段</div>
            </div>
          </div>
          <div class="pipeline-step ${(p.merged || (p.totalSegments > 0 && p.completedCount === p.totalSegments)) ? "is-done" : (staleCount ? "is-warn" : "")}">
            <span class="p-step-num">4</span>
            <div>
              <div class="p-step-title">出片与合片</div>
              <div class="p-step-sub">${p.completedCount}/${p.totalSegments} 段${p.merged ? " · 已合片" : ""}</div>
            </div>
            ${staleCount ? `<button type="button" class="btn btn-sm" data-reset-stale="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo }))}" ${state.busyAction ? "disabled" : ""}>清卡死(${staleCount})</button>` : ""}
          </div>
        </div>`
      : "";

    stageBodyHtml = `
      <section class="stage-card">
        <div class="episode-banner">
          <div>
            <h2>${esc(activeEp.series)} · ${esc(activeEp.title)}</h2>
            <div class="episode-sub">
              ${ws.ratio ? `${esc(ws.ratio)} · ` : ""}完成度 <strong>${p.pct}%</strong> · 角色 ${ws.characters.length}（音色 ${ws.boundVoiceCount}/${ws.characters.length}）· 场景 ${ws.scenes.length} · 道具 ${ws.props.length}${activeEp.episodeNo ? ` · 分镜 ${p.storyboardCount}/${p.totalSegments} · 视频 ${p.completedCount}/${p.totalSegments}` : ""}
            </div>
          </div>
          <div style="display:flex;gap:8px;align-items:center">
            ${state.busyAction ? `<span class="pill pill-running">${esc(state.busyAction)}...</span>` : ""}
            ${state.toastMessage ? `<span class="pill pill-completed">${esc(state.toastMessage)}</span>` : ""}
          </div>
        </div>
        ${pipelineStripHtml}
        <div class="asset-tabs" role="tablist">
          ${tabs
            .map(
              (t) => `
            <button type="button" class="asset-tab ${state.activeAssetTab === t.key ? "active" : ""}" data-asset-tab="${t.key}">
              <span>${esc(t.label)}</span>
              <span class="asset-tab-count">${esc(t.count)}</span>
            </button>`,
            )
            .join("")}
        </div>
      </section>
      ${tabContentHtml}`;
  } else {
    stageBodyHtml = `
      <section class="stage-card">
        <div class="episode-banner">
          <div>
            <h2>${esc(activeEp.series)} · ${esc(activeEp.title)}</h2>
            ${activeEp.episodeNo && activeEp.metas[0]?.ownerKind !== "owner"
              ? `<button type="button" class="btn btn-secondary" data-manage-owner="${esc(activeEp.metas[0].ownerUserId)}" data-manage-key="${esc(activeEp.series + " #" + activeEp.episodeNo)}">管理这集</button>` : ""}
            <div class="episode-sub">共 ${activeEp.metas.length} 次动作 · ${activeEp.videoCount} 段视频 · ${activeEp.imageCount} 张图 · 最近更新 ${esc(formatTime(activeEp.latestAt))}</div>
          </div>
        </div>
      </section>
      ${renderFallbackRunsStage(activeEp)}`;
  }

  return `
    <div class="board-layout">
      <aside class="series-sidebar">
        <div class="sidebar-head">
          <span>剧集与分集</span>
          <span class="section-count">${groups.length} 部剧</span>
        </div>
        <div class="series-tree">${sidebarHtml}</div>
      </aside>
      <div class="episode-stage">${stageBodyHtml}</div>
    </div>`;
}

function renderTimeline(metas) {
  if (!metas.length) {
    return renderEmptyRunsState(state.runs.length);
  }
  return `
    <section class="stage-card">
      <div class="section-head">
        <h3>全部短剧工坊任务时间线</h3>
        <span class="section-count">共 ${metas.length} 条</span>
      </div>
      <div class="ledger-list">
        ${metas
          .map(
            (m) => `
          <div class="ledger-row" data-open-run="${esc(m.run.packageRunId)}">
            <span class="pill pill-${esc(m.run.status)}">${esc(STATUS_LABELS[m.run.status] || m.run.status)}</span>
            <div>
              <div class="ledger-title">${esc(m.series)} · ${esc(m.episodeTitle)}${renderOwnerPill(m.ownerKind, m.ownerBadge, m.ownerUserId)}${m.isDeleted ? ` <span class="pill pill-deleted">已删除</span>` : ""}${m.segmentKey ? ` · ${esc(m.segmentKey)}` : ""} · ${esc(m.actionLabel)}</div>
            </div>
            <div class="ledger-err">${esc(m.errorMessage || (m.videos.length ? `产出 ${m.videos.length} 段视频` : m.images.length ? `产出 ${m.images.length} 张图` : "—"))}</div>
            <div class="ledger-time">${esc(formatTime(m.run.createdAt))}</div>
            <button type="button" class="btn btn-sm" data-open-run="${esc(m.run.packageRunId)}">审片详情</button>
          </div>`,
          )
          .join("")}
      </div>
    </section>`;
}

function syncSeriesSelect(allMetas) {
  const sel = document.getElementById("series-select");
  if (!sel) return;
  const baseMetas = getFilteredMetas(allMetas, { ignoreSeriesFilter: true });
  const counts = new Map();
  for (const m of baseMetas) {
    counts.set(m.series, (counts.get(m.series) || 0) + 1);
  }
  const names = Array.from(counts.keys());
  if (state.seriesFilter !== "all" && !counts.has(state.seriesFilter)) {
    state.seriesFilter = "all";
  }
  sel.innerHTML = [
    `<option value="all"${state.seriesFilter === "all" ? " selected" : ""}>全部剧集（${names.length}）</option>`,
    ...names.map(
      (name) =>
        `<option value="${esc(name)}"${state.seriesFilter === name ? " selected" : ""}>${esc(name)}（${counts.get(name)}）</option>`,
    ),
  ].join("");
}

function syncOwnerSelect(allMetas) {
  const sel = document.getElementById("owner-select");
  if (!sel) return;
  const visible = state.showDeleted ? allMetas : allMetas.filter((m) => !m.isDeleted);
  const cardCount = visible.filter((m) => m.ownerKind === "card").length;
  const userCount = visible.filter((m) => m.ownerKind === "user").length;
  const ownerCount = visible.filter((m) => m.ownerKind === "owner").length;
  sel.innerHTML = [
    `<option value="all"${state.ownerFilter === "all" ? " selected" : ""}>全部来源（${visible.length}）</option>`,
    `<option value="card"${state.ownerFilter === "card" ? " selected" : ""}>仅卡券（${cardCount}）</option>`,
    `<option value="user"${state.ownerFilter === "user" ? " selected" : ""}>仅普通用户（${userCount}）</option>`,
    `<option value="owner"${state.ownerFilter === "owner" ? " selected" : ""}>仅管理员（${ownerCount}）</option>`,
  ].join("");
}

function renderMain() {
  const allMetas = getAllMetas();
  const deletedCount = allMetas.filter((m) => m.isDeleted).length;
  const badge = document.getElementById("deleted-count-badge");
  if (badge) {
    badge.textContent = String(deletedCount);
    badge.classList.toggle("hidden", deletedCount === 0);
  }
  syncOwnerSelect(allMetas);
  syncSeriesSelect(allMetas);
  const metas = getFilteredMetas(allMetas);
  renderKpis(metas);
  const main = document.getElementById("main-content");
  const content = state.view === "board" ? renderBoard(metas) : renderTimeline(metas);
  const loadMore = state.hasMore
    ? `<div class="load-more-wrap"><button type="button" id="load-more-btn" class="btn">加载更多历史任务</button></div>`
    : "";
  main.innerHTML = content + loadMore;
}

function renderTakesDrawer() {
  const drawer = document.getElementById("detail-drawer");
  const metas = getFilteredMetas(getAllMetas());
  const { activeEp } = getActiveEpisodeFromMetas(metas);
  const ws = getActiveWorkspace(activeEp);
  const seg = ws?.videos.find((v) => v.segment === state.drawerSegmentKey);
  if (!ws || !seg) {
    drawer.innerHTML = `
      <div class="drawer-head">
        <strong>未找到分段版本记录</strong>
        <button type="button" class="btn btn-sm" id="close-drawer-btn">关闭</button>
      </div>`;
    return;
  }

  drawer.innerHTML = `
    <div class="drawer-head">
      <div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="seg-badge">${esc(seg.segment)}</span>
          <strong>多版视频对比与选片（共 ${seg.takes.length} 版）</strong>
        </div>
        <div class="ledger-sub" style="margin-top:4px">${esc(ws.series)} · 第 ${esc(ws.episodeNo)} 集 · 点击「采纳此版」即可切换本段生效视频</div>
      </div>
      <button type="button" class="btn btn-sm" id="close-drawer-btn">关闭</button>
    </div>
    <div class="drawer-body">
      ${seg.takes
        .map((t) => {
          const qcBits = t.qc ? [t.qc.resolution, t.qc.durationSec, t.qc.fps, t.qc.hasAudio ? "有音轨" : "无音轨"].filter(Boolean) : [];
          return `
          <div class="take-card ${t.isActive ? "is-active" : ""}">
            <div class="take-card-head">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                <strong>版本 #${t.index}</strong>
                ${t.isActive ? `<span class="pill pill-completed">当前采纳</span>` : ""}
                ${t.productionRoute === "first_frame_refs" ? `<span class="pill pill-accent">${t.panelSplitMode === "per_panel" ? "逐格首帧" : "首帧+参考"}</span>` : ""}
                <span class="pill pill-${esc(t.status)}">${esc(STATUS_LABELS[t.status] || t.status)}</span>
              </div>
              <span class="ledger-sub">${esc(formatTime(t.at))}</span>
            </div>
            ${t.videoUrl ? `<video controls preload="metadata" playsinline style="width:100%;max-height:240px;border-radius:6px;background:#000" src="${esc(t.videoUrl)}"></video>` : `<div class="ledger-sub">${esc(t.error || "无成片视频")}</div>`}
            ${qcBits.length ? `<div class="qc-line">${esc(qcBits.join(" · "))}</div>` : ""}
            <div class="asset-card-actions">
              ${t.status === "completed" && !t.isActive ? `<button type="button" class="btn btn-sm btn-accent" data-select-take="${esc(JSON.stringify({ series: ws.series, episodeNo: ws.episodeNo, segment: seg.segment, takeId: t.takeId }))}" ${state.busyAction ? "disabled" : ""}>采纳此版</button>` : ""}
              ${t.packageRunId ? `<button type="button" class="btn btn-sm" data-open-run="${esc(t.packageRunId)}">查看运行详情</button>` : ""}
            </div>
          </div>`;
        })
        .join("")}
    </div>`;
}

function renderDrawer() {
  const backdrop = document.getElementById("drawer-backdrop");
  const drawer = document.getElementById("detail-drawer");
  if (!state.drawerMode) {
    backdrop.classList.add("hidden");
    drawer.classList.add("hidden");
    return;
  }
  backdrop.classList.remove("hidden");
  drawer.classList.remove("hidden");

  if (state.drawerMode === "takes") {
    renderTakesDrawer();
    return;
  }

  if (state.drawerLoading || !state.drawerDetail) {
    drawer.innerHTML = `
      <div class="drawer-head">
        <strong>正在加载审片详情...</strong>
        <button type="button" class="btn btn-sm" id="close-drawer-btn">关闭</button>
      </div>`;
    return;
  }
  const d = state.drawerDetail;
  const meta = extractRunMeta({
    packageRunId: d.packageRunId,
    ownerUserId: d.ownerUserId,
    status: d.status,
    createdAt: d.createdAt,
    updatedAt: d.updatedAt,
    snapshot: { inputs: d.inputs, result: d.result, error: d.error, logs: d.logs },
  });
  const outputs = d.result && typeof d.result === "object" && d.result.outputs ? d.result.outputs : d.result;
  const scriptText = typeof outputs?.script === "string" ? outputs.script : "";
  const qcData = outputs?.qc;

  drawer.innerHTML = `
    <div class="drawer-head">
      <div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="pill pill-${esc(d.status)}">${esc(STATUS_LABELS[d.status] || d.status)}</span>
          ${renderOwnerPill(meta.ownerKind, meta.ownerBadge, meta.ownerUserId)}
          <strong>${esc(d.view?.title || meta.actionLabel)}</strong>
        </div>
        <div class="ledger-sub" style="margin-top:4px">${esc(d.packageRunId)} · 来源：${esc(meta.ownerUserId)} · ${esc(formatTime(d.createdAt))} · ${esc(formatDuration(d.createdAt, d.updatedAt, d.status))}</div>
      </div>
      <div style="display:flex;gap:6px">
        ${d.status === "running" ? `<button type="button" class="btn btn-sm btn-danger" id="cancel-run-btn">取消任务</button>` : ""}
        <button type="button" class="btn btn-sm" id="close-drawer-btn">关闭</button>
      </div>
    </div>
    <div class="drawer-body">
      ${d.error ? `<div class="error-banner"><strong>${esc(d.error.code || "执行失败")}</strong>：${esc(d.error.message || "")}</div>` : ""}

      ${meta.videos.length ? `
        <div class="drawer-section">
          <h4>成片视频</h4>
          ${meta.videos.map((v) => `<video controls playsinline style="width:100%;max-height:360px;border-radius:8px;background:#000" src="${esc(v.url)}"></video>`).join("")}
        </div>` : ""}

      ${meta.images.length ? `
        <div class="drawer-section">
          <h4>关键帧 / 分镜 / 定妆图（点击放大）</h4>
          <div class="frame-strip">
            ${meta.images.map((img) => `<img src="${esc(img.url)}" alt="${esc(img.label)}" data-lightbox-url="${esc(img.url)}" data-lightbox-cap="${esc(img.label)}" />`).join("")}
          </div>
        </div>` : ""}

      ${d.view?.summaryFields?.length ? `
        <div class="drawer-section">
          <h4>任务上下文</h4>
          <div class="kv-grid">
            ${d.view.summaryFields.map((f) => `<div class="kv-item"><div class="kv-label">${esc(f.label)}</div><div class="kv-val">${esc(f.value)}</div></div>`).join("")}
          </div>
        </div>` : ""}

      ${d.childRuns?.length ? `
        <div class="drawer-section">
          <h4>关联底层场景运行（点击跳转到场景运行记录）</h4>
          ${d.childRuns
            .map(
              (c) => `
            <button type="button" class="child-run-btn" data-jump-workflow-run="${esc(c.runId)}">
              <div>
                <div style="font-weight:700;font-size:12.5px">${esc(c.runTitle || c.workflowName || c.sceneId)}</div>
                <div class="ledger-sub">${esc(c.sceneId)} · ${c.stepCount} 步 · ${c.outputCount} 产物</div>
              </div>
              <span class="pill pill-${c.status === "completed" ? "completed" : c.status === "failed" ? "failed" : "running"}">${esc(c.status)} →</span>
            </button>`,
            )
            .join("")}
        </div>` : ""}

      ${scriptText ? `
        <details class="drawer-section">
          <summary style="cursor:pointer;font-weight:700">提示词 / 分段脚本（点击展开）</summary>
          <pre class="pre-box">${esc(scriptText)}</pre>
        </details>` : ""}

      ${qcData ? `
        <details class="drawer-section">
          <summary style="cursor:pointer;font-weight:700">质检报告（QC）</summary>
          <pre class="pre-box">${esc(JSON.stringify(qcData, null, 2))}</pre>
        </details>` : ""}

      ${d.logs?.length ? `
        <details class="drawer-section">
          <summary style="cursor:pointer;font-weight:700">执行日志（${d.logs.length} 条）</summary>
          <pre class="pre-box">${esc(d.logs.map((l) => `[${l.level || "info"}] ${l.message || ""}`).join("\n"))}</pre>
        </details>` : ""}

      <details class="drawer-section">
        <summary style="cursor:pointer;font-weight:700">原始输入与结果 JSON</summary>
        <pre class="pre-box">${esc(JSON.stringify({ inputs: d.inputs, result: d.result }, null, 2))}</pre>
      </details>
    </div>`;
}

async function fetchRuns(cursor) {
  state.loading = true;
  showError("");
  try {
    const collected = cursor ? [...state.runs] : [];
    const seenIds = new Set(collected.map((x) => x.packageRunId));
    let cur = cursor || null;
    let hasMore = false;
    const maxPages = cursor ? 1 : 20;
    for (let page = 0; page < maxPages; page += 1) {
      const qs = `?limit=100${cur ? `&cursor=${encodeURIComponent(cur)}` : ""}`;
      const res = await fetch(`/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs${qs}`, {
        credentials: "same-origin",
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const items = Array.isArray(data.items) ? data.items : (Array.isArray(data.runs) ? data.runs : []);
      for (const it of items) {
        if (!seenIds.has(it.packageRunId)) {
          seenIds.add(it.packageRunId);
          collected.push(it);
        }
      }
      cur = data.nextCursor || null;
      hasMore = Boolean(data.hasMore && cur);
      if (!hasMore || !items.length) break;
    }
    state.runs = collected;
    state.nextCursor = cur;
    state.hasMore = hasMore;
    renderMain();
  } catch (err) {
    showError(`加载短剧工坊记录失败：${err instanceof Error ? err.message : String(err)}`);
  } finally {
    state.loading = false;
  }
}

async function openDrawer(runId) {
  state.drawerMode = "run";
  state.drawerRunId = runId;
  state.drawerDetail = null;
  state.drawerLoading = true;
  renderDrawer();
  try {
    const res = await fetch(
      `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/admin-runs/${encodeURIComponent(runId)}`,
      { credentials: "same-origin" },
    );
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    state.drawerDetail = await res.json();
  } catch (err) {
    showError(`读取详情失败：${err instanceof Error ? err.message : String(err)}`);
    state.drawerMode = null;
    state.drawerRunId = null;
  } finally {
    state.drawerLoading = false;
    renderDrawer();
  }
}

function openTakesDrawer(segmentKey) {
  state.drawerMode = "takes";
  state.drawerSegmentKey = segmentKey;
  renderDrawer();
}

function closeDrawer() {
  state.drawerMode = null;
  state.drawerRunId = null;
  state.drawerDetail = null;
  state.drawerSegmentKey = null;
  renderDrawer();
}

async function cancelActiveRun() {
  if (!state.drawerRunId) return;
  try {
    const res = await fetch(
      `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs/${encodeURIComponent(state.drawerRunId)}/cancel`,
      {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: "管理员在短剧工坊审片台取消" }),
      },
    );
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    await refreshAll({ forceShards: true });
    await openDrawer(state.drawerRunId);
  } catch (err) {
    showError(`取消任务失败：${err instanceof Error ? err.message : String(err)}`);
  }
}

function openRetakeModal(payload) {
  state.retakeModal = {
    series: payload.series,
    episodeNo: payload.episodeNo,
    segment: payload.segment,
    notes: payload.notes || "",
    inheritPrev: false,
  };
  const modal = document.getElementById("retake-modal");
  const title = document.getElementById("retake-title");
  const textarea = document.getElementById("retake-notes-input");
  const routeSelect = document.getElementById("retake-route-select");
  const inheritChk = document.getElementById("retake-inherit-prev");
  if (!modal || !title || !textarea || !inheritChk) return;
  title.textContent = `${payload.segment} · 出片 / 讲戏重拍`;
  textarea.value = payload.notes || "";
  if (routeSelect) routeSelect.value = "ref2va";
  inheritChk.checked = false;
  modal.classList.remove("hidden");
  textarea.focus();
}

function closeRetakeModal() {
  state.retakeModal = null;
  const modal = document.getElementById("retake-modal");
  if (modal) modal.classList.add("hidden");
}

function submitRetakeModal() {
  if (!state.retakeModal) return;
  const textarea = document.getElementById("retake-notes-input");
  const routeSelect = document.getElementById("retake-route-select");
  const inheritChk = document.getElementById("retake-inherit-prev");
  const notes = textarea ? textarea.value.trim() : "";
  const routeRaw = routeSelect ? String(routeSelect.value || "ref2va") : "ref2va";
  const inheritPrev = inheritChk ? Boolean(inheritChk.checked) : false;
  const { series, episodeNo, segment } = state.retakeModal;
  const routeInputs = routeRaw === "first_frame_refs:first_panel"
    ? { production_route: "first_frame_refs", panel_split_mode: "first_panel" }
    : routeRaw === "first_frame_refs:per_panel"
      ? { production_route: "first_frame_refs", panel_split_mode: "per_panel" }
      : {};
  closeRetakeModal();
  void runPackageAction(
    {
      action: "run_segment",
      series,
      episode_no: episodeNo,
      segment,
      ...(notes ? { director_notes: notes } : {}),
      ...routeInputs,
      inherit_prev_last_frame: inheritPrev,
    },
    `提交 ${segment} 出片`,
    { asyncWait: true },
  );
}

function openDeleteConfirm(series, count) {
  state.confirmSeries = series;
  state.confirmCount = count;
  const modal = document.getElementById("confirm-modal");
  const desc = document.getElementById("confirm-desc");
  const okBtn = document.getElementById("confirm-ok-btn");
  const cancelBtn = document.getElementById("confirm-cancel-btn");
  if (!modal || !desc || !okBtn || !cancelBtn) return;
  desc.textContent = `确定软删除剧集「${series}」吗？将从当前剧集列表移除（含 ${count} 项分集/全局档案），历史运行记录与底层素材不会丢失，勾选右上角「显示已删除」可随时回看。`;
  okBtn.disabled = false;
  cancelBtn.disabled = false;
  okBtn.textContent = "确认删除";
  modal.classList.remove("hidden");
}

function closeDeleteConfirm() {
  if (state.deletingSeries) return;
  state.confirmSeries = null;
  state.confirmCount = 0;
  const modal = document.getElementById("confirm-modal");
  if (modal) modal.classList.add("hidden");
}

async function executeDeleteSeries() {
  const series = state.confirmSeries;
  if (!series || state.deletingSeries) return;
  state.deletingSeries = true;
  const okBtn = document.getElementById("confirm-ok-btn");
  const cancelBtn = document.getElementById("confirm-cancel-btn");
  if (okBtn) {
    okBtn.disabled = true;
    okBtn.textContent = "删除中...";
  }
  if (cancelBtn) cancelBtn.disabled = true;
  showError("");
  try {
    const startRes = await fetch(
      `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs`,
      {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ inputs: { action: "delete_series", series } }),
      },
    );
    if (!startRes.ok) {
      const txt = await startRes.text().catch(() => "");
      throw new Error(txt || `HTTP ${startRes.status}`);
    }
    const accepted = await startRes.json();
    const runId = accepted?.packageRunId;
    if (!runId) throw new Error("未返回任务编号");
    let finalDetail = accepted;
    for (let i = 0; i < 40; i += 1) {
      if (finalDetail?.status && finalDetail.status !== "running") break;
      await new Promise((r) => setTimeout(r, 350));
      const pollRes = await fetch(
        `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs/${encodeURIComponent(runId)}`,
        { credentials: "same-origin" },
      );
      if (pollRes.ok) finalDetail = await pollRes.json();
    }
    if (finalDetail?.status === "failed" || finalDetail?.status === "cancelled") {
      throw new Error(finalDetail?.errorMessage || finalDetail?.error || `任务状态：${finalDetail.status}`);
    }
    if (state.seriesFilter === series) state.seriesFilter = "all";
    state.selectedEpisodeKey = null;
    state.deletingSeries = false;
    closeDeleteConfirm();
    await refreshAll({ forceShards: true });
  } catch (err) {
    state.deletingSeries = false;
    closeDeleteConfirm();
    showError(`删除剧集「${series}」失败：${err instanceof Error ? err.message : String(err)}`);
  }
}

function openLightbox(url, caption) {
  const lb = document.getElementById("lightbox");
  document.getElementById("lightbox-img").src = url;
  document.getElementById("lightbox-caption").textContent = caption || "";
  lb.classList.remove("hidden");
}

function closeLightbox() {
  document.getElementById("lightbox").classList.add("hidden");
  document.getElementById("lightbox-img").src = "";
}

async function fetchActiveState() {
  try {
    const val = await fetchStateShard("episode-state");
    if (!val) return;
    state.summaryDoc = val;
    const seriesSet = new Set();
    const episodeSet = new Set();
    const epSummaryMap = new Map();
    if (Array.isArray(val.seriesList)) {
      for (const s of val.seriesList) {
        if (typeof s === "string" && s.trim()) seriesSet.add(s.trim());
      }
    }
    if (val.series && typeof val.series === "object") {
      for (const [k, obj] of Object.entries(val.series)) {
        if (obj && typeof obj === "object" && obj.deleted) continue;
        const name = obj && typeof obj === "object" && typeof obj.series === "string" && obj.series.trim() ? obj.series.trim() : k.trim();
        if (name) seriesSet.add(name);
      }
    }
    if (val.episodes && typeof val.episodes === "object") {
      for (const [k, obj] of Object.entries(val.episodes)) {
        if (obj && typeof obj === "object" && obj.deleted) continue;
        let seriesName = obj && typeof obj === "object" && typeof obj.series === "string" ? obj.series.trim() : "";
        let epNo = obj && typeof obj === "object" && (obj.episode_no ?? obj.episodeNo) != null
          ? String(obj.episode_no ?? obj.episodeNo).trim()
          : "";
        if ((!seriesName || !epNo) && k.includes("#")) {
          const idx = k.lastIndexOf("#");
          if (!seriesName) seriesName = k.slice(0, idx).trim();
          if (!epNo) epNo = k.slice(idx + 1).trim();
        }
        if (seriesName) {
          seriesSet.add(seriesName);
          if (epNo) {
            const epCacheKey = `${seriesName}::${epNo}`;
            episodeSet.add(epCacheKey);
            epSummaryMap.set(epCacheKey, obj);
          }
        }
      }
    }
    state.activeSeriesSet = seriesSet;
    state.activeEpisodeSet = episodeSet;
    state.episodeSummaryByKey = epSummaryMap;
    state.stateLoaded = true;
  } catch {
    // 读取状态失败时回退为不过滤，避免误隐藏记录
  }
}

async function refreshAll({ forceShards = false } = {}) {
  if (forceShards) {
    state.seriesDocs.clear();
    state.episodeDocs.clear();
  }
  await Promise.all([fetchActiveState(), fetchRuns()]);
  renderMain();
}

document.addEventListener("click", (e) => {
  const target = e.target;
  if (!(target instanceof Element)) return;

  const tab = target.closest("[data-view]");
  if (tab) {
    state.view = tab.getAttribute("data-view") || "board";
    document.querySelectorAll(".view-tab").forEach((b) => b.classList.toggle("active", b === tab));
    renderMain();
    return;
  }

  const clearFiltersBtn = target.closest("[data-clear-filters]");
  if (clearFiltersBtn) {
    state.search = "";
    state.seriesFilter = "all";
    state.ownerFilter = "all";
    state.statusFilter = "all";
    state.selectedEpisodeKey = null;
    const sInput = document.getElementById("search-input");
    const stSelect = document.getElementById("status-select");
    const owSelect = document.getElementById("owner-select");
    const srSelect = document.getElementById("series-select");
    if (sInput) sInput.value = "";
    if (stSelect) stSelect.value = "all";
    if (owSelect) owSelect.value = "all";
    if (srSelect) srSelect.value = "all";
    renderMain();
    return;
  }

  const assetTab = target.closest("[data-asset-tab]");
  if (assetTab) {
    state.activeAssetTab = assetTab.getAttribute("data-asset-tab") || "videos";
    renderMain();
    return;
  }

  const vidFilter = target.closest("[data-video-filter]");
  if (vidFilter) {
    state.videoStatusFilter = vidFilter.getAttribute("data-video-filter") || "all";
    renderMain();
    return;
  }

  const sbFilter = target.closest("[data-sb-filter]");
  if (sbFilter) {
    state.storyboardFilter = sbFilter.getAttribute("data-sb-filter") || "all";
    renderMain();
    return;
  }

  const promoteBtn = target.closest("[data-promote-asset]");
  if (promoteBtn) {
    e.stopPropagation();
    try {
      const payload = JSON.parse(promoteBtn.getAttribute("data-promote-asset") || "{}");
      void runPackageAction(
        {
          action: "manage_assets",
          asset_op: "upsert",
          save_scope: "series",
          series: payload.series,
          asset_type: payload.assetType,
          asset_ref: payload.ref,
          asset_name: payload.name,
        },
        `将「${payload.name}」升为全剧资产`,
      );
    } catch {
      // ignore invalid payload
    }
    return;
  }

  const removeBtn = target.closest("[data-remove-asset]");
  if (removeBtn) {
    e.stopPropagation();
    try {
      const payload = JSON.parse(removeBtn.getAttribute("data-remove-asset") || "{}");
      if (!window.confirm(`确定从${payload.scope === "episode" ? "本集" : "全剧"}资产库移除「${payload.name}」吗？（不会删除底层素材文件）`)) return;
      void runPackageAction(
        {
          action: "manage_assets",
          asset_op: "remove",
          save_scope: payload.scope,
          series: payload.series,
          ...(payload.scope === "episode" && payload.episodeNo ? { episode_no: payload.episodeNo } : {}),
          asset_type: payload.assetType,
          ...(payload.assetId ? { asset_id: payload.assetId } : { asset_name: payload.name }),
        },
        `移除资产「${payload.name}」`,
      );
    } catch {
      // ignore
    }
    return;
  }

  const selectTakeBtn = target.closest("[data-select-take]");
  if (selectTakeBtn) {
    e.stopPropagation();
    try {
      const payload = JSON.parse(selectTakeBtn.getAttribute("data-select-take") || "{}");
      void runPackageAction(
        {
          action: "select_take",
          series: payload.series,
          episode_no: payload.episodeNo,
          segment: payload.segment,
          take_id: payload.takeId,
        },
        `切换 ${payload.segment} 采纳版本`,
      );
    } catch {
      // ignore
    }
    return;
  }

  const assembleBtn = target.closest("[data-assemble-episode]");
  if (assembleBtn) {
    e.stopPropagation();
    try {
      const payload = JSON.parse(assembleBtn.getAttribute("data-assemble-episode") || "{}");
      const msg = payload.allowPartial
        ? `确定先合成《${payload.series}》第 ${payload.episodeNo} 集的已完成分段（${payload.readyCount}/${payload.totalCount} 段）做粗剪预览吗？`
        : `确定合成《${payload.series}》第 ${payload.episodeNo} 集的全部已完成分段吗？`;
      if (!window.confirm(msg)) return;
      void runPackageAction(
        {
          action: "assemble_episode",
          series: payload.series,
          episode_no: payload.episodeNo,
          ...(payload.allowPartial ? { allow_partial: true } : {}),
        },
        payload.allowPartial ? `预览粗剪第 ${payload.episodeNo} 集` : `合成第 ${payload.episodeNo} 集`,
      );
    } catch {
      // ignore
    }
    return;
  }

  const redrawSbBtn = target.closest("[data-redraw-storyboard]");
  if (redrawSbBtn) {
    e.stopPropagation();
    try {
      const payload = JSON.parse(redrawSbBtn.getAttribute("data-redraw-storyboard") || "{}");
      if (!window.confirm(`确定重绘 ${payload.segment} 的分镜图吗？（将原地更新该段，不清空其他段）`)) return;
      void runPackageAction(
        {
          action: "generate_storyboard",
          series: payload.series,
          episode_no: payload.episodeNo,
          segment: payload.segment,
        },
        `重绘 ${payload.segment} 分镜`,
        { asyncWait: true },
      );
    } catch {
      // ignore
    }
    return;
  }

  const resetStaleBtn = target.closest("[data-reset-stale]");
  if (resetStaleBtn) {
    e.stopPropagation();
    try {
      const payload = JSON.parse(resetStaleBtn.getAttribute("data-reset-stale") || "{}");
      const desc = payload.segment
        ? `确定重置 ${payload.segment} 的卡死运行状态吗？（有历史完成版会自动恢复，否则重置为待出片）`
        : `确定一键清理本集所有卡死的 running 分段状态吗？`;
      if (!window.confirm(desc)) return;
      void runPackageAction(
        {
          action: "reset_stale_segments",
          series: payload.series,
          episode_no: payload.episodeNo,
          ...(payload.segment ? { segment: payload.segment, force: true } : { force: true }),
        },
        payload.segment ? `重置 ${payload.segment} 状态` : "清理卡死状态",
      );
    } catch {
      // ignore
    }
    return;
  }

  const backfillVoiceBtn = target.closest("[data-backfill-voices]");
  if (backfillVoiceBtn) {
    e.stopPropagation();
    try {
      const payload = JSON.parse(backfillVoiceBtn.getAttribute("data-backfill-voices") || "{}");
      void runPackageAction(
        {
          action: "generate_assets",
          series: payload.series,
          episode_no: payload.episodeNo,
          asset_scope: "仅角色音色",
        },
        "补生成角色音色",
        { asyncWait: true },
      );
    } catch {
      // ignore
    }
    return;
  }

  const openRetakeBtn = target.closest("[data-open-retake]");
  if (openRetakeBtn) {
    e.stopPropagation();
    try {
      const payload = JSON.parse(openRetakeBtn.getAttribute("data-open-retake") || "{}");
      openRetakeModal(payload);
    } catch {
      // ignore
    }
    return;
  }

  if (target.id === "retake-cancel-btn" || target.id === "retake-modal") {
    closeRetakeModal();
    return;
  }

  if (target.id === "retake-ok-btn") {
    submitRetakeModal();
    return;
  }

  const openTakesBtn = target.closest("[data-open-takes]");
  if (openTakesBtn) {
    e.stopPropagation();
    const segKey = openTakesBtn.getAttribute("data-open-takes");
    if (segKey) openTakesDrawer(segKey);
    return;
  }

  const delSeriesBtn = target.closest("[data-delete-series]");
  if (delSeriesBtn) {
    e.stopPropagation();
    const s = delSeriesBtn.getAttribute("data-delete-series");
    const c = Number(delSeriesBtn.getAttribute("data-delete-count") || 0);
    if (s) openDeleteConfirm(s, c);
    return;
  }

  if (target.id === "confirm-cancel-btn" || target.id === "confirm-modal") {
    closeDeleteConfirm();
    return;
  }

  if (target.id === "confirm-ok-btn") {
    void executeDeleteSeries();
    return;
  }

  const epBtn = target.closest("[data-episode-key]");
  if (epBtn) {
    const nextKey = epBtn.getAttribute("data-episode-key");
    if (nextKey !== state.selectedEpisodeKey) {
      state.selectedEpisodeKey = nextKey;
      state.videoStatusFilter = "all";
      state.storyboardFilter = "all";
      state.includeArchivedRuns = false;
    }
    renderMain();
    return;
  }

  const lbEl = target.closest("[data-lightbox-url]");
  if (lbEl) {
    openLightbox(lbEl.getAttribute("data-lightbox-url"), lbEl.getAttribute("data-lightbox-cap"));
    return;
  }

  const jumpBtn = target.closest("[data-jump-workflow-run]");
  if (jumpBtn) {
    const runId = jumpBtn.getAttribute("data-jump-workflow-run");
    if (runId && window.parent && window.parent !== window) {
      window.parent.postMessage({ type: "zane:open-workflow-run", runId }, window.location.origin);
    }
    return;
  }

  const openRunEl = target.closest("[data-open-run]");
  if (openRunEl) {
    const runId = openRunEl.getAttribute("data-open-run");
    if (runId) void openDrawer(runId);
    return;
  }

  if (target.id === "close-drawer-btn" || target.id === "drawer-backdrop") {
    closeDrawer();
    return;
  }

  if (target.id === "cancel-run-btn") {
    void cancelActiveRun();
    return;
  }

  if (target.id === "load-more-btn" && state.nextCursor) {
    void fetchRuns(state.nextCursor);
    return;
  }

  if (target.id === "lightbox-close" || target.id === "lightbox") {
    closeLightbox();
  }
});

document.addEventListener("change", (e) => {
  const target = e.target;
  if (!(target instanceof HTMLInputElement)) return;
  if (target.id === "include-archived-runs-toggle") {
    state.includeArchivedRuns = Boolean(target.checked);
    renderMain();
  }
});

const searchInputEl = document.getElementById("search-input");
if (searchInputEl) {
  if (searchInputEl.value) searchInputEl.value = "";
  const unlockSearchInput = () => {
    searchInputEl.removeAttribute("readonly");
  };
  searchInputEl.addEventListener("pointerdown", unlockSearchInput);
  searchInputEl.addEventListener("focus", unlockSearchInput);
  searchInputEl.addEventListener("keydown", unlockSearchInput);
  searchInputEl.addEventListener("input", (e) => {
    state.search = e.target.value || "";
    renderMain();
  });
}

document.getElementById("status-select").addEventListener("change", (e) => {
  state.statusFilter = e.target.value || "all";
  renderMain();
});

document.getElementById("owner-select")?.addEventListener("change", (e) => {
  state.ownerFilter = e.target.value || "all";
  state.selectedEpisodeKey = null;
  renderMain();
});

document.getElementById("series-select")?.addEventListener("change", (e) => {
  state.seriesFilter = e.target.value || "all";
  state.selectedEpisodeKey = null;
  renderMain();
});

document.getElementById("show-deleted-toggle")?.addEventListener("change", (e) => {
  state.showDeleted = Boolean(e.target.checked);
  renderMain();
});

document.getElementById("refresh-btn").addEventListener("click", () => {
  void refreshAll({ forceShards: true });
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!document.getElementById("retake-modal")?.classList.contains("hidden")) {
      closeRetakeModal();
    } else if (!document.getElementById("confirm-modal")?.classList.contains("hidden")) {
      closeDeleteConfirm();
    } else if (!document.getElementById("lightbox").classList.contains("hidden")) {
      closeLightbox();
    } else if (state.drawerMode) {
      closeDrawer();
    }
  }
});

void refreshAll();
