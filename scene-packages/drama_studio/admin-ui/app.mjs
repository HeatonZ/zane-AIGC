/**
 * 短剧工坊独立管理端 UI（100% 由 drama_studio 场景包自行维护，与管理端宿主代码解耦）。
 * 通过标准受控 API 读取本包运行记录与详情，并通过 postMessage 与宿主桥接跳转到底层场景运行。
 */

const PACKAGE_ID = new URLSearchParams(window.location.search).get("packageId") || "drama_studio";

const STAGES = [
  { key: "ideate", num: "01", label: "剧本与设定", actions: new Set(["create_series", "update_series", "delete_series", "ideate_topics", "create_story", "adapt_source", "adapt_long_text", "create_episode", "update_episode", "delete_episode", "design_plan", "design_short_video"]) },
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
  generate_assets: "视觉定妆",
  design_visual_assets: "视觉定妆",
  manage_assets: "资产库管理",
  generate_storyboard: "分镜设计",
  produce_segment: "分段出片",
  select_take: "多版选片",
  upscale_segment: "超分增强",
  rebuild_episode: "整集拼片",
  assemble_episode: "整集拼片",
};

const STATUS_LABELS = {
  running: "运行中",
  completed: "已完成",
  failed: "失败",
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
  activeSeriesSet: new Set(),
  activeEpisodeSet: new Set(),
  selectedEpisodeKey: null,
  selectedStageKey: null,
  drawerRunId: null,
  drawerDetail: null,
  drawerLoading: false,
  confirmSeries: null,
  confirmCount: 0,
  deletingSeries: false,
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

function toAdminMediaUrl(url) {
  if (typeof url !== "string" || !url.trim()) return "";
  const trimmed = url.trim();
  if (trimmed.startsWith("/api/v1/self/runs/")) {
    return trimmed.replace("/api/v1/self/runs/", "/api/v1/runs/");
  }
  return trimmed;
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

function extractRunMeta(run) {
  const snap = run.snapshot || {};
  const inputs = snap.inputs || {};
  const rawResult = snap.result || {};
  const outputs = (rawResult && typeof rawResult === "object" && rawResult.outputs) ? rawResult.outputs : rawResult;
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
    episodeTitle: episodeNo ? `第 ${episodeNo} 集` : "剧集全局与起稿",
    segmentKey,
    errorMessage: snap.error?.message || snap.error?.code || "",
    videos,
    images,
  };
}

function isDeletedMeta(m) {
  // 外部卡券/普通用户的剧集档案在各自独立状态空间，不能用管理员自身的 episode-state 判删除；运行中任务也永不隐藏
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

function groupBySeriesAndEpisode(metas) {
  const seriesMap = new Map();
  for (const m of metas) {
    const groupKey = JSON.stringify([m.ownerUserId, m.series]);
    if (!seriesMap.has(groupKey)) {
      seriesMap.set(groupKey, { series: m.series, episodes: new Map(), latestAt: m.run.createdAt });
    }
    const s = seriesMap.get(groupKey);
    if (m.run.createdAt > s.latestAt) s.latestAt = m.run.createdAt;
    if (!s.episodes.has(m.episodeKey)) {
      s.episodes.set(m.episodeKey, {
        key: m.episodeKey,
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
    ep.imageCount = ep.imageUrls.size;
    if (m.run.status === "running") ep.runningCount += 1;
    if (m.run.status === "failed") ep.failedCount += 1;
    if (m.run.createdAt > ep.latestAt) ep.latestAt = m.run.createdAt;
  }
  return Array.from(seriesMap.values()).map((s) => ({
    series: s.series,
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

function renderKpis(metas) {
  const el = document.getElementById("kpi-strip");
  const seriesCount = new Set(metas.map((m) => JSON.stringify([m.ownerUserId, m.series]))).size;
  const epCount = new Set(metas.filter((m) => m.episodeNo).map((m) => m.episodeKey)).size;
  const videoCount = metas.reduce((acc, m) => acc + m.videos.length, 0);
  const runningCount = metas.filter((m) => m.run.status === "running").length;
  const failedCount = metas.filter((m) => m.run.status === "failed").length;
  el.innerHTML = `
    <span class="kpi-pill">剧集 <strong>${seriesCount}</strong></span>
    <span class="kpi-pill">分集 <strong>${epCount}</strong></span>
    <span class="kpi-pill is-ok">成片视频 <strong>${videoCount}</strong></span>
    <span class="kpi-pill is-running">运行中 <strong>${runningCount}</strong></span>
    <span class="kpi-pill is-failed">失败 <strong>${failedCount}</strong></span>
  `;
}

function renderBoard(metas) {
  const groups = groupBySeriesAndEpisode(metas);
  const allEpisodes = groups.flatMap((g) => g.episodes);
  if (!allEpisodes.length) {
    return `<div class="empty-state">暂无匹配的短剧工坊任务记录。</div>`;
  }
  if (!state.selectedEpisodeKey || !allEpisodes.some((e) => e.key === state.selectedEpisodeKey)) {
    state.selectedEpisodeKey = allEpisodes[0].key;
    state.selectedStageKey = null;
  }
  const activeEp = allEpisodes.find((e) => e.key === state.selectedEpisodeKey) || allEpisodes[0];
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
              const pct = Math.min(100, Math.round((ep.completedStages.size / STAGES.length) * 100));
              const active = ep.key === activeEp.key ? "active" : "";
              return `
              <button type="button" class="episode-card ${active}" data-episode-key="${esc(ep.key)}">
                <div class="episode-card-top">
                  <span>${esc(ep.title)}${ep.isDeleted ? ` <span class="pill pill-deleted">已删除</span>` : ""}</span>
                  ${ep.runningCount ? `<span class="pill pill-running">${ep.runningCount} 运行中</span>` : ep.failedCount ? `<span class="pill pill-failed">${ep.failedCount} 失败</span>` : `<span class="pill pill-completed">${ep.metas.length} 条</span>`}
                </div>
                <div class="episode-card-meta">
                  <span>成片 ${ep.videoCount}</span>
                  <span>视觉 ${ep.imageCount}</span>
                  <span>${esc(formatTime(ep.latestAt))}</span>
                </div>
                <div class="mini-bar"><span style="width:${pct}%"></span></div>
              </button>`;
            })
            .join("")}
        </div>
      </div>`;
    })
    .join("");

  const stageCardsHtml = STAGES.map((st) => {
    const stageRuns = activeEp.metas.filter((m) => m.stageKey === st.key);
    const hasRunning = stageRuns.some((m) => m.run.status === "running");
    const hasCompleted = stageRuns.some((m) => m.run.status === "completed");
    const hasFailed = stageRuns.some((m) => m.run.status === "failed");
    const stClass = hasRunning ? "st-running" : hasCompleted ? "st-completed" : hasFailed ? "st-failed" : "";
    const selected = state.selectedStageKey === st.key ? "selected" : "";
    const summary = !stageRuns.length
      ? "未执行"
      : hasRunning
        ? `进行中 · ${stageRuns.length} 次`
        : hasCompleted
          ? `已完成 · ${stageRuns.length} 次`
          : `失败 · ${stageRuns.length} 次`;
    return `
      <button type="button" class="pipeline-step ${stClass} ${selected}" data-stage-key="${st.key}">
        <div class="pipeline-step-num">STEP ${st.num}</div>
        <div class="pipeline-step-name">${esc(st.label)}</div>
        <div class="pipeline-step-meta">${esc(summary)}</div>
      </button>`;
  }).join("");

  const scopedMetas = state.selectedStageKey
    ? activeEp.metas.filter((m) => m.stageKey === state.selectedStageKey)
    : activeEp.metas;

  const videoCards = [];
  const imageCards = [];
  const seenVideos = new Set();
  const seenImages = new Set();
  for (const m of scopedMetas) {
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
  videoCards.sort((a, b) => (a.meta.segmentKey || "zz").localeCompare(b.meta.segmentKey || "zz", "zh-CN", { numeric: true }));

  const videosSectionHtml = videoCards.length
    ? `
      <section class="stage-card">
        <div class="section-head">
          <h3>成片与分段视频审片</h3>
          <span class="section-count">共 ${videoCards.length} 条可播视频</span>
        </div>
        <div class="video-grid">
          ${videoCards
            .map(
              (vc) => `
            <article class="media-card">
              <div class="media-viewport">
                <video controls preload="metadata" playsinline src="${esc(vc.url)}"></video>
              </div>
              <div class="media-card-body">
                <div class="media-card-top">
                  <span class="media-card-title">${esc(vc.meta.segmentKey ? `${vc.meta.segmentKey} · ${vc.meta.actionLabel}` : vc.label)}</span>
                  <span class="pill pill-${esc(vc.meta.run.status)}">${esc(STATUS_LABELS[vc.meta.run.status] || vc.meta.run.status)}</span>
                </div>
                <div class="media-card-meta">${esc(formatTime(vc.meta.run.createdAt))} · ${esc(formatDuration(vc.meta.run.createdAt, vc.meta.run.updatedAt, vc.meta.run.status))}</div>
                <button type="button" class="btn btn-sm" data-open-run="${esc(vc.meta.run.packageRunId)}">查看审片与底层运行</button>
              </div>
            </article>`,
            )
            .join("")}
        </div>
      </section>`
    : "";

  const imagesSectionHtml = imageCards.length
    ? `
      <section class="stage-card">
        <div class="section-head">
          <h3>定妆 / 分镜 / 关键帧画廊</h3>
          <span class="section-count">共 ${imageCards.length} 张图片 · 点击放大</span>
        </div>
        <div class="image-grid">
          ${imageCards
            .map(
              (ic) => `
            <figure class="image-card" style="margin:0" data-lightbox-url="${esc(ic.url)}" data-lightbox-cap="${esc(`${ic.label} · ${ic.meta.actionLabel}`)}">
              <img loading="lazy" src="${esc(ic.url)}" alt="${esc(ic.label)}" />
              <figcaption class="image-card-cap">
                <span>${esc(ic.label)}</span>
                <span>${esc(ic.meta.actionLabel)}</span>
              </figcaption>
            </figure>`,
            )
            .join("")}
        </div>
      </section>`
    : "";

  const ledgerHtml = `
    <section class="stage-card">
      <div class="section-head">
        <h3>${state.selectedStageKey ? `${esc(STAGES.find((s) => s.key === state.selectedStageKey)?.label || "")} · 任务记录` : "本集全部动作记录"}</h3>
        <div style="display:flex;align-items:center;gap:8px">
          <span class="section-count">${scopedMetas.length} 条</span>
          ${state.selectedStageKey ? `<button type="button" class="btn btn-sm" id="clear-stage-btn">查看全部阶段</button>` : ""}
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

  return `
    <div class="board-layout">
      <aside class="series-sidebar">
        <div class="sidebar-head">
          <span>剧集与分集</span>
          <span class="section-count">${groups.length} 部剧</span>
        </div>
        <div class="series-tree">${sidebarHtml}</div>
      </aside>
      <div class="episode-stage">
        <section class="stage-card">
          <div class="episode-banner">
            <div>
              <h2>${esc(activeEp.series)} · ${esc(activeEp.title)}</h2>
              ${activeEp.episodeNo && activeEp.metas[0].ownerKind !== "owner"
                ? `<button type="button" class="btn btn-secondary" data-manage-owner="${esc(activeEp.metas[0].ownerUserId)}" data-manage-key="${esc(activeEp.series + " #" + activeEp.episodeNo)}">管理这集</button>` : ""}
              <div class="episode-sub">共 ${activeEp.metas.length} 次动作 · ${activeEp.videoCount} 段成片 · ${activeEp.imageCount} 张视觉素材 · 最近更新 ${esc(formatTime(activeEp.latestAt))}</div>
            </div>
          </div>
          <div class="pipeline-grid">${stageCardsHtml}</div>
        </section>
        ${videosSectionHtml}
        ${imagesSectionHtml}
        ${ledgerHtml}
      </div>
    </div>`;
}

function renderTimeline(metas) {
  if (!metas.length) {
    return `<div class="empty-state">暂无匹配的短剧工坊任务记录。</div>`;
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

function renderDrawer() {
  const backdrop = document.getElementById("drawer-backdrop");
  const drawer = document.getElementById("detail-drawer");
  if (!state.drawerRunId) {
    backdrop.classList.add("hidden");
    drawer.classList.add("hidden");
    return;
  }
  backdrop.classList.remove("hidden");
  drawer.classList.remove("hidden");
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
  const outputs = (d.result && typeof d.result === "object" && d.result.outputs) ? d.result.outputs : d.result;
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

      ${(d.view?.summaryFields?.length) ? `
        <div class="drawer-section">
          <h4>任务上下文</h4>
          <div class="kv-grid">
            ${d.view.summaryFields.map((f) => `<div class="kv-item"><div class="kv-label">${esc(f.label)}</div><div class="kv-val">${esc(f.value)}</div></div>`).join("")}
          </div>
        </div>` : ""}

      ${(d.childRuns?.length) ? `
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

      ${(d.logs?.length) ? `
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
  const errEl = document.getElementById("error-banner");
  errEl.classList.add("hidden");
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
    errEl.textContent = `加载短剧工坊记录失败：${err instanceof Error ? err.message : String(err)}`;
    errEl.classList.remove("hidden");
  } finally {
    state.loading = false;
  }
}

async function openDrawer(runId) {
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
    const errEl = document.getElementById("error-banner");
    errEl.textContent = `读取详情失败：${err instanceof Error ? err.message : String(err)}`;
    errEl.classList.remove("hidden");
    state.drawerRunId = null;
  } finally {
    state.drawerLoading = false;
    renderDrawer();
  }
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
    await fetchRuns();
    await openDrawer(state.drawerRunId);
  } catch (err) {
    const errEl = document.getElementById("error-banner");
    errEl.textContent = `取消任务失败：${err instanceof Error ? err.message : String(err)}`;
    errEl.classList.remove("hidden");
  }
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
  const errEl = document.getElementById("error-banner");
  if (okBtn) {
    okBtn.disabled = true;
    okBtn.textContent = "删除中...";
  }
  if (cancelBtn) cancelBtn.disabled = true;
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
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
      if (pollRes.ok) {
        finalDetail = await pollRes.json();
      }
    }
    if (finalDetail?.status === "failed" || finalDetail?.status === "cancelled") {
      throw new Error(finalDetail?.errorMessage || finalDetail?.error || `任务状态：${finalDetail.status}`);
    }
    if (state.seriesFilter === series) {
      state.seriesFilter = "all";
    }
    if (state.selectedEpisodeKey) {
      state.selectedEpisodeKey = null;
      state.selectedStageKey = null;
    }
    state.deletingSeries = false;
    closeDeleteConfirm();
    await Promise.all([fetchActiveState(), fetchRuns()]);
    renderMain();
  } catch (err) {
    state.deletingSeries = false;
    closeDeleteConfirm();
    if (errEl) {
      errEl.textContent = `删除剧集「${series}」失败：${err instanceof Error ? err.message : String(err)}`;
      errEl.classList.remove("hidden");
    }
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
    state.selectedEpisodeKey = epBtn.getAttribute("data-episode-key");
    state.selectedStageKey = null;
    renderMain();
    return;
  }

  const stageBtn = target.closest("[data-stage-key]");
  if (stageBtn) {
    const k = stageBtn.getAttribute("data-stage-key");
    state.selectedStageKey = state.selectedStageKey === k ? null : k;
    renderMain();
    return;
  }

  if (target.id === "clear-stage-btn") {
    state.selectedStageKey = null;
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
    state.drawerRunId = null;
    state.drawerDetail = null;
    renderDrawer();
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

document.getElementById("search-input").addEventListener("input", (e) => {
  state.search = e.target.value || "";
  renderMain();
});

document.getElementById("status-select").addEventListener("change", (e) => {
  state.statusFilter = e.target.value || "all";
  renderMain();
});

async function fetchActiveState() {
  try {
    const res = await fetch(
      `/api/v1/self/packages/${encodeURIComponent(PACKAGE_ID)}/state?key=episode-state`,
      { credentials: "same-origin" },
    );
    if (!res.ok) return;
    const data = await res.json();
    const val = data?.value;
    if (!val || typeof val !== "object") return;
    const seriesSet = new Set();
    const episodeSet = new Set();
    if (Array.isArray(val.seriesList)) {
      for (const s of val.seriesList) {
        if (typeof s === "string" && s.trim()) seriesSet.add(s.trim());
      }
    }
    if (val.series && typeof val.series === "object") {
      for (const [k, obj] of Object.entries(val.series)) {
        if (obj && typeof obj === "object" && obj.deleted) continue;
        const name = (obj && typeof obj === "object" && typeof obj.series === "string" && obj.series.trim()) ? obj.series.trim() : k.trim();
        if (name) seriesSet.add(name);
      }
    }
    if (val.episodes && typeof val.episodes === "object") {
      for (const [k, obj] of Object.entries(val.episodes)) {
        if (obj && typeof obj === "object" && obj.deleted) continue;
        let seriesName = (obj && typeof obj === "object" && typeof obj.series === "string") ? obj.series.trim() : "";
        let epNo = (obj && typeof obj === "object" && (obj.episode_no ?? obj.episodeNo) != null)
          ? String(obj.episode_no ?? obj.episodeNo).trim()
          : "";
        if ((!seriesName || !epNo) && k.includes("#")) {
          const idx = k.lastIndexOf("#");
          if (!seriesName) seriesName = k.slice(0, idx).trim();
          if (!epNo) epNo = k.slice(idx + 1).trim();
        }
        if (seriesName) {
          seriesSet.add(seriesName);
          if (epNo) episodeSet.add(`${seriesName}::${epNo}`);
        }
      }
    }
    state.activeSeriesSet = seriesSet;
    state.activeEpisodeSet = episodeSet;
    state.stateLoaded = true;
  } catch {
    // 读取状态失败时回退为不过滤，避免误隐藏记录
  }
}

document.getElementById("owner-select")?.addEventListener("change", (e) => {
  state.ownerFilter = e.target.value || "all";
  state.selectedEpisodeKey = null;
  state.selectedStageKey = null;
  renderMain();
});

document.getElementById("series-select")?.addEventListener("change", (e) => {
  state.seriesFilter = e.target.value || "all";
  state.selectedEpisodeKey = null;
  state.selectedStageKey = null;
  renderMain();
});

document.getElementById("show-deleted-toggle")?.addEventListener("change", (e) => {
  state.showDeleted = Boolean(e.target.checked);
  renderMain();
});

document.getElementById("refresh-btn").addEventListener("click", () => {
  void Promise.all([fetchActiveState(), fetchRuns()]);
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!document.getElementById("confirm-modal")?.classList.contains("hidden")) {
      closeDeleteConfirm();
    } else if (!document.getElementById("lightbox").classList.contains("hidden")) {
      closeLightbox();
    } else if (state.drawerRunId) {
      state.drawerRunId = null;
      state.drawerDetail = null;
      renderDrawer();
    }
  }
});

void Promise.all([fetchActiveState(), fetchRuns()]).then(() => renderMain());
