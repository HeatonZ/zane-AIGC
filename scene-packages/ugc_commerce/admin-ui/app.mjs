/**
 * AI 真人 UGC 带货（ugc_commerce）独立管理端 UI。
 * 视图：
 * 1. 商品与视频矩阵（左侧商品列表 -> 中间多条 30 秒视频 -> 右侧逐镜首帧/出片选版与成片）
 * 2. 包内全局人物库（锚点图 + 音色锁状态）
 * 3. 运行流水与排障抽屉
 */

const PACKAGE_ID = new URLSearchParams(window.location.search).get("packageId") || "ugc_commerce";

const STATUS_LABELS = { running: "运行中", completed: "已完成", failed: "失败", cancelled: "已取消" };
const ROLE_LABELS = {
  hook: "前3秒Hook",
  talking_head: "真人口播",
  product_demo: "商品实测",
  comparison: "痛点对比",
  cta: "行动号召",
};
const VOICE_SOURCE_LABELS = {
  creator_voice_ref: "跟随人物音色",
  h3_default: "H3默认原生",
  creator_voice_clone_tts: "人物音色TTS驱动",
  creator_voice_design_tts: "音色描述TTS驱动",
  voiceover_external_optional: "B-roll静音/可配画外音",
  none: "静音画面",
};

const state = {
  view: "matrix",
  search: "",
  statusFilter: "all",
  summary: { creators: {}, products: {}, videos: {} },
  selectedProductId: null,
  selectedVideoKey: null,
  videoDocs: {},
  creatorDocs: {},
  runs: [],
  drawerRunId: null,
  drawerDetail: null,
  busy: false,
};

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toMediaUrl(raw) {
  if (!raw) return "";
  const url = typeof raw === "string" ? raw.trim() : String(raw.previewUrl || raw.url || "").trim();
  if (!url) return "";
  if (url.startsWith("/api/v1/self/runs/")) {
    return url.replace("/api/v1/self/runs/", "/api/v1/runs/");
  }
  return url;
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

function showError(msg) {
  const el = document.getElementById("error-banner");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.classList.remove("hidden");
}

function setActionStatus(msg) {
  const el = document.getElementById("action-status");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.classList.remove("hidden");
}

async function fetchStateKey(key) {
  const res = await fetch(
    `/api/v1/self/packages/${encodeURIComponent(PACKAGE_ID)}/state?key=${encodeURIComponent(key)}`,
    { credentials: "same-origin" },
  );
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`读取状态 ${key} 失败（HTTP ${res.status}）`);
  const data = await res.json();
  return data?.value ?? null;
}

async function fetchRuns() {
  const res = await fetch(`/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs?limit=100`, {
    credentials: "same-origin",
  });
  if (!res.ok) throw new Error(`读取运行列表失败（HTTP ${res.status}）`);
  const data = await res.json();
  return Array.isArray(data?.runs) ? data.runs : (Array.isArray(data?.items) ? data.items : []);
}

