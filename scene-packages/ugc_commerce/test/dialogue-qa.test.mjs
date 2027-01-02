import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import manifest from "../package.json";
import createPackage, { __test } from "../index.mjs";
import { EN_VOICE_SAMPLE_TEXT, ZH_VOICE_SAMPLE_TEXT } from "../lib/actions/audio.mjs";
import { splitSubtitleSegments } from "../lib/actions/assemble.mjs";
import { creatorStoreKey, videoStoreKey } from "../lib/state.mjs";
import { evaluateDialogue, extractTranscriptText } from "../lib/dialogue_qa.mjs";

const SCRIPT_EN =
  "Cat hair all over your sofa? Watch this. I just roll it back and forth, no sticky refills needed. The hair collects inside — tap the link to try it!";
const ASR_DRIFT_EN =
  "Cat hair all over your sofa? Watch this! I just roll it back and forth, no sticky refills needed. The hair collects inside? Mbache tree. And what's fave for the front-the-cotching watching? Tap the link to try it!";
const ASR_CLEAN_EN =
  "Cat hair all over your sofa? Watch this. I just roll it back and forth, no sticky refills needed. The hair collects inside, tap the link to try it!";

const KV_KEY_RE = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,200}$/;

/**
 * 可配置 mock：支持覆盖 scenes.list()、视频 take 队列与 ASR 结果队列。
 */
function createQaMockFramework({ boundKeys, videoQueue = [], asrQueue = [] } = {}) {
  const storeMap = new Map();
  const sceneCalls = [];
  const exportCalls = [];
  const logs = [];
  let seq = 0;

  const framework = {
    log: (level, msg, meta) => { logs.push({ level, msg, meta }); },
    store: {
      async get(key) {
        if (!KV_KEY_RE.test(String(key || ""))) throw new Error(`INVALID_STORE_KEY: ${key}`);
        const entry = storeMap.get(key);
        return entry ? { key, revision: entry.revision, value: structuredClone(entry.value) } : null;
      },
      async set(key, value, options = {}) {
        if (!KV_KEY_RE.test(String(key || ""))) throw new Error(`INVALID_STORE_KEY: ${key}`);
        const prev = storeMap.get(key);
        const prevRev = prev ? prev.revision : 0;
        if (options?.expectedRevision !== undefined && options.expectedRevision !== prevRev) {
          throw new Error(`REVISION_MISMATCH: ${key}`);
        }
        const nextRev = prevRev + 1;
        storeMap.set(key, { revision: nextRev, value: structuredClone(value) });
        return { key, revision: nextRev };
      },
      async delete(key) {
        storeMap.delete(key);
      },
    },
    scenes: {
      list() {
        if (Array.isArray(boundKeys)) return boundKeys.map((key) => ({ key }));
        return ["image", "video", "voice", "music", "upscale", "interpolate", "asr"].map((key) => ({ key }));
      },
      async run({ scene, inputValues, title }) {
        seq += 1;
        sceneCalls.push({ scene, inputValues: structuredClone(inputValues), title });
        if (scene === "asr") {
          const next = asrQueue.length ? asrQueue.shift() : { text: ASR_CLEAN_EN };
          if (next instanceof Error) throw next;
          if (next && next.__raw) return { runId: `run_asr_${seq}`, ...next.__raw };
          return {
            runId: `run_asr_${seq}`,
            status: next?.status || "completed",
            error: next?.error,
            outputs: next?.outputs || [
              { key: "transcribe", type: "json", value: { text: next?.text ?? ASR_CLEAN_EN, language: "en" } },
            ],
          };
        }
        if (scene === "video") {
          const v = videoQueue.length > 1 ? videoQueue.shift() : (videoQueue[0] || `vid_default_${seq}`);
          return {
            runId: `run_vid_${seq}`,
            status: "completed",
            outputs: [{ key: "videos", type: "video_list", value: [v] }],
          };
        }
        if (scene === "voice") {
          return {
            runId: `run_vox_${seq}`,
            status: "completed",
            outputs: [{ key: "audios", type: "audio_list", value: [`/vox/${seq}.wav`] }],
          };
        }
        return {
          runId: `run_img_${seq}`,
          status: "completed",
          outputs: [{ key: "images", type: "image_list", value: [`/img/${seq}.png`] }],
        };
      },
    },
    localExport: {
      async writePlan(plan) {
        exportCalls.push(structuredClone(plan));
        if (plan.kind === "video-keyframes") {
          return {
            frames: [{ previewUrl: `/kf/${plan.runId}_1.png` }],
            contactSheet: { previewUrl: `/kf/${plan.runId}_sheet.png` },
            qc: { passed: true, probe: { durationSec: 15.0, width: 720, height: 1280 } },
          };
        }
        if (plan.planOnly) {
          return { editingPlan: { schema: "zane.editing_plan/v1" }, otio: {} };
        }
        return { url: "/export/out.mp4", qc: { passed: true, probe: { durationSec: 15.0 } } };
      },
    },
  };
  return { framework, sceneCalls, exportCalls, storeMap, logs };
}

