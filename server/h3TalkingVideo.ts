type RecordValue = Record<string, unknown>;

interface TalkingServices {
  request: (route: string, init?: RequestInit, signal?: AbortSignal) => Promise<unknown>;
  delay: (ms: number, signal?: AbortSignal) => Promise<void>;
  progress?: (message: string) => Promise<void>;
}

export interface TalkingMedia {
  filename: string;
  subfolder: string;
  type: 'output';
}

export const TALKING_PLAN_SCHEMA = 'h3talking.segment-plan/v1';
export const TALKING_CLIENT_ID = 'zane-aigc-studio';
/** 插件 talking_rh.prompts.save_draft 的上限是 32000；这里按自适应步骤的既有口径取 20000。 */
const PROMPT_LIMIT = 20_000;
const POLL_INTERVAL_MS = 2_000;
const ACTIVE_RUN_STATUSES = ['running', 'pausing', 'stopping', 'merging'];

function record(value: unknown): RecordValue | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as RecordValue : undefined;
}

function jsonPost(value: unknown): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value) };
}

function checkedPlan(value: unknown, projectId: string): RecordValue {
  const plan = record(value);
  if (!plan || plan.id !== projectId || !Array.isArray(plan.segments) || !plan.segments.length) {
    throw new Error('H3 口播项目返回了无效的分段方案');
  }
  return plan;
}

function segmentRows(plan: RecordValue): RecordValue[] {
  return (plan.segments as unknown[]).map((value) => {
    const row = record(value);
    if (!row || !Number.isInteger(row.index) || !Number.isInteger(row.start_sample)
      || !Number.isInteger(row.end_sample) || !Number.isInteger(row.generation_frames)) {
      throw new Error('H3 口播项目的分段记录无效');
    }
    return row;
  });
}

function media(value: unknown): TalkingMedia | undefined {
  const item = record(value);
  if (typeof item?.filename !== 'string' || !item.filename || /[\\/]/.test(item.filename) || !/\.mp4$/i.test(item.filename)) return undefined;
  const subfolder = typeof item.subfolder === 'string' ? item.subfolder.replace(/\\/g, '/') : '';
  if (subfolder.startsWith('/') || subfolder.split('/').some((part) => part === '.' || part === '..')) return undefined;
  return { filename: item.filename, subfolder, type: 'output' };
}

/** 导出计划校验：只接受 ZaneH3TalkingAnalyzeExport 的 h3talking.segment-plan/v1。 */
export function readTalkingPlan(value: unknown): { projectId: string; revision: number; segments: RecordValue[] } {
  const plan = record(value);
  if (plan?.schema !== TALKING_PLAN_SCHEMA) {
    throw new Error('H3 口播数字人需要口播分析步骤输出的 h3talking.segment-plan/v1 数据');
  }
  const projectId = plan.project_id;
  if (typeof projectId !== 'string' || !/^[a-f0-9]{32}$/i.test(projectId)) {
    throw new Error('H3 口播项目 ID 无效，请重新运行口播分析步骤');
  }
  const revision = plan.revision ?? 0;
  if (!Number.isInteger(revision)) throw new Error('H3 口播分段计划缺少有效的修订号');
  const raw = plan.segments;
  if (!Array.isArray(raw) || !raw.length) throw new Error('H3 口播分段计划为空');
  const segments = raw.map((value, position) => {
    const row = record(value);
    const start = row?.start_sample;
    const end = row?.end_sample;
    if (!row || row.index !== position || !Number.isInteger(start) || !Number.isInteger(end)
      || !Number.isInteger(row.edit_frames) || !Number.isInteger(row.generation_frames)
      || (start as number) < 0 || (end as number) <= (start as number)) {
      throw new Error("H3 口播分段计划第 " + (position + 1) + " 段缺少有效的音频边界或帧数");
    }
    return row;
  });
  return { projectId, revision: revision as number, segments };
}