async function triggerAction(action, inputs, label) {
  if (state.busy) return;
  state.busy = true;
  showError("");
  setActionStatus(`正在执行：${label || action}...`);
  try {
    const startRes = await fetch(`/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, inputs }),
    });
    if (!startRes.ok) {
      const errText = await startRes.text();
      throw new Error(`执行失败（HTTP ${startRes.status}）：${errText.slice(0, 200)}`);
    }
    const created = await startRes.json();
    const runId = created?.packageRunId || created?.runId;
    if (runId) {
      for (let i = 0; i < 60; i += 1) {
        const pollRes = await fetch(
          `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/runs/${encodeURIComponent(runId)}`,
          { credentials: "same-origin" },
        );
        if (pollRes.ok) {
          const detail = await pollRes.json();
          if (detail?.status && detail.status !== "running") {
            if (detail.status === "failed") {
              throw new Error(detail.error || "执行失败");
            }
            break;
          }
        }
        await new Promise((r) => setTimeout(r, 400));
      }
    }
    setActionStatus(`已完成：${label || action}`);
    await loadAll();
  } catch (err) {
    showError(String(err?.message || err));
    setActionStatus("");
  } finally {
    state.busy = false;
  }
}

async function loadSelectedVideoDoc() {
  const key = state.selectedVideoKey;
  if (!key) return;
  try {
    const doc = await fetchStateKey(key);
    if (doc) state.videoDocs[key] = doc;
  } catch (err) {
    showError(String(err?.message || err));
  }
}

async function loadAll() {
  showError("");
  try {
    const [summary, runs] = await Promise.all([
      fetchStateKey("summary").catch(() => null),
      fetchRuns().catch(() => []),
    ]);
    state.summary = summary && typeof summary === "object"
      ? {
          creators: summary.creators || {},
          products: summary.products || {},
          videos: summary.videos || {},
        }
      : { creators: {}, products: {}, videos: {} };
    state.runs = runs;

    const products = Object.values(state.summary.products);
    if (!state.selectedProductId && products.length) {
      state.selectedProductId = products[0].productId;
    }
    const matchingVideos = Object.values(state.summary.videos).filter(
      (v) => !state.selectedProductId || v.productId === state.selectedProductId,
    );
    if (
      (!state.selectedVideoKey || !state.summary.videos[state.selectedVideoKey]) &&
      matchingVideos.length
    ) {
      state.selectedVideoKey = matchingVideos[0].videoKey;
    }
    if (state.selectedVideoKey) {
      await loadSelectedVideoDoc();
    }
    render();
  } catch (err) {
    showError(String(err?.message || err));
  }
}

function renderKpis() {
  const creators = Object.values(state.summary.creators);
  const products = Object.values(state.summary.products);
  const videos = Object.values(state.summary.videos);
  const mergedCount = videos.filter((v) => Boolean(v.mergedFile)).length;
  const voicedCreators = creators.filter((c) => c.hasVoice).length;

  document.getElementById("kpi-strip").innerHTML = [
    `<span class="kpi-pill">全局人物<strong>${creators.length}</strong>（含音色 ${voicedCreators}）</span>`,
    `<span class="kpi-pill">商品<strong>${products.length}</strong></span>`,
    `<span class="kpi-pill">30秒视频<strong>${videos.length}</strong>（已成片 ${mergedCount}）</span>`,
  ].join("");
}

function renderMatrixView() {
  const q = state.search.trim().toLowerCase();
  const products = Object.values(state.summary.products).filter(
    (p) => !q || `${p.productId} ${p.name} ${p.category}`.toLowerCase().includes(q),
  );
  const allVideos = Object.values(state.summary.videos);

  if (!products.length && !allVideos.length) {
    return `<div class="empty-state">暂无商品与带货视频。先通过 MCP / 工作台创建包内全局人物（<code>upsert_creator</code>）与商品（<code>upsert_product</code>），再在商品下创建 30 秒带货视频（<code>create_video</code>）。</div>`;
  }

  const productListHtml = products
    .map((p) => {
      const active = p.productId === state.selectedProductId ? "active" : "";
      const img = toMediaUrl(p.primaryImagePreview);
      return `
        <button type="button" class="item-card ${active}" data-select-product="${esc(p.productId)}">
          ${img ? `<img class="thumb-sm" src="${esc(img)}" alt="${esc(p.name)}" />` : `<div class="thumb-placeholder">商品</div>`}
          <div class="item-body">
            <div class="item-title">${esc(p.name || p.productId)}</div>
            <div class="item-sub">${esc(p.category || "未分类")} · ${p.refCount || 0} 张参考图</div>
            <div class="pill-row">
              <span class="pill pill-accent">${p.videoCount || 0} 条视频</span>
            </div>
          </div>
        </button>`;
    })
    .join("");

  const videos = allVideos
    .filter((v) => (!state.selectedProductId || v.productId === state.selectedProductId))
    .filter((v) => !q || `${v.videoNo} ${v.title} ${v.creatorName} ${v.hookAngle}`.toLowerCase().includes(q));

  const videoListHtml = videos.length
    ? videos
        .map((v) => {
          const active = v.videoKey === state.selectedVideoKey ? "active" : "";
          const creatorSummary = Object.values(state.summary.creators).find((c) => c.creatorId === v.creatorId);
          return `
            <button type="button" class="item-card ${active}" data-select-video="${esc(v.videoKey)}">
              <div class="item-body">
                <div class="item-title">${esc(v.videoNo)} · ${esc(v.title)}</div>
                <div class="item-sub">人物：${esc(v.creatorName || v.creatorId || "未绑定")} · ${v.plannedSeconds || 0}s / ${v.clipCount || 0}镜</div>
                <div class="pill-row">
                  <span class="pill">首帧 ${v.keyframeCount || 0}/${v.clipCount || 0}</span>
                  <span class="pill ${v.completedClipCount === v.clipCount && v.clipCount > 0 ? "pill-ok" : ""}">视频 ${v.completedClipCount || 0}/${v.clipCount || 0}</span>
                  ${creatorSummary?.hasVoice ? `<span class="pill pill-ok">人物音色</span>` : `<span class="pill">H3默认声</span>`}
                  ${v.mergedFile ? `<span class="pill pill-accent">已成片</span>` : ""}
                </div>
              </div>
            </button>`;
        })
        .join("")
    : `<div class="item-sub">该商品下暂无视频</div>`;

  const videoDoc = state.selectedVideoKey ? state.videoDocs[state.selectedVideoKey] : null;
  const detailHtml = videoDoc ? renderVideoDetail(videoDoc) : `<div class="empty-state">请在左侧选择一条带货视频查看逐镜首帧、出片与成片。</div>`;

  return `
    <div class="matrix-layout">
      <section class="col-panel">
        <div class="col-header"><span>商品库（${products.length}）</span></div>
        <div class="list-stack">${productListHtml}</div>
      </section>
      <section class="col-panel">
        <div class="col-header"><span>商品下 30 秒视频（${videos.length}）</span></div>
        <div class="list-stack">${videoListHtml}</div>
      </section>
      <section class="col-panel">${detailHtml}</section>
    </div>`;
}

function renderVideoDetail(video) {
  const order = Array.isArray(video.clipOrder) ? video.clipOrder : Object.keys(video.clips || {});
  const mergedUrl = toMediaUrl(video.mergedFile);
  const bgmUrl = toMediaUrl(video.bgm?.audio);
  const creatorSummary = Object.values(state.summary.creators).find((c) => c.creatorId === video.creatorId);
  const voiceBadge = creatorSummary?.hasVoice
    ? `<span class="pill pill-ok">口播跟随人物音色（${esc(creatorSummary.name)}）</span>`
    : `<span class="pill">人物未锁音色 · 口播默认 H3 原生</span>`;

  // 计算像素规格（优先读实测 probe，回退按 ratio + 1MP 估算）
  const mergedProbe = video.mergedQc?.probe;
  const ratioDefaultPx = { "9:16": "768×1344", "16:9": "1344×768", "3:4": "896×1152", "1:1": "1024×1024" }[video.ratio || "9:16"] || "768×1344";
  const resBadge = mergedProbe?.width && mergedProbe?.height
    ? `${mergedProbe.width}×${mergedProbe.height}`
    : `≈${ratioDefaultPx} (1MP)`;

  // 计算整条视频预计总消耗与待生成消耗（首帧 0.05 + 视频 0.35 + 外轨配音 0.02 + BGM 0.05）
  let estTotalCredits = 0;
  let estRemainingCredits = 0;
  for (const cid of order) {
    const c = video.clips?.[cid];
    if (!c) continue;
    const hasKf = Array.isArray(c.keyframeTakes) && c.keyframeTakes.length > 0;
    const hasVid = Array.isArray(c.takes) && c.takes.length > 0;
    const needsVo = (c.creatorInFrame === false || ["product_demo", "demo", "comparison"].includes(String(c.role || "").toLowerCase())) && Boolean(String(c.spokenLine || "").trim());
    estTotalCredits += 0.05 + 0.35 + (needsVo ? 0.02 : 0);
    if (!hasKf) estRemainingCredits += 0.05;
    if (!hasVid) estRemainingCredits += 0.35;
    if (needsVo && !c.voiceTrack?.audio) estRemainingCredits += 0.02;
  }
  estTotalCredits += 0.05; // 含 BGM
  if (!bgmUrl) estRemainingCredits += 0.05;
  const costText = `预计整条总消耗 ≈ ${estTotalCredits.toFixed(2)} 积分（含首帧/视频/配音/BGM）；剩余待生成 ≈ ${estRemainingCredits.toFixed(2)} 积分`;

  const clipsHtml = order
    .map((cid) => {
      const clip = video.clips?.[cid];
      if (!clip) return "";
      const kfTakes = Array.isArray(clip.keyframeTakes) ? clip.keyframeTakes : [];
      const activeKf = kfTakes.find((t) => t.takeId === clip.activeKeyframeTakeId) || kfTakes[kfTakes.length - 1] || null;
      const takes = Array.isArray(clip.takes) ? clip.takes : [];
      const activeTake = takes.find((t) => t.takeId === clip.activeTakeId) || takes[takes.length - 1] || null;
      const kfUrl = toMediaUrl(activeKf?.image);
      const vidUrl = toMediaUrl(activeTake?.video);
      const clipProbe = activeTake?.qc?.probe;
      const clipPx = clipProbe?.width && clipProbe?.height ? `${clipProbe.width}×${clipProbe.height}` : ratioDefaultPx;

      const takeSwitchBtns = takes.length > 1
        ? takes
            .map(
              (t, idx) =>
                `<button type="button" class="btn btn-sm ${t.takeId === activeTake?.takeId ? "btn-primary" : ""}" data-select-take="${esc(video.productId)}|${esc(video.videoNo)}|${esc(cid)}|${esc(t.takeId)}">版#${idx + 1}</button>`,
            )
            .join("")
        : "";

      return `
        <article class="clip-card">
          <div class="clip-head">
            <strong>${esc(cid)} · ${esc(ROLE_LABELS[clip.role] || clip.role)}</strong>
            <span class="pill">${clip.durationSeconds || 5}s · ${esc(clipPx)}</span>
          </div>
          <div class="pill-row">
            <span class="pill pill-accent">首帧+参考 I2V</span>
            <span class="pill">${esc(VOICE_SOURCE_LABELS[activeTake?.voiceSource] || clip.audioMode || "auto")}</span>
            ${(activeTake?.isUpscaled || activeTake?.isInterpolated || activeTake?.upscaledFrom) ? `<span class="pill pill-ok">${activeTake.isUpscaled && activeTake.isInterpolated ? `已超分 · ${esc(String(activeTake.targetFps || 30))}fps` : activeTake.isInterpolated ? `已补帧 · ${esc(String(activeTake.targetFps || 30))}fps` : "已超分"}</span>` : ""}
            <span class="pill">首帧 ${kfTakes.length} 版 · 视频 ${takes.length} 版</span>
          </div>
          <div class="clip-media-pair">
            <div class="media-slot">
              <div class="media-slot-label">9:16 首帧</div>
              ${kfUrl ? `<img src="${esc(kfUrl)}" alt="${esc(cid)} 首帧" data-lightbox="${esc(kfUrl)}" data-caption="${esc(cid)} 首帧" />` : `<div class="media-empty">未出首帧</div>`}
            </div>
            <div class="media-slot">
              <div class="media-slot-label">采纳出片</div>
              ${vidUrl ? `<video src="${esc(vidUrl)}" controls playsinline preload="metadata"></video>` : `<div class="media-empty">未出视频</div>`}
            </div>
          </div>
          ${clip.visualBrief ? `<div class="clip-text">${esc(clip.visualBrief)}</div>` : ""}
          ${clip.spokenLine ? `<div class="clip-line">口播/画外音：“${esc(clip.spokenLine)}”</div>` : ""}
          <div class="clip-actions">
            <button type="button" class="btn btn-sm" data-run-kf="${esc(video.productId)}|${esc(video.videoNo)}|${esc(cid)}">重抽首帧</button>
            <button type="button" class="btn btn-sm" data-run-clip="${esc(video.productId)}|${esc(video.videoNo)}|${esc(cid)}">首帧+参考出片</button>
            ${vidUrl ? `<button type="button" class="btn btn-sm" data-upscale-clip="${esc(video.productId)}|${esc(video.videoNo)}|${esc(cid)}">超分补帧</button>` : ""}
            ${vidUrl ? `<a class="btn btn-sm" href="${esc(vidUrl)}" download="${esc(video.productId)}_${esc(video.videoNo)}_${esc(cid)}.mp4">下载单镜 MP4</a>` : ""}
          </div>
        </article>`;
    })
    .join("");

  return `
    <div class="video-hero">
      <div>
        <h2>${esc(video.productId)} · ${esc(video.videoNo)} — ${esc(video.title)}</h2>
        <div class="pill-row">
          <span class="pill">${esc(video.ratio || "9:16")} · ${esc(resBadge)}</span>
          <span class="pill">目标 ≤${video.targetSeconds || 24}s</span>
          ${video.hookAngle ? `<span class="pill pill-accent">Hook：${esc(video.hookAngle)}</span>` : ""}
          ${voiceBadge}
        </div>
        <div class="item-sub" style="margin-top:6px">${esc(costText)}</div>
      </div>
      <div class="clip-actions">
        <button type="button" class="btn btn-sm" data-upscale-video="${esc(video.productId)}|${esc(video.videoNo)}">批量超分补帧</button>
        <button type="button" class="btn btn-sm btn-primary" data-assemble="${esc(video.productId)}|${esc(video.videoNo)}">合成 30 秒成片</button>
        <button type="button" class="btn btn-sm" data-export-otio="${esc(video.productId)}|${esc(video.videoNo)}">导出 .otio 工程</button>
      </div>
    </div>
    ${(() => {
      const bgmTakes = Array.isArray(video.bgmTakes) && video.bgmTakes.length
        ? video.bgmTakes
        : (video.bgm?.audio ? [{ takeId: video.bgm.takeId || "bgm_legacy", ...video.bgm }] : []);
      const bgmEnabled = video.bgmEnabled !== false;
      const activeBgmId = video.activeBgmId || (bgmTakes.length ? bgmTakes[bgmTakes.length - 1].takeId : null);
      const bgmVol = Number(video.bgmVolume ?? 0.2);
      const subCfg = video.subtitleConfig || { enabled: true, size: "large", position: "bottom", style: "bold_outline" };
      const subEnabled = subCfg.enabled !== false;
      const bgmRows = bgmTakes.length
        ? bgmTakes
            .map((t, idx) => {
              return `<div class="bgm-take-row ${isAct ? "is-active" : ""}">
                <span class="pill ${isAct ? "pill-accent" : ""}">#${idx + 1} ${esc(t.stylePreset || "bgm")}${isAct ? " · 当前启用" : ""}</span>
                ${u ? `<audio src="${esc(u)}" controls preload="metadata"></audio>` : ""}
                ${!isAct ? `<button type="button" class="btn btn-sm" data-bgm-select="${esc(video.productId)}|${esc(video.videoNo)}|${esc(t.takeId)}">使用此版</button>` : ""}
                ${u ? `<a class="btn btn-sm" href="${esc(u)}" download="${esc(video.productId)}_${esc(video.videoNo)}_${esc(t.takeId)}.wav">下载</a>` : ""}
              </div>`;
            })
            .join("")
        : `<div class="item-sub">暂无 BGM，选风格点「生成新 BGM」或绑定自有音频。</div>`;
      const clipSubRows = order
        .map((cid) => {
          const c = video.clips?.[cid] || {};
          const val = c.subtitleText !== undefined && c.subtitleText !== "" ? c.subtitleText : (c.spokenLine || "");
          return `<div class="clip-sub-row">
            <span class="pill">${esc(cid)}</span>
            <input type="text" class="input-sm input-sm-wide" data-clip-sub-input="${esc(cid)}" value="${esc(val)}" placeholder="留空则沿用口播台词" />
          </div>`;
        })
        .join("");
      return `<section class="packaging-card">
        <div class="packaging-head">
          <strong>后期包装：BGM 与字幕管理（改完重合成片仅需 2 秒 · 0 积分）</strong>
          <span class="item-sub">支持独立换歌、纯人声版、逐镜改字幕、无字幕干净版与 .srt 导出</span>
        </div>
        <div class="packaging-section">
          <div class="packaging-row">
            <span class="packaging-label">配乐 BGM</span>
            <select id="ugc-bgm-style" class="select-sm" title="BGM 风格预设">
              <option value="upbeat_acoustic">轻快吉他 UGC</option>
              <option value="energetic_pop">动感流行带货</option>
              <option value="warm_lofi">温暖 Lo-Fi 氛围</option>
              <option value="minimal_piano">极简温柔钢琴</option>
              <option value="tech_modern">现代科技轻节奏</option>
            </select>
            <input id="ugc-bgm-prompt" class="input-sm" type="text" placeholder="可选：自定义风格描述" />
            <button type="button" class="btn btn-sm" data-bgm="${esc(video.productId)}|${esc(video.videoNo)}">生成新 BGM</button>
            <button type="button" class="btn btn-sm" data-bgm-upload="${esc(video.productId)}|${esc(video.videoNo)}">绑定音频 URL</button>
            <select id="ugc-bgm-vol" class="select-sm" title="BGM 音量">
              <option value="0.12" ${Math.abs(bgmVol - 0.12) < 0.03 ? "selected" : ""}>音量 12%</option>
              <option value="0.2" ${Math.abs(bgmVol - 0.2) < 0.04 ? "selected" : ""}>音量 20% (默认)</option>
              <option value="0.3" ${Math.abs(bgmVol - 0.3) < 0.05 ? "selected" : ""}>音量 30%</option>
              <option value="0.45" ${bgmVol >= 0.4 ? "selected" : ""}>音量 45%</option>
            </select>
            <button type="button" class="btn btn-sm" data-bgm-toggle="${esc(video.productId)}|${esc(video.videoNo)}|${bgmEnabled ? "off" : "on"}">${bgmEnabled ? "静音（出纯人声版）" : "重新开启 BGM"}</button>
          </div>
          ${bgmRows}
        </div>
        <div class="packaging-section">
          <div class="packaging-row">
            <span class="packaging-label">压屏字幕</span>
            <label class="checkbox-label">
              <input type="checkbox" id="ugc-sub-enabled" ${subEnabled ? "checked" : ""} /> 启用字幕（取消即无字幕干净版）
            </label>
            <select id="ugc-sub-size" class="select-sm" title="字幕字号">
              <option value="large" ${(subCfg.size || "large") === "large" ? "selected" : ""}>字号：大 (54px)</option>
              <option value="medium" ${subCfg.size === "medium" ? "selected" : ""}>字号：中 (48px)</option>
              <option value="small" ${subCfg.size === "small" ? "selected" : ""}>字号：小 (38px)</option>
            </select>
            <select id="ugc-sub-pos" class="select-sm" title="字幕位置">
              <option value="bottom" ${(subCfg.position || "bottom") === "bottom" ? "selected" : ""}>位置：底部居中</option>
              <option value="lower_third" ${subCfg.position === "lower_third" ? "selected" : ""}>位置：中下部防遮挡</option>
              <option value="center" ${subCfg.position === "center" ? "selected" : ""}>位置：画面居中</option>
              <option value="top" ${subCfg.position === "top" ? "selected" : ""}>位置：顶部居中</option>
            </select>
            <select id="ugc-sub-style" class="select-sm" title="字幕样式">
              <option value="bold_outline" ${(subCfg.style || "bold_outline") === "bold_outline" ? "selected" : ""}>样式：粗体白字黑描边</option>
              <option value="yellow_outline" ${subCfg.style === "yellow_outline" ? "selected" : ""}>样式：粗体黄字黑描边</option>
              <option value="box" ${subCfg.style === "box" ? "selected" : ""}>样式：粗体白字黑底条</option>
            </select>
            <button type="button" class="btn btn-sm" data-save-subs="${esc(video.productId)}|${esc(video.videoNo)}">保存字幕</button>
            <button type="button" class="btn btn-sm" data-download-srt="${esc(video.productId)}|${esc(video.videoNo)}">下载 .srt</button>
          </div>
          ${clipSubRows}
        </div>
      </section>`;
    })()}
    ${
      mergedUrl
        ? `<div class="merged-box">
             <video src="${esc(mergedUrl)}" controls playsinline preload="metadata"></video>
             <div>
               <div><strong>30 秒成片已合成（${esc(resBadge)}）</strong></div>
               <div class="item-sub">合成时间：${esc(formatTime(video.mergedAt))}</div>
               <div class="item-sub">镜头：${esc((video.mergedClips || []).join(" → "))}</div>
               <div class="clip-actions" style="margin-top:8px">
                 <a class="btn btn-sm btn-primary" href="${esc(mergedUrl)}" download="${esc(video.productId)}_${esc(video.videoNo)}_final.mp4">下载成片 MP4</a>
                 <button type="button" class="btn btn-sm" data-upscale-merged="${esc(video.productId)}|${esc(video.videoNo)}">成片超分补帧</button>
                 <a class="btn btn-sm" href="${esc(mergedUrl)}" target="_blank" rel="noreferrer">新标签打开直链</a>
               </div>
             </div>
           </div>`
        : ""
    }
    <div class="clips-grid">${clipsHtml || `<div class="empty-state">尚未配置镜头表</div>`}</div>`;
}