async function seedUgcProject(framework, {
  voiceDesign = "",
  spokenLine = SCRIPT_EN,
  withVoiceRef = false,
  creatorVoiceInEnglish = true,
} = {}) {
  const pkg = createPackage(framework);
  await pkg.run({
    action: "upsert_product",
    inputs: { product_id: "pet-hair-remover-roller", product_name: "粘毛器", appearance_lock: "白色滚筒" },
  });
  await pkg.run({
    action: "upsert_creator",
    inputs: {
      creator_id: "meipet",
      creator_name: "MeiPetHome",
      voice_design: voiceDesign,
      ...(withVoiceRef ? { voice_audio: [{ assetId: "va1", assetVersion: 1, previewUrl: "/vox/ref.wav" }] } : {}),
    },
  });
  await pkg.run({
    action: "create_video",
    inputs: {
      product_id: "pet-hair-remover-roller",
      video_no: "v03",
      creator_id: "meipet",
      ratio: "9:16",
      clips: [
        {
          clip_id: "c01",
          role: "talking_head",
          duration_seconds: 15,
          visual_brief: "0-5s holds roller, 5-10s rolls on sofa, 10-15s smiles and points down",
          spoken_line: spokenLine,
        },
      ],
    },
  });
  void creatorVoiceInEnglish;
  return pkg;
}

describe("A · 参考音色样句语言一致", () => {
  test("英文 voice_design 未传 voice_sample_text → 合成英文样句且 creator.voice.sampleLanguage === 'en'", async () => {
    const { framework, sceneCalls } = createQaMockFramework();
    const pkg = createPackage(framework);
    await pkg.run({
      action: "upsert_creator",
      inputs: {
        creator_id: "mei_en",
        voice_design: "Natural friendly Asian woman, warm conversational English, clear and upbeat",
      },
    });
    const res = await pkg.run({
      action: "synthesize_voice",
      inputs: { creator_id: "mei_en" },
    });
    const voiceCall = sceneCalls.find((c) => c.scene === "voice");
    expect(voiceCall).toBeTruthy();
    expect(/[一-鿿]/.test(voiceCall.inputValues.text)).toBe(false);
    expect(voiceCall.inputValues.text).toBe(EN_VOICE_SAMPLE_TEXT);
    expect(voiceCall.inputValues.text).not.toBe(ZH_VOICE_SAMPLE_TEXT);
    expect(voiceCall.inputValues.mode).toBe("voice_design");
    expect(voiceCall.inputValues.voice_description).toContain("English");
    expect("voice_design" in voiceCall.inputValues).toBe(false);
    expect(res.outputs.creator).toBeTruthy();

    const creatorDoc = await framework.store.get(creatorStoreKey("mei_en"));
    expect(creatorDoc.value.voice.sampleLanguage).toBe("en");
    expect(creatorDoc.value.voice.sampleText).toBe(EN_VOICE_SAMPLE_TEXT);
  });

  test("中文 voice_design → 保持中文样句 sampleLanguage='zh'；显式 voice_sample_text / spoken_line 优先", async () => {
    const { framework, sceneCalls } = createQaMockFramework();
    const pkg = createPackage(framework);
    await pkg.run({
      action: "upsert_creator",
      inputs: { creator_id: "zh_creator", voice_design: "25岁女生，自然亲切口语感，语速偏快带笑意" },
    });
    await pkg.run({ action: "synthesize_voice", inputs: { creator_id: "zh_creator" } });
    let voiceCalls = sceneCalls.filter((c) => c.scene === "voice");
    expect(voiceCalls[0].inputValues.text).toBe(ZH_VOICE_SAMPLE_TEXT);
    expect(/[一-鿿]/.test(voiceCalls[0].inputValues.text)).toBe(true);
    let doc = await framework.store.get(creatorStoreKey("zh_creator"));
    expect(doc.value.voice.sampleLanguage).toBe("zh");

    await pkg.run({
      action: "synthesize_voice",
      inputs: { creator_id: "zh_creator", voice_sample_text: "Custom explicit sample line in English." },
    });
    voiceCalls = sceneCalls.filter((c) => c.scene === "voice");
    expect(voiceCalls[1].inputValues.text).toBe("Custom explicit sample line in English.");
    doc = await framework.store.get(creatorStoreKey("zh_creator"));
    expect(doc.value.voice.sampleLanguage).toBe("en");

    await pkg.run({
      action: "upsert_creator",
      inputs: { creator_id: "ref_only", voice_audio: [{ assetId: "ref_a", assetVersion: 1 }] },
    });
    await pkg.run({
      action: "synthesize_voice",
      inputs: { creator_id: "ref_only", spoken_line: "Explicit spoken line from input" },
    });
    voiceCalls = sceneCalls.filter((c) => c.scene === "voice");
    expect(voiceCalls[2].inputValues.text).toBe("Explicit spoken line from input");
  });

  test("package.json voice_sample_text 标签与 asr 执行器 / 新输入登记齐全", () => {
    const zsp = manifest.zaneScenePackage;
    const vs = zsp.inputs.find((i) => i.key === "voice_sample_text");
    expect(vs.label).toBe("人物音色样音台词（可选；须与口播语言一致，留空按音色描述语言自动选中/英文样句）");
    expect(zsp.executors).toContainEqual({ key: "asr", sceneId: "video_audio_review", versionId: "latest" });
    const qa = zsp.inputs.find((i) => i.key === "dialogue_qa");
    expect(qa.options).toEqual(["auto", "off", "strict"]);
    expect(qa.defaultValue).toBe("auto");
    const retries = zsp.inputs.find((i) => i.key === "dialogue_max_retries");
    expect(retries.minimum).toBe(0);
    expect(retries.maximum).toBe(2);
    expect(retries.defaultValue).toBe(1);
  });
});

