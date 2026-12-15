import { describe, test, expect } from 'bun:test';
import { readFileSync } from 'node:fs';
import * as videoPromptText from './video-prompt-text.mjs';
import { danglingReferences, transformVideoPromptSnapshot, VIDEO_REWRITE_PROMPT_TEMPLATE, VIDEO_REWRITE_SYSTEM } from './video-prompt-text.mjs';

const load = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const v15 = load('../scripts/fixtures/video-prompt-v15.json');
const v16 = load('../scripts/fixtures/video-prompt-v16.json');
const source = load('../examples/scenes/video-prompt-source.json');
const published = load('../examples/scenes/video-prompt-text.json');
const step = (snapshot, id) => snapshot.workflow.steps.find(item => item.id === id);
const migrate = snapshot => transformVideoPromptSnapshot(snapshot);
const migrated = () => migrate(v16);
const runParameters = (inputs, snapshot = migrated()) =>
  new Function('inputs', step(snapshot, 'tela_video_parameters').capabilityConfig.code)(inputs);
const expectedIds = ['tela_video_parameters', 'h3_rewrite', 'tela_first_last_video', 'tela_reference_video', 'step_mul09e0j_3', 'select_video_output'];
const oldStoryboardParagraph = `When mode is storyboard, combine all items into this ONE prompt.
Produce one [Shot N] block per supplied item, in item order. Never restart
numbering or emit six sections for every item. Use each item's supplied
start_seconds as the global cut time for subsequent shots:
[Shot 2] At 00:03.000, ...
Preserve each item's duration and boundaries. Do not add or remove shots.
Treat timing in each item's source as local to that item and express it
on the complete video's timeline without contradicting the supplied boundaries.

`;
const oldCuts = 'For non-storyboard requests, add extra Shot blocks only for cuts explicitly\nrequested by the source. Cut times must increase and remain inside\ntotal_seconds.';
const newCuts = 'Add extra [Shot N] blocks only for cuts explicitly requested by the source. Cut times must increase and remain inside total_seconds.';
const selectCode = 'return { result: [...(inputs.tela ?? []), ...(inputs.comfy ?? []), ...(inputs.firstLast ?? [])] };';

