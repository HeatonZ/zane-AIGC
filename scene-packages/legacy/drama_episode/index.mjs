/**
 * 短剧出片包：先建一集（剧集名 + 集号 + 这一集的全局设定），再一段一段往下出。
 *
 * 为什么是这个形状：
 * 用户的工作方式是「一段一段做好，分析之后再进入下一段」。一次提交整集的
 * shots，看了第 3 段才发现第 4 段要改，包里改不了——只能整单重跑。所以这里把
 * 「段」做成一等公民：每次运行只出一段，出完就停，用户看完再说下一段。
 *
 * 集的身份 = 剧集名 + 集号。同一集只在第一次提交时填全局设定（时代地点、色调光位、
 * 人物站位基准、镜头语言这些贯穿整集的东西），之后每段自动带上账上存下来的那一份，
 * 不用每段重抄，也不会因为某段漏抄而漂到另一个世界里去。
 *
 * 集与段记在包自己的工程账上（framework.store）：同一集可以反复提交不同段，段号与
 * 状态累积。合片不单独做成一个要付费的动作——拼片只花本地几秒，让它跟着出段自动
 * 发生，用户不必为「把已有的段拼起来」再掏一次钱。
 *
 * 执行面：两条执行版本（package.json 的 executors）——有稿走只吃 shots 的出片版，
 * 没稿走自带 Writer 的写稿版。包里不做「假装能写」的事。
 */
import { readFile, writeFile, mkdir, rm } from "node:fs/promises";
import path from "node:path";
import crypto from "node:crypto";

const STATE_KEY = "episode-state";

/**
 * 剧集名/集号/段号会进状态键与文件名，不能让路径逃逸。
 * 允许中文（剧集名基本是中文），但禁掉路径分隔符、上跳、控制字符与首尾点号。
 */
