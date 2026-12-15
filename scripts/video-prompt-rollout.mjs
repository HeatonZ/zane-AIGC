#!/usr/bin/env bun
// Dry-run by default. Only explicitly supplied --apply writes the target draft,
// and only --apply --publish with a pre-saved publicationId publishes it.
import { pathToFileURL } from 'node:url';
import { transformVideoPromptSnapshot } from './video-prompt-text.mjs';

function changedPaths(before, after, path = '', out = []) {
  if (JSON.stringify(before) === JSON.stringify(after)) return out;
  if (before && after && typeof before === 'object' && typeof after === 'object' && Array.isArray(before) === Array.isArray(after)) {
    for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) changedPaths(before[key], after[key], `${path}/${key.replace(/~/g,'~0').replace(/\//g,'~1')}`, out);
  } else out.push(path || '/');
  return out;
}

// Resolve array positions from the current identities, never from fixed indices.
// Every changed leaf must belong to an explicitly permitted field before any write.
export function assertVideoPromptChanges(before, after) {
  const paths = changedPaths(before, after);
  const fields = {
    tela_video_parameters: ['capabilityConfig/code','outputs'],
    h3_rewrite: ['execution','inputs','outputs','promptTemplate','capabilityConfig/outputMode','capabilityConfig/retries','capabilityConfig/systemPrompt','capabilityConfig/promptTemplate'],
    normalized_prompt: ['inputs','capabilityConfig/code'],
  };
  const allowed = ['/scene/description'];
  const inputs = before.workflow?.inputs;
  const steps = before.workflow?.steps;
  if (!Array.isArray(inputs) || !Array.isArray(steps)) throw new Error('变更白名单需要现行工作流');
  inputs.forEach((input,i) => {
    if (input.key === 'prompt' && after.workflow?.inputs?.[i]?.key === 'prompt') {
      allowed.push(`/workflow/inputs/${i}/label`, `/workflow/inputs/${i}/placeholder`);
    }
  });
  for (const [id,keys] of Object.entries(fields)) {
    const indices = steps.flatMap((step,i) => step.id === id ? [i] : []);
    if (indices.length !== 1 || after.workflow?.steps?.[indices[0]]?.id !== id) throw new Error('步骤身份不符合变更白名单');
    for (const key of keys) allowed.push(`/workflow/steps/${indices[0]}/${key}`);
  }
  const forbidden = paths.filter(path => !allowed.some(prefix => path === prefix || path.startsWith(prefix+'/')));
  if (forbidden.length) throw new Error('变更超出白名单：'+forbidden.join(', '));
  return paths;
}

export async function runVideoPromptRollout(options) {
  const { fetchImpl = globalThis.fetch, transformSnapshot = transformVideoPromptSnapshot, apiUrl = 'http://127.0.0.1:8799', token, sceneId, expectedRevision, apply = false, publish = false, publicationId, log = console.log } = options;
  if (typeof fetchImpl !== 'function' || !token || !sceneId) throw new Error('缺少本地管理凭据或目标场景');
  if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 1) throw new Error('必须显式提供正整数 --expected-revision');
  if (publish && !apply) throw new Error('--publish 只能与 --apply 同时使用');
  if (publish && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(publicationId || ''))) throw new Error('--publish 必须提供预先保存的唯一 UUID --publication-id');
  let base;
  try { base = new URL(apiUrl); } catch { throw new Error('API 地址无效'); }
  if (base.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname) || base.username || base.password || base.pathname !== '/' || base.search || base.hash) {
    throw new Error('仅允许本机 HTTP 管理端，不接受 URL 内凭据或远端地址');
  }
  const endpoint = base.origin;
  const request = async (method, path, body) => {
    const response = await fetchImpl(endpoint + path, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    if (!response.ok) {
      let code = '';
      try { const parsed = await response.json(); code = typeof parsed?.code === 'string' ? parsed.code : ''; } catch { /* no payload needed */ }
      const error = new Error(`管理端 ${method} 失败：HTTP ${response.status}${code && /^[A-Z0-9_]{2,64}$/.test(code) ? ` ${code}` : ''}`);
      error.status = response.status;
      throw error;
    }
    return response.json();
  };
  const scenePath = `/api/v1/scenes/${encodeURIComponent(sceneId)}`;
  const current = await request('GET', scenePath);
  if (current.sceneId !== sceneId || current.draft?.workflow?.sceneId !== sceneId) throw new Error('场景身份不匹配');
  if (current.revision !== expectedRevision) throw new Error(`revision 已变化：期望 ${expectedRevision}，实际 ${current.revision}；停止，不自动重试`);
  const next = transformSnapshot(structuredClone(current.draft));
  const paths = assertVideoPromptChanges(current.draft, next);
  const summary = { mode: apply ? 'apply' : 'dry-run', sceneId, expectedRevision, publish, changedPaths: paths };
  log(JSON.stringify(summary));
  if (!apply) return { ...summary, applied: false, published: false };

  const updated = await request('PATCH', scenePath, { revision: expectedRevision, scene: next.scene, workflow: next.workflow });
  if (updated.sceneId !== sceneId || !Number.isSafeInteger(updated.revision) || updated.revision === expectedRevision) throw new Error('更新回执缺少新的 revision；停止，不发布');
  if (JSON.stringify(updated.draft?.workflow) !== JSON.stringify(next.workflow) || JSON.stringify(updated.draft?.scene) !== JSON.stringify(next.scene)) throw new Error('更新回执正文与候选不一致；停止，不发布');
  const applied = { ...summary, applied: true, revision: updated.revision, published: false };
  log(JSON.stringify({ stage: 'updated', revision: updated.revision, contentHash: updated.contentHash }));
  if (!publish) return applied;

  const published = await request('POST', `${scenePath}/publish`, { revision: updated.revision, publicationId });
  if (published.created !== true || !published.version || !Number.isInteger(published.version.version) || published.version.publicationId !== publicationId
    || JSON.stringify(published.version.snapshot?.workflow) !== JSON.stringify(updated.draft.workflow)
    || JSON.stringify(published.version.snapshot?.scene) !== JSON.stringify(updated.draft.scene)) {
    throw new Error('发布回执不符合候选或未创建；停止并人工核对，不自动重发');
  }
  log(JSON.stringify({ stage: 'published', revision: updated.revision, version: published.version.version, publicationId }));
  return { ...applied, published: true, version: published.version.version, publicationId };
}

export function parseRolloutArgs(argv) {
  const result = { apiUrl: 'http://127.0.0.1:8799', apply: false, publish: false };
  const valueFlags = new Set(['--api-url', '--scene-id', '--expected-revision', '--publication-id']);
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--apply') result.apply = true;
    else if (arg === '--publish') result.publish = true;
    else if (valueFlags.has(arg) && i + 1 < argv.length) result[arg.slice(2).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = argv[++i];
    else throw new Error(`未知或不完整参数：${arg}`);
  }
  result.expectedRevision = Number(result.expectedRevision);
  return result;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    await runVideoPromptRollout({ ...parseRolloutArgs(process.argv.slice(2)), token: process.env.ZANE_ADMIN_TOKEN });
  } catch (error) {
    console.error(String(error.message || error));
    process.exitCode = 1;
  }
}
