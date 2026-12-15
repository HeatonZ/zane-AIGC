import { describe, test, expect } from 'bun:test';
import { readFileSync } from 'node:fs';
import { transformVideoPromptSnapshot, validateVideoPromptText, normalizeVideoPrompts } from './video-prompt-text.mjs';

const baseline = JSON.parse(readFileSync(new URL('../examples/scenes/video-prompt-source.json', import.meta.url), 'utf8'));
const request = (source = 'A bird lands.', mode = 'T2VA', refs = []) => ({mode, refs, items:[{index:1, seconds:5, source}]});
const prose = (body = 'A bird lands.', sound = 'None', music = 'None') => `integrated_multimodal_description:\n[Shot 1] ${body}\n\noverall_soundscape: ${sound}\n\nnon_diegetic_music: ${music}`;
const refProse = (body, refs) => `subject_definitions:\n${refs.join('\n')}\n\nsummary: A referenced scene.\n\nretention_analysis:\n${refs.join('\n')}\n\ndetailed_description:\n[Shot 1] ${body}\n\noverall_soundscape: None\n\nnon_diegetic_music: None`;
const execute = (code, inputs) => new Function('inputs', code)(inputs);

describe('per-item natural-language video prompts', () => {
  test('single prose is retained, never parsed as model JSON', () => {
    const text = prose();
    const result = normalizeVideoPrompts(request(), [{reply:text}]);
    expect(result.prompt).toContain(text);
    expect(result.prompt).toContain('No subtitles');
    expect(result.shots).toEqual([]);
    expect(() => JSON.parse(result.prompt)).toThrow();
  });
  test('program keeps original order and durations for independent shot texts', () => {
    const req = {mode:'storyboard', refs:[], items:[{index:1,seconds:2.5,source:'Bird lands.'},{index:2,seconds:7,source:'Bird flies.'}]};
    const result = normalizeVideoPrompts(req, [{reply:prose('Bird lands.')},{reply:prose('Bird flies.')}]);
    expect(result.shots.map(s=>s.seconds)).toEqual([2.5,7]);
    expect(result.shots[0].prompt).toContain('Bird lands.');
    expect(result.shots[1].prompt).toContain('Bird flies.');
    expect(()=>normalizeVideoPrompts(req,[{reply:prose()}])).toThrow();
    expect(()=>normalizeVideoPrompts(req,[{reply:prose(),seconds:99},{reply:prose()}])).toThrow();
  });
  test('Ref2VA requires typed references in visual/audio body, not just metadata', () => {
    const refs=['<Picture 1>','<Video 1>','<Audio 1>'];
    const req=request('Use <Picture 1> and <Video 1>, conditioned by <Audio 1>.','Ref2VA',refs);
    expect(validateVideoPromptText(req,req.items[0],refProse('Use <Picture 1> and <Video 1>, conditioned by <Audio 1>.',refs))).toContain('subject_definitions:');
    expect(()=>validateVideoPromptText(req,req.items[0],refProse('Use <Picture 1>.',refs))).toThrow();
    expect(()=>validateVideoPromptText(req,req.items[0],refProse('Use <Picture 2> and <Video 1> and <Audio 1>.',refs))).toThrow();
  });
  test.each([['I2VA',1,'first'],['L2VA',1,'final'],['FL2VA',2,'final']])('aligns %s frames deterministically', (mode,n,position) => {
    const req=request('Bird lands.',mode,Array.from({length:n},(_,i)=>`<Picture ${i+1}>`));
    const result=normalizeVideoPrompts(req,[{reply:prose('Bird lands.')}]);
    expect(result.prompt).toContain(`<Picture ${n}> is the ${position} frame`);
    expect(result.prompt).toContain(position==='first'?'0.00 seconds':'5.00 seconds');
    expect(()=>normalizeVideoPrompts(req,[{reply:prose('<Picture 1> is the final frame.')}])).toThrow();
  });
  test('dialogue and quotes keep exact text, repetitions and order', () => {
    const source='He says <d>你好</d>, then <d>你好</d>. A sign reads “商店”.';
    const req=request(source);
    expect(()=>normalizeVideoPrompts(req,[{reply:prose(source)}])).not.toThrow();
    for (const distorted of [source.replace('你好','hello'),source.replace('<d>你好</d>, then ',''),source.replace('“商店”','“商城”'),source+' <d>再见</d>']) {
      expect(()=>normalizeVideoPrompts(req,[{reply:prose(distorted)}])).toThrow();
    }
    expect(()=>normalizeVideoPrompts(request('Sign “one”, then “two”.'),[{reply:prose('Sign “two”, then “one”.')}])).toThrow();
  });
  test.each(['','  ','\u200b','I cannot help with that request.','抱歉，我无法生成。','```json\n{"items":[]}\n```','{"items":[]}','[]',prose('I cannot comply.'),prose('A bird lands. Add subtitles.'),prose('No subtitles. Add closed captions.'),prose('显示字幕'),prose('A bird lands.','None','Soft piano music')])('rejects invalid text %s', text => {
    expect(()=>normalizeVideoPrompts(request(),[{reply:text}])).toThrow();
  });
  test('valid negative subtitle policy and natural quoted signage survive', () => {
    const req=request('A sign reads “OPEN”.');
    expect(()=>normalizeVideoPrompts(req,[{reply:prose('A sign reads “OPEN”. No subtitles.')}])).not.toThrow();
  });
  test('allows exact program policy echo but rejects mixed positive subtitles/unsolicited music', () => {
    const policy='No subtitles, closed captions, or on-screen dialogue text or translations in any frame. Keep spoken dialogue audible. Natural in-scene text, such as signs and product labels, may remain.';
    expect(()=>normalizeVideoPrompts(request(),[{reply:prose('A bird lands.\n'+policy)}])).not.toThrow();
    expect(()=>normalizeVideoPrompts(request(),[{reply:prose('A bird lands. No subtitles, add captions.')}])).toThrow();
    expect(()=>normalizeVideoPrompts(request('No music.'),[{reply:prose('A bird lands.','None','Soft piano music')}])).toThrow();
    expect(()=>normalizeVideoPrompts(request('No music.'),[{reply:prose('A bird lands.','Piano music','None')}])).toThrow();
    expect(()=>normalizeVideoPrompts(request('Play soft piano music.'),[{reply:prose('A bird lands.','None','Soft piano music')}])).not.toThrow();
  });
  test.each([
    ['A bird lands.', '<d>A bird lands.</d>'],
    ['A sign reads “Hello”.', 'He says <d>Hello</d>. A sign reads “Hello”.'],
    ['<d>Hello</d>. A sign reads “Hello”.', 'He says <d>Hello</d>, then <d>Hello</d>. A sign reads “Hello”.'],
  ])('rejects invented dialogue for source %s', (source, body) => {
    expect(()=>normalizeVideoPrompts(request(source),[{reply:prose(body)}])).toThrow();
  });
  test('dialogue outside narrative is rejected and identical repetitions remain exact', () => {
    const source='<d>Hello</d>, then <d>Hello</d>. A sign reads “Hello”.';
    expect(()=>normalizeVideoPrompts(request(source),[{reply:prose(source)}])).not.toThrow();
    expect(()=>normalizeVideoPrompts(request(source),[{reply:prose(source,'<d>Hello</d>')}])).toThrow();
    expect(()=>normalizeVideoPrompts(request('A bird lands.'),[{reply:prose()}])).not.toThrow();
    expect(()=>normalizeVideoPrompts(request('A sign reads “Hello”.'),[{reply:prose('A sign reads Hello.')}])).toThrow();
  });
  test.each(['Add captions.', 'Add caption.', 'No subtitles, add captions.'])('rejects bare caption instruction %s', body => {
    expect(()=>normalizeVideoPrompts(request(),[{reply:prose(body)}])).toThrow();
  });
  test('caption recognition does not match ordinary longer words', () => {
    expect(()=>normalizeVideoPrompts(request(),[{reply:prose('A captioned book rests on a table.')}])).not.toThrow();
  });
  test.each(['Soft piano music plays.', 'A soundtrack plays.', '背景音乐响起。'])('rejects unsolicited narrative music %s', body => {
    expect(()=>normalizeVideoPrompts(request(),[{reply:prose(body)}])).toThrow();
  });
  test('explicit music permission and literal music words remain valid', () => {
    expect(()=>normalizeVideoPrompts(request('Play soft piano music.'),[{reply:prose('Soft piano music plays.','Piano music','Soft piano music')}])).not.toThrow();
    for (const source of ['He says <d>I love music</d>.', 'A sign reads “Music shop”.']) {
      expect(()=>normalizeVideoPrompts(request(source),[{reply:prose(source)}])).not.toThrow();
      expect(()=>normalizeVideoPrompts(request(source),[{reply:prose(source+' Soft piano music plays.')}])).toThrow();
    }
    expect(()=>normalizeVideoPrompts(request('A music shop. Play soft piano music.'),[{reply:prose('A music shop. Soft piano music plays.')}])).not.toThrow();
  });
  test('storyboard single-cut and 16000 characters; timed cuts are bounded', () => {
    expect(()=>normalizeVideoPrompts(request('Bird.', 'storyboard'),[{reply:prose('Bird.\n[Shot 2] At 00:01.000, flies.')}])).toThrow();
    expect(()=>normalizeVideoPrompts(request('Bird.', 'storyboard'),[{reply:prose('鸟'.repeat(16000))}])).toThrow();
    expect(()=>normalizeVideoPrompts(request(),[{reply:prose('Bird.\n[Shot 2] At 00:05.000, flies.')}])).toThrow();
    expect(()=>normalizeVideoPrompts(request(),[{reply:prose('Bird.\n[Shot 2] At 00:02.000, flies.')}])).not.toThrow();
  });
});

