#!/usr/bin/env bun
// Dry-run by default. Only explicitly supplied --apply writes the target draft,
// and only --apply --publish with a pre-saved publicationId publishes it.
import { pathToFileURL } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import {
  danglingReferences,
  transformVideoPromptSnapshot,
  VIDEO_REWRITE_PROMPT_TEMPLATE,
  VIDEO_REWRITE_SYSTEM,
} from './video-prompt-text.mjs';

const PARAMETERS_STEP = 'tela_video_parameters';
const REWRITE_STEP = 'h3_rewrite';
const NORMALIZED_STEP = 'normalized_prompt';
const STORYBOARD_STEP = 'tela_storyboard_video';
const FIRST_LAST_STEP = 'tela_first_last_video';
const REFERENCE_STEP = 'tela_reference_video';
const COMFY_STEP = 'step_mul09e0j_3';
const SELECT_STEP = 'select_video_output';
const REQUEST_REF = 'step.tela_video_parameters.outputs.request';
const PROMPT_REF = 'step.h3_rewrite.outputs.prompt';
const LEGACY_PROMPT_PLACEHOLDER = '与分镜列表二选一；';
const REWRITE_REQUEST_INPUT = {key: 'request', label: '完整视频描述、时长与素材编号', sourceRef: REQUEST_REF};
const REWRITE_PROMPT_OUTPUT = {key: 'prompt', type: 'text', label: 'H3 视频提示词', description: ''};
const SELECT_CODE = 'return { result: [...(inputs.tela ?? []), ...(inputs.comfy ?? []), ...(inputs.firstLast ?? [])] };';

const same = (left, right) => isDeepStrictEqual(left, right);

function deny(detail) {
  throw new Error('变更超出白名单：' + detail);
}

function requireSame(actual, expected, detail) {
  if (!same(actual, expected)) deny(detail);
}

function changedPaths(before, after, path = '', out = []) {
  if (same(before, after)) return out;
  if (before && after && typeof before === 'object' && typeof after === 'object' && Array.isArray(before) === Array.isArray(after)) {
    for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) changedPaths(before[key], after[key], `${path}/${key.replace(/~/g,'~0').replace(/\//g,'~1')}`, out);
  } else out.push(path || '/');
  return out;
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

function removeExactlyOne(list, key, value, detail) {
  if (!Array.isArray(list)) deny(detail);
  const found = list.filter(item => item?.[key] === value);
  if (found.length !== 1) deny(detail);
  return list.filter(item => item?.[key] !== value);
}

function replaceExactlyOnce(text, from, to, detail) {
  if (typeof text !== 'string') deny(detail);
  const at = text.indexOf(from);
  if (at < 0 || text.indexOf(from, at + from.length) >= 0) deny(detail);
  return text.slice(0, at) + to + text.slice(at + from.length);
}

function expectedPromptInputs(inputs) {
  if (!Array.isArray(inputs)) deny('生成步骤缺少输入端口');
  return inputs
    .filter(input => input?.key !== 'shots')
    .map(input => (input.key === 'prompt' ? {...input, sourceRef: PROMPT_REF} : input));
}

function expectedPromptBindings(bindings) {
  if (!Array.isArray(bindings)) deny('ComfyUI 步骤缺少绑定');
  const promptPorts = bindings.filter(binding => binding?.key === 'prompt' && binding.direction === 'input');
  if (promptPorts.length !== 1) deny('ComfyUI 步骤缺少唯一的 prompt 输入绑定');
  return bindings.map(binding => (binding?.key === 'prompt' && binding.direction === 'input' ? {...binding, sourceRef: PROMPT_REF} : binding));
}

function assertParameterCode(code) {
  if (typeof code !== 'string' || !code) deny(PARAMETERS_STEP + ' 缺少校验代码');
  if (code.includes('rewrite_items') || code.includes('Math.ceil(inputs.time * 24)')
    || /\b(?:board|storyboard|shots)\b/.test(code)
    || !code.includes('frameGrid(totalSeconds)') || !code.includes('total_seconds:totalSeconds')
    || !code.includes('start_seconds') || !code.includes('end_seconds')) {
    deny(PARAMETERS_STEP + ' 校验代码不是单次提示词形态');
  }
}

function assertOtherFieldsUnchanged(id, beforeStep, afterStep, allowed) {
  const keys = new Set([...Object.keys(beforeStep), ...Object.keys(afterStep)]);
  for (const key of keys) {
    if (allowed.includes(key)) continue;
    if (!same(beforeStep[key], afterStep[key])) deny('步骤 ' + id + ' 的 ' + key + ' 不允许改变');
  }
}

