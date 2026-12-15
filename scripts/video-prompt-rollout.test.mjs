import { describe, test, expect } from 'bun:test';
import { readFileSync } from 'node:fs';
import { assertVideoPromptChanges, runVideoPromptRollout, parseRolloutArgs } from './video-prompt-rollout.mjs';
import { transformVideoPromptSnapshot } from './video-prompt-text.mjs';

const load = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const v15 = load('../scripts/fixtures/video-prompt-v15.json');
const v16 = load('../scripts/fixtures/video-prompt-v16.json');
const published = load('../examples/scenes/video-prompt-text.json');
const sceneId = v16.scene.id;
const revision = 1959;
const uuid = '11111111-1111-4111-8111-111111111111';
const secret = 'do-not-print-sentinel';
const step = (draft, id) => draft.workflow.steps.find(item => item.id === id);
const draft = (snapshot = v16) => {
  const value = structuredClone(snapshot);
  step(value, 'h3_rewrite').capabilityConfig.providerId = 'fixture-provider-id';
  return { scene: value.scene, workflow: value.workflow };
};
const migrated = snapshot => transformVideoPromptSnapshot(draft(snapshot));
const response = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });

function fakeServer({ currentRevision = revision, stored = draft(), publishCreated = true } = {}) {
  const calls = [];
  let current = stored;
  const info = rev => ({ sceneId, revision: rev, contentHash: `hash-${rev}`, draft: current });
  const fetchImpl = async (url, init = {}) => {
    calls.push({ url, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null, auth: init.headers.Authorization });
    const u = new URL(url);
    const path = `/api/v1/scenes/${sceneId}`;
    const body = init.body ? JSON.parse(init.body) : null;
    if (init.method === 'GET') return response(info(currentRevision));
    if (u.pathname === path && init.method === 'PATCH') {
      if (body.revision !== currentRevision) return response({}, 409);
      current = { scene: body.scene, workflow: body.workflow };
      return response(info(currentRevision + 1));
    }
    if (u.pathname === path + '/publish' && init.method === 'POST') {
      return response({ created: publishCreated, version: { version: 15, publicationId: body.publicationId, snapshot: { ...current, draftContentHash: 'fixture' } } });
    }
    return response({}, 404);
  };
  return { fetchImpl, calls };
}

const logs = [];
const log = value => logs.push(String(value));
const run = (server, extras = {}) => runVideoPromptRollout({ fetchImpl: server.fetchImpl, token: secret, sceneId, expectedRevision: revision, log, ...extras });
const patched = (mutate, snapshot) => {
  const next = migrated(snapshot);
  mutate(next);
  return next;
};