describe("B · native 口播 prompt 直接编译 <d> 标签与防挤压硬约束", () => {
  test("英文 native + usesAudioTag：<d>[English]...</d>、台词全文仅出现一次、含 <Audio 1> 与不添加约束", () => {
    const clip = { spokenLine: SCRIPT_EN, visualBrief: "0-5s hook / 5-10s demo / 10-15s cta" };
    const prompt = __test.buildI2vRefPrompt({
      creator: { creatorId: "mei", name: "MeiPetHome" },
      product: { name: "Roller" },
      video: {},
      clip,
      audioPlan: { effectiveMode: "native", usesAudioTag: true },
      creatorRefIndex: 1,
      productRefIndices: [2],
    });
    expect(prompt).toContain(`<d>[English] ${SCRIPT_EN}</d>`);
    expect(prompt.split(SCRIPT_EN).length - 1).toBe(1);
    expect(prompt).toContain("说话人音色严格跟随 <Audio 1>");
    expect(prompt).toContain("<Audio 1>");
    expect(prompt).toContain("不添加");
    expect(prompt).toContain("不增词、不减词、不重复");
    expect(prompt).toContain("严禁即兴添加对白标签以外的任何台词");
  });

  test("中文台词 <d>[Chinese]；无参考音色时不含 <Audio 1>；forced / silent 分支不变", () => {
    const zh = "这款粘毛器来回滚两下就干净，不用换替换芯。";
    const nativeNoRef = __test.buildI2vRefPrompt({
      creator: null,
      product: { name: "粘毛器" },
      video: {},
      clip: { spokenLine: zh, visualBrief: "演示粘毛" },
      audioPlan: { effectiveMode: "native", usesAudioTag: false },
      creatorRefIndex: null,
      productRefIndices: [1],
    });
    expect(nativeNoRef).toContain(`<d>[Chinese] ${zh}</d>`);
    expect(nativeNoRef.split(zh).length - 1).toBe(1);
    expect(nativeNoRef).not.toContain("<Audio 1>");
    expect(nativeNoRef).toContain("不添加");

    const forced = __test.buildI2vRefPrompt({
      creator: null, product: null, video: {}, clip: { spokenLine: zh },
      audioPlan: { effectiveMode: "forced" }, creatorRefIndex: null, productRefIndices: [],
    });
    expect(forced).toContain("【外部音频驱动口型】");
    expect(forced).not.toContain("<d>");

    const silent = __test.buildI2vRefPrompt({
      creator: null, product: null, video: {}, clip: { spokenLine: "" },
      audioPlan: { effectiveMode: "silent" }, creatorRefIndex: null, productRefIndices: [],
    });
    expect(silent).toContain("【静音画面】");
    expect(silent).not.toContain("<d>");
  });
});

/**
 * 反契约测试：用与下游 `video-prompt-text` 的 tela_video_parameters 完全相同的正则跑一遍，
 * 剥离成对 `<d>...</d>` 后残留必须为 0。
 *
 * 生产事故（v0.19.7 部署后约 11 小时）：native 口播 prompt 在「解释」标签时写了裸 `<d>`，
 * 下游 `/<\s*\/?\s*d\b/i` 命中 → 抛「对白标签不完整」→ CODE_EXECUTION_FAILED，
 * 线上所有带口播的 native 单镜全部无法出片。CI 全绿是因为旧断言把 bug 锁成了预期行为。
 */
const DOWNSTREAM_DIALOGUE_PAIR = /<d>([^<>]*)<\/d>/g;
const DOWNSTREAM_LEFTOVER = /<\s*\/?\s*d\b/i;
const RETAKE_CORRECTION =
  "\n\n【重拍口播硬纠偏】上次原声出现了指定台词以外的多余发音或漏词。本次必须严格逐字说出对白标签内的文本，语速连贯干净，不添加任何其他词语、语气词或旁白。";

function assertDialogueTagsClean(prompt) {
  const stripped = prompt.replace(DOWNSTREAM_DIALOGUE_PAIR, "");
  expect(DOWNSTREAM_LEFTOVER.test(stripped)).toBe(false);
}