function assertCapabilityConfig(id, beforeStep, afterStep, allowedChangedKeys) {
  if (!same(Object.keys(beforeStep.capabilityConfig ?? {}), Object.keys(afterStep.capabilityConfig ?? {}))) {
    deny('步骤 ' + id + ' 的 capabilityConfig 字段集合不允许改变');
  }
  for (const [key, value] of Object.entries(beforeStep.capabilityConfig ?? {})) {
    if (same(value, afterStep.capabilityConfig?.[key])) continue;
    if (!allowedChangedKeys.includes(key)) deny('步骤 ' + id + ' 的 capabilityConfig.' + key + ' 不允许改变');
  }
}

function assertStepChanges(id, beforeStep, afterStep, stages, paths, stepPath) {
  if (id === PARAMETERS_STEP) {
    const beforeOutputs = beforeStep.outputs;
    const expectedOutputs = stages.removesNormalized
      ? removeExactlyOne(beforeOutputs, 'key', 'rewrite_items', PARAMETERS_STEP + ' 缺少唯一的 rewrite_items 输出')
      : beforeOutputs;
    requireSame(afterStep.outputs, expectedOutputs, PARAMETERS_STEP + ' 的 outputs 只允许删除 rewrite_items');
    const expectedInputs = stages.removesStoryboard
      ? removeExactlyOne(beforeStep.inputs, 'key', 'shots', PARAMETERS_STEP + ' 缺少唯一的 shots 输入')
      : beforeStep.inputs;
    requireSame(afterStep.inputs, expectedInputs, PARAMETERS_STEP + ' 的 inputs 只允许删除 shots');
    assertCapabilityConfig(id, beforeStep, afterStep, ['code']);
    assertParameterCode(afterStep.capabilityConfig?.code);
  } else if (id === REWRITE_STEP) {
    if (stages.removesNormalized) {
      if (Object.hasOwn(afterStep, 'execution')) deny(REWRITE_STEP + ' 必须删除 execution');
      requireSame(afterStep.inputs, [REWRITE_REQUEST_INPUT], REWRITE_STEP + ' 的 inputs 只允许单个完整请求');
      requireSame(afterStep.outputs, [REWRITE_PROMPT_OUTPUT], REWRITE_STEP + ' 的 outputs 只允许单个 text prompt 端口');
      requireSame(afterStep.promptTemplate, VIDEO_REWRITE_PROMPT_TEMPLATE, REWRITE_STEP + ' 的 promptTemplate 不允许改变');
      const expectedConfig = {...beforeStep.capabilityConfig, outputMode: 'text', retries: 0, systemPrompt: VIDEO_REWRITE_SYSTEM, promptTemplate: VIDEO_REWRITE_PROMPT_TEMPLATE};
      requireSame(afterStep.capabilityConfig, expectedConfig, REWRITE_STEP + ' 的 capabilityConfig 只允许单次文本配置');
      assertOtherFieldsUnchanged(id, beforeStep, afterStep, ['execution', 'inputs', 'outputs', 'promptTemplate', 'capabilityConfig']);
    } else {
      const expectedConfig = {...beforeStep.capabilityConfig, systemPrompt: VIDEO_REWRITE_SYSTEM};
      requireSame(afterStep.capabilityConfig, expectedConfig, REWRITE_STEP + ' 的 capabilityConfig 只允许 systemPrompt 改变');
      assertOtherFieldsUnchanged(id, beforeStep, afterStep, ['capabilityConfig']);
    }
  } else if (id === FIRST_LAST_STEP || id === REFERENCE_STEP) {
    const expectedInputs = stages.removesNormalized ? expectedPromptInputs(beforeStep.inputs) : beforeStep.inputs;
    requireSame(afterStep.inputs, expectedInputs, id + ' 的 inputs 只允许删除 shots 并改绑 h3_rewrite 提示词');
    const expectedRules = stages.removesStoryboard
      ? removeExactlyOne(beforeStep.startCondition?.rules, 'id', 'shots_absent', id + ' 缺少唯一的 shots_absent 条件')
      : beforeStep.startCondition?.rules;
    requireSame(afterStep.startCondition, {...beforeStep.startCondition, rules: expectedRules}, id + ' 的 startCondition 只允许删除 shots_absent');
    assertOtherFieldsUnchanged(id, beforeStep, afterStep, ['inputs', 'startCondition']);
  } else if (id === COMFY_STEP) {
    if (stages.removesNormalized) {
      const expectedComfy = {...beforeStep.comfyui, bindings: expectedPromptBindings(beforeStep.comfyui?.bindings)};
      requireSame(afterStep.inputs, expectedPromptInputs(beforeStep.inputs), COMFY_STEP + ' 的 inputs 只允许改绑 h3_rewrite 提示词');
      requireSame(afterStep.comfyui, expectedComfy, COMFY_STEP + ' 的 comfyui 只允许改绑 prompt 绑定');
      assertOtherFieldsUnchanged(id, beforeStep, afterStep, ['inputs', 'comfyui']);
    } else {
      requireSame(afterStep, beforeStep, COMFY_STEP + ' 不允许改变');
    }
  } else if (id === SELECT_STEP) {
    if (stages.removesStoryboard) {
      const expectedInputs = removeExactlyOne(beforeStep.inputs, 'key', 'storyboard', SELECT_STEP + ' 缺少唯一的 storyboard 端口');
      requireSame(afterStep.inputs, expectedInputs, SELECT_STEP + ' 的 inputs 只允许删除 storyboard 端口');
      requireSame(afterStep.capabilityConfig, {...beforeStep.capabilityConfig, code: SELECT_CODE}, SELECT_STEP + ' 的代码只允许精确删除 storyboard 聚合');
      assertOtherFieldsUnchanged(id, beforeStep, afterStep, ['inputs', 'capabilityConfig']);
    } else {
      requireSame(afterStep, beforeStep, SELECT_STEP + ' 不允许改变');
    }
  } else {
    requireSame(afterStep, beforeStep, '未列入白名单的步骤 ' + id + ' 不允许改变');
  }
  changedPaths(beforeStep, afterStep, stepPath, paths);
}