/** 提示词表：长度必须等于段数，元素只允许 {index,prompt}，正文交给插件补 FL2VA 外壳。 */
export function talkingPromptRows(value: unknown, count: number): Map<number, string> {
  if (!Array.isArray(value) || value.length !== count) {
    throw new Error('Hermes 提示词数量必须与口播分段数量一致');
  }
  const result = new Map<number, string>();
  for (const entry of value) {
    const row = record(entry);
    const index = row?.index;
    const prompt = row?.prompt;
    if (typeof index !== 'number' || !Number.isInteger(index) || index < 0 || index >= count || result.has(index)) {
      throw new Error('Hermes 提示词段号缺失、重复或越界');
    }
    if (Object.keys(row!).some((key) => key !== 'index' && key !== 'prompt')) {
      throw new Error('Hermes 每段只能返回 index 和 prompt，音频时间与帧数由系统保留');
    }
    if (typeof prompt !== 'string' || !prompt.trim() || prompt.length > PROMPT_LIMIT) {
      throw new Error('第 ' + (index + 1) + ' 段提示词为空或超过 ' + PROMPT_LIMIT + ' 字');
    }
    result.set(index, prompt);
  }
  return result;
}

async function failureDetail(plan: RecordValue, services: TalkingServices, signal?: AbortSignal): Promise<string> {
  let detail = String(plan.error || '请查看 H3 口播项目记录');
  const failed = segmentRows(plan).map((row) => record(row.job)).find((job) => job?.status === 'failed');
  if (typeof failed?.prompt_id === 'string') {
    try {
      const history = record(await services.request('/history/' + encodeURIComponent(failed.prompt_id), undefined, signal));
      const messages = record(record(history?.[failed.prompt_id])?.status)?.messages;
      if (Array.isArray(messages)) {
        const error = messages.find((entry) => Array.isArray(entry) && entry[0] === 'execution_error');
        const nodeError = Array.isArray(error) ? record(error[1]) : undefined;
        if (typeof nodeError?.exception_message === 'string') {
          detail += ' (' + String(nodeError.node_type || nodeError.node_id || '') + ': ' + nodeError.exception_message.trim().slice(0, 1200) + ')';
        }
      }
    } catch { /* 历史不可读时保留插件自己的错误 */ }
  }
  return detail;
}

/**
 * 口播数字人：建好的项目里写入逐段提示词、确认、顺序生成并合成。
 *
 * 与旧 h3_long_video 的区别是这里不再提交整图：每个分段由插件从已捕获的画布
 * 起任务，成片由 flat.assemble 合成，适配器只负责 API 契约与状态机。
 */
