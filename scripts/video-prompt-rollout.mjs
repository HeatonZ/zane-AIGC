#!/usr/bin/env bun
// Dry-run by default. Only explicitly supplied --apply writes the target draft,
// and only --apply --publish with a pre-saved publicationId publishes it.
import { pathToFileURL } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { danglingReferences, transformVideoPromptSnapshot } from './video-prompt-text.mjs';


function changedPaths(before, after, path = '', out = []) {
  if (JSON.stringify(before) === JSON.stringify(after)) return out;
  if (before && after && typeof before === 'object' && typeof after === 'object' && Array.isArray(before) === Array.isArray(after)) {
    for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) changedPaths(before[key], after[key], `${path}/${key.replace(/~/g,'~0').replace(/\//g,'~1')}`, out);
  } else out.push(path || '/');
  return out;
}

function deny(detail) {
  throw new Error('变更超出白名单：' + detail);
}

function uniqueStepIds(steps, label) {
  const ids = steps.map(step => (step && typeof step === 'object' ? step.id : undefined));
  if (ids.some(id => typeof id !== 'string' || !id)) deny(label + '步骤缺少 id');
  if (new Set(ids).size !== ids.length) deny(label + '步骤 id 重复');
  return ids;
}

// The canonical transformation is the allowlist, not a broad workflow write grant.
// Compare steps by identity and preserve their current order, including reordered drafts.
export function assertVideoPromptChanges(before, after) {
  const beforeSteps = before?.workflow?.steps;
  const afterSteps = after?.workflow?.steps;
  if (!Array.isArray(beforeSteps) || !Array.isArray(afterSteps)) deny('需要现行工作流');
  const beforeIds = uniqueStepIds(beforeSteps, '变更前');
  const afterIds = uniqueStepIds(afterSteps, '变更后');
  if (!beforeIds.includes('tela_storyboard_video')) deny('没有待删除的 Tela 分镜步骤');
  let expected;
  try { expected = transformVideoPromptSnapshot(before); } catch { deny('源工作流不是受支持的单次迁移结构'); }
  if (afterIds.length !== expected.workflow.steps.length || afterIds.some((id, i) => id !== expected.workflow.steps[i].id)) deny('步骤集合或顺序变化');
  // Only scene description and prompt label/placeholder are independently editable.
  if (expected.scene && after.scene) expected.scene.description = after.scene.description;
  const expectedPrompt = expected.workflow.inputs.find(input => input.key === 'prompt');
  const afterPrompt = after.workflow?.inputs?.find(input => input.key === 'prompt');
  if (expectedPrompt && afterPrompt) {
    for (const key of ['label', 'placeholder']) {
      if (Object.hasOwn(afterPrompt, key)) expectedPrompt[key] = afterPrompt[key];
      else delete expectedPrompt[key];
    }
  }
  if (!isDeepStrictEqual(expected, after)) deny('只允许确定性的 Tela 分镜删除与单次 LLM 迁移');
  const paths = [];
  for (const [index, step] of beforeSteps.entries()) {
    const next = afterSteps.find(item => item.id === step.id);
    changedPaths(step, next, '/workflow/steps/' + index, paths);
  }
  const withoutSteps = snapshot => ({...snapshot, workflow: {...snapshot.workflow, steps: []}});
  changedPaths(withoutSteps(before), withoutSteps(after), '', paths);
  const dangling = danglingReferences(after);
  if (dangling.length) deny('引用无效：' + dangling.join('；'));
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
  if (!isDeepStrictEqual(updated.draft?.workflow, next.workflow) || !isDeepStrictEqual(updated.draft?.scene, next.scene)) throw new Error('更新回执正文与候选不一致；停止，不发布');
  const applied = { ...summary, applied: true, revision: updated.revision, published: false };
  log(JSON.stringify({ stage: 'updated', revision: updated.revision, contentHash: updated.contentHash }));
  if (!publish) return applied;

  const published = await request('POST', `${scenePath}/publish`, { revision: updated.revision, publicationId });
  if (published.created !== true || !published.version || !Number.isInteger(published.version.version) || published.version.publicationId !== publicationId
    || !isDeepStrictEqual(published.version.snapshot?.workflow, updated.draft.workflow)
    || !isDeepStrictEqual(published.version.snapshot?.scene, updated.draft.scene)) {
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
