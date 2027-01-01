/**
 * 故事分镜工坊独立管理端 UI（P2，100% 由 story_video 场景包自行维护，与管理端宿主解耦）。
 */

const PACKAGE_ID = new URLSearchParams(window.location.search).get("packageId") || "story_video";

const STAGES = [
  { key: "story", num: "01", label: "文案与设定", actions: new Set(["ideate_topics", "write_story", "adapt_source", "create_series", "update_series", "delete_series", "create_story", "update_story", "delete_story"]) },
  { key: "assets", num: "02", label: "资产库", actions: new Set(["generate_assets", "manage_assets"]) },
  { key: "media", num: "03", label: "配音与分镜", actions: new Set(["synthesize_voice", "generate_bgm", "produce_frame", "select_frame_take"]) },
  { key: "cover", num: "04", label: "封面制作", actions: new Set(["generate_cover", "select_cover_take"]) },
  { key: "assemble", num: "05", label: "成片合成", actions: new Set(["assemble_story", "create_story_video"]) },
];

const ACTION_LABELS = {
  create_story_video: "一键直出",
  ideate_topics: "爆款选题",
  write_story: "内置编剧",
  adapt_source: "长文改编",
  create_series: "建系列",
  update_series: "更新系列",
  delete_series: "删除系列",
  create_story: "建故事",
  update_story: "更新故事",
  delete_story: "删除故事",
  generate_assets: "资产定妆",
  manage_assets: "资产管理",
  upsert_narrator: "保存说书人",
  list_narrators: "查询说书人",
  delete_narrator: "删除说书人",
  synthesize_voice: "旁白配音",
  generate_bgm: "配套音乐",
  produce_frame: "分镜出图",
  select_frame_take: "分镜选片",
  generate_cover: "封面出图",
  select_cover_take: "封面选片",
  assemble_story: "成片合成",
};
const STATUS_LABELS = { running: "运行中", completed: "已完成", failed: "失败" };