describe('current published scene transformation', () => {
  test('clones source, preserves prechecks/downstream logic, leaves old snapshot unchanged', () => {
    const before=JSON.stringify(baseline);
    const next=transformVideoPromptSnapshot(baseline);
    expect(JSON.stringify(baseline)).toBe(before);
    const steps=next.workflow.steps;
    expect(steps.slice(3)).toEqual(baseline.workflow.steps.slice(3));
    expect(next.workflow.inputs.find(i=>i.key==='prompt').label).not.toContain('直接送');
    expect(next.scene.description).toContain('整理');
    const rewrite=steps.find(s=>s.id==='h3_rewrite');
    expect(rewrite.execution).toEqual({mode:'for_each',sourceRef:'step.tela_video_parameters.outputs.rewrite_items',itemConcurrency:1});
    expect(rewrite.capabilityConfig.outputMode).toBe('text');
    expect(rewrite.capabilityConfig.systemPrompt).toContain('Never return JSON');
    expect(rewrite.inputs[0].sourceRef).toBe('item');
    expect(rewrite.promptTemplate).toContain('{{input.item.request}}');
    expect(rewrite.capabilityConfig.providerId).toBeUndefined();
  });
  test.each(['tela_video_parameters','h3_rewrite','normalized_prompt'])('rejects own legacy config on %s before transformation', id => {
    for (const config of [{outputMode:'json',systemPrompt:'legacy',promptTemplate:'legacy'}, {code:'return legacy;'}, {}, null]) {
      const value=structuredClone(baseline);
      value.workflow.steps.find(s=>s.id===id).config=config;
      expect(()=>transformVideoPromptSnapshot(value)).toThrow('config');
    }
    expect(baseline.workflow.steps.filter(s=>['tela_video_parameters','h3_rewrite','normalized_prompt'].includes(s.id)).every(s=>!Object.hasOwn(s,'config'))).toBe(true);
  });
  test('replaces capability template so runtime cannot render legacy text', () => {
    const value=structuredClone(baseline);
    value.workflow.steps.find(s=>s.id==='h3_rewrite').capabilityConfig.promptTemplate='legacy';
    const rewrite=transformVideoPromptSnapshot(value).workflow.steps.find(s=>s.id==='h3_rewrite');
    expect(rewrite.capabilityConfig.promptTemplate).toBe(rewrite.promptTemplate);
    expect(rewrite.capabilityConfig.promptTemplate).toContain('{{input.item.request}}');
  });
  test('embedded parameter and validator code work together for multi-shot text', () => {
    const next=transformVideoPromptSnapshot(baseline);
    const params=execute(next.workflow.steps[0].capabilityConfig.code,{mp:0.98,ratio:'16:9',shots:[{prompt:'Bird lands.',seconds:3},{prompt:'Bird flies.',seconds:4}]});
    expect(params.rewrite_items.map(i=>JSON.parse(i.request).items[0].seconds)).toEqual([3,4]);
    const normalized=execute(next.workflow.steps[2].capabilityConfig.code,{request:params.request,replies:[{reply:prose('Bird lands.')},{reply:prose('Bird flies.')}]});
    expect(normalized.shots.map(s=>s.seconds)).toEqual([3,4]);
    expect(()=>execute(next.workflow.steps[0].capabilityConfig.code,{mp:1,ratio:'16:9',prompt:'Use <Picture 2>.',time:5,references:[{}]})).toThrow();
  });
  test('Ref2VA, first-last and ComfyUI branches continue consuming normalized prompt', () => {
    const next=transformVideoPromptSnapshot(baseline);
    for (const id of ['tela_reference_video','tela_first_last_video','step_mul09e0j_3']) {
      const step=next.workflow.steps.find(s=>s.id===id);
      expect(step.inputs.find(i=>i.key==='prompt').sourceRef).toBe('step.normalized_prompt.outputs.prompt');
    }
    expect(next.workflow.steps.find(s=>s.id==='tela_storyboard_video').inputs.find(i=>i.key==='shots').sourceRef).toBe('step.normalized_prompt.outputs.shots');
    const p=execute(next.workflow.steps[0].capabilityConfig.code,{mp:1,ratio:'16:9',time:5,prompt:'Use <Audio 1> and <Audio 2>.',audio_references:[{},{}]});
    expect(JSON.parse(p.request).mode).toBe('Ref2VA');
    expect(p.audio_count).toBe(2);
    const req=JSON.parse(p.request);
    expect(()=>normalizeVideoPrompts(req,[{reply:refProse('Use <Audio 1> and <Audio 2>.',req.refs)}])).not.toThrow();
  });
});