describe('safe revision-checked rollout tool', () => {
  test('dry-run is default: GET only, no write, no secret printed', async () => {
    logs.length = 0;
    const server = fakeServer();
    const result = await run(server);
    expect(result.applied).toBe(false);
    expect(result.published).toBe(false);
    expect(server.calls.map(c => c.method)).toEqual(['GET']);
    expect(server.calls[0].auth).toBe(`Bearer ${secret}`);
    expect(logs.join('')).not.toContain(secret);
    expect(logs.join('')).not.toContain('fixture-provider-id');
    expect(logs.join('')).not.toContain('Never call');
  });

  test('revision and scene identity checks stop before any write', async () => {
    const wrongRevision = fakeServer({ currentRevision: revision + 1 });
    await expect(run(wrongRevision)).rejects.toThrow('revision 已变化');
    expect(wrongRevision.calls.every(c => c.method === 'GET')).toBe(true);
    const foreign = fakeServer();
    await expect(run(foreign, { sceneId: 'scene-other' })).rejects.toThrow('场景身份');
    expect(foreign.calls.every(c => c.method === 'GET')).toBe(true);
  });

  test('PATCH is explicit and preserves provider binding while removing the storyboard chain', async () => {
    const server = fakeServer();
    const result = await run(server, { apply: true });
    expect(result.applied).toBe(true);
    expect(result.revision).toBe(revision + 1);
    expect(server.calls.map(c => c.method)).toEqual(['GET', 'PATCH']);
    const body = server.calls[1].body;
    expect(Object.keys(body).sort()).toEqual(['revision', 'scene', 'workflow']);
    expect(body.workflow.steps.map(item => item.id)).toEqual(published.workflow.steps.map(item => item.id));
    expect(step(body, 'h3_rewrite').capabilityConfig.providerId).toBe('fixture-provider-id');
    expect(step(body, 'select_video_output').capabilityConfig.code).toBe('return { result: [...(inputs.tela ?? []), ...(inputs.comfy ?? []), ...(inputs.firstLast ?? [])] };');
    expect(step(body, 'select_video_output').inputs.map(item => item.key)).toEqual(['tela', 'comfy', 'firstLast']);
  });

  test('a v15 draft migrates both stages in one revision-checked run', async () => {
    const server = fakeServer({ stored: draft(v15) });
    const result = await run(server, { apply: true });
    expect(result.applied).toBe(true);
    expect(server.calls[1].body.workflow.steps.map(item => item.id)).toEqual(published.workflow.steps.map(item => item.id));
    const paths = assertVideoPromptChanges(draft(v15), migrated(v15));
    expect(paths).toContain('/workflow/steps/2');
    expect(paths).toContain('/workflow/steps/3');
  });

  test('publish requires explicit apply, pre-saved UUID and uses updated CAS revision', async () => {
    const dry = fakeServer();
    await expect(run(dry, { publish: true })).rejects.toThrow('--publish');
    await expect(run(dry, { apply: true, publish: true })).rejects.toThrow('UUID');
    expect(dry.calls.length).toBe(0);
    const server = fakeServer();
    const done = await run(server, { apply: true, publish: true, publicationId: uuid });
    expect(done.published).toBe(true);
    expect(server.calls.map(c => c.method)).toEqual(['GET', 'PATCH', 'POST']);
    expect(server.calls[2].url.endsWith('/publish')).toBe(true);
    expect(server.calls[2].body).toEqual({ revision: revision + 1, publicationId: uuid });
  });

  test('accepts semantically equal responses whose JSON object keys were reordered by storage', async () => {
    const server = fakeServer();
    const originalFetch = server.fetchImpl;
    const reorder = value => Array.isArray(value) ? value.map(reorder) : value && typeof value === 'object'
      ? Object.fromEntries(Object.entries(value).reverse().map(([key, item]) => [key, reorder(item)])) : value;
    server.fetchImpl = async (url, init = {}) => {
      const res = await originalFetch(url, init);
      if (init.method === 'PATCH' || init.method === 'POST') return response(reorder(await res.json()), res.status);
      return res;
    };
    const done = await run(server, { apply: true, publish: true, publicationId: uuid });
    expect(done.published).toBe(true);
    expect(done.version).toBe(15);
  });

  test('conflicting revision and failed publish are not retried', async () => {
    const conflict = fakeServer();
    const originalFetch = conflict.fetchImpl;
    conflict.fetchImpl = async (url, init) => init.method === 'PATCH' ? response({}, 409) : originalFetch(url, init);
    await expect(run(conflict, { apply: true })).rejects.toThrow('HTTP 409');
    const failedPublish = fakeServer({ publishCreated: false });
    await expect(run(failedPublish, { apply: true, publish: true, publicationId: uuid })).rejects.toThrow('发布回执');
    expect(failedPublish.calls.filter(c => c.method === 'POST').length).toBe(1);
  });

  test('remote or credential-bearing API URL is refused', async () => {
    const server = fakeServer();
    await expect(run(server, { apiUrl: 'https://example.com' })).rejects.toThrow('本机 HTTP');
    await expect(run(server, { apiUrl: 'http://token@127.0.0.1:8799' })).rejects.toThrow('本机 HTTP');
    expect(server.calls.length).toBe(0);
  });

  test('deleting tela_storyboard_video shifts later step indices without a false alarm', () => {
    const before = draft();
    const after = migrated();
    const paths = assertVideoPromptChanges(before, after);
    expect(paths).toContain('/workflow/steps/2');
    const indices = before.workflow.steps.map((_, i) => i);
    for (const path of paths) {
      const match = /^\/workflow\/steps\/(\d+)/.exec(path);
      if (match) expect(indices).toContain(Number(match[1]));
    }
    // A guarded field on a step that shifted forward is still refused.
    expect(() => assertVideoPromptChanges(before, patched(next => { step(next, 'tela_reference_video').capabilityConfig.sampler = 'euler'; })))
      .toThrow('白名单');
  });

  test('only the exact placeholder edit and shots port removal may touch workflow inputs', () => {
    expect(() => assertVideoPromptChanges(draft(), migrated())).not.toThrow();
    const mutations = [
      next => { next.workflow.inputs.find(input => input.key === 'prompt').label = '视频描述（单次整理为 H3 提示词）'; },
      next => { next.workflow.inputs.find(input => input.key === 'prompt').placeholder = '新的占位说明。'; },
      next => { next.workflow.inputs.push({key: 'shots', label: 'shots', type: 'json'}); },
      next => { next.scene.description = '更新后的场景说明。'; },
      next => { next.workflow.outputs.find(output => output.key === 'normalized_prompt').label = '其他提示词'; },
      next => { next.workflow.outputs.find(output => output.key === 'normalized_prompt').type = 'json'; },
    ];
    for (const mutate of mutations) expect(() => assertVideoPromptChanges(draft(), patched(mutate))).toThrow('白名单');
  });

  test.each([false, true])('out-of-scope changes fail closed before PATCH (apply=%s)', async apply => {
    const mutations = [
      next => { next.scene.name = 'unexpected'; },
      next => { next.workflow.inputs.find(input => input.key === 'prompt').type = 'json'; },
      next => { step(next, 'h3_rewrite').capabilityConfig.providerId = 'unexpected'; },
      next => { step(next, 'h3_rewrite').capabilityConfig.model = 'other/model'; },
      next => { step(next, 'h3_rewrite').execution = {mode: 'for_each'}; },
      next => { step(next, 'h3_rewrite').capabilityConfig.systemPrompt = 'unexpected'; },
      next => { step(next, 'h3_rewrite').name = 'unexpected'; },
      next => { step(next, 'tela_video_parameters').inputs = []; },
      next => { step(next, 'tela_video_parameters').outputs[0].label = 'unexpected'; },
      next => { step(next, 'tela_video_parameters').outputs.push({key: 'rewrite_items', type: 'json', label: '逐镜整理请求', description: ''}); },
      next => { step(next, 'tela_video_parameters').capabilityConfig.code += '\nconst board = [];'; },
      next => { step(next, 'tela_reference_video').inputs = []; },
      next => { step(next, 'tela_first_last_video').capabilityConfig.knots = [1, 0]; },
      next => { step(next, 'tela_first_last_video').startCondition.match = 'any'; },
      next => { step(next, 'tela_reference_video').startCondition.rules[0].valueSource = 'reference'; },
      next => { step(next, 'tela_reference_video').startCondition.rules[0].operator = 'equals'; },
      next => { step(next, 'step_mul09e0j_3').comfyui.bindings[0].nodeId = '999'; },
      next => { step(next, 'step_mul09e0j_3').comfyui.bindings[0].property = 'text'; },
      next => { step(next, 'step_mul09e0j_3').comfyui.workflowFile = 'other.json'; },
      next => { step(next, 'select_video_output').name = 'unexpected'; },
      next => { step(next, 'select_video_output').inputs.push({key: 'storyboard', label: 'storyboard', sourceRef: 'step.tela_storyboard_video.outputs.result', referenceType: 'video_list'}); },
      next => { step(next, 'select_video_output').capabilityConfig.code = 'return { result: [...(inputs.storyboard ?? [])] };'; },
      next => { next.workflow.steps.push({id: 'extra'}); },
      next => { next.workflow.steps = next.workflow.steps.filter(item => item.id !== 'tela_first_last_video'); },
      next => { next.workflow.steps.splice(2, 0, {id: 'normalized_prompt', kind: 'capability'}); },
      next => { [next.workflow.steps[2], next.workflow.steps[3]] = [next.workflow.steps[3], next.workflow.steps[2]]; },
      next => { next.workflow.steps.push(structuredClone(step(next, 'h3_rewrite'))); },
      next => { step(next, 'tela_reference_video').inputs.push({key: 'references', label: 'dup', sourceRef: 'input.references'}); },
      next => { next.workflow.outputs.find(output => output.key === 'result').label = 'unexpected'; },
      next => { next.workflow.outputs.find(output => output.key === 'normalized_prompt').key = 'prompt'; },
      next => { next.workflow.extra = 'unexpected'; },
      next => { next.optionPresets = []; },
    ];
    for (const mutate of mutations) {
      const server = fakeServer();
      await expect(run(server, {
        apply,
        transformSnapshot: current => {
          const next = transformVideoPromptSnapshot(current);
          mutate(next);
          return next;
        },
      })).rejects.toThrow('白名单');
      expect(server.calls.map(c => c.method)).toEqual(['GET']);
    }
  });

  test('duplicate step ids and duplicate ports are refused before any write', () => {
    const duplicateBefore = draft();
    duplicateBefore.workflow.steps.push(structuredClone(step(duplicateBefore, 'h3_rewrite')));
    expect(() => assertVideoPromptChanges(duplicateBefore, migrated())).toThrow('白名单');
    const duplicateAfter = patched(next => { next.workflow.steps.push(structuredClone(step(next, 'select_video_output'))); });
    expect(() => assertVideoPromptChanges(draft(), duplicateAfter)).toThrow('白名单');
    const duplicateOutput = patched(next => { step(next, 'h3_rewrite').outputs.push({key: 'prompt', type: 'text', label: 'dup', description: ''}); });
    expect(() => assertVideoPromptChanges(draft(), duplicateOutput)).toThrow('白名单');
    const duplicateInputKey = patched(next => { next.workflow.inputs.push({key: 'prompt', type: 'textarea'}); });
    expect(() => assertVideoPromptChanges(draft(), duplicateInputKey)).toThrow('白名单');
  });

  test('a draft that already migrated to six steps is refused', async () => {
    const server = fakeServer();
    const originalFetch = server.fetchImpl;
    server.fetchImpl = async (url, init) => {
      const res = await originalFetch(url, init);
      if (init.method !== 'GET') return res;
      const body = await res.json();
      body.draft = migrated();
      return response(body);
    };
    await expect(run(server, { apply: true })).rejects.toThrow('白名单');
    expect(server.calls.map(c => c.method)).toEqual(['GET']);
  });

  test('step whitelist follows identity, not position', async () => {
    const server = fakeServer();
    const original = server.fetchImpl;
    server.fetchImpl = async (url, init) => {
      const res = await original(url, init);
      const body = await res.json();
      if (init.method === 'GET') body.draft.workflow.steps.reverse();
      return response(body);
    };
    expect((await run(server, { apply: true })).applied).toBe(true);
  });

  test('CLI requires explicit values and defaults to dry-run', () => {
    const args = parseRolloutArgs(['--scene-id', sceneId, '--expected-revision', '1959']);
    expect(args.apply).toBe(false);
    expect(args.publish).toBe(false);
    expect(args.expectedRevision).toBe(1959);
    expect(() => parseRolloutArgs(['--scene-id', sceneId, '--expected-revision', '1959', '--force'])).toThrow();
  });
});
