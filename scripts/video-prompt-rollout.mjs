#!/usr/bin/env bun
// Dry-run by default. Only explicitly supplied --apply writes the target draft,
// and only --apply --publish with a pre-saved publicationId publishes it.
import { pathToFileURL } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { danglingReferences, transformVideoPromptSnapshot } from './video-prompt-text.mjs';

const PROMPT_REF = 'step.h3_rewrite.outputs.prompt';
const REMOVED_STEP = 'normalized_prompt';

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

function uniquePortKeys(step, field, list, label) {
  const keys = list.map(entry => entry?.key);
  if (keys.some(key => typeof key !== 'string' || !key)) deny(label + '步骤 ' + step.id + ' 的 ' + field + ' 端口缺少 key');
  if (new Set(keys).size !== keys.length) deny(label + '步骤 ' + step.id + ' 的 ' + field + ' 端口 key 重复');
  return keys;
}

const dropShots = inputs =>
  (Array.isArray(inputs) ? inputs : [])
    .filter(input => input?.key !== 'shots')
    .map(input => (input.key === 'prompt' ? {...input, sourceRef: PROMPT_REF} : input));

// Storyboard generation keeps no shots port at all; the single prompt carries
// every shot, so the derived inputs also gain the missing timing inputs.
function storyboardInputs(inputs) {
  const kept = dropShots(inputs);
  const result = kept.some(input => input.key === 'prompt') ? kept : [{key: 'prompt', label: 'prompt', sourceRef: PROMPT_REF}, ...kept];
  for (const key of ['size', 'frames', 'audio', 'seed']) {
    if (!result.some(input => input.key === key)) result.push({key, label: key, sourceRef: `step.tela_video_parameters.outputs.${key}`});
  }
  return result;
}

function promptBindings(bindings, id) {
  if (!Array.isArray(bindings)) deny(id + ' 缺少绑定');
  const promptPorts = bindings.filter(binding => binding?.key === 'prompt' && binding.direction === 'input');
  if (promptPorts.length !== 1) deny(id + ' 缺少唯一的 prompt 输入绑定');
  return bindings.map(binding => (binding?.key === 'prompt' && binding.direction === 'input' ? {...binding, sourceRef: PROMPT_REF} : binding));
}