export async function runH3TalkingVideo(
  planValue: unknown,
  promptRowsValue: unknown,
  services: TalkingServices,
  timeoutMs: number,
  signal?: AbortSignal,
): Promise<{ video: TalkingMedia; prompts: { index: number; prompt: string }[]; plan: RecordValue }> {
  const exported = readTalkingPlan(planValue);
  const prompts = talkingPromptRows(promptRowsValue, exported.segments.length);
  const route = '/h3talk/project/' + encodeURIComponent(exported.projectId);
  let plan = checkedPlan(await services.request(route, undefined, signal), exported.projectId);
  if (plan.controller_active === true || ACTIVE_RUN_STATUSES.includes(String(plan.run_status))) {
    throw new Error('此 H3 口播项目仍在生成，请等待它结束');
  }
  const current = segmentRows(plan);
  if (Number(plan.revision ?? 0) !== exported.revision || current.length !== exported.segments.length) {
    throw new Error('H3 口播分段方案在分析之后已变化，请重新分析后运行');
  }
  current.forEach((row, index) => {
    const original = exported.segments[index]!;
    if (row.start_sample !== original.start_sample || row.end_sample !== original.end_sample
      || row.generation_frames !== original.generation_frames) {
      throw new Error('H3 口播第 ' + (index + 1) + ' 段音频边界或帧数已变化');
    }
    if (row.job) throw new Error('此 H3 口播项目已经有生成记录，请使用新的口播分析项目');
  });
  const versions = record(await services.request(route + '/prompts', undefined, signal));
  const windows = versions?.windows;
  if (versions?.editable === false) throw new Error('此 H3 口播项目只展示历史提示词，无法写入新的分段提示词');
  if (!Array.isArray(windows) || windows.length !== exported.segments.length) {
    throw new Error('H3 口播项目的提示词窗口与分段数量不一致');
  }
  // 插件按「当前草稿」做乐观并发：乐观字段就是 draft.sha256，新项目为 null（见 talking_rh/prompts.save_draft）。
  const draftShas = windows.map((value, position) => {
    const window = record(value);
    if (window?.index !== position) throw new Error('H3 口播提示词窗口顺序与分段不一致');
    const draft = record(window.draft);
    return typeof draft?.sha256 === 'string' ? draft.sha256 : null;
  });
  const fingerprint = typeof plan.editing_fingerprint === 'string' ? plan.editing_fingerprint : undefined;
  await services.progress?.('正在写入 ' + exported.segments.length + ' 段口播提示词');
  for (const [index, text] of [...prompts.entries()].sort((left, right) => left[0] - right[0])) {
    await services.request(route + '/prompt', jsonPost({
      index,
      text,
      expected_sha256: draftShas[index],
      ...(fingerprint ? { expected_fingerprint: fingerprint } : {}),
    }), signal);
  }
  const confirmed = record(await services.request(route + '/prompts', undefined, signal));
  const confirmedWindows = Array.isArray(confirmed?.windows) ? confirmed.windows : [];
  if (confirmedWindows.length !== exported.segments.length) throw new Error('H3 口播提示词写入后无法复核');
  for (const [index, text] of prompts) {
    const window = record(confirmedWindows[index]);
    const draft = record(window?.draft);
    const next = record(window?.next_prompt);
    if (draft?.text !== text) throw new Error('第 ' + (index + 1) + ' 段提示词没有按提交内容写入');
    const nextText = typeof next?.text === 'string' ? next.text : '';
    if (nextText.trim() !== text.trim() && !nextText.includes(text.trim())) {
      throw new Error('第 ' + (index + 1) + ' 段提示词与插件读取到的版本不一致');
    }
  }
  plan = checkedPlan(await services.request(route + '/approve', jsonPost({}), signal), exported.projectId);
  if (plan.approved !== true) throw new Error('H3 口播分段方案确认失败');
  const runFingerprint = typeof plan.editing_fingerprint === 'string' ? plan.editing_fingerprint : fingerprint;
  if (!runFingerprint) throw new Error('H3 口播项目缺少编辑指纹，无法启动生成');

  const stop = async () => {
    try { await services.request(route + '/stop', jsonPost({})); } catch { /* 保留原始错误 */ }
  };
  let started = false;
  const onAbort = () => { if (started) void stop(); };
  signal?.addEventListener('abort', onAbort, { once: true });
  const deadline = Date.now() + timeoutMs;
  let previousProgress = '';
  try {
    started = true;
    // flat 项目必须带 expected_fingerprint，否则插件拒绝启动（参考图/切点未核对）。
    const queued = record(await services.request(route + '/run', jsonPost({
      expected_fingerprint: runFingerprint,
      client_id: TALKING_CLIENT_ID,
    }), signal));
    if (queued?.started === false) throw new Error('H3 口播顺序生成没有成功启动');
    plan = checkedPlan(queued ?? {}, exported.projectId);
    if (plan.run_status === 'failed') throw new Error('H3 口播数字人生成失败：' + await failureDetail(plan, services, signal));
    await services.progress?.('H3 口播项目 ' + exported.projectId + ' 已启动顺序生成');
    while (Date.now() < deadline) {
      plan = checkedPlan(await services.request(route, undefined, signal), exported.projectId);
      const rows = segmentRows(plan);
      const completed = rows.filter((row) => record(row.job)?.status === 'completed').length;
      const message = plan.run_status === 'failed' ? ''
        : 'H3 口播已生成 ' + completed + '/' + rows.length + ' 段' + (plan.run_status === 'merging' ? '，正在合成成片' : '');
      if (message && message !== previousProgress) {
        await services.progress?.(message);
        previousProgress = message;
      }
      if (plan.run_status === 'failed') {
        throw new Error('H3 口播数字人生成失败：' + await failureDetail(plan, services, signal));
      }
      if (plan.run_status === 'paused' || plan.run_status === 'stopped') {
        throw new Error('H3 口播数字人已暂停或停止，项目 ID：' + exported.projectId);
      }
      if (plan.run_status === 'completed' && !plan.final_stale && plan.canvas_preview_kind === 'final') {
        const video = media(plan.canvas_preview);
        if (!video || completed !== rows.length) throw new Error('H3 口播生成已结束，但成片或分段记录不完整');
        return { video, prompts: [...prompts].map(([index, prompt]) => ({ index, prompt })), plan };
      }
      await services.delay(POLL_INTERVAL_MS, signal);
    }
    throw new Error('H3 口播数字人生成超时，请在口播项目中查看已有分段：' + exported.projectId);
  } catch (error) {
    if (started) await stop();
    throw error;
  } finally {
    signal?.removeEventListener('abort', onAbort);
  }
}
