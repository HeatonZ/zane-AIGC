// Pure formatting, grouping, and label helpers for drama_studio admin-ui.

export const STATUS_LABELS = {
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  draft: "待出片",
  stale_running: "已取消待同步",
};

export const SCOPE_LABELS = {
  series: "全剧资产",
  episode: "本集覆盖",
  both: "全剧 + 本集",
};

export const ASSET_TYPE_MAP = {
  characters: "character",
  scenes: "scene",
  props: "prop",
};


export function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function classifyOwner(ownerUserId) {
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

export function renderOwnerPill(ownerKind, ownerBadge, ownerFull) {
  if (ownerKind === "card") {
    return `<span class="pill pill-card" title="${esc(ownerFull)}">${esc(ownerBadge)}</span>`;
  }
  if (ownerKind === "user") {
    return `<span class="pill pill-user" title="${esc(ownerFull)}">${esc(ownerBadge)}</span>`;
  }
  return "";
}

export function isVideoUrl(url) {
  return /\.(mp4|webm|mov)(\?|$)/i.test(url || "");
}

export function isImageUrl(url) {
  return /\.(png|jpe?g|webp|gif)(\?|$)/i.test(url || "");
}

export function formatTime(iso) {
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

export function formatDuration(startIso, endIso, status) {
  if (status === "running") return "执行中";
  if (!startIso || !endIso) return "—";
  const ms = new Date(endIso).getTime() - new Date(startIso).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "—";
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}


export function groupBySeriesAndEpisode(metas) {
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