function safeId(value, label) {
  const text = String(value ?? "").trim();
  if (!text) throw new Error(label + "不能为空");
  if (text.length > 40) throw new Error(label + "最多 40 个字符");
  if (/[\\/\x00-\x1f:*?"<>|]/.test(text) || text.includes("..") || /^\./.test(text) || /\.$/.test(text)) {
    throw new Error(label + "里不能有斜杠、冒号、问号、星号、竖线、引号或连续的点（它会进文件名）");
  }
  return text;
}

export default function createPackage(framework) {
  /**
   * 工程账：一集一条记录，记这一集的全局设定、每段的段号、子运行 ID、产出视频的
   * 本地文件、状态。存的是「已出过哪些段」而不是分镜稿本身——稿每次提交都可能改，
   * 改的是下一次运行。
   */
  async function loadState() {
    const doc = await framework.store.get(STATE_KEY);
    return {
      doc,
      state: doc && doc.value && typeof doc.value === "object" ? structuredClone(doc.value) : { episodes: {} },
    };
  }

  async function saveState(state, revision) {
    await framework.store.set(STATE_KEY, state, { expectedRevision: revision });
  }

  /**
   * 修改工程账的统一入口：读最新 → 改 → 写，遇到并发冲突就重读重试。
   *
   * 为什么必须重试：工程账是乐观锁（写的时候带 expectedRevision），两次提交撞上
   * 就会 409。段是一次几分钟的出片，用户完全可能在等第一段时先把第二段递进来。
   * 不重试就等于「后交的那一段白跑」——视频出了，段号却没记上。
   * mutate 必须能从最新的 doc 重新算出结果，不能依赖闭包里抓到的旧值。
   */
  async function updateState(mutate, log) {
    for (let attempt = 0; attempt < 3; attempt++) {
      const { doc, state } = await loadState();
      const result = await mutate(state, doc?.revision ?? 0);
      try {
        await saveState(state, doc?.revision ?? 0);
        return result;
      } catch (error) {
        const conflict = /CONFLICT|409|已被修改/.test(String(error && error.message ? error.message : error));
        if (!conflict || attempt === 2) throw error;
        log?.("warn", "工程账正好被另一次提交改了，重读后重试", { attempt: attempt + 1 });
      }
    }
    throw new Error("工程账写入失败");
  }

  /** 一集的键：剧集名 + 集号。同一集的所有段都必须命中同一个键。 */
  function episodeKey(series, episodeNo) {
    return series + " #" + episodeNo;
  }

  /** 给人看的集名。 */
  function episodeLabel(series, episodeNo) {
    return series + " 第" + episodeNo + "集";
  }

  /**
   * 把页面行表单填出的「一镜一行」转成场景要的分镜结构。
   *
   * 为什么需要这一步：用户端现在是可增删的行表单（presentation 声明 object_array），每行是扁平的
   * index/seconds/prompt/characters/scenes/props/continuity；而 scene_long_text_to_video 要的是
   * 每镜一个 selection{characters[],scenes[],props[],voices[]}，编号从 1 起。
   * 不转这一步，行表单填出来的东西场景看不懂，用户会以为「填了没用」。
   *
   * 两种形态都收：数组（行表单/旧稿）与 {shots:[...]}。每行若已带 selection 就原样尊重，
   * 只把缺的扁平字段补进去——不覆盖用户自己写的结构。
   */
  function normalizeShotRows(raw) {
    let list = raw;
    if (typeof list === "string") {
      const text = list.trim();
      if (!text) return undefined;
      try { list = JSON.parse(text); } catch { throw new Error("分镜稿不是合法 JSON：请用上面的行表单逐镜填写，或贴合法 JSON"); }
    }
    if (list && typeof list === "object" && !Array.isArray(list) && Array.isArray(list.shots)) list = list.shots;
    if (!Array.isArray(list)) return undefined;
    const rows = list.filter(row => row && typeof row === "object" && !Array.isArray(row));
    if (!rows.length) return undefined;

    /** 页面里编号用逗号/顿号/空格分隔的字符串或数字，统一成正整数数组。 */
    function ids(value) {
      if (value === undefined || value === null || value === "") return [];
      const parts = Array.isArray(value) ? value : String(value).split(/[,，、\s]+/);
      const out = [];
      for (const part of parts) {
        const n = Number(part);
        if (Number.isInteger(n) && n > 0) out.push(n);
      }
      return out;
    }

    return rows.map((row, position) => {
      const shot = { ...row };
      // 镜号缺了就按行序补：用户加了行忘了填镜号，不该整单失败。
      // 行表单的数字格回来是字符串，必须转成数字——场景按数字判 index 连续。
      const index = Number(row.index);
      shot.index = Number.isInteger(index) && index > 0 ? index : position + 1;
      const seconds = Number(row.seconds);
      if (Number.isFinite(seconds)) shot.seconds = seconds;
      else delete shot.seconds;
      // selection：已有就保留，缺的类别用扁平字段补。
      const given = row.selection && typeof row.selection === "object" && !Array.isArray(row.selection) ? row.selection : {};
      const selection = { ...given };
      for (const [flatKey, selectionKey] of [["characters", "characters"], ["scenes", "scenes"], ["props", "props"], ["voices", "voices"]]) {
        const collected = ids(row[flatKey]);
        if (collected.length) selection[selectionKey] = collected;
        delete shot[flatKey];
      }
      if (Object.keys(selection).length) shot.selection = selection;
      // 行表单的「续接上一镜」下拉：空值不写，避免场景把空串当续接意图。
      if (row.continuity === "context") shot.continuity = "context";
      else delete shot.continuity;
      return shot;
    });
  }

  function getEpisode(state, key) {
    const episodes = state.episodes && typeof state.episodes === "object" ? state.episodes : {};
    return episodes[key];
  }

  function ensureEpisode(state, key, label) {
    if (!state.episodes || typeof state.episodes !== "object") state.episodes = {};
    if (!state.episodes[key]) {
      state.episodes[key] = { key, label, segments: {}, createdAt: new Date().toISOString() };
    }
    return state.episodes[key];
  }

  /**
   * 让页面能看到「这一集已经出了哪几段」。
   * 框架的只读状态接口原样返回这份 doc，所以这里额外维护一个顶层镜像，指向最近
   * 操作过的那一集——用户手上通常只有一集在跑，不必先选集才能看进度。
   */
  function refreshSummary(state, key) {
    const episode = state.episodes?.[key];
    if (!episode) return;
    const segments = Object.values(episode.segments || {})
      .filter(s => s && typeof s.segment === "string")
      .sort((a, b) => a.segment.localeCompare(b.segment, "en", { numeric: true }))
      .map(s => s.segment);
    state.activeEpisode = key;
    state.activeEpisodeLabel = episode.label;
    state.segments = segments;
    state.bibleReady = Boolean(episode.series_bible || episode.bible);
    state.mergedAt = episode.mergedAt || null;
  }

  /**
   * 从场景产出里取出视频的本地文件路径。
   * 运行产物落在 <项目>/.zane/runs/<runId>/outputs/media/<文件名>，这里只认这种归档地址：
   * 拿到本地文件才能用 ffmpeg 拼接，拿 URL 拼不了。
   */
  function localVideoFiles(outputs, projectDirectory) {
    const files = [];
    for (const output of outputs || []) {
      if (!output || !/^video(_list)?$/.test(String(output.type || ""))) continue;
      const values = Array.isArray(output.value) ? output.value : [output.value];
      for (const value of values) {
        const url = typeof value === "string" ? value : value && typeof value === "object" && typeof value.url === "string" ? value.url : "";
        const archived = /^\/api\/(?:v1\/runs|workflows\/runs)\/([a-f0-9-]{36})\/media\/([^/?]+)$/i.exec(url);
        if (!archived) continue;
        const filename = decodeURIComponent(archived[2]);
        if (!filename || filename === "." || filename === ".." || /[\\/\x00]/.test(filename)) continue;
        files.push(path.join(projectDirectory, ".zane", "runs", archived[1], "outputs", "media", filename));
      }
    }
    return files;
  }

  /** 场景产出的文本（用于把自动写好的分镜稿回报给用户看）。 */
  function textOutputs(outputs) {
    const texts = [];
    for (const output of outputs || []) {
      if (!output || !/^(text|json)$/.test(String(output.type || ""))) continue;
      const values = Array.isArray(output.value) ? output.value : [output.value];
      for (const value of values) if (typeof value === "string" && value.trim()) texts.push({ key: output.key, text: value });
    }
    return texts;
  }

  /**
   * 把这一集已出的段按段号拼成整集。
   * 不单独收费、不单独动作：它只是几秒本地拼接，每次都从「账上现有的段」重算，
   * 所以重出中间某段后整集会跟着更新，不会留一个过时的旧文件。
   */
  async function rebuildEpisode({ key, log }) {
    const before = await loadState();
    const target = getEpisode(before.state, key);
    const segments = target?.segments && typeof target.segments === "object" ? target.segments : {};
    const ordered = Object.values(segments)
      .filter(s => s && typeof s.segment === "string")
      .sort((a, b) => a.segment.localeCompare(b.segment, "en", { numeric: true }));

    // 逐段核文件：缺文件就跳过并点名，不拼一个缺段的片子出来。
    const missing = [];
    const entries = [];
    for (const item of ordered) {
      const files = Array.isArray(item.files) ? item.files : [];
      if (!files.length) { missing.push(item.segment + " → 没记录文件"); continue; }
      for (const file of files) {
        try { await readFile(file); entries.push(file); }
        catch { missing.push(item.segment + " → " + path.basename(String(file))); }
      }
    }
    if (!entries.length) return { ok: false, missing, segments: [] };

    // ffmpeg concat：只做顺序拼接，不加转场——转场会在段与段之间插帧，破坏连续性。
    const slug = String(target?.label || key).replace(/[\\/:*?"<>|\s]+/g, "-");
    const outDir = path.join(framework.env.projectDirectory, ".zane", "packages", "drama_episode", slug);
    await mkdir(outDir, { recursive: true });
    const concatFile = path.join(outDir, "concat-" + Date.now() + ".txt");
    await writeFile(concatFile, entries.map(f => "file '" + f.replace(/'/g, "'\\''") + "'").join("\n"), "utf8");
    const output = path.join(outDir, slug + "-整集.mp4");

    try {
      const { spawn } = await import("node:child_process");
      await new Promise((resolve, reject) => {
        const child = spawn("ffmpeg", ["-y", "-f", "concat", "-safe", "0", "-i", concatFile, "-c", "copy", output], { windowsHide: true });
        let err = "";
        child.stderr.on("data", chunk => { err += String(chunk); });
        child.on("error", error => reject(new Error("调不起 ffmpeg：" + error.message)));
        child.on("close", code => code === 0 ? resolve() : reject(new Error("ffmpeg 拼接失败：" + err.slice(-300))));
      });
    } finally {
      await rm(concatFile, { force: true }).catch(() => {});
    }

    const segs = ordered.filter(s => (s.files || []).length).map(s => s.segment);
    // 拼片结果也走 updateState：拼片期间用户可能又提了一段，直接写会 409 把新段冲掉。
    try {
      await updateState((state2) => {
        if (state2.episodes?.[key]) {
          state2.episodes[key].mergedAt = new Date().toISOString();
          state2.episodes[key].mergedFile = output;
          state2.episodes[key].mergedSegments = segs;
          refreshSummary(state2, key);
        }
      }, log);
    } catch (error) {
      log("warn", "整集已拼好，但账上没记下拼片时间", { error: String(error) });
    }
    return { ok: true, file: output, missing, segments: segs };
  }

  function pruneTakes(takes) {
    while (takes.length > 20) {
      const index = takes.findIndex(take => take.status === "completed");
      if (index < 0) break;
      takes.splice(index, 1);
    }
  }

  function snapshotTake(segmentRecord, take) {
    segmentRecord.activeTakeId = take.takeId;
    for (const key of ["segment", "status", "packageRunId", "sceneRunId", "files", "outputs", "error", "wroteScript", "at"]) segmentRecord[key] = take[key];
  }

  function legacyTakes(record) {
    if (Array.isArray(record.takes)) return record.takes;
    if (!Array.isArray(record.files)) return [];
    return [{ takeId: record.packageRunId || "legacy", at: record.at || record.startedAt || new Date(0).toISOString(), status: record.status || "completed", packageRunId: record.packageRunId, sceneRunId: record.sceneRunId, files: record.files, outputs: record.outputs || [], error: record.error || null, wroteScript: Boolean(record.wroteScript) }];
  }

  async function selectTake(inputs) {
    const series = safeId(inputs.series, "剧集名"), episodeNo = safeId(inputs.episode_no, "集号"), segment = safeId(inputs.segment, "段号");
    const key = episodeKey(series, episodeNo);
    return updateState(state => {
      const record = state.episodes?.[key]?.segments?.[segment];
      if (!record) throw new Error("分段不存在：" + segment);
      if (!Array.isArray(record.takes) && Array.isArray(record.files)) record.takes = legacyTakes(record);
      const take = legacyTakes(record).find(item => item.takeId === inputs.take_id);
      if (!take) throw new Error("历史版本不存在：" + inputs.take_id);
      if (take.status !== "completed") throw new Error("只能选择已完成的历史版本");
      if (!Array.isArray(record.takes)) record.takes = legacyTakes(record);
      snapshotTake(record, take);
      refreshSummary(state, key);
      return { action: "select_take", takeId: take.takeId };
    }, framework.log);
  }

  async function runSegment({ inputs, log, runId }) {
    const series = safeId(inputs.series, "剧集名");
    const episodeNo = safeId(inputs.episode_no, "集号");
    const segment = safeId(inputs.segment, "段号");
    const key = episodeKey(series, episodeNo);
    const label = episodeLabel(series, episodeNo);

    const shots = inputs.shots;
    const brief = typeof inputs.brief === "string" ? inputs.brief.trim() : "";
    const continuity = typeof inputs.continuity_note === "string" ? inputs.continuity_note.trim() : "";
    const rawShots = normalizeShotRows(shots);
    const hasShots = rawShots !== undefined;
    // 两个都没给就没法出片：不猜、不自动编剧情。
    if (!hasShots && !brief) throw new Error("请至少给一样：分镜稿（shots），或这一段要拍什么的剧情描述（brief）");

    // 全局设定：建集时填一次就够。之后每段留空，自动沿用这一集存下来的那一份；
    // 只有明确给了新内容才覆盖——不让「这一段忘了填」变成「这一段换了世界」。
    const inputBible = typeof inputs.series_bible === "string" ? inputs.series_bible.trim() : "";
    const { state: stateBefore } = await loadState();
    const existing = getEpisode(stateBefore, key);
    if (!existing) throw new Error("请先在工作台创建这一集，再提交分段");
    const inherited = existing;
    const storedBible = existing?.series_bible && typeof existing.series_bible === "string" ? existing.series_bible.trim() : (existing?.bible && typeof existing.bible === "string" ? existing.bible.trim() : "");
    const bible = inputBible || storedBible;
    if (!bible) {
      throw new Error("这一集还没有全局设定：请先在工作台创建这一集。");
    }

    // 两条执行版本：出片版只要 shots；写稿版自带 Writer（要 content + target_seconds）。
    // 有稿走出片版，没稿走写稿版——包里不做「假装能写」的事。
    const sceneInputs = { ratio: inherited.ratio ?? inputs.ratio, mp: inherited.mp ?? inputs.mp };
    for (const assetKey of ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio"]) {
      const value = inherited[assetKey] ?? inputs[assetKey];
      if (Array.isArray(value) && value.length) sceneInputs[assetKey] = value;
    }
    if (hasShots) {
      // 贴稿这条路径：出片版只吃 shots，没有任何字段能收全局设定。
      // 不擅自改写用户写的 prompt（他的稿就是定稿），但必须让这件事可见——
      // 否则用户以为设定生效了，实际这一段的 prompt 里根本没有它。
      sceneInputs.shots = rawShots;
    } else {
      // 没稿：把「这一集的世界 + 这一段要拍什么 + 上一段结束时是什么状态」一起交给写稿版。
      // 全局设定写进 content（写稿场景只吃 content），写在这里才真的被读到。
      const parts = ["【这一集的全局设定】\n" + bible, "【这一段要拍什么】\n" + brief];
      if (continuity) parts.push("【上一段结束时的画面状态】\n" + continuity);
      sceneInputs.content = parts.join("\n\n");
      // 写稿版必填目标时长。没给就用默认值：一段按 3 镜 × 4 秒 ≈ 12 秒，
      // 用户想更短/更长就自己填 target_seconds，不替他猜创作节奏。
      const wanted = Number(inputs.target_seconds);
      sceneInputs.target_seconds = Number.isFinite(wanted) && wanted >= 1 && wanted <= 120 ? Math.round(wanted) : 12;
    }

    const sceneKey = hasShots ? "shots" : "write";
    log("info", "开始出这一段", {
      episode: label,
      segment,
      用哪条版本: sceneKey,
      briefLength: brief.length,
      全局设定来源: inputBible ? (storedBible ? "本次更新" : "首次建立") : "沿用本集已存",
    });

    const takeId = crypto.randomUUID();
    await updateState((current) => {
      const target = getEpisode(current, key);
      const record = target.segments[segment] ?? { segment };
      const takes = legacyTakes(record);
      const take = { takeId, at: new Date().toISOString(), status: "running", packageRunId: runId, sceneRunId: null, files: [], outputs: [], error: null, wroteScript: !hasShots };
      takes.push(take); pruneTakes(takes); record.takes = takes;
      target.segments[segment] = record;
      snapshotTake(record, take);
      refreshSummary(current, key);
    }, log);
    const started = await framework.scenes.run({
      scene: sceneKey,
      inputValues: sceneInputs,
      title: label + " " + segment,
    });
    await updateState((current) => {
      const target = getEpisode(current, key);
      const record = target.segments[segment]; const take = record.takes.find(item => item.takeId === takeId);
      take.sceneRunId = started.runId; take.packageRunId = runId; snapshotTake(record, take);
      refreshSummary(current, key);
    }, log).catch(error => log("warn", "已提交运行，但工程账的运行ID暂未写入", { segment, sceneRunId: started.runId, error: String(error) }));
    log("info", "已提交出片", { sceneRunId: started.runId });

    let finished;
    try {
      finished = await framework.scenes.wait(started.runId);
      if (finished.status !== "completed") throw new Error("这一段没有跑成：" + (finished.error || finished.status));
    } catch (error) {
      await updateState((current) => {
        const target = getEpisode(current, key);
        const record = target.segments[segment]; const take = record.takes.find(item => item.takeId === takeId);
        Object.assign(take, { status: "failed", sceneRunId: started.runId, error: String(error && error.message ? error.message : error).slice(0, 500), at: new Date().toISOString() }); if (record.activeTakeId === takeId) snapshotTake(record, take);
        refreshSummary(current, key);
      }, log).catch(writeError => log("error", "分段失败且状态写账失败", { segment, sceneRunId: started.runId, error: String(writeError) }));
      throw error;
    }

    const { outputs } = await framework.scenes.outputs(started.runId);
    const files = localVideoFiles(outputs, framework.env.projectDirectory);
    if (!files.length) {
      const error = new Error("这一段跑完了但没有视频产出，请到运行记录里看这一步的输出");
      await updateState((current) => {
        const target = getEpisode(current, key);
        const record = target.segments[segment]; const take = record.takes.find(item => item.takeId === takeId);
        Object.assign(take, { status: "failed", sceneRunId: started.runId, error: error.message, at: new Date().toISOString() }); if (record.activeTakeId === takeId) snapshotTake(record, take);
        refreshSummary(current, key);
      }, log).catch(writeError => log("error", "分段缺失输出且状态写账失败", { segment, sceneRunId: started.runId, error: String(writeError) }));
      throw error;
    }

    // 记进工程账：同一段号重出就覆盖，段号就是它的身份。
    // 走 updateState 而不是直接写：并发提交时 409 会丢段，这里重读重试。
    const episode3 = await updateState((state3) => {
      const target = ensureEpisode(state3, key, label);
      if (inputBible) { target.bible = inputBible; target.bibleAt = new Date().toISOString(); }
      else if (!target.bible) { target.bible = bible; target.bibleAt = new Date().toISOString(); }
      const record = target.segments[segment];
      const take = record.takes.find(item => item.takeId === takeId);
      Object.assign(take, { status: "completed", packageRunId: runId, sceneRunId: started.runId, files, outputs, error: null, wroteScript: !hasShots, at: new Date().toISOString() });
      if (record.activeTakeId === takeId) snapshotTake(record, take);
      refreshSummary(state3, key);
      return target;
    }, log).catch((error) => {
      // 账没记上不算失败：视频已经出了，用户还能拿到产出；但要说清楚，免得他以为段号已被记住。
      log("warn", "段已出片，但没记进工程账（下次合集会找不到这一段）", { segment, error: String(error && error.message ? error.message : error) });
      return null;
    });

    const texts = textOutputs(outputs);

    const segmentsSoFar = Object.keys(episode3?.segments || {
      [segment]: true,
    })
      .sort((a, b) => a.localeCompare(b, "en", { numeric: true }));

    return {
      outputs: {
        action: "出这一段",
        episode: label,
        episodeKey: key,
        segment,
        result: files,
        sceneRunId: started.runId,
        packageRunId: runId,
        // 自动写稿时把稿也回传，用户能看见这一段实际按什么拍的。
        ...(texts.length ? { script: texts.map(t => t.text).join("\n\n") } : {}),
        segmentsSoFar,
        // 贴稿时全局设定进不去（出片版没有这个输入位），必须当面说清楚，不能装没事。
        ...(hasShots ? { notice: "这一段用的是你自己贴的分镜稿：出片版没有接收全局设定的位置，所以这一集的全局设定没有随这段送进去。要让它生效，请把设定要点写进每镜 prompt。" } : {}),
      },
    };
  }

  async function createEpisode(inputs) {
    const series = safeId(inputs.series, "剧集名");
    const episodeNo = safeId(inputs.episode_no, "集号");
    const key = episodeKey(series, episodeNo);
    const bible = typeof inputs.series_bible === "string" ? inputs.series_bible.trim() : "";
    if (!bible) throw new Error("请填写这一集的全局设定");
    const { state } = await loadState();
    if (getEpisode(state, key)) throw new Error("这一集已存在，请选择现有集");
    await updateState(current => {
      if (getEpisode(current, key)) throw new Error("这一集已存在，请选择现有集");
      ensureEpisode(current, key, episodeLabel(series, episodeNo));
      current.episodes[key].series = series;
      current.episodes[key].episode_no = episodeNo;
      current.episodes[key].series_bible = bible;
      current.episodes[key].bible = bible;
      for (const assetKey of ["character_assets", "scene_assets", "prop_assets", "voice_reference_audio", "ratio", "mp"]) {
        if (inputs[assetKey] !== undefined && inputs[assetKey] !== null && inputs[assetKey] !== "") current.episodes[key][assetKey] = inputs[assetKey];
      }
    }, framework.log);
    return { action: "create_episode", episodeKey: key, episode: episodeLabel(series, episodeNo) };
  }

  return {
    async run({ inputs = {}, log = framework.log, runId, action }) {
      if (action === "create_episode") return createEpisode(inputs);
      if (action === "select_take") return selectTake(inputs);
      if (action === "run_segment") return runSegment({ inputs, log, runId });
      // Existing package clients retain the original execution behavior.
      return runSegment({ inputs, log, runId });
    },
  };
}