describe("B2 · 反契约：对白标签在真实下游正则下残留必须为 0", () => {
  const base = { creator: { creatorId: "mei", name: "Mei" }, product: { name: "Roller" }, video: {} };

  test("native + 有参考音色 / native + 无参考音色 / forced / silent 四分支", () => {
    const nativeRef = __test.buildI2vRefPrompt({
      ...base, clip: { spokenLine: SCRIPT_EN, visualBrief: "hook" },
      audioPlan: { effectiveMode: "native", usesAudioTag: true }, creatorRefIndex: 1, productRefIndices: [2],
    });
    assertDialogueTagsClean(nativeRef);
    expect(nativeRef.match(DOWNSTREAM_DIALOGUE_PAIR)).toEqual([`<d>[English] ${SCRIPT_EN}</d>`]);

    const nativeNoRef = __test.buildI2vRefPrompt({
      ...base, clip: { spokenLine: "这款粘毛器来回滚两下就干净。", visualBrief: "演示" },
      audioPlan: { effectiveMode: "native", usesAudioTag: false }, creatorRefIndex: 1, productRefIndices: [2],
    });
    assertDialogueTagsClean(nativeNoRef);

    for (const [mode, spokenLine] of [["forced", SCRIPT_EN], ["silent", ""]]) {
      const prompt = __test.buildI2vRefPrompt({
        ...base, clip: { spokenLine }, audioPlan: { effectiveMode: mode }, creatorRefIndex: 1, productRefIndices: [2],
      });
      assertDialogueTagsClean(prompt);
      expect(prompt.match(DOWNSTREAM_DIALOGUE_PAIR)).toBeNull();
    }
  });

  test("重拍 prompt（prompt + DIALOGUE_RETAKE_CORRECTION）同样干净", () => {
    const prompt = __test.buildI2vRefPrompt({
      ...base, clip: { spokenLine: SCRIPT_EN }, audioPlan: { effectiveMode: "native", usesAudioTag: true },
      creatorRefIndex: 1, productRefIndices: [2],
    });
    assertDialogueTagsClean(`${prompt}${RETAKE_CORRECTION}`);
    expect(RETAKE_CORRECTION).not.toMatch(DOWNSTREAM_LEFTOVER);
  });

  test("台词自带尖括号（'Save 5 > 3 dollars'、'<Pro>'）被清洗后仍能通过", () => {
    for (const spokenLine of ["Save 5 > 3 dollars today", "Try the new <Pro> formula", "a < b and c > d"]) {
      const prompt = __test.buildI2vRefPrompt({
        ...base, clip: { spokenLine }, audioPlan: { effectiveMode: "native", usesAudioTag: true },
        creatorRefIndex: 1, productRefIndices: [2],
      });
      assertDialogueTagsClean(prompt);
      expect(prompt.match(DOWNSTREAM_DIALOGUE_PAIR)).toHaveLength(1);
      expect(prompt).toContain(spokenLine.replace(/[<>]/g, ""));
      expect(prompt).not.toContain(spokenLine);
    }
  });

  test("回归哨兵：旧实现（裸 <d> 说明 / 台词含尖括号）在真实下游正则下必红", () => {
    expect(DOWNSTREAM_LEFTOVER.test("逐字说出 <d>[English] hi</d>。严禁即兴添加 <d> 以外的任何台词。".replace(DOWNSTREAM_DIALOGUE_PAIR, ""))).toBe(true);
    expect(DOWNSTREAM_LEFTOVER.test("逐字说出 <d>[English] Save 5 > 3</d>。".replace(DOWNSTREAM_DIALOGUE_PAIR, ""))).toBe(true);
  });
});

/**
 * 端到端：把真实生成的 prompt 喂给 `examples/scenes/video-prompt-text.json` 里
 * `tela_video_parameters` 的原版校验代码（就是线上抛「对白标签不完整」的那段）。
 * 覆盖验收项：native 英文/中文台词、重拍 prompt、台词含尖括号、15s 与 30s。
 */
describe("B3 · 真实下游 tela_video_parameters 校验代码端到端", () => {
  const sceneJson = JSON.parse(
    readFileSync(new URL("../../../examples/scenes/video-prompt-text.json", import.meta.url), "utf8"),
  );
  const validatorCode = sceneJson.workflow.steps.find((s) => s.id === "tela_video_parameters").capabilityConfig.code;
  const runValidator = (inputs) => new Function("inputs", validatorCode)(inputs);

  const base = { creator: { creatorId: "mei", name: "Mei" }, product: { name: "Roller" }, video: {} };
  const refsInputs = { references: [{}, {}], audio_references: [{}] };

  test("native 英文台词 15s：通过真实校验并解析出对白", () => {
    const prompt = __test.buildI2vRefPrompt({
      ...base, clip: { spokenLine: SCRIPT_EN, visualBrief: "hook" },
      audioPlan: { effectiveMode: "native", usesAudioTag: true }, creatorRefIndex: 1, productRefIndices: [2],
    });
    const out = runValidator({ mp: 1, ratio: "9:16", time: 15, prompt, ...refsInputs });
    expect(out.frames).toBe(362);
    expect(JSON.parse(out.request).items[0].source).toContain(`<d>[English] ${SCRIPT_EN}</d>`);
  });

  test("native 中文台词 15s：通过真实校验", () => {
    const zh = "这款粘毛器来回滚两下就干净，不用换替换芯。";
    const prompt = __test.buildI2vRefPrompt({
      ...base, clip: { spokenLine: zh, visualBrief: "演示" },
      audioPlan: { effectiveMode: "native", usesAudioTag: false }, creatorRefIndex: 1, productRefIndices: [2],
    });
    const out = runValidator({ mp: 1, ratio: "9:16", time: 15, prompt, references: [{}, {}] });
    expect(out.frames).toBe(362);
    expect(JSON.parse(out.request).items[0].source).toContain(`<d>[Chinese] ${zh}</d>`);
  });

  test("重拍 prompt 与含尖括号台词：通过真实校验", () => {
    const prompt = __test.buildI2vRefPrompt({
      ...base, clip: { spokenLine: "Save 5 > 3 dollars on the <Pro> formula" },
      audioPlan: { effectiveMode: "native", usesAudioTag: true }, creatorRefIndex: 1, productRefIndices: [2],
    });
    expect(() => runValidator({ mp: 1, ratio: "9:16", time: 15, prompt: `${prompt}${RETAKE_CORRECTION}`, ...refsInputs })).not.toThrow();
  });

  test("30s 通过真实校验（736 帧），31s 被下游拒绝", () => {
    const prompt = __test.buildI2vRefPrompt({
      ...base, clip: { spokenLine: SCRIPT_EN, durationSeconds: 30 },
      audioPlan: { effectiveMode: "native", usesAudioTag: true }, creatorRefIndex: 1, productRefIndices: [2],
    });
    const out = runValidator({ mp: 1, ratio: "9:16", time: 30, prompt, ...refsInputs });
    expect(out.frames).toBe(736);
    expect(() => runValidator({ mp: 1, ratio: "9:16", time: 31, prompt, ...refsInputs })).toThrow("请填写 1–30 秒视频时长");
  });
});