// Resolve array positions from the current identities, never from fixed indices.
// Every changed leaf must belong to an explicitly permitted field before any write.
export function assertVideoPromptChanges(before, after) {
  const beforeSteps = before?.workflow?.steps;
  const afterSteps = after?.workflow?.steps;
  const beforeInputs = before?.workflow?.inputs;
  const afterInputs = after?.workflow?.inputs;
  if (!Array.isArray(beforeSteps) || !Array.isArray(afterSteps) || !Array.isArray(beforeInputs) || !Array.isArray(afterInputs)) {
    throw new Error('变更白名单需要现行工作流');
  }
  const beforeIds = uniqueStepIds(beforeSteps, '变更前');
  const afterIds = uniqueStepIds(afterSteps, '变更后');
  for (const [label, steps] of [['变更前', beforeSteps], ['变更后', afterSteps]]) {
    for (const step of steps) {
      uniquePortKeys(step, 'inputs', Array.isArray(step.inputs) ? step.inputs : [], label);
      uniquePortKeys(step, 'outputs', Array.isArray(step.outputs) ? step.outputs : [], label);
      if (Array.isArray(step.comfyui?.bindings)) uniquePortKeys(step, 'comfyui.bindings', step.comfyui.bindings, label);
    }
  }
  for (const [label, inputs] of [['变更前', beforeInputs], ['变更后', afterInputs]]) {
    const keys = inputs.map(input => input?.key);
    if (keys.some(key => typeof key !== 'string' || !key)) deny(label + '工作流输入缺少 key');
    if (new Set(keys).size !== keys.length) deny(label + '工作流输入 key 重复');
  }
  const removedIndex = beforeIds.indexOf(REMOVED_STEP);
  if (removedIndex < 0) deny('变更前工作流缺少 ' + REMOVED_STEP);
  const expectedIds = beforeIds.filter(id => id !== REMOVED_STEP);
  if (afterIds.length !== expectedIds.length || afterIds.some((id, i) => id !== expectedIds[i])) deny('步骤集合或顺序变化');

  const paths = [`/workflow/steps/${removedIndex}`];
  for (const id of expectedIds) {
    const beforeIndex = beforeIds.indexOf(id);
    const beforeStep = beforeSteps[beforeIndex];
    const afterStep = afterSteps[afterIds.indexOf(id)];
    const path = `/workflow/steps/${beforeIndex}`;
    if (id === 'tela_video_parameters') {
      const ports = (Array.isArray(beforeStep.outputs) ? beforeStep.outputs : []).filter(output => output?.key === 'rewrite_items');
      if (ports.length !== 1) deny('tela_video_parameters 缺少唯一的 rewrite_items 输出');
      const expected = {...beforeStep, outputs: beforeStep.outputs.filter(output => output?.key !== 'rewrite_items')};
      if (!isDeepStrictEqual(expected.outputs, afterStep.outputs)) deny('tela_video_parameters 只允许删除 rewrite_items 输出');
      changedPaths(expected, afterStep, path, paths);
    } else if (id === 'h3_rewrite') {
      if (Object.hasOwn(afterStep, 'execution')) deny('h3_rewrite 必须删除 execution');
      changedPaths(beforeStep, afterStep, path, paths);
    } else if (id === 'tela_storyboard_video' || id === 'tela_reference_video' || id === 'tela_first_last_video' || id === 'step_mul09e0j_3') {
      const expected = id === 'tela_storyboard_video' ? storyboardInputs(beforeStep.inputs) : dropShots(beforeStep.inputs);
      if (!isDeepStrictEqual(expected, afterStep.inputs)) deny(id + ' 的输入只允许删除 shots 并改绑 h3_rewrite 提示词');
      if (id === 'step_mul09e0j_3' && !isDeepStrictEqual(promptBindings(beforeStep.comfyui?.bindings, id), afterStep.comfyui?.bindings)) {
        deny(id + ' 的绑定只允许改绑 prompt 输入');
      }
      changedPaths(beforeStep, afterStep, path, paths);
    } else {
      changedPaths(beforeStep, afterStep, path, paths);
    }
  }

  // Everything outside the step list (scene text, workflow inputs and outputs)
  // still compares leaf by leaf against the current draft.
  const withoutSteps = snapshot => {
    const workflow = {...(snapshot?.workflow ?? {})};
    delete workflow.steps;
    return {...snapshot, workflow};
  };
  changedPaths(withoutSteps(before), withoutSteps(after), '', paths);

  const allowed = ['/scene/description'];
  beforeInputs.forEach((input, i) => {
    if (afterInputs[i]?.key === input?.key && (input.key === 'prompt' || input.key === 'shots')) {
      allowed.push(`/workflow/inputs/${i}/label`, `/workflow/inputs/${i}/placeholder`);
    }
  });
  const beforeOutputs = Array.isArray(before?.workflow?.outputs) ? before.workflow.outputs : [];
  const afterOutputs = Array.isArray(after?.workflow?.outputs) ? after.workflow.outputs : [];
  if (!beforeOutputs.some(output => output?.key === REMOVED_STEP)) deny('变更前工作流缺少外部提示词输出');
  beforeOutputs.forEach((output, i) => {
    if (output?.key === REMOVED_STEP && afterOutputs[i]?.key === REMOVED_STEP) {
      allowed.push(`/workflow/outputs/${i}/label`, `/workflow/outputs/${i}/sourceRef`);
    }
  });
  const fields = {
    tela_video_parameters: ['capabilityConfig/code'],
    h3_rewrite: ['execution','inputs','outputs','promptTemplate','capabilityConfig/outputMode','capabilityConfig/retries','capabilityConfig/systemPrompt','capabilityConfig/promptTemplate'],
    tela_storyboard_video: ['inputs'],
    tela_reference_video: ['inputs'],
    tela_first_last_video: ['inputs'],
    step_mul09e0j_3: ['inputs','comfyui/bindings'],
  };
  for (const id of expectedIds) {
    for (const key of fields[id] ?? []) allowed.push(`/workflow/steps/${beforeIds.indexOf(id)}/${key}`);
  }
  allowed.push(`/workflow/steps/${removedIndex}`);
  const forbidden = paths.filter(path => !allowed.some(prefix => path === prefix || path.startsWith(prefix + '/')));
  if (forbidden.length) deny(forbidden.join(', '));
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