// Whitelist for the two migration stages (v15 -> v16 -> v17). The stage that
// applies is derived from the identities present before the transform; every
// leaf outside the per-stage whitelist must stay byte-for-byte identical.
// Returned paths use pre-migration positions.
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

  const removesNormalized = beforeIds.includes(NORMALIZED_STEP);
  const removesStoryboard = beforeIds.includes(STORYBOARD_STEP);
  if (!removesNormalized && !removesStoryboard) deny('变更前工作流不含待迁移的旧重写步骤或分镜步骤');
  const stages = {removesNormalized, removesStoryboard};
  const removed = [removesNormalized ? NORMALIZED_STEP : null, removesStoryboard ? STORYBOARD_STEP : null].filter(Boolean);
  const expectedIds = beforeIds.filter(id => !removed.includes(id));
  if (afterIds.length !== expectedIds.length || afterIds.some((id, i) => id !== expectedIds[i])) deny('步骤集合或顺序变化');

  const paths = removed.map(id => `/workflow/steps/${beforeIds.indexOf(id)}`);
  for (const id of expectedIds) {
    const beforeIndex = beforeIds.indexOf(id);
    assertStepChanges(id, beforeSteps[beforeIndex], afterSteps[afterIds.indexOf(id)], stages, paths, `/workflow/steps/${beforeIndex}`);
  }

  // Everything outside the step list is compared leaf by leaf against the
  // expected workflow: only the prompt placeholder and shots input may change
  // when the storyboard stage runs, and only the external prompt output label
  // and source may change when the legacy normalized_prompt stage runs.
  const expectedWorkflow = structuredClone(before.workflow);
  delete expectedWorkflow.steps;
  if (removesStoryboard) {
    expectedWorkflow.inputs = removeExactlyOne(expectedWorkflow.inputs, 'key', 'shots', '工作流缺少唯一的 shots 输入');
    const promptInputs = expectedWorkflow.inputs.filter(input => input?.key === 'prompt');
    if (promptInputs.length !== 1) deny('工作流缺少唯一的 prompt 输入');
    promptInputs[0].placeholder = replaceExactlyOnce(promptInputs[0].placeholder, LEGACY_PROMPT_PLACEHOLDER, '', '工作流 prompt 占位说明不匹配');
  }
  if (removesNormalized) {
    const promptOutputs = expectedWorkflow.outputs.filter(output => output?.key === NORMALIZED_STEP);
    if (promptOutputs.length !== 1) deny('工作流缺少唯一的提示词输出');
    promptOutputs[0].label = 'H3 视频提示词';
    promptOutputs[0].sourceRef = PROMPT_REF;
  }
  const beforeWorkflow = structuredClone(before.workflow);
  delete beforeWorkflow.steps;
  const actualWorkflow = structuredClone(after.workflow ?? {});
  delete actualWorkflow.steps;
  requireSame(actualWorkflow, expectedWorkflow, '工作流步骤以外的字段不允许改变');
  changedPaths(beforeWorkflow, actualWorkflow, '/workflow', paths);

  const beforeRest = structuredClone(before);
  const afterRest = structuredClone(after ?? {});
  delete beforeRest.workflow;
  delete afterRest.workflow;
  requireSame(afterRest.scene, beforeRest.scene, '场景说明不允许改变');
  requireSame({...afterRest, scene: undefined}, {...beforeRest, scene: undefined}, '快照其他字段不允许改变');
  changedPaths({...beforeRest, scene: undefined}, {...afterRest, scene: undefined}, '', paths);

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