function renderCreators() {
  const q = state.search.trim().toLowerCase();
  const creators = Object.values(state.summary.creators).filter(
    (c) => !q || `${c.creatorId} ${c.name} ${c.appearance} ${c.personaNote}`.toLowerCase().includes(q),
  );
  if (!creators.length) {
    return `<div class="empty-state">包内全局人物库为空。调用 <code>upsert_creator</code> 或 <code>generate_creator_anchor</code> 创建通用真人达人（可带参考音色）。</div>`;
  }
  const cards = creators
    .map((c) => {
      const img = toMediaUrl(c.activeAnchorPreview);
      const voiceUrl = toMediaUrl(c.voicePreview);
      return `
        <article class="creator-card">
          ${img ? `<img src="${esc(img)}" alt="${esc(c.name)}" data-lightbox="${esc(img)}" data-caption="${esc(c.name)} 锚点图" />` : `<div class="media-empty">未生成锚点图</div>`}
          <div class="clip-head">
            <strong>${esc(c.name || c.creatorId)}</strong>
            <span class="pill ${c.hasVoice ? "pill-ok" : "pill-warn"}">${c.hasVoice ? "已锁参考音色" : "无音色·默认H3"}</span>
          </div>
          <div class="item-sub">ID：${esc(c.creatorId)} · 锚点 ${c.anchorCount || 0} 版</div>
          ${c.appearance ? `<div class="clip-text">${esc(c.appearance)}</div>` : ""}
          ${c.voiceDesign ? `<div class="item-sub">音色描述：${esc(c.voiceDesign)}</div>` : ""}
          ${voiceUrl ? `<audio src="${esc(voiceUrl)}" controls preload="none"></audio>` : ""}
        </article>`;
    })
    .join("");
  return `<div class="creators-grid">${cards}</div>`;
}