describe("C1 · dialogue_qa 纯函数 LCS 指标", () => {
  test("实测病灶样本判 false（高插入段 / 高 extraRatio）", () => {
    const r = evaluateDialogue(SCRIPT_EN, ASR_DRIFT_EN);
    expect(r.passed).toBe(false);
    expect(r.maxInsertionRun).toBeGreaterThan(3);
    expect(r.extraRatio).toBeGreaterThan(0.25);
    expect(r.scriptTokenCount).toBeGreaterThan(20);
  });

  test("干净转写判 true；1 个词微小口语误差不误杀", () => {
    expect(evaluateDialogue(SCRIPT_EN, ASR_CLEAN_EN).passed).toBe(true);
    const tinyDiff = ASR_CLEAN_EN.replace("collects inside", "collecting inside");
    const r = evaluateDialogue(SCRIPT_EN, tinyDiff);
    expect(r.passed).toBe(true);
    expect(r.coverage).toBeGreaterThanOrEqual(0.9);
  });

  test("漏念后半句（只说前两句）判 false", () => {
    const partial = evaluateDialogue(SCRIPT_EN, "Cat hair all over your sofa? Watch this.");
    expect(partial.passed).toBe(false);
    expect(partial.coverage).toBeLessThan(0.4);
  });

  test("中文照念判 true；中文大段插入口水话/错词判 false；token 上限保护生效", () => {
    const scriptZh = "哈喽大家好今天给大家实测一款我自己最近一直在用的好物真的特别顺手。";
    expect(evaluateDialogue(scriptZh, scriptZh).passed).toBe(true);
    const driftZh = "哈喽大家好嗯那个今天外面天气真的特别不错我们一会儿出去吃顿火锅再说吧这个东西随便看看吧反正也就那样没必要认真听";
    const rz = evaluateDialogue(scriptZh, driftZh);
    expect(rz.passed).toBe(false);
    expect(rz.maxInsertionRun).toBeGreaterThan(3);

    const hugeScript = "cat hair ".repeat(3000);
    const hugeRes = evaluateDialogue(hugeScript, hugeScript);
    expect(hugeRes.scriptTokenCount).toBeLessThanOrEqual(1500);
    expect(hugeRes.passed).toBe(true);
  });

  test("整段重复（wholeRepeat）：台词被完整念两遍判 true 且 passed=false，正常单遍不误判", () => {
    const doubled = `${ASR_CLEAN_EN} ${ASR_CLEAN_EN}`;
    const r = evaluateDialogue(SCRIPT_EN, doubled);
    expect(r.wholeRepeat).toBe(true);
    expect(r.passed).toBe(false);

    const clean = evaluateDialogue(SCRIPT_EN, ASR_CLEAN_EN);
    expect(clean.wholeRepeat).toBe(false);
    expect(clean.passed).toBe(true);

    const scriptZh = "哈喽大家好今天给大家实测一款我自己最近一直在用的好物真的特别顺手。";
    const zhRepeat = evaluateDialogue(scriptZh, `${scriptZh}${scriptZh}`);
    expect(zhRepeat.wholeRepeat).toBe(true);
    expect(zhRepeat.passed).toBe(false);
  });

  test("extractTranscriptText 兼容 transcribe.value.text / 字符串 / key=text / 兜底 value.text", () => {
    expect(extractTranscriptText([{ key: "transcribe", value: { text: "hello world" } }])).toBe("hello world");
    expect(extractTranscriptText([{ key: "transcribe", value: "direct str" }])).toBe("direct str");
    expect(extractTranscriptText([{ key: "other", value: { text: "fallback" } }, { key: "text", value: "key text" }])).toBe("key text");
    expect(extractTranscriptText([{ key: "other", value: { text: "fallback" } }])).toBe("fallback");
    expect(extractTranscriptText([{ key: "transcribe", value: {} }])).toBeNull();
    expect(extractTranscriptText(null)).toBeNull();
  });
});