const state = {
  runs: [],
  narrators: {},
  nextCursor: null,
  hasMore: false,
  view: "board",
  seriesFilter: "all",
  ownerFilter: "all",
  statusFilter: "all",
  search: "",
  selectedStoryKey: null,
  drawerRunId: null,
  drawerDetail: null,
  confirmTarget: null,
  confirmBusy: false,
  narratorForm: {
    editingId: null,
    narratorId: "",
    name: "",
    tags: "",
    description: "",
    voiceReferenceUrl: "",
    voiceReferenceText: "",
    voiceInstruct: "",
    voice: "",
    generateVoiceSample: false,
    sampleText: "",
    clearVoiceReference: false,
    uploading: false,
    saving: false,
  },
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

function renderOwnerBadge(ownerKind, ownerBadge, ownerFull) {
  if (ownerKind === "card") {
    return ` <span class="badge badge-card" title="${esc(ownerFull)}">${esc(ownerBadge)}</span>`;
  }
  if (ownerKind === "user") {
    return ` <span class="badge badge-user" title="${esc(ownerFull)}">${esc(ownerBadge)}</span>`;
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

function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(d);
}

function extractMeta(run) {
  const snap = run.snapshot || {};
  const inputs = snap.inputs || {};
  const rawRes = snap.result || {};
  const outputs = rawRes.outputs && typeof rawRes.outputs === "object" ? rawRes.outputs : rawRes;
  const action = String(inputs.action || outputs.action || "create_story_video");
  const series = String(inputs.series || outputs.series || "单篇直出").trim() || "单篇直出";
  const epRaw = inputs.episode_no ?? outputs.episodeNo ?? outputs.episode_no ?? "";
  const episodeNo = String(epRaw).trim() || (action === "create_story_video" ? run.packageRunId.slice(-6) : "1");
  const stage = STAGES.find((s) => s.actions.has(action)) || STAGES[STAGES.length - 1];

  const videos = [];
  const covers = [];
  const images = [];
  const audios = [];
  const seen = new Set();

  const pushUnique = (list, rawUrl, label) => {
    const url = toAdminMediaUrl(rawUrl);
    if (!url || seen.has(url)) return;
    seen.add(url);
    list.push({ url, label });
  };

  if (typeof outputs.video === "string") pushUnique(videos, outputs.video, `${ACTION_LABELS[action] || action} 成片`);
  if (Array.isArray(outputs.result)) {
    outputs.result.forEach((u, i) => {
      if (typeof u === "string") pushUnique(videos, u, `成片 #${i + 1}`);
    });
  }
  if (typeof outputs.cover === "string") {
    pushUnique(covers, outputs.cover, `封面 ${outputs.takeId || ""}`.trim());
  }
  if (typeof outputs.characterReferenceImage === "string") {
    pushUnique(images, outputs.characterReferenceImage, "主角定妆参考图");
  }
  if (typeof outputs.image === "string" && outputs.image !== outputs.cover) {
    pushUnique(images, outputs.image, `${outputs.frameId || "分镜"} ${outputs.takeId || ""}`.trim());
  }
  if (Array.isArray(outputs.images)) {
    outputs.images.forEach((u, i) => {
      if (typeof u === "string") pushUnique(images, u, `分镜 #${i + 1}`);
    });
  }
  if (Array.isArray(outputs.assets)) {
    outputs.assets.forEach((a, i) => {
      const u = typeof a === "string"
        ? a
        : (a?.url || a?.previewUrl || (a?.assetId && Number(a?.assetVersion) > 0
            ? `/api/v1/assets/${encodeURIComponent(a.assetId)}/versions/${a.assetVersion}/media`
            : ""));
      if (u) pushUnique(images, u, a?.assetName || `参考资产 #${i + 1}`);
    });
  }
  if (Array.isArray(outputs.propAssets)) {
    outputs.propAssets.forEach((a, i) => {
      const u = typeof a === "string"
        ? a
        : (a?.url || a?.previewUrl || (a?.assetId && Number(a?.assetVersion) > 0
            ? `/api/v1/assets/${encodeURIComponent(a.assetId)}/versions/${a.assetVersion}/media`
            : ""));
      if (u) pushUnique(images, u, a?.assetName || `道具参考 #${i + 1}`);
    });
  }
  if (typeof outputs.audio === "string") {
    pushUnique(audios, outputs.audio, action === "generate_bgm" ? "配套纯音乐" : "说书人旁白");
  }
  const ownerInfo = classifyOwner(run.ownerUserId);
  return {
    ownerUserId: ownerInfo.full,
    ownerKind: ownerInfo.kind,
    ownerLabel: ownerInfo.label,
    ownerBadge: ownerInfo.badge,
    action,
    actionLabel: ACTION_LABELS[action] || action,
    series,
    episodeNo,
    storyGroupKey: `${series}::${episodeNo}`,
    stageKey: stage.key,
    videos,
    covers,
    images,
    audios,
    outputs,
    inputs,
  };
}

function getFilteredRuns() {
  const q = state.search.trim().toLowerCase();
  return state.runs.filter((run) => {
    const m = extractMeta(run);
    if (state.ownerFilter !== "all" && m.ownerKind !== state.ownerFilter) return false;
    if (state.seriesFilter !== "all" && m.series !== state.seriesFilter) return false;
    if (state.statusFilter !== "all" && run.status !== state.statusFilter) return false;
    if (q) {
      const hay = `${m.series} ${m.episodeNo} ${m.action} ${m.actionLabel} ${m.ownerUserId} ${m.ownerLabel} ${run.packageRunId}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderHeader(filtered) {
  const kpiEl = document.getElementById("kpi-strip");
  const total = state.runs.length;
  const completed = state.runs.filter((r) => r.status === "completed").length;
  const running = state.runs.filter((r) => r.status === "running").length;
  const narratorCount = Object.keys(state.narrators || {}).length;
  kpiEl.innerHTML = `
    <span class="kpi-pill">说书人 <strong>${narratorCount}</strong></span>
    <span class="kpi-pill">总任务 <strong>${total}</strong></span>
    <span class="kpi-pill">已完成 <strong>${completed}</strong></span>
    <span class="kpi-pill">运行中 <strong>${running}</strong></span>
    <span class="kpi-pill">当前筛选 <strong>${filtered.length}</strong></span>
  `;
  if (ownerSel) {
    const metas = state.runs.map((r) => extractMeta(r));
    const cardCount = metas.filter((m) => m.ownerKind === "card").length;
    const userCount = metas.filter((m) => m.ownerKind === "user").length;
    const ownerCount = metas.filter((m) => m.ownerKind === "owner").length;
    ownerSel.innerHTML = [
      `<option value="all"${state.ownerFilter === "all" ? " selected" : ""}>全部来源 (${total})</option>`,
      `<option value="card"${state.ownerFilter === "card" ? " selected" : ""}>仅卡券 (${cardCount})</option>`,
      `<option value="user"${state.ownerFilter === "user" ? " selected" : ""}>仅普通用户 (${userCount})</option>`,
      `<option value="owner"${state.ownerFilter === "owner" ? " selected" : ""}>仅管理员 (${ownerCount})</option>`,
    ].join("");
  }

  const sel = document.getElementById("series-select");
  const seriesSet = new Set(state.runs.map((r) => extractMeta(r).series));
  const current = state.seriesFilter;
  sel.innerHTML = `<option value="all">全部系列 (${seriesSet.size})</option>` +
    [...seriesSet].map((s) => `<option value="${esc(s)}"${s === current ? " selected" : ""}>${esc(s)}</option>`).join("");
}

function renderBoard(filtered) {
  if (!filtered.length) {
    return `<div class="panel empty-state">暂无匹配的故事分镜工坊任务记录。</div>`;
  }
  const groups = new Map();
  for (const run of filtered) {
    const m = extractMeta(run);
    if (!groups.has(m.storyGroupKey)) {
      groups.set(m.storyGroupKey, {
        key: m.storyGroupKey,
        series: m.series,
        episodeNo: m.episodeNo,
        runs: [],
        videos: [],
        covers: [],
        images: [],
        audios: [],
        stages: { story: 0, assets: 0, media: 0, cover: 0, assemble: 0 },
      });
    }
    const g = groups.get(m.storyGroupKey);
    g.runs.push({ run, meta: m });
    g.stages[m.stageKey] = (g.stages[m.stageKey] || 0) + 1;
    g.videos.push(...m.videos);
    g.covers.push(...m.covers);
    g.images.push(...m.images);
    g.audios.push(...m.audios);
  }

  const list = [...groups.values()];
  if (!state.selectedStoryKey || !groups.has(state.selectedStoryKey)) {
    state.selectedStoryKey = list[0].key;
  }
  const active = groups.get(state.selectedStoryKey);

  return `
    <div class="board-layout">
      <section class="panel">
        <div class="panel-header">
          <h3 class="panel-title">故事列表 (${list.length})</h3>
          ${active.series !== "单篇直出" && active.runs.some((r) => r.meta.ownerKind === "owner") ? `<button type="button" class="btn btn-danger" data-delete-series="${esc(active.series)}">软删除系列</button>` : ""}
        </div>
        <div class="story-list">
          ${list.map((g) => {
            const firstExt = g.runs.find((r) => r.meta.ownerKind !== "owner")?.meta;
            return `
            <button type="button" class="story-card ${g.key === active.key ? "active" : ""}" data-select-story="${esc(g.key)}">
              <div class="story-card-title">${esc(g.series)} · 第${esc(g.episodeNo)}篇${firstExt ? renderOwnerBadge(firstExt.ownerKind, firstExt.ownerLabel, firstExt.ownerUserId) : ""}</div>
              <div class="story-card-meta">
                <span>${g.runs.length} 次任务 · ${g.covers.length} 封面 · ${g.images.length} 图 · ${g.videos.length} 成片</span>
                <span>${formatTime(g.runs[0]?.run?.createdAt)}</span>
              </div>
            </button>`;
          }).join("")}
        </div>
      </section>

      <section class="panel">
        <div class="panel-header">
          <h3 class="panel-title">${esc(active.series)} · 第${esc(active.episodeNo)}篇</h3>
          <span class="badge badge-accent">共 ${active.runs.length} 次运行</span>
        </div>

        <div class="stage-bar">
          ${STAGES.map((st) => `
            <div class="stage-step ${(active.stages[st.key] || 0) > 0 ? "done" : ""}">
              <div class="stage-step-num">STAGE ${st.num}</div>
              <div class="stage-step-label">${st.label}</div>
              <div class="stage-step-count">${active.stages[st.key] || 0} 次运行</div>
            </div>
          `).join("")}
        </div>
        ${active.covers.length ? `
          <div class="media-section">
            <h4>故事封面 (${active.covers.length})</h4>
            <div class="gallery-grid">
              ${active.covers.map((img) => `
                <div class="thumb-card" data-lightbox-src="${esc(img.url)}" data-lightbox-cap="${esc(img.label)}">
                  <img src="${esc(img.url)}" alt="${esc(img.label)}" loading="lazy" />
                  <div class="thumb-caption">${esc(img.label)}</div>
                </div>
              `).join("")}
            </div>
          </div>` : ""}

        ${active.videos.length ? `
          <div class="media-section">
            <h4>成片预览 (${active.videos.length})</h4>
            <div class="video-grid">
              ${active.videos.map((v) => `
                <div class="video-card">
                  <video controls preload="metadata" src="${esc(v.url)}"></video>
                  <div class="video-caption">${esc(v.label)}</div>
                </div>
              `).join("")}
            </div>
          </div>` : ""}

        ${active.audios.length ? `
          <div class="media-section">
            <h4>旁白与配乐音轨 (${active.audios.length})</h4>
            <div class="audio-list">
              ${active.audios.map((a) => `
                <div class="audio-row">
                  <span class="badge">${esc(a.label)}</span>
                  <audio controls preload="metadata" src="${esc(a.url)}"></audio>
                </div>
              `).join("")}
            </div>
          </div>` : ""}

        ${active.images.length ? `
          <div class="media-section">
            <h4>资产与分镜画廊 (${active.images.length})</h4>
            <div class="gallery-grid">
              ${active.images.map((img) => `
                <div class="thumb-card" data-lightbox-src="${esc(img.url)}" data-lightbox-cap="${esc(img.label)}">
                  <img src="${esc(img.url)}" alt="${esc(img.label)}" loading="lazy" />
                  <div class="thumb-caption">${esc(img.label)}</div>
                </div>
              `).join("")}
            </div>
          </div>` : ""}

        <div class="media-section">
          <h4>本篇执行流水</h4>
          <table class="run-table">
            <thead>
              <tr><th>动作</th><th>状态</th><th>时间</th><th>Run ID</th></tr>
            </thead>
            <tbody>
              ${active.runs.map(({ run, meta }) => `
                <tr data-open-run="${esc(run.packageRunId)}">
                  <td><span class="badge badge-accent">${esc(meta.actionLabel)}</span></td>
                  <td><span class="badge badge-${esc(run.status)}">${esc(STATUS_LABELS[run.status] || run.status)}</span></td>
                  <td>${formatTime(run.createdAt)}</td>
                  <td><code>${esc(run.packageRunId.slice(0, 12))}</code></td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  `;
}

function renderTimeline(filtered) {
  if (!filtered.length) {
    return `<div class="panel empty-state">暂无匹配的故事分镜工坊任务记录。</div>`;
  }
  return `
    <div class="panel">
      <div class="panel-header"><h3 class="panel-title">全部故事分镜工坊任务流水 (${filtered.length})</h3></div>
      <table class="run-table">
        <thead>
          <tr><th>系列 / 篇号</th><th>动作</th><th>状态</th><th>创建时间</th><th>Run ID</th></tr>
        </thead>
        <tbody>
          ${filtered.map((run) => {
            const m = extractMeta(run);
            return `
              <tr data-open-run="${esc(run.packageRunId)}">
                <td><strong>${esc(m.series)}</strong> · 第${esc(m.episodeNo)}篇${renderOwnerBadge(m.ownerKind, m.ownerBadge, m.ownerUserId)}</td>
                <td><span class="badge badge-accent">${esc(m.actionLabel)}</span></td>
                <td><span class="badge badge-${esc(run.status)}">${esc(STATUS_LABELS[run.status] || run.status)}</span></td>
                <td>${formatTime(run.createdAt)}</td>
                <td><code>${esc(run.packageRunId)}</code></td>
              </tr>`;
          }).join("")}
        </tbody>
      </table>
    </div>
  `;
}

function renderNarrators() {
  const q = state.search.trim().toLowerCase();
  const list = Object.values(state.narrators || {})
    .filter(Boolean)
    .filter((n) => {
      if (!q) return true;
      const hay = `${n.narratorId} ${n.name} ${n.description} ${(n.tags || []).join(" ")} ${n.voice || ""}`.toLowerCase();
      return hay.includes(q);
    })
    .sort((a, b) => String(b.updatedAt || "").localeCompare(String(a.updatedAt || "")));

  const f = state.narratorForm;
  const isEditing = Boolean(f.editingId);
  const previewAudioUrl = toAdminMediaUrl(f.voiceReferenceUrl);

  const cardsHtml = list.length
    ? `<div class="narrator-grid">${list.map((n) => {
        const audioUrl = toAdminMediaUrl(n.voiceReferenceUrl);
        const editingCls = f.editingId === n.narratorId ? "editing" : "";
        const tagsHtml = Array.isArray(n.tags) && n.tags.length
          ? `<div class="tag-row">${n.tags.map((t) => `<span class="badge">${esc(t)}</span>`).join("")}</div>`
          : "";
        return `
          <article class="narrator-card ${editingCls}">
            <div class="narrator-card-head">
              <div class="narrator-card-title">${esc(n.name || n.narratorId)}</div>
              <span class="badge ${n.hasVoiceReference ? "badge-completed" : "badge-accent"}">${n.hasVoiceReference ? "已锁克隆音色" : "仅声音描述"}</span>
            </div>
            <div class="narrator-card-meta">ID：<code>${esc(n.narratorId)}</code> · 更新于 ${formatTime(n.updatedAt)}</div>
            ${tagsHtml}
            ${n.description ? `<div class="narrator-card-desc">${esc(n.description)}</div>` : ""}
            ${n.voiceInstruct ? `<div class="narrator-card-meta">默认语气：${esc(n.voiceInstruct)}</div>` : ""}
            ${n.voiceReferenceText ? `<div class="narrator-card-meta">参考台词：${esc(n.voiceReferenceText.slice(0, 80))}${n.voiceReferenceText.length > 80 ? "…" : ""}</div>` : ""}
            ${audioUrl ? `<audio controls preload="metadata" src="${esc(audioUrl)}"></audio>` : `<div class="narrator-card-meta">尚未绑定参考音频</div>`}
            <div class="narrator-card-actions">
              <button type="button" class="btn btn-sm" data-edit-narrator="${esc(n.narratorId)}">编辑</button>
              <button type="button" class="btn btn-sm btn-danger" data-delete-narrator="${esc(n.narratorId)}">删除</button>
            </div>
          </article>
        `;
      }).join("")}</div>`
    : `<div class="empty-state">暂无说书人常用语音。可在右侧上传一段 5–15 秒清晰人声（或用声音描述自动生成样音），建档后在系列或故事里填写 <code>narrator_id</code> 即可一键克隆配音。</div>`;

  return `
    <div class="narrators-layout">
      <section class="panel">
        <div class="panel-header">
          <h3 class="panel-title">常用说书人语音库 (${list.length})</h3>
          <button type="button" class="btn btn-sm" id="narrator-new-btn">+ 新建说书人</button>
        </div>
        ${cardsHtml}
      </section>

      <section class="panel">
        <div class="panel-header">
          <h3 class="panel-title">${isEditing ? `编辑说书人 · ${esc(f.editingId)}` : "新建说书人（常用语音）"}</h3>
          ${isEditing ? `<button type="button" class="btn btn-sm" id="narrator-reset-btn">取消编辑</button>` : ""}
        </div>
        <form id="narrator-form" class="form-stack">
          <div class="form-field">
            <label for="nf-id">说书人 ID（必填，系列/故事通过此 ID 绑定）</label>
            <input id="nf-id" class="form-input" type="text" required maxlength="48" placeholder="例如 laozhang 或 深夜说书人" value="${esc(f.narratorId)}" ${isEditing ? "disabled" : ""} />
          </div>
          <div class="form-field">
            <label for="nf-name">显示名称</label>
            <input id="nf-name" class="form-input" type="text" maxlength="48" placeholder="留空默认同 ID，例如 老张说书" value="${esc(f.name)}" />
          </div>
          <div class="form-field">
            <label for="nf-tags">风格标签（逗号分隔）</label>
            <input id="nf-tags" class="form-input" type="text" placeholder="例如 男声, 悬疑, 低沉稳重" value="${esc(f.tags)}" />
          </div>
          <div class="form-field">
            <label for="nf-desc">声音特点与适用题材</label>
            <textarea id="nf-desc" class="form-textarea" placeholder="例如：45岁沉稳低音男声，语速从容，适合悬疑/年代纪实/历史故事">${esc(f.description)}</textarea>
          </div>
          <div class="form-field">
            <label>克隆参考音色音频（建议 5–15 秒干净人声 WAV/MP3/M4A）</label>
            <div class="upload-row">
              <input id="nf-audio-file" type="file" accept="audio/*,.wav,.mp3,.m4a,.ogg,.flac" ${f.uploading ? "disabled" : ""} />
              <span class="form-hint">${f.uploading ? "正在上传音频到素材库..." : "选择文件自动上传并填入下方地址"}</span>
            </div>
            <input id="nf-audio-url" class="form-input" type="text" placeholder="或直接粘贴已有音频地址（/api/v1/assets/.../media）" value="${esc(f.voiceReferenceUrl)}" />
            ${previewAudioUrl ? `<audio controls preload="metadata" src="${esc(previewAudioUrl)}" style="width:100%;height:32px;margin-top:4px;"></audio>` : ""}
          </div>
          <div class="form-field">
            <label for="nf-ref-text">参考音频对应台词文本（强烈建议填写，开启 VoxCPM2 高保真克隆）</label>
            <textarea id="nf-ref-text" class="form-textarea" placeholder="准确填写参考音频前 12 秒内说出的文字；留空则走普通克隆">${esc(f.voiceReferenceText)}</textarea>
          </div>
          <div class="form-field">
            <label for="nf-instruct">默认配音语气指令（可选）</label>
            <textarea id="nf-instruct" class="form-textarea" placeholder="例如：第三人称说书人沉稳讲故事，吐字清晰，转折处略作停顿">${esc(f.voiceInstruct)}</textarea>
          </div>
          <div class="form-field">
            <label for="nf-voice">声音描述 Voice Design（未上传音频时备用或用于自动生成参考样音）</label>
            <input id="nf-voice" class="form-input" type="text" placeholder="例如：普通话男声，中年感，温厚沉稳，带轻微沙哑" value="${esc(f.voice)}" />
          </div>
          ${!f.voiceReferenceUrl ? `
            <label class="checkbox-row">
              <input id="nf-gen-sample" type="checkbox" ${f.generateVoiceSample ? "checked" : ""} />
              <span>暂未上传音频：保存时按上方「声音描述」用 TTS 自动生成一段参考样音并锁定</span>
            </label>
            ${f.generateVoiceSample ? `
              <div class="form-field">
                <label for="nf-sample-text">自动生成样音台词（可选，留空用内置试听句）</label>
                <textarea id="nf-sample-text" class="form-textarea" placeholder="夜色渐深，老巷口那盏昏黄的路灯又亮了起来...">${esc(f.sampleText)}</textarea>
              </div>
            ` : ""}
          ` : `
            <label class="checkbox-row">
              <input id="nf-clear-ref" type="checkbox" ${f.clearVoiceReference ? "checked" : ""} />
              <span>清空当前已绑定的参考音色音频</span>
            </label>
          `}
          <div class="form-actions">
            <button type="button" class="btn" id="narrator-form-reset">重置</button>
            <button type="submit" class="btn btn-primary" ${f.saving || f.uploading ? "disabled" : ""}>${f.saving ? "保存中..." : (isEditing ? "更新说书人" : "保存说书人")}</button>
          </div>
        </form>
      </section>
    </div>
  `;
}

function renderMain() {
  const filtered = getFilteredRuns();
  renderHeader(filtered);
  const main = document.getElementById("main-content");
  if (state.view === "narrators") {
    main.innerHTML = renderNarrators();
    bindNarratorFormEvents();
    return;
  }
  const content = state.view === "board" ? renderBoard(filtered) : renderTimeline(filtered);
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
  if (!state.drawerDetail) {
    drawer.innerHTML = `<div class="empty-state">正在加载运行详情...</div>`;
    return;
  }
  const d = state.drawerDetail;
  const ownerInfo = classifyOwner(d.ownerUserId);
  drawer.innerHTML = `
    <div class="panel-header">
      <h3 class="panel-title">任务详情 · ${esc(state.drawerRunId.slice(0, 14))}</h3>
      <div style="display:flex;gap:8px;">
        ${d.status === "running" ? `<button type="button" id="cancel-run-btn" class="btn btn-danger">取消任务</button>` : ""}
        <button type="button" id="close-drawer-btn" class="btn">关闭</button>
      </div>
    </div>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
      <span>状态：<span class="badge badge-${esc(d.status)}">${esc(STATUS_LABELS[d.status] || d.status)}</span></span>
      <span>来源：${renderOwnerBadge(ownerInfo.kind, ownerInfo.badge, ownerInfo.full) || `<span class="badge">管理员</span>`} <code>${esc(ownerInfo.full)}</code></span>
    </div>
    <details open>
      <summary style="cursor:pointer;font-weight:700;margin-bottom:6px;">输入与产出 JSON</summary>
      <pre class="pre-box">${esc(JSON.stringify({ inputs: d.inputs, result: d.result }, null, 2))}</pre>
    </details>
  `;
  drawer.querySelector("#close-drawer-btn")?.addEventListener("click", () => {
    state.drawerRunId = null;
    state.drawerDetail = null;
    renderDrawer();
  });
  drawer.querySelector("#cancel-run-btn")?.addEventListener("click", cancelActiveRun);
}

function setActionStatus(msg) {
  const el = document.getElementById("action-status");
  if (!el) return;
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.classList.remove("hidden");
}

function resetNarratorForm() {
  state.narratorForm = {
    editingId: null,
    narratorId: "",
    name: "",
    tags: "",
    description: "",
    voiceReferenceUrl: "",
    voiceReferenceText: "",
    voiceInstruct: "",
    voice: "",
    generateVoiceSample: false,
    sampleText: "",
    clearVoiceReference: false,
    uploading: false,
    saving: false,
  };
}

function syncNarratorFormFromDom() {
  const f = state.narratorForm;
  const val = (id) => {
    const el = document.getElementById(id);
    return el ? el.value : undefined;
  };
  if (!f.editingId && val("nf-id") !== undefined) f.narratorId = val("nf-id");
  if (val("nf-name") !== undefined) f.name = val("nf-name");
  if (val("nf-tags") !== undefined) f.tags = val("nf-tags");
  if (val("nf-desc") !== undefined) f.description = val("nf-desc");
  if (val("nf-audio-url") !== undefined) f.voiceReferenceUrl = val("nf-audio-url");
  if (val("nf-ref-text") !== undefined) f.voiceReferenceText = val("nf-ref-text");
  if (val("nf-instruct") !== undefined) f.voiceInstruct = val("nf-instruct");
  if (val("nf-voice") !== undefined) f.voice = val("nf-voice");
  if (val("nf-sample-text") !== undefined) f.sampleText = val("nf-sample-text");
  const genEl = document.getElementById("nf-gen-sample");
  if (genEl) f.generateVoiceSample = Boolean(genEl.checked);
  const clrEl = document.getElementById("nf-clear-ref");
  if (clrEl) f.clearVoiceReference = Boolean(clrEl.checked);
}

async function fetchNarratorsState() {
  try {
    const res = await fetch(
      `/api/v1/self/packages/${encodeURIComponent(PACKAGE_ID)}/state?key=story-state`,
      { credentials: "same-origin" },
    );
    if (res.status === 404) {
      state.narrators = {};
      return;
    }
    if (!res.ok) return;
    const data = await res.json();
    const val = data?.value;
    state.narrators = val && typeof val === "object" && val.narrators && typeof val.narrators === "object"
      ? val.narrators
      : {};
  } catch {
    // Non-blocking: board/timeline still work even if state endpoint fails.
  }
}

async function runPackageActionAndWait(action, inputs, label) {
  setActionStatus(`正在执行：${label || action}...`);
  const res = await fetch(`/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, inputs: { ...inputs, action } }),
  });
  if (!res.ok) {
    throw new Error(await readErrorMessage(res));
  }
  const created = await res.json();
  const runId = created?.packageRunId || created?.runId;
  if (runId) {
    for (let i = 0; i < 90; i += 1) {
      const pollRes = await fetch(
        `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs/${encodeURIComponent(runId)}`,
        { credentials: "same-origin" },
      );
      if (pollRes.ok) {
        const detail = await pollRes.json();
        if (detail?.status && detail.status !== "running") {
          if (detail.status === "failed") {
            throw new Error(detail.error || detail.snapshot?.error || "执行失败");
          }
          break;
        }
      }
      await new Promise((r) => setTimeout(r, 400));
    }
  }
  setActionStatus(`已完成：${label || action}`);
}

async function handleNarratorAudioUpload(file) {
  if (!file) return;
  syncNarratorFormFromDom();
  const errEl = document.getElementById("error-banner");
  errEl.classList.add("hidden");
  state.narratorForm.uploading = true;
  renderMain();
  try {
    const createId = (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function")
      ? crypto.randomUUID()
      : `nar-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
    const displayName = (state.narratorForm.name || state.narratorForm.narratorId || file.name).trim();
    const qs = new URLSearchParams({
      createId,
      kind: "audio",
      project: "story_video",
      category: "narrator",
      name: displayName,
    });
    const res = await fetch(`/api/v1/assets/upload?${qs.toString()}`, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-File-Name": encodeURIComponent(file.name),
      },
      body: file,
    });
    if (!res.ok) {
      throw new Error(await readErrorMessage(res));
    }
    const data = await res.json();
    const refUrl = data?.reference?.previewUrl
      || data?.reference?.url
      || (data?.asset?.id
          ? `/api/v1/assets/${encodeURIComponent(data.asset.id)}/versions/${data?.latestVersion?.version || 1}/media`
          : "");
    if (!refUrl) throw new Error("上传成功但未返回音频访问地址");
    state.narratorForm.voiceReferenceUrl = refUrl;
    state.narratorForm.clearVoiceReference = false;
    state.narratorForm.generateVoiceSample = false;
    setActionStatus(`音频已上传：${file.name}`);
  } catch (err) {
    errEl.textContent = `上传参考音频失败：${err instanceof Error ? err.message : String(err)}`;
    errEl.classList.remove("hidden");
  } finally {
    state.narratorForm.uploading = false;
    renderMain();
  }
}

async function handleNarratorFormSubmit(e) {
  e.preventDefault();
  syncNarratorFormFromDom();
  const f = state.narratorForm;
  if (f.saving || f.uploading) return;
  const narratorId = String(f.editingId || f.narratorId || "").trim();
  if (!narratorId) return;
  const errEl = document.getElementById("error-banner");
  errEl.classList.add("hidden");
  f.saving = true;
  renderMain();
  try {
    const inputs = {
      narrator_id: narratorId,
      narrator_name: String(f.name || narratorId).trim(),
      narrator_tags: String(f.tags || "").trim(),
      narrator_description: String(f.description || "").trim(),
      voice_reference_text: String(f.voiceReferenceText || "").trim(),
      voice_instruct: String(f.voiceInstruct || "").trim(),
      voice: String(f.voice || "").trim(),
    };
    const audioUrl = String(f.voiceReferenceUrl || "").trim();
    if (f.clearVoiceReference) {
      inputs.clear_voice_reference = true;
    } else if (audioUrl) {
      inputs.voice_reference = [audioUrl];
    } else if (f.generateVoiceSample) {
      inputs.generate_voice_sample = true;
      if (String(f.sampleText || "").trim()) {
        inputs.narrator_sample_text = String(f.sampleText).trim();
      }
    }
    await runPackageActionAndWait("upsert_narrator", inputs, `保存说书人「${inputs.narrator_name}」`);
    resetNarratorForm();
    await fetchRuns();
  } catch (err) {
    errEl.textContent = `保存说书人失败：${err instanceof Error ? err.message : String(err)}`;
    errEl.classList.remove("hidden");
  } finally {
    state.narratorForm.saving = false;
    renderMain();
  }
}

function bindNarratorFormEvents() {
  document.getElementById("narrator-form")?.addEventListener("submit", handleNarratorFormSubmit);
  document.getElementById("nf-audio-file")?.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (file) void handleNarratorAudioUpload(file);
  });
  document.getElementById("nf-gen-sample")?.addEventListener("change", () => {
    syncNarratorFormFromDom();
    renderMain();
  });
  document.getElementById("nf-audio-url")?.addEventListener("change", () => {
    syncNarratorFormFromDom();
    renderMain();
  });
  document.getElementById("narrator-new-btn")?.addEventListener("click", () => {
    resetNarratorForm();
    renderMain();
  });
  document.getElementById("narrator-reset-btn")?.addEventListener("click", () => {
    resetNarratorForm();
    renderMain();
  });
  document.getElementById("narrator-form-reset")?.addEventListener("click", () => {
    resetNarratorForm();
    renderMain();
  });
}

async function fetchRuns(cursor) {
  const errEl = document.getElementById("error-banner");
  errEl.classList.add("hidden");
  try {
    const collected = cursor ? [...state.runs] : [];
    const seenIds = new Set(collected.map((x) => x.packageRunId));
    let cur = cursor || null;
    let hasMore = false;
    if (!cursor) {
      await fetchNarratorsState();
    }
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
    errEl.textContent = `加载故事分镜工坊记录失败：${err instanceof Error ? err.message : String(err)}`;
    errEl.classList.remove("hidden");
  }
}

async function openDrawer(runId) {
  state.drawerRunId = runId;
  state.drawerDetail = null;
  renderDrawer();
  try {
    const res = await fetch(
      `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/admin-runs/${encodeURIComponent(runId)}`,
      { credentials: "same-origin" },
    );
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    state.drawerDetail = await res.json();
    renderDrawer();
  } catch (err) {
    state.drawerRunId = null;
    renderDrawer();
    const errEl = document.getElementById("error-banner");
    errEl.textContent = `读取详情失败：${err instanceof Error ? err.message : String(err)}`;
    errEl.classList.remove("hidden");
  }
}

async function readErrorMessage(res) {
  try {
    const data = await res.json();
    return data?.error?.message || data?.message || data?.detail || `HTTP ${res.status}`;
  } catch {
    return `HTTP ${res.status}`;
  }
}

async function cancelActiveRun() {
  if (!state.drawerRunId) return;
  const errEl = document.getElementById("error-banner");
  errEl.classList.add("hidden");
  try {
    const res = await fetch(
      `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs/${encodeURIComponent(state.drawerRunId)}/cancel`,
      {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: "管理员在故事分镜工坊审片台取消" }),
      },
    );
    if (!res.ok) {
      throw new Error(await readErrorMessage(res));
    }
    await fetchRuns();
    await openDrawer(state.drawerRunId);
  } catch (err) {
    errEl.textContent = `取消任务失败：${err instanceof Error ? err.message : String(err)}`;
    errEl.classList.remove("hidden");
  }
}

async function executeConfirmDelete() {
  const target = state.confirmTarget;
  if (!target || state.confirmBusy) return;
  const errEl = document.getElementById("error-banner");
  errEl.classList.add("hidden");
  state.confirmBusy = true;
  try {
    if (target.kind === "narrator") {
      await runPackageActionAndWait("delete_narrator", { narrator_id: target.id }, `删除说书人「${target.id}」`);
      if (state.narratorForm.editingId === target.id) {
        resetNarratorForm();
      }
    } else {
      const res = await fetch(`/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ inputs: { action: "delete_series", series: target.id } }),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res));
      }
    }
    state.confirmTarget = null;
    document.getElementById("confirm-modal").classList.add("hidden");
    await fetchRuns();
  } catch (err) {
    document.getElementById("confirm-modal").classList.add("hidden");
    errEl.textContent = `${target.kind === "narrator" ? "删除说书人" : "软删除系列"}失败：${err instanceof Error ? err.message : String(err)}`;
    errEl.classList.remove("hidden");
  } finally {
    state.confirmBusy = false;
  }
}

function bindEvents() {
  document.querySelectorAll(".view-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".view-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.view = btn.dataset.view;
      renderMain();
    });
  });
  document.getElementById("refresh-btn").addEventListener("click", () => { void fetchRuns(); });
  document.getElementById("owner-select")?.addEventListener("change", (e) => {
    state.ownerFilter = e.target.value || "all";
    state.selectedStoryKey = null;
    renderMain();
  });
  document.getElementById("series-select").addEventListener("change", (e) => {
    state.seriesFilter = e.target.value;
    renderMain();
  });
  document.getElementById("status-select").addEventListener("change", (e) => {
    state.statusFilter = e.target.value;
    renderMain();
  });
  document.getElementById("search-input").addEventListener("input", (e) => {
    state.search = e.target.value;
    renderMain();
  });
  document.getElementById("drawer-backdrop").addEventListener("click", () => {
    state.drawerRunId = null;
    state.drawerDetail = null;
    renderDrawer();
  });
  document.getElementById("confirm-cancel-btn").addEventListener("click", () => {
    state.confirmTarget = null;
    document.getElementById("confirm-modal").classList.add("hidden");
  });
  document.getElementById("confirm-ok-btn").addEventListener("click", executeConfirmDelete);
  document.getElementById("lightbox-close").addEventListener("click", () => {
    document.getElementById("lightbox").classList.add("hidden");
  });

  document.getElementById("main-content").addEventListener("click", (e) => {
    if (e.target.id === "load-more-btn" && state.nextCursor) {
      void fetchRuns(state.nextCursor);
      return;
    }
    const storyBtn = e.target.closest("[data-select-story]");
    if (storyBtn) {
      state.selectedStoryKey = storyBtn.dataset.selectStory;
      renderMain();
      return;
    }
    const delBtn = e.target.closest("[data-delete-series]");
    const editNarBtn = e.target.closest("[data-edit-narrator]");
    if (editNarBtn) {
      const nar = state.narrators[editNarBtn.dataset.editNarrator];
      if (nar) {
        state.narratorForm = {
          editingId: nar.narratorId,
          narratorId: nar.narratorId,
          name: nar.name || nar.narratorId,
          tags: Array.isArray(nar.tags) ? nar.tags.join(", ") : "",
          description: nar.description || "",
          voiceReferenceUrl: nar.voiceReferenceUrl || "",
          voiceReferenceText: nar.voiceReferenceText || "",
          voiceInstruct: nar.voiceInstruct || "",
          voice: nar.voice || "",
          generateVoiceSample: false,
          sampleText: "",
          clearVoiceReference: false,
          uploading: false,
          saving: false,
        };
        renderMain();
      }
      return;
    }
    const delNarBtn = e.target.closest("[data-delete-narrator]");
    if (delNarBtn) {
      const nid = delNarBtn.dataset.deleteNarrator;
      const nar = state.narrators[nid];
      state.confirmTarget = { kind: "narrator", id: nid };
      document.getElementById("confirm-title").textContent = "确认删除说书人";
      document.getElementById("confirm-desc").textContent = `确定软删除说书人「${nar?.name || nid}」（ID: ${nid}）吗？已生成过的历史故事配音不受影响。`;
      document.getElementById("confirm-modal").classList.remove("hidden");
      return;
    }
    const delBtn = e.target.closest("[data-delete-series]");
    if (delBtn) {
      state.confirmTarget = { kind: "series", id: delBtn.dataset.deleteSeries };
      document.getElementById("confirm-title").textContent = "确认软删除系列";
      document.getElementById("confirm-desc").textContent = `确定软删除系列「${delBtn.dataset.deleteSeries}」及其下属故事记录吗？`;
      document.getElementById("confirm-modal").classList.remove("hidden");
      return;
    }
    if (thumb) {
      document.getElementById("lightbox-img").src = thumb.dataset.lightboxSrc;
      document.getElementById("lightbox-caption").textContent = thumb.dataset.lightboxCap || "";
      document.getElementById("lightbox").classList.remove("hidden");
      return;
    }
    const runRow = e.target.closest("[data-open-run]");
    if (runRow) {
      openDrawer(runRow.dataset.openRun);
    }
  });
}

bindEvents();
fetchRuns();