function renderTimelineView() {
  const q = state.search.trim().toLowerCase();
  const rows = state.runs.filter((r) => {
    if (state.statusFilter !== "all" && r.status !== state.statusFilter) return false;
    if (!q) return true;
    return `${r.packageRunId} ${r.title || ""} ${r.status || ""}`.toLowerCase().includes(q);
  });
  if (!rows.length) {
    return `<div class="empty-state">暂无匹配的运行记录。</div>`;
  }
  const body = rows
    .map(
      (r) => `
      <tr data-open-run="${esc(r.packageRunId)}">
        <td><strong>${esc(r.title || r.packageRunId)}</strong></td>
        <td><span class="pill ${r.status === "completed" ? "pill-ok" : (r.status === "failed" ? "pill-failed" : "pill-accent")}">${esc(STATUS_LABELS[r.status] || r.status)}</span></td>
        <td>${esc(formatTime(r.createdAt || r.startedAt))}</td>
        <td><code>${esc(String(r.packageRunId || "").slice(0, 14))}</code></td>
      </tr>`,
    )
    .join("");
  return `
    <table class="timeline-table">
      <thead><tr><th>任务</th><th>状态</th><th>时间</th><th>Run ID</th></tr></thead>
      <tbody>${body}</tbody>
    </table>`;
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
  const d = state.drawerDetail;
  drawer.innerHTML = d
    ? `
      <div class="clip-head" style="margin-bottom:12px">
        <strong>${esc(d.presentation?.title || d.run?.title || state.drawerRunId)}</strong>
        <button type="button" class="btn btn-sm" id="close-drawer-btn">关闭</button>
      </div>
      <div class="item-sub" style="margin-bottom:10px">${esc(d.presentation?.subtitle || "")}</div>
      <pre class="json-pre">${esc(JSON.stringify(d.run?.snapshot?.result || d.run || d, null, 2))}</pre>`
    : `<div class="item-sub">加载中...</div>`;
}