describe("C2 · produceClip ASR 质检与有限重拍集成（全 mock）", () => {
  async function runProduce(mockOpts, extraInputs = {}, seedOpts = {}) {
    const mock = createQaMockFramework(mockOpts);
    const pkg = await seedUgcProject(mock.framework, {
      voiceDesign: "Natural friendly conversational English voice",
      withVoiceRef: true,
      spokenLine: SCRIPT_EN,
      ...seedOpts,
    });
    const before = await mock.framework.store.get(videoStoreKey("pet-hair-remover-roller", "v03"));
    const prevTakes = before.value.clips.c01.takes?.length || 0;
    const prevActive = before.value.clips.c01.activeTakeId ?? null;
    const result = await pkg.run({
      action: "produce_clip",
      inputs: {
        product_id: "pet-hair-remover-roller",
        video_no: "v03",
        clip_id: "c01",
        ...extraInputs,
      },
    });
    const after = await mock.framework.store.get(videoStoreKey("pet-hair-remover-roller", "v03"));
    return { ...mock, pkg, result, clip: after.value.clips.c01, prevTakes, prevActive };
  }

  test("① 首次飘 → 第 2 次干净：只追加最终选定 1 个 take，dialogueVerified=true，attempts 记 2 次", async () => {
    const r = await runProduce({
      videoQueue: ["take_drift.mp4", "take_clean.mp4"],
      asrQueue: [{ text: ASR_DRIFT_EN }, { text: ASR_CLEAN_EN }],
    });
    expect(r.clip.takes).toHaveLength(r.prevTakes + 1);
    expect(r.clip.takes.length).toBe(1);
    expect(r.result.outputs.video).toBe("take_clean.mp4");
    expect(r.clip.activeTakeId).toBe(r.clip.takes[0].takeId);
    expect(r.clip.takes[0].dialogueVerified).toBe(true);
    expect(r.result.outputs.dialogueQa.status).toBe("passed");
    expect(r.result.outputs.dialogueVerified).toBe(true);
    expect(r.result.outputs.dialogueQa.attempts).toHaveLength(2);
    expect(r.result.outputs.dialogueQa.attempts[0].takeVideo).toBe("take_drift.mp4");
    expect(r.result.outputs.dialogueQa.attempts[0].passed).toBe(false);
    expect(r.result.outputs.dialogueQa.attempts[1].passed).toBe(true);
    expect(r.result.outputs.dialogueQa.attempts[1].transcript.length).toBeLessThanOrEqual(200);

    const vidCalls = r.sceneCalls.filter((c) => c.scene === "video");
    const asrCalls = r.sceneCalls.filter((c) => c.scene === "asr");
    expect(vidCalls).toHaveLength(2);
    expect(asrCalls).toHaveLength(2);
    expect(vidCalls[1].inputValues.prompt).toContain("【重拍口播硬纠偏】");
    expect(asrCalls[0].inputValues.language).toBe("en");
    expect(asrCalls[0].inputValues.video).toEqual(["take_drift.mp4"]);
  });

  test("② 首次与重拍都飘（auto）：交付 coverage 较高者，dialogueVerified=false，takes 不堆积废候选", async () => {
    const partialTranscript = "Cat hair all over your sofa? Watch this. I just roll it back and forth, sticky refills needed, inside tap the link.";
    const r = await runProduce({
      videoQueue: ["worst.mp4", "better.mp4"],
      asrQueue: [{ text: ASR_DRIFT_EN }, { text: partialTranscript }],
    });
    expect(r.clip.takes).toHaveLength(1);
    const s0 = r.result.outputs.dialogueQa.attempts[0];
    const s1 = r.result.outputs.dialogueQa.attempts[1];
    expect(s0.passed).toBe(false);
    expect(s1.passed).toBe(false);
    // coverage 较高者（此处 partialTranscript coverage 高于病灶样本? 动态断言取较高者）
    const expectedVideo = s1.coverage >= s0.coverage ? "better.mp4" : "worst.mp4";
    expect(r.result.outputs.video).toBe(expectedVideo);
    expect(r.result.outputs.dialogueVerified).toBe(false);
    expect(r.result.outputs.dialogueQa.status).toBe("failed");
    expect(r.result.outputs.dialogueQa.attempts).toHaveLength(2);
    expect(r.logs.some((l) => l.level === "warn")).toBe(true);
  });

  test("③ strict 两次都飘：抛 DIALOGUE_DRIFT 且不写 take、不改 activeTakeId", async () => {
    const mock = createQaMockFramework({
      videoQueue: ["bad1.mp4", "bad2.mp4"],
      asrQueue: [{ text: ASR_DRIFT_EN }, { text: ASR_DRIFT_EN }],
    });
    const pkg = await seedUgcProject(mock.framework, { voiceDesign: "English voice", withVoiceRef: true });
    let caught = null;
    try {
      await pkg.run({
        action: "produce_clip",
        inputs: {
          product_id: "pet-hair-remover-roller",
          video_no: "v03",
          clip_id: "c01",
          dialogue_qa: "strict",
          dialogue_max_retries: 1,
        },
      });
    } catch (err) {
      caught = err;
    }
    expect(caught).not.toBeNull();
    expect(caught.code).toBe("DIALOGUE_DRIFT");
    const doc = await frameworkDoc(mock.framework, videoStoreKey("pet-hair-remover-roller", "v03"));
    expect(doc.value.clips.c01.takes || []).toHaveLength(0);
    expect(doc.value.clips.c01.activeTakeId || null).toBeNull();
  });

  test("③b strict 且已有先前 activeTakeId：抛错时保持先前 activeTakeId 不变", async () => {
    const mock = createQaMockFramework({
      videoQueue: ["good_first.mp4", "bad1.mp4", "bad2.mp4"],
      asrQueue: [{ text: ASR_CLEAN_EN }, { text: ASR_DRIFT_EN }, { text: ASR_DRIFT_EN }],
    });
    const pkg = await seedUgcProject(mock.framework, { voiceDesign: "English voice", withVoiceRef: true });
    await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "pet-hair-remover-roller", video_no: "v03", clip_id: "c01" },
    });
    const prevDoc = await frameworkDoc(mock.framework, videoStoreKey("pet-hair-remover-roller", "v03"));
    const prevActive = prevDoc.value.clips.c01.activeTakeId;
    expect(prevActive).toBeTruthy();
    let caught = null;
    try {
      await pkg.run({
        action: "produce_clip",
        inputs: { product_id: "pet-hair-remover-roller", video_no: "v03", clip_id: "c01", dialogue_qa: "strict" },
      });
    } catch (err) {
      caught = err;
    }
    expect(caught?.code).toBe("DIALOGUE_DRIFT");
    const nextDoc = await frameworkDoc(mock.framework, videoStoreKey("pet-hair-remover-roller", "v03"));
    expect(nextDoc.value.clips.c01.activeTakeId).toBe(prevActive);
    expect(nextDoc.value.clips.c01.takes).toHaveLength(1);
  });

  test("④ ASR status!=='completed'、抛异常或返回空文本：视频正常返回，状态记 unavailable", async () => {
    for (const asrItem of [
      { status: "failed", error: "asr boom" },
      new Error("asr network exception"),
      { text: "", outputs: [{ key: "transcribe", value: {} }] },
    ]) {
      const r = await runProduce({ videoQueue: ["take_ok.mp4"], asrQueue: [asrItem] });
      expect(r.result.outputs.video).toBe("take_ok.mp4");
      expect(r.result.outputs.dialogueQa.status).toBe("unavailable");
      expect(r.result.outputs.dialogueQa.verified).toBe(false);
      expect(r.clip.takes).toHaveLength(1);
      expect(r.sceneCalls.filter((c) => c.scene === "video")).toHaveLength(1);
    }
  });

  test("⑤ scenes.list() 非空且无 asr → skipped_unbound，不调 asr 正常交付", async () => {
    const r = await runProduce({ boundKeys: ["video", "image"] });
    expect(r.result.outputs.video).toBeTruthy();
    expect(r.result.outputs.dialogueQa.status).toBe("skipped_unbound");
    expect(r.result.outputs.dialogueQa.verified).toBe(false);
    expect(r.sceneCalls.filter((c) => c.scene === "asr")).toHaveLength(0);
  });

  test("⑥ dialogue_qa='off' / audio_mode='silent' / 无 spokenLine → 不触发 asr", async () => {
    const off = await runProduce({}, { dialogue_qa: "off" });
    expect(off.sceneCalls.filter((c) => c.scene === "asr")).toHaveLength(0);
    expect(off.result.outputs.dialogueQa).toBeUndefined();

    const silent = await runProduce({}, { audio_mode: "silent" });
    expect(silent.sceneCalls.filter((c) => c.scene === "asr")).toHaveLength(0);

    const noLine = await runProduce({}, {}, { spokenLine: "" });
    expect(noLine.sceneCalls.filter((c) => c.scene === "asr")).toHaveLength(0);
  });

  test("⑥b dialogue_max_retries 越界钳制（5 → 最多 2 次重拍，共 3 次尝试）", async () => {
    const r = await runProduce({
      videoQueue: ["b1.mp4", "b2.mp4", "b3.mp4", "b4.mp4"],
      asrQueue: [{ text: ASR_DRIFT_EN }, { text: ASR_DRIFT_EN }, { text: ASR_DRIFT_EN }, { text: ASR_DRIFT_EN }],
    }, { dialogue_max_retries: 5 });
    expect(r.sceneCalls.filter((c) => c.scene === "video")).toHaveLength(3);
    expect(r.result.outputs.dialogueQa.attempts).toHaveLength(3);
    expect(r.clip.takes).toHaveLength(1);
  });

  test("⑦ render_video 透传 dialogue_qa / dialogue_max_retries 给 produceClip", async () => {
    const mock = createQaMockFramework({
      videoQueue: ["drift_v.mp4", "clean_v.mp4"],
      asrQueue: [{ text: ASR_DRIFT_EN }, { text: ASR_CLEAN_EN }],
    });
    const pkg = await seedUgcProject(mock.framework, { voiceDesign: "English voice", withVoiceRef: true });
    const batch = await pkg.run({
      action: "render_video",
      inputs: {
        product_id: "pet-hair-remover-roller",
        video_no: "v03",
        dialogue_qa: "auto",
        dialogue_max_retries: 1,
      },
    });
    expect(batch.outputs.renderedCount).toBe(1);
    const vidCalls = mock.sceneCalls.filter((c) => c.scene === "video");
    expect(vidCalls).toHaveLength(2);
    expect(vidCalls[1].inputValues.prompt).toContain("【重拍口播硬纠偏】");
    const doc = await frameworkDoc(mock.framework, videoStoreKey("pet-hair-remover-roller", "v03"));
    expect(doc.value.clips.c01.takes).toHaveLength(1);
    expect(doc.value.clips.c01.takes[0].dialogueVerified).toBe(true);
  });

  test("⑧ forced / silent 等非 native 模式即使开口播也不触发 asr", async () => {
    const forced = await runProduce({}, { audio_mode: "forced" });
    expect(forced.sceneCalls.filter((c) => c.scene === "asr")).toHaveLength(0);
    const nativeSilent = await runProduce({}, { audio_mode: "silent", dialogue_qa: "strict" });
    expect(nativeSilent.sceneCalls.filter((c) => c.scene === "asr")).toHaveLength(0);
  });
});