describe('workflow shots removal, retaining H3 Shot blocks', () => {
  test('public examples are the published six-step shape', () => {
    expect(source.workflow.steps.map(item => item.id)).toEqual(expectedIds);
    expect(published).toEqual(source);
    expect(migrate(source)).toEqual(source);
  });

  test.each([['v15', v15], ['v16', v16]])('%s migrates directly to six steps without mutating its input', (_, before) => {
    const frozen = JSON.stringify(before);
    const next = migrate(before);
    expect(next.workflow.steps.map(item => item.id)).toEqual(expectedIds);
    expect(next).toEqual(published);
    expect(JSON.stringify(before)).toBe(frozen);
    expect(danglingReferences(next)).toEqual([]);
    expect(migrate(next)).toEqual(next);
    expect(migrate(migrate(v15))).toEqual(migrate(v16));
    expect(migrate(v15)).toEqual(migrate(v16));
  });

  test('removes every workflow shots reference and storyboard port while keeping other inputs and outputs', () => {
    const next = migrated();
    const expectedInputs = structuredClone(v16.workflow.inputs.filter(input => input.key !== 'shots'));
    expectedInputs.find(input => input.key === 'prompt').placeholder = expectedInputs.find(input => input.key === 'prompt').placeholder.replace('与分镜列表二选一；', '');
    expect(next.workflow.inputs).toEqual(expectedInputs);
    expect(step(next, 'tela_video_parameters').inputs).toEqual(step(v16, 'tela_video_parameters').inputs.filter(input => input.key !== 'shots'));
    const select = step(next, 'select_video_output');
    expect(select.inputs).toEqual(step(v16, 'select_video_output').inputs.filter(input => input.key !== 'storyboard'));
    expect(select.capabilityConfig.code).toBe(selectCode);
    expect(next.workflow.outputs).toEqual(v16.workflow.outputs);
    expect(next.workflow.outputs.find(output => output.key === 'normalized_prompt')).toEqual({key: 'normalized_prompt', type: 'text', label: 'H3 视频提示词', sourceRef: 'step.h3_rewrite.outputs.prompt'});
    const serialized = JSON.stringify(next);
    expect(serialized).not.toMatch(/tela_storyboard_video|input\.shots|"key":"shots"|"key":"storyboard"|shots_absent|shots_present/);
    expect(step(next, 'tela_video_parameters').capabilityConfig.code).not.toMatch(/\b(?:board|storyboard|shots)\b/);
  });

  test('system contract only loses the storyboard paragraph and changes the next cuts paragraph', () => {
    const oldSystem = step(v16, 'h3_rewrite').capabilityConfig.systemPrompt;
    expect(VIDEO_REWRITE_SYSTEM).toBe(oldSystem.replace(oldStoryboardParagraph, '').replace(oldCuts, newCuts));
    for (const heading of ['subject_definitions:', 'summary:', 'retention_analysis:', 'detailed_description:', 'overall_soundscape:', 'non_diegetic_music:']) expect(VIDEO_REWRITE_SYSTEM).toContain(heading);
    expect(VIDEO_REWRITE_SYSTEM).toContain('detailed_description starts with [Shot 1]');
    expect(VIDEO_REWRITE_SYSTEM).toContain('[Shot N]');
    expect(VIDEO_REWRITE_SYSTEM).toContain('Add extra [Shot N] blocks');
    expect(VIDEO_REWRITE_SYSTEM).toContain('first frame of [Shot 1] at 0.00 seconds');
    expect(VIDEO_REWRITE_SYSTEM).toContain('For T2VA or storyboard with no references, do not invent');
    expect(VIDEO_REWRITE_SYSTEM).not.toContain('When mode is storyboard,');
    expect(VIDEO_REWRITE_PROMPT_TEMPLATE).toContain('{{input.request}}');
    const rewrite = step(migrated(), 'h3_rewrite');
    expect(Object.hasOwn(rewrite, 'execution')).toBe(false);
    expect(rewrite.inputs).toEqual([{key: 'request', label: '完整视频描述、时长与素材编号', sourceRef: 'step.tela_video_parameters.outputs.request'}]);
    expect(rewrite.outputs).toHaveLength(1);
    expect(rewrite.outputs[0]).toMatchObject({key: 'prompt', type: 'text'});
    expect(rewrite.promptTemplate).toBe(VIDEO_REWRITE_PROMPT_TEMPLATE);
    expect(rewrite.capabilityConfig).toEqual({...step(v16, 'h3_rewrite').capabilityConfig, systemPrompt: VIDEO_REWRITE_SYSTEM});
  });

  test('only removes the two exact shots_absent rules, preserving all other rule fields and sampling', () => {
    const next = migrated();
    for (const id of ['tela_first_last_video', 'tela_reference_video']) {
      const before = step(v16, id);
      expect(step(next, id)).toEqual({...before, startCondition: {...before.startCondition, rules: before.startCondition.rules.filter(rule => rule.id !== 'shots_absent')}});
    }
    const comfy = step(next, 'step_mul09e0j_3');
    expect(comfy).toEqual(step(v16, 'step_mul09e0j_3'));
    expect(next.scene).toEqual(v16.scene);
  });

  test('preserves provider and model across both migrations', () => {
    for (const snapshot of [v15, v16]) {
      const value = structuredClone(snapshot);
      step(value, 'h3_rewrite').capabilityConfig.providerId = 'fixture-provider-id';
      const rewrite = step(migrate(value), 'h3_rewrite');
      expect(rewrite.capabilityConfig.providerId).toBe('fixture-provider-id');
      expect(rewrite.capabilityConfig.model).toBe('group/my-chat');
    }
  });

  test('single request keeps one timed item and frame grid; unexpected shots data cannot select a branch', () => {
    const inputs = {mp: 1, ratio: '16:9', time: 5, prompt: 'A bird lands.'};
    const params = runParameters(inputs);
    expect(JSON.parse(params.request)).toEqual({mode: 'T2VA', refs: [], total_seconds: 5, items: [{index: 1, seconds: 5, start_seconds: 0, end_seconds: 5, source: 'A bird lands.'}]});
    expect(params.frames).toBe(124);
    expect(params.audio).toBe('generate');
    expect(params.seed).toBe(-1);
    expect(runParameters({...inputs, shots: [{prompt: 'ignored', seconds: 30}]})).toEqual(params);
    expect(Object.hasOwn(params, 'rewrite_items')).toBe(false);
  });

  test.each([
    [{}, 'T2VA', []],
    [{first_frame: [{}]}, 'I2VA', ['<Picture 1>']],
    [{last_frame: [{}]}, 'L2VA', ['<Picture 1>']],
    [{first_frame: [{}], last_frame: [{}]}, 'FL2VA', ['<Picture 1>', '<Picture 2>']],
    [{references: [{}], video_references: [{}], audio_references: [{}]}, 'Ref2VA', ['<Picture 1>', '<Video 1>', '<Audio 1>']],
    [{audio_references: [{}, {}]}, 'Ref2VA', ['<Audio 1>', '<Audio 2>']],
  ])('retains mode and independent labels for %j', (media, mode, refs) => {
    const params = runParameters({mp: 1, ratio: '16:9', time: 3.125, prompt: 'Bird.', ...media});
    const request = JSON.parse(params.request);
    expect(request.mode).toBe(mode);
    expect(request.refs).toEqual(refs);
    expect(request.total_seconds).toBe(3.125);
    expect(request.items[0]).toMatchObject({start_seconds: 0, end_seconds: 3.125});
    expect(params.frames).toBe(90);
  });

  test('non-storyboard validation and results are byte-for-byte equivalent to v16', () => {
    const valid = [
      {prompt: 'Bird.'}, {prompt: 'He says <d>hello</d> beneath "STOP".'},
      {prompt: 'Bird.\n<d>\n'}, {prompt: 'a'.repeat(16001)},
      {prompt: 'Use <Picture 1>.', references: [{}]},
      {prompt: 'Use <Audio 1> and <Audio 2>.', audio_references: [{}, {}]},
    ];
    for (const item of valid) {
      const input = {mp: 1, ratio: '16:9', time: 5, ...item};
      expect(runParameters(input)).toEqual(runParameters(input, v16));
    }
    const invalid = [
      {time: 2}, {time: 31}, {time: undefined}, {time: []}, {prompt: ''}, {prompt: 42}, {prompt: '\0Bird'},
      {prompt: 'He says <d>hello.'}, {prompt: '<d> </d>'},
      {prompt: 'Use <Picture 2>.', references: [{}]}, {prompt: 'Use <picture 1>.', references: [{}]},
      {first_frame: [{}, {}]}, {last_frame: [{}, {}]}, {references: Array(10).fill({})},
      {references: {}}, {video_references: [{}, {}]}, {audio_references: [{}, {}], video_references: [{}]},
      {first_frame: [{}], references: [{}]}, {last_frame: [{}], audio_references: [{}]}, {mp: 0},
    ];
    for (const item of invalid) {
      const input = {mp: 1, ratio: '16:9', time: 5, prompt: 'Bird.', ...item};
      let oldError;
      try { runParameters(input, v16); } catch (error) { oldError = error.message; }
      expect(oldError).toBeDefined();
      expect(() => runParameters(input)).toThrow(oldError);
    }
  });

  test('every generation branch and ComfyUI binding reads h3_rewrite verbatim', () => {
    const next = migrated();
    for (const id of ['tela_reference_video', 'tela_first_last_video', 'step_mul09e0j_3']) {
      expect(step(next, id).inputs.find(input => input.key === 'prompt').sourceRef).toBe('step.h3_rewrite.outputs.prompt');
    }
    expect(step(next, 'step_mul09e0j_3').comfyui).toEqual(step(v16, 'step_mul09e0j_3').comfyui);
    expect(videoPromptText.validateVideoPromptText).toBeUndefined();
    expect(videoPromptText.normalizeVideoPrompts).toBeUndefined();
    const serialized = JSON.stringify(next);
    expect(serialized).not.toContain('normalizeVideoPrompts');
    expect(serialized).not.toContain('视频提示词未通过校验');
  });

  test.each(['tela_video_parameters', 'h3_rewrite', 'normalized_prompt'])('rejects own legacy config on %s', id => {
    for (const config of [{}, null, {code: 'return legacy;'}]) {
      const value = structuredClone(v15);
      step(value, id).config = config;
      expect(() => migrate(value)).toThrow('config');
    }
  });

  test('rejects parameter and select drift instead of guessing', () => {
    const retimed = structuredClone(v15);
    const params15 = step(retimed, 'tela_video_parameters');
    params15.capabilityConfig.code = params15.capabilityConfig.code.replace('const frames = 5 + Math.ceil((Math.ceil(inputs.time * 24) - 5) / 17) * 17;', 'const frames = 121;');
    expect(() => migrate(retimed)).toThrow('参数校验代码不匹配');

    const missingTail = structuredClone(v15);
    const tail15 = step(missingTail, 'tela_video_parameters');
    tail15.capabilityConfig.code = tail15.capabilityConfig.code.replace('rewrite_items:items.map(item=>({request:JSON.stringify({mode,refs,items:[item]})}))', 'rewrite_items:[]');
    expect(() => migrate(missingTail)).toThrow('参数校验代码不匹配');

    const v16NoShotsSetup = structuredClone(v16);
    const params16 = step(v16NoShotsSetup, 'tela_video_parameters');
    params16.capabilityConfig.code = params16.capabilityConfig.code.replace('const raw = inputs.shots;\n', '');
    expect(() => migrate(v16NoShotsSetup)).toThrow('参数校验代码不匹配');

    const v16BoardMode = structuredClone(v16);
    const paramsBoard = step(v16BoardMode, 'tela_video_parameters');
    paramsBoard.capabilityConfig.code = paramsBoard.capabilityConfig.code.replace('const mode = board.length ? "storyboard" : referenceCount ? "Ref2VA"', 'const mode = referenceCount ? "Ref2VA"');
    expect(() => migrate(v16BoardMode)).toThrow('参数校验代码不匹配');

    const v16Select = structuredClone(v16);
    step(v16Select, 'select_video_output').capabilityConfig.code = 'return { result: [] };';
    expect(() => migrate(v16Select)).toThrow('select_video_output 代码不匹配');

    const v16Prompt = structuredClone(v16);
    step(v16Prompt, 'h3_rewrite').capabilityConfig.systemPrompt = 'unexpected';
    expect(() => migrate(v16Prompt)).toThrow('h3_rewrite 系统提示词不匹配');

    const v17Board = structuredClone(published);
    step(v17Board, 'tela_video_parameters').capabilityConfig.code += '\nconst board = [];';
    expect(() => migrate(v17Board)).toThrow('参数校验代码不是单次提示词形态');

    const v17Select = structuredClone(published);
    step(v17Select, 'select_video_output').capabilityConfig.code = 'return { result: [...(inputs.storyboard ?? [])] };';
    expect(() => migrate(v17Select)).toThrow('视频选择步骤代码不匹配');
  });

  test('new shape is assert-only, rejects residual shots and bad rule fields, output keys and dangling references', () => {
    const mutations = [
      next => { next.workflow.extra = 'input.shots'; },
      next => { next.workflow.inputs.push({key: 'shots', type: 'json'}); },
      next => { step(next, 'tela_video_parameters').capabilityConfig.code += '\nconst board = [];'; },
      next => { step(next, 'tela_first_last_video').startCondition.rules[0].rightValue = '1'; },
      next => { step(next, 'tela_reference_video').startCondition.rules[0].valueSource = 'reference'; },
      next => { step(next, 'tela_reference_video').startCondition.match = 'any'; },
      next => { step(next, 'step_mul09e0j_3').startCondition.rules[0].rightValue = '2'; },
      next => { step(next, 'tela_reference_video').startCondition.rules.push({id: 'shots_absent', leftRef: 'input.shots', operator: 'is_empty', valueSource: 'literal'}); },
      next => { step(next, 'h3_rewrite').execution = {mode: 'single'}; },
      next => { step(next, 'h3_rewrite').capabilityConfig.systemPrompt = 'unexpected'; },
      next => { next.workflow.outputs.find(output => output.key === 'normalized_prompt').key = 'prompt'; },
      next => { next.workflow.outputs.find(output => output.key === 'normalized_prompt').sourceRef = 'step.normalized_prompt.outputs.prompt'; },
      next => { step(next, 'tela_reference_video').inputs[0].sourceRef = 'step.normalized_prompt.outputs.prompt'; },
      next => { step(next, 'select_video_output').inputs.push({key: 'storyboard', label: 'storyboard', sourceRef: 'step.tela_storyboard_video.outputs.result', referenceType: 'video_list'}); },
      next => { next.workflow.steps.push(structuredClone(step(next, 'h3_rewrite'))); },
      next => { next.workflow.steps.push({id: 'extra'}); },
      next => { next.workflow.steps.push({id: 'tela_storyboard_video', kind: 'capability'}); },
    ];
    for (const mutate of mutations) {
      const value = migrated();
      mutate(value);
      expect(() => migrate(value)).toThrow();
    }
    const partial = structuredClone(v15);
    partial.workflow.steps = partial.workflow.steps.filter(item => item.id !== 'normalized_prompt');
    expect(() => migrate(partial)).toThrow();
  });
});