function render() {
  renderKpis();
  const main = document.getElementById("main-content");
  if (state.view === "creators") {
    main.innerHTML = renderCreatorsView();
  } else if (state.view === "timeline") {
    main.innerHTML = renderTimelineView();
  } else {
    main.innerHTML = renderMatrixView();
  }
  renderDrawer();
}

async function openRunDrawer(runId) {
  state.drawerRunId = runId;
  state.drawerDetail = null;
  renderDrawer();
  try {
    const res = await fetch(
      `/api/v1/code-packages/${encodeURIComponent(PACKAGE_ID)}/admin-runs/${encodeURIComponent(runId)}`,
      { credentials: "same-origin" },
    );
    if (res.ok) state.drawerDetail = await res.json();
  } catch (err) {
    showError(String(err?.message || err));
  }
  renderDrawer();
}

document.addEventListener("click", async (ev) => {
  const tab = ev.target.closest("[data-view]");
  if (tab) {
    state.view = tab.getAttribute("data-view");
    document.querySelectorAll(".view-tab").forEach((b) => b.classList.toggle("active", b === tab));
    render();
    return;
  }

  const prodBtn = ev.target.closest("[data-select-product]");
  if (prodBtn) {
    state.selectedProductId = prodBtn.getAttribute("data-select-product");
    const firstVideo = Object.values(state.summary.videos).find((v) => v.productId === state.selectedProductId);
    state.selectedVideoKey = firstVideo ? firstVideo.videoKey : null;
    await loadSelectedVideoDoc();
    render();
    return;
  }

  const vidBtn = ev.target.closest("[data-select-video]");
  if (vidBtn) {
    state.selectedVideoKey = vidBtn.getAttribute("data-select-video");
    await loadSelectedVideoDoc();
    render();
    return;
  }

  const lb = ev.target.closest("[data-lightbox]");
  if (lb) {
    document.getElementById("lightbox-img").src = lb.getAttribute("data-lightbox");
    document.getElementById("lightbox-caption").textContent = lb.getAttribute("data-caption") || "";
    document.getElementById("lightbox").classList.remove("hidden");
    return;
  }

  if (ev.target.id === "lightbox-close" || ev.target.id === "lightbox") {
    document.getElementById("lightbox").classList.add("hidden");
    return;
  }

  if (ev.target.id === "close-drawer-btn" || ev.target.id === "drawer-backdrop") {
    state.drawerRunId = null;
    state.drawerDetail = null;
    renderDrawer();
    return;
  }

  const openRun = ev.target.closest("[data-open-run]");
  if (openRun) {
    await openRunDrawer(openRun.getAttribute("data-open-run"));
    return;
  }

  const selectTakeBtn = ev.target.closest("[data-select-take]");
  if (selectTakeBtn) {
    const [product_id, video_no, clip_id, take_id] = selectTakeBtn.getAttribute("data-select-take").split("|");
    await triggerAction("select_take", { product_id, video_no, clip_id, take_id }, `切换 ${clip_id} 版本`);
    return;
  }

  const kfBtn = ev.target.closest("[data-run-kf]");
  if (kfBtn) {
    const [product_id, video_no, clip_id] = kfBtn.getAttribute("data-run-kf").split("|");
    await triggerAction("generate_keyframe", { product_id, video_no, clip_id }, `重抽 ${clip_id} 首帧`);
    return;
  }

  const clipBtn = ev.target.closest("[data-run-clip]");
  if (clipBtn) {
    const [product_id, video_no, clip_id] = clipBtn.getAttribute("data-run-clip").split("|");
    await triggerAction("produce_clip", { product_id, video_no, clip_id }, `${clip_id} 首帧+参考出片`);
    return;
  }
  const upscaleClipBtn = ev.target.closest("[data-upscale-clip]");
  if (upscaleClipBtn) {
    const [product_id, video_no, clip_id] = upscaleClipBtn.getAttribute("data-upscale-clip").split("|");
    await triggerAction("upscale_clip", { product_id, video_no, clip_id, postproc_mode: "both", target_fps: 30 }, `${clip_id} 超分补帧`);
    return;
  }

  const upscaleVideoBtn = ev.target.closest("[data-upscale-video]");
  if (upscaleVideoBtn) {
    const [product_id, video_no] = upscaleVideoBtn.getAttribute("data-upscale-video").split("|");
    await triggerAction("upscale_video", { product_id, video_no, upscale_scope: "clips", postproc_mode: "both", target_fps: 30 }, `批量超分补帧 ${video_no}`);
    return;
  }

  const upscaleMergedBtn = ev.target.closest("[data-upscale-merged]");
  if (upscaleMergedBtn) {
    const [product_id, video_no] = upscaleMergedBtn.getAttribute("data-upscale-merged").split("|");
    await triggerAction("upscale_video", { product_id, video_no, upscale_scope: "merged", postproc_mode: "both", target_fps: 30 }, `成片超分补帧 ${video_no}`);
    return;
  }

  const assembleBtn = ev.target.closest("[data-assemble]");
  if (assembleBtn) {
    const [product_id, video_no] = assembleBtn.getAttribute("data-assemble").split("|");
    const auto_subtitles = document.getElementById("ugc-sub-enabled")?.checked ?? true;
    const subtitle_size = document.getElementById("ugc-sub-size")?.value || "large";
    const subtitle_position = document.getElementById("ugc-sub-pos")?.value || "bottom";
    const subtitle_style = document.getElementById("ugc-sub-style")?.value || "bold_outline";
    const bgm_volume = Number(document.getElementById("ugc-bgm-vol")?.value || 0.2);
    await triggerAction(
      "assemble_video",
      { product_id, video_no, auto_subtitles, subtitle_size, subtitle_position, subtitle_style, bgm_volume },
      `合成 ${product_id} ${video_no}`
    );
    return;
  }
  const bgmBtn = ev.target.closest("[data-bgm]");
  if (bgmBtn) {
    const [product_id, video_no] = bgmBtn.getAttribute("data-bgm").split("|");
    const bgm_style = document.getElementById("ugc-bgm-style")?.value || "upbeat_acoustic";
    const bgm_prompt = document.getElementById("ugc-bgm-prompt")?.value?.trim() || "";
    await triggerAction("generate_bgm", { product_id, video_no, bgm_style, bgm_prompt }, `生成 ${video_no} 配乐 BGM`);
    return;
  }
  const bgmSelectBtn = ev.target.closest("[data-bgm-select]");
  if (bgmSelectBtn) {
    const [product_id, video_no, take_id] = bgmSelectBtn.getAttribute("data-bgm-select").split("|");
    const bgm_volume = Number(document.getElementById("ugc-bgm-vol")?.value || 0.2);
    await triggerAction("manage_bgm", { product_id, video_no, bgm_mode: "select", take_id, bgm_volume }, `切换 ${video_no} BGM`);
    return;
  }
  const bgmToggleBtn = ev.target.closest("[data-bgm-toggle]");
  if (bgmToggleBtn) {
    const [product_id, video_no, target] = bgmToggleBtn.getAttribute("data-bgm-toggle").split("|");
    const bgm_volume = Number(document.getElementById("ugc-bgm-vol")?.value || 0.2);
    await triggerAction(
      "manage_bgm",
      { product_id, video_no, bgm_mode: "toggle", bgm_enabled: target === "on", bgm_volume },
      target === "on" ? `开启 ${video_no} BGM` : `静音 ${video_no} BGM`
    );
    return;
  }
  const bgmUploadBtn = ev.target.closest("[data-bgm-upload]");
  if (bgmUploadBtn) {
    const [product_id, video_no] = bgmUploadBtn.getAttribute("data-bgm-upload").split("|");
    const bgm_audio = window.prompt("粘贴自有/客户指定 BGM 音频直链 URL（支持 MP3/WAV）：", "");
    if (bgm_audio && bgm_audio.trim()) {
      await triggerAction("manage_bgm", { product_id, video_no, bgm_mode: "upload", bgm_audio: bgm_audio.trim() }, `绑定 ${video_no} 自有 BGM`);
    }
    return;
  }
  const saveSubsBtn = ev.target.closest("[data-save-subs]");
  if (saveSubsBtn) {
    const [product_id, video_no] = saveSubsBtn.getAttribute("data-save-subs").split("|");
    const auto_subtitles = document.getElementById("ugc-sub-enabled")?.checked ?? true;
    const subtitle_size = document.getElementById("ugc-sub-size")?.value || "large";
    const subtitle_position = document.getElementById("ugc-sub-pos")?.value || "bottom";
    const subtitle_style = document.getElementById("ugc-sub-style")?.value || "bold_outline";
    const clip_subtitles = {};
    document.querySelectorAll("[data-clip-sub-input]").forEach((el) => {
      clip_subtitles[el.getAttribute("data-clip-sub-input")] = el.value;
    });
    await triggerAction(
      "manage_subtitles",
      { product_id, video_no, auto_subtitles, subtitle_size, subtitle_position, subtitle_style, clip_subtitles },
      `保存 ${video_no} 字幕配置`
    );
    return;
  }
  const srtBtn = ev.target.closest("[data-download-srt]");
  if (srtBtn) {
    const [product_id, video_no] = srtBtn.getAttribute("data-download-srt").split("|");
    const inputs = [...document.querySelectorAll("[data-clip-sub-input]")];
    const fmt = (s) => {
      const ms = Math.max(0, Math.round(s * 1000));
      const h = String(Math.floor(ms / 3600000)).padStart(2, "0");
      const m = String(Math.floor((ms % 3600000) / 60000)).padStart(2, "0");
      const sc = String(Math.floor((ms % 60000) / 1000)).padStart(2, "0");
      const r = String(ms % 1000).padStart(3, "0");
      return `${h}:${m}:${sc},${r}`;
    };
    const vKey = state.selectedVideoKey;
    const vDoc = vKey ? state.videoCache.get(vKey) : null;
    let cur = 0;
    const lines = [];
    inputs.forEach((el) => {
      const cid = el.getAttribute("data-clip-sub-input");
      const c = vDoc?.clips?.[cid];
      const act = c?.takes?.find((t) => t.takeId === c.activeTakeId) || c?.takes?.[c.takes.length - 1];
      const dur = Number(act?.qc?.probe?.durationSec || act?.durationSeconds || c?.durationSeconds || 5);
      const txt = (el.value || "").trim();
      if (txt) lines.push(`${lines.length + 1}\n${fmt(cur)} --> ${fmt(cur + dur)}\n${txt}`);
      cur += dur;
    });
    const blob = new Blob([lines.join("\n\n")], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${product_id}_${video_no}.srt`;
    a.click();
    URL.revokeObjectURL(a.href);
    return;
  }
  const otioBtn = ev.target.closest("[data-export-otio]");
  if (otioBtn) {
    const [product_id, video_no] = otioBtn.getAttribute("data-export-otio").split("|");
    await triggerAction("export_editing_plan", { product_id, video_no, emit_otio: true }, `导出 ${video_no} .otio`);
  }
});

document.getElementById("refresh-btn").addEventListener("click", () => loadAll());
document.getElementById("search-input").addEventListener("input", (ev) => {
  state.search = ev.target.value || "";
  render();
});
document.getElementById("status-select").addEventListener("change", (ev) => {
  state.statusFilter = ev.target.value || "all";
  render();
});

loadAll();