async function frameworkDoc(framework, key) {
  return framework.store.get(key);
}

describe("D (JS) · 英文字幕切分与 audioMode 映射", () => {
  test("病灶 4 句英文台词切分后每条 ≤7 词、不切词、单词序列完整还原", () => {
    const parts = splitSubtitleSegments(SCRIPT_EN, 16);
    expect(parts.length).toBeGreaterThanOrEqual(5);
    for (const p of parts) {
      expect(p.split(/\s+/).length).toBeLessThanOrEqual(7);
    }
    expect(parts.join(" ").split(/\s+/)).toEqual(SCRIPT_EN.split(/\s+/));
    expect(parts.some((p) => p.includes("Watch this"))).toBe(true);
  });

  test('"1.5L" 与 "v1.2.3" 不被句号规则切开；无标点 18 词英文按词装箱', () => {
    const parts = splitSubtitleSegments("1.5L bottle is great. Works on v1.2.3 models too.", 16);
    expect(parts.join(" ")).toContain("1.5L");
    expect(parts.join(" ")).toContain("v1.2.3");
    expect(parts.join(" ").replace(/\s+/g, " ")).toBe("1.5L bottle is great. Works on v1.2.3 models too.");

    const longNoPunct = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november oscar papa quebec romeo";
    const boxed = splitSubtitleSegments(longNoPunct, 16);
    expect(boxed.length).toBeGreaterThanOrEqual(3);
    for (const chunk of boxed) expect(chunk.split(/\s+/).length).toBeLessThanOrEqual(7);
    expect(boxed.join(" ")).toBe(longNoPunct);
  });

  test("英文相邻短片段合并不粘连；中文长句切分与拼接保持正常", () => {
    const shortEn = splitSubtitleSegments("Oh! Wow! Nice!", 16);
    expect(shortEn.join(" ")).toBe("Oh! Wow! Nice!");
    const mixedEn = splitSubtitleSegments("Yes! Okay. Sure. Fine.", 16);
    expect(mixedEn.join(" ")).toBe("Yes! Okay. Sure. Fine.");

    const zh = "这款粘毛器真的特别好用！来回滚两下就干净了，而且不用换替换芯，非常省心。";
    const zhParts = splitSubtitleSegments(zh, 16);
    expect(zhParts.length).toBeGreaterThanOrEqual(2);
    expect(zhParts.join("").replace(/\s+/g, "")).toBe(zh.replace(/\s+/g, ""));
  });

  test("prepareExport 只对 audioModeUsed==='native' 的镜头写 audioMode:'native'，其它不传该字段", async () => {
    const { framework, exportCalls } = createQaMockFramework({ boundKeys: ["video", "image", "voice"] });
    const pkg = createPackage(framework);
    await pkg.run({
      action: "upsert_creator",
      inputs: { creator_id: "c_mix", voice_design: "English voice", voice_audio: ["/vox/ref.wav"] },
    });
    await pkg.run({
      action: "upsert_product",
      inputs: { product_id: "p_mix", name: "mix" },
    });
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "p_mix",
        video_no: "v01",
        creator_id: "c_mix",
        clips: [
          { clip_id: "c01", role: "talking_head", duration_seconds: 5, visual_brief: "a", spoken_line: "Hello world" },
          { clip_id: "c02", role: "product_demo", creator_in_frame: false, duration_seconds: 5, visual_brief: "b", spoken_line: "" },
          { clip_id: "c03", role: "talking_head", duration_seconds: 5, visual_brief: "c", spoken_line: "Line three" },
        ],
      },
    });
    await pkg.run({ action: "produce_clip", inputs: { product_id: "p_mix", video_no: "v01", clip_id: "c01", audio_mode: "native" } });
    await pkg.run({ action: "produce_clip", inputs: { product_id: "p_mix", video_no: "v01", clip_id: "c02", audio_mode: "silent" } });
    await pkg.run({ action: "produce_clip", inputs: { product_id: "p_mix", video_no: "v01", clip_id: "c03", audio_mode: "forced" } });

    exportCalls.length = 0;
    await pkg.run({ action: "assemble_video", inputs: { product_id: "p_mix", video_no: "v01" } });
    const ep = exportCalls.find((c) => c.kind === "episode-video");
    expect(ep).toBeTruthy();
    expect(ep.segments[0].audioMode).toBe("native");
    expect("audioMode" in ep.segments[1]).toBe(false);
    expect("audioMode" in ep.segments[2]).toBe(false);
  });
});
