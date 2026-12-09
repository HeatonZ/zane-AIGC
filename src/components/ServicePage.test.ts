import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MultiTurnWorkspace, segmentScopeValues } from "./MultiTurnWorkspace";
import { groupCreateFields, inheritedItems } from "../lib/multiTurnLayout";
import { ServicePage, ServiceActionBar } from "../components/ServicePage";
import { ServiceWorkspace } from "../components/ServiceWorkspace";
import { validatePresentation } from "../../server/domain/packageContracts.js";
import { postPackage, readPackageReceipt, type PackageIntent, type PackageReceipt } from "../lib/packageSubmission";

/** 三栏骨架的渲染辅助：只关心「哪一栏出现了什么」，不关心具体字段控件。 */
const renderWorkspace = (props: Partial<Parameters<typeof MultiTurnWorkspace>[0]> = {}) => renderToStaticMarkup(createElement(MultiTurnWorkspace, {
  title: "短剧出片",
  subtitle: "左边是剧集，中间是本集分段，右边是所选这一段的参数与产出。",
  episodes: {},
  selectedEpisode: "",
  selectedSegment: "",
  creating: true,
  createGroups: [{ id: "identity", title: "剧集信息", fields: createElement("div", null, "IDENTITY_FIELDS") },
    { id: "bible", title: "这一集的全局设定", fields: createElement("div", null, "BIBLE_FIELDS") },
    { id: "assets", title: "资产素材", fields: createElement("div", null, "ASSET_FIELDS") }],
  inherited: [],
  onCreate: () => {}, onCancelCreate: () => {}, onNewEpisode: () => {}, onSelectEpisode: () => {},
  onSelectSegment: () => {}, onNewSegment: () => {}, busy: false, onSubmit: () => {},
  ...props,
}));

test("无剧集时首屏是建集向导：字段分块、资产独立成块，且不含段级字段", () => {
  const html = renderWorkspace();
  assert.match(html, /data-mtw-stage="wizard"/);
  assert.match(html, /新建一集/);
  assert.match(html, /data-create-group="identity"/);
  assert.match(html, /data-create-group="bible"/);
  assert.match(html, /data-create-group="assets"/);
  assert.match(html, /IDENTITY_FIELDS/); assert.match(html, /BIBLE_FIELDS/); assert.match(html, /ASSET_FIELDS/);
  // 建集按钮文案＝「创建剧集」，并写明建集不出片；不能出现出段按钮。
  assert.match(html, /创建剧集/);
  assert.match(html, /建集本身不出片/);
  assert.doesNotMatch(html, /出这一段/);
  // 段级字段不得出现在建集首屏。
  assert.doesNotMatch(html, /SEGMENT_FIELDS|data-mtw-stage="segment"/);
  // 结构区常驻：即使一集都没有，剧集栏与分段栏也在，并给出空态与新建入口。
  assert.match(html, /data-mtw="episodes"/);
  assert.match(html, /data-mtw="segments"/);
  assert.match(html, /还没有剧集/);
  assert.match(html, /新建剧集/);
  assert.match(html, /本集还没有分段|左边先选一集/);
});

test("有剧集时三栏同时出现：剧集列表、本集分段、段工作区", () => {
  const html = renderWorkspace({
    episodes: {
      "剧A #1": { series: "剧A", episode_no: "1", segments: { s01: { status: "completed" }, s02: { status: "failed" } } },
      "剧A #2": { series: "剧A", episode_no: "2", segments: {} },
    },
    selectedEpisode: "剧A #1", selectedSegment: "s01", creating: false,
    segmentFields: createElement("div", null, "SEGMENT_FIELDS"),
    inherited: [{ label: "剧集名", value: "剧A" }, { label: "人物资产", value: "已上传 2 个" }],
    segmentStatus: "completed",
  });
  assert.match(html, /data-mtw="episodes"/);
  assert.match(html, /data-mtw="segments"/);
  assert.match(html, /data-mtw="stage"/);
  // 三栏顺序：剧集 → 分段 → 段工作区。
  const order = ["data-mtw=\"episodes\"", "data-mtw=\"segments\"", "data-mtw=\"stage\""].map(name => html.indexOf(name));
  assert.ok(order.every(position => position >= 0), "三栏都要渲染：" + JSON.stringify(order));
  assert.deepEqual([...order].sort((a, b) => a - b), order, "三栏顺序必须是 剧集→分段→段工作区");
  // 剧集列表显示每一集，未选中集不串段。
  assert.match(html, /data-episode-key="剧A #1"/);
  assert.match(html, /data-episode-key="剧A #2"/);
  assert.match(html, /1\/2 段已出片/);
  // 本集分段列出该集两段与状态；另一集的段不出现。
  assert.match(html, /data-segment-key="s01"/);
  assert.match(html, /data-segment-key="s02"/);
  assert.match(html, /已出片/); assert.match(html, /没成功/);
  // 段工作区只挂段级字段，集级设定只读展示，不重复渲染上传控件。
  assert.match(html, /SEGMENT_FIELDS/);
  assert.match(html, /data-mtw-stage="segment"/);
  assert.match(html, /data-selected-segment="s01"/);
  assert.match(html, /本段继承本集设定/);
  assert.match(html, /已上传 2 个/);
  // 选中段时按钮才是「出这一段」，建集按钮不在这屏。
  assert.match(html, /data-segment-key="s01"[\s\S]*?第 1 版/);
  assert.doesNotMatch(html, /aria-label="历史版本"/);

});

test("take 历史只在多版本时展示，列出失败摘要并区分查看与设为当前", () => {
  const html = renderWorkspace({
    episodes: { "剧A #1": { segments: { s01: { status: "completed", activeTakeId: "take-2", takes: [
      { takeId: "take-1", at: "2026-10-28T01:00:00.000Z", status: "completed" },
      { takeId: "take-2", at: "2026-10-28T02:00:00.000Z", status: "completed" },
      { takeId: "take-3", at: "2026-10-28T03:00:00.000Z", status: "failed", error: "upstream timeout" },
    ] } } } },
    selectedEpisode: "剧A #1", selectedSegment: "s01", creating: false,
    onSelectTake: () => {},
  });
  assert.match(html, /第 3 版/);
  assert.match(html, /aria-label="历史版本"/);
  assert.match(html, /upstream timeout/);
  assert.match(html, /设为当前/);
  assert.match(html, /查看/);
});

test("未选段时结果区不空白：显示本集进度/分段状态与「先选一段」引导", () => {
  const html = renderWorkspace({
    episodes: { "剧A #1": { segments: { s01: { status: "completed" }, s02: { status: "running" } } } },
    selectedEpisode: "剧A #1", selectedSegment: "", creating: false,
    segmentFields: createElement("div", null, "SEGMENT_FIELDS"),
    stateSummary: createElement("div", null, "STATE_SUMMARY"),
    inherited: [{ label: "剧集名", value: "剧A" }],
  });
  assert.match(html, /data-mtw-stage="episode"/);
  assert.match(html, /在中间栏选中一段开始配置/);
  assert.match(html, /STATE_SUMMARY/);
  assert.match(html, /s01/); assert.match(html, /生成中/);
  assert.match(html, /本集设定（每一段都继承）/);
  // 没选段就不挂段级字段，也没有「出这一段」这个提交按钮（引导文案里提到它不算）。
  assert.doesNotMatch(html, /SEGMENT_FIELDS/);
  assert.doesNotMatch(html, />出这一段</);

  // 连剧集都没选：也要有引导与本集进度，不是空白画布。
  const picking = renderWorkspace({ episodes: { "剧A #1": {} }, selectedEpisode: "", creating: false, stateSummary: createElement("div", null, "STATE_SUMMARY") });
  assert.match(picking, /data-mtw-stage="pick-episode"/);
  assert.match(picking, /先选一集/);
  assert.match(picking, /STATE_SUMMARY/);
  assert.match(picking, /共 1 集/);
});

test("建集字段按语义分块：资产上传独立成块，任意多轮包都适用", () => {
  const groups = groupCreateFields([
    { key: "series", label: "剧集名", type: "text" },
    { key: "episode_no", label: "集号", type: "text" },
    { key: "series_bible", label: "全局设定", type: "textarea" },
    { key: "ratio", label: "画幅", type: "select" },
    { key: "character_assets", label: "人物资产", type: "image_list" },
    { key: "voice_reference_audio", label: "参考音色", type: "audio_list" },
  ]);
  assert.deepEqual(groups.map(group => group.id), ["identity", "bible", "look", "assets"]);
  assert.deepEqual(groups.find(group => group.id === "assets")!.fields.map(field => field.key), ["character_assets", "voice_reference_audio"]);
  // 没有资产字段的包不会留一个空块。
  assert.deepEqual(groupCreateFields([{ key: "a", label: "A", type: "text" }]).map(group => group.id), ["identity"]);
  // 只读继承项：媒体只报数量，空值不占位。
  assert.deepEqual(inheritedItems([
    { key: "series", label: "剧集名", type: "text" },
    { key: "ratio", label: "画幅", type: "select" },
    { key: "character_assets", label: "人物资产", type: "image_list" },
  ], { series: "剧A", character_assets: [{ url: "a" }, { url: "b" }] }), [
    { label: "剧集名", value: "剧A" },
    { label: "人物资产", value: "已上传 2 个" },
  ]);
  assert.deepEqual(inheritedItems([{ key: "series", label: "剧集名", type: "text" }], undefined), []);
});

test("切换剧集时段级输入回到默认值，不携带上一集数据", () => {
  const scoped = segmentScopeValues({
    defaults: { segment: "", brief: "默认", shots: [], ratio: "16:9" },
    segmentFields: ["segment", "brief", "shots"], keyField: "segment",
  });
  assert.deepEqual(scoped, { segment: "", brief: "默认", shots: [] });
  const selected = segmentScopeValues({
    defaults: { segment: "", brief: "默认", shots: [] },
    segmentFields: ["segment", "brief", "shots"], keyField: "segment",
    record: { segment: "s02", brief: "本段", shots: [{ prompt: "镜头" }] },
  });
  assert.deepEqual(selected, { segment: "s02", brief: "本段", shots: [{ prompt: "镜头" }] });
});

test("非 multiTurn 包仍按原有普通工作区渲染", () => {
  const html = renderToStaticMarkup(createElement(ServiceWorkspace, {
    presentation: validatePresentation({ layout: "workspace", workspace: { title: "普通工具" } }),
    title: "普通工具", form: createElement("div", null, "ORDINARY_FIELDS"), result: createElement("div", null, "ORDINARY_RESULT"), onSubmit: () => {},
  }));
  assert.match(html, /ORDINARY_FIELDS/);
  assert.match(html, /ORDINARY_RESULT/);
  assert.doesNotMatch(html, /新建剧集|本集分段|data-mtw=/);
});

test("多轮工作台按 workspace.multiTurn 是否存在分流，按钮文案与动作一致", async () => {
  const portal = await readFile(fileURLToPath(new URL("../features/UserPortal.tsx", import.meta.url)), "utf8");
  // 分流判据：multiTurn 存在走新三栏骨架；否则仍是通用 ServiceWorkspace。
  assert.match(portal, /layout === "workspace" && activePackage\.presentation\?\.workspace\?\.multiTurn/);
  assert.match(portal, /<MultiTurnWorkspace/);
  assert.match(portal, /<ServiceWorkspace/);
  // 建集与出段是两个独立动作，按钮文案跟着状态切换。
  assert.match(portal, /if \(multiTurnCreating\(\)\) return "创建剧集";/);
  assert.match(portal, /return "出这一段";/);
  assert.match(portal, /if \(multiTurnCreating\(\)\) \{ void createMultiTurnEpisode\(\); return; \}/);
  // 页面上不得再出现「自动重拼/自动拼整集」的说法。
  assert.doesNotMatch(portal, /自动重拼|自动拼整集|生成分段/);
});

test("建集和分段都经 packageRun 路径受理；建集不再假装同步写入", async t => {
  const portalPath = fileURLToPath(new URL("../features/UserPortal.tsx", import.meta.url));
  const portal = await readFile(portalPath, "utf8");
  // Exercise the same adapter as the workbench, not its inline TypeScript spelling.
  // POST returns an envelope, while GET returns the bare, still-running service record.
  let receipt: PackageReceipt;
  const requests: Array<{ path: string; method: string; body?: unknown }> = [];
  t.mock.method(globalThis, "fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    requests.push({ path: String(input), method, ...(init?.body ? { body: JSON.parse(String(init.body)) } : {}) });
    return method === "POST" ? Response.json({ created: true, packageRun: receipt }, { status: 202 }) : Response.json(receipt);
  });
  for (const operation of ["create_episode", "run_segment"] as const) {
    const intent: PackageIntent = { packageId: "fixture-drama", operation, runId: crypto.randomUUID() };
    receipt = { packageRunId: intent.runId, packageId: intent.packageId, status: "running", title: "Fixture", createdAt: "2000-01-01T00:00:00Z" };
    const body = operation === "create_episode" ? { action: operation, inputValues: { series: "fixture" } }
      : { inputValues: { action: operation, segment: "test-segment" } };
    const session = new AbortController().signal;
    assert.deepEqual(await postPackage("fixture-actor", intent, body, session), receipt);
    assert.deepEqual(await readPackageReceipt("fixture-actor", intent, session), receipt);
    assert.deepEqual(requests.splice(0), [
      { path: "/api/v1/self/packages/fixture-drama/runs", method: "POST", body: { ...body, packageRunId: intent.runId } },
      { path: "/api/v1/self/package-runs/" + intent.runId, method: "GET" },
    ]);
  }
  assert.match(portal, /已受理但档案尚未回账/);
  assert.match(portal, /action: "run_segment"/);
  // 段提交只送身份 + 段级字段：集级设定/资产/画幅由包从本集档案继承，
  // 否则取消掉的建集草稿会覆盖这一集已存的设定。
  assert.match(portal, /\[\.\.\.multiTurn\.identityFields, \.\.\.multiTurn\.segmentFields\]/);
  assert.match(portal, /\.\.\.segmentOnly\b/);
  // The notice belongs after acceptance, not to the write-error path. The browser
  // fixture also fails the first history read after a 202 and checks the actual UI.
  const submit = portal.slice(portal.indexOf("async function submitPackage()"), portal.indexOf("async function confirmPackageItem("));
  const accepted = submit.indexOf("setPackageRun(result)");
  const refresh = submit.indexOf("await loadPackageRuns()", accepted);
  const refreshNotice = submit.indexOf('setNotice("已提交成功，列表刷新失败', refresh);
  assert.ok(accepted >= 0 && refresh > accepted && refreshNotice > refresh, "应先展示已受理的运行，再把列表刷新失败单独提示");
});

test("打开服务时工程账必须真的回填：异步守卫不能读闭包里的旧 activePackage", async () => {
  const portal = await readFile(fileURLToPath(new URL("../features/UserPortal.tsx", import.meta.url)), "utf8");
  // 回归：曾用 `activePackage?.packageId === detailPackageId` 当守卫。activePackage 在
  // openPackage 的闭包里是打开之前的值，首次打开恒为 undefined，判等永不成立 →
  // setPackageState 从不执行 → 有剧集也显示「还没有剧集」，并强制进建集向导。
  assert.doesNotMatch(portal, /activePackage\?\.packageId === detailPackageId/);
  assert.match(portal, /const openToken = \+\+openSequence\.current;/);
  assert.match(portal, /if \(openToken === openSequence\.current\) setPackageState\(/);
  // 打开序号必须在 setPackageState(null) 之后递增，否则旧请求会覆盖新服务。
  const reset = portal.indexOf("setPackageState(null)");
  const token = portal.indexOf("const openToken = ++openSequence.current;");
  const fill = portal.indexOf("if (openToken === openSequence.current) setPackageState(");
  assert.ok(reset >= 0 && token > reset && fill > token, "清空→取序号→回填的顺序必须成立");
});

/**
 * 每个服务包可以有自己的页面，但页面只能由基础组件拼出来。
 * 这组测试锁住两件事：区块真的按配置渲染；没配置的旧包仍然能渲染出完整页面。
 */
test("服务页按发布快照的区块顺序渲染，每块内容都来自配置", () => {
  const presentation = validatePresentation({
    theme: { accent: "#2f6b4f", heroFrom: "#24543d", heroTo: "#10201a" },
    page: [
      { type: "hero", eyebrow: "长文视频", headline: "把一篇小说变成成片", subline: "分镜、画面、配音一次跑完", actions: [{ label: "开始创作", action: "form" }] },
      { type: "features", title: "包含什么", items: [{ title: "自动分镜", detail: "按原文切镜" }] },
      { type: "steps", title: "怎么用", items: [{ title: "写分镜" }, { title: "出画面" }] },
      { type: "text", title: "说明", body: "第一段\n\n第二段" },
      { type: "form", title: "开始创作", note: "按项结算" },
      { type: "faq", title: "常见问题", items: [{ question: "多久？", answer: "按镜头数" }] },
      { type: "cta", headline: "现在就试", label: "去生成", action: "form" },
    ],
  });
  const html = renderToStaticMarkup(createElement(ServicePage, {
    presentation, title: "长文视频", summary: "默认摘要", form: createElement("div", null, "FORM-CONTENT"),
  }));
  const order = ["spage-hero", "spage-features", "spage-steps", "spage-text", "spage-form-block", "spage-faq", "spage-cta"];
  const positions = order.map(name => html.indexOf(name));
  assert.ok(positions.every(position => position >= 0), "每个区块都要渲染：" + JSON.stringify(positions));
  assert.deepEqual([...positions].sort((a, b) => a - b), positions, "区块必须按配置顺序出现");
  assert.match(html, /把一篇小说变成成片/);
  assert.match(html, /自动分镜/);
  assert.match(html, /写分镜/);
  assert.match(html, /第二段/);
  assert.match(html, /FORM-CONTENT/);
  assert.match(html, /按镜头数/);
  assert.match(html, /现在就试/);
  // 表单只渲染一次：重复的表单会让用户不知道哪个按钮才是提交。
  assert.equal((html.match(/FORM-CONTENT/g) ?? []).length, 1);
});

test("没配置 page 的旧包按 hero + 卖点 + 表单 + 结果合成完整页面，不出现空白页", () => {
  const presentation = validatePresentation({
    hero: { headline: "旧包标题", showcase: [] },
    highlights: [{ title: "卖点一", detail: "说明" }],
  });
  const html = renderToStaticMarkup(createElement(ServicePage, {
    presentation, title: "旧包标题", form: createElement("div", null, "FORM-CONTENT"),
  }));
  assert.match(html, /spage-hero/);
  assert.match(html, /旧包标题/);
  assert.match(html, /卖点一/);
  assert.match(html, /spage-form-block/);
  assert.match(html, /FORM-CONTENT/);
  assert.match(html, /spage-results-block/);
});

test("客户端外壳是顶部导航的全幅页面，不是后台侧栏", async () => {
  const [portal, clientCss, pageCss] = await Promise.all([
    "src/features/UserPortal.tsx", "src/styles/client.css", "src/styles/service-page.css",
  ].map(path => readFile(path, "utf8")));
  // 客户端顶栏 + 全幅服务页；不再出现管理端式侧栏骨架。
  assert.match(portal, /className="zclient"/);
  assert.match(portal, /zclient-topbar/);
  assert.match(portal, /zclient-shell is-wide/);
  assert.doesNotMatch(portal, /studio-nav|studio-main/);
  // 服务页渲染器只消费发布快照里的 page 区块。
  assert.match(portal, /ServicePage/);
  assert.match(pageCss, /\.spage-block/);
  assert.match(clientCss, /\.zclient-topbar/);
});

test("工作台布局：左控制栏与右结果画布同屏，提交按钮不在营销页里", () => {
  const presentation = validatePresentation({
    layout: "workspace",
    workspace: { title: "生图", subtitle: "写一句描述", resultTitle: "生成结果", emptyHint: "点生成后出现在这里", history: false },
  });
  const html = renderToStaticMarkup(createElement(ServiceWorkspace, {
    presentation,
    title: "生图",
    summary: "默认说明",
    form: createElement("div", null, "FIELDS"),
    result: createElement("div", null, "RESULT-AREA"),
    history: createElement("div", null, "HISTORY"),
    cost: 0.1,
    onSubmit: () => {},
  }));
  assert.match(html, /sws-controls/);
  assert.match(html, /sws-canvas/);
  assert.match(html, /FIELDS/);
  assert.match(html, /RESULT-AREA/);
  // 工作台标题与结果区标题来自 workspace 配置。
  assert.match(html, /生图/);
  assert.match(html, /生成结果/);
  // history:false 时不渲染历史条。
  assert.doesNotMatch(html, /HISTORY/);
  assert.doesNotMatch(html, /spage-hero/);
  // 积分只在最顶部导航栏出现一处：工作台内不得再重复显示余额。
  assert.doesNotMatch(html, /可用/);
  assert.doesNotMatch(html, /sws-credit/);
});

test("服务页底部操作栏不再重复显示余额，只在余额不足时提示", () => {
  const rich = renderToStaticMarkup(createElement(ServiceActionBar, {
    cost: 0.1, available: 98.9, busy: false, onSubmit: () => {},
  }));
  assert.doesNotMatch(rich, /可用/);
  assert.match(rich, /未消耗自动退回/);

  const poor = renderToStaticMarkup(createElement(ServiceActionBar, {
    cost: 0.1, available: 0.05, busy: false, onSubmit: () => {},
  }));
  assert.match(poor, /余额不足/);
});

test("工作台默认显示历史条；配置隐藏时才不渲染", () => {
  const shown = renderToStaticMarkup(createElement(ServiceWorkspace, {
    presentation: validatePresentation({ layout: "workspace", workspace: { title: "生图" } }),
    title: "生图", form: createElement("div"), result: createElement("div"), history: createElement("div", null, "HISTORY"),
    onSubmit: () => {},
  }));
  assert.match(shown, /HISTORY/);
  assert.match(shown, /sws-history/);
});

test("历史侧栏工作台：深色主题与 rail 骨架只在配置开启时出现", () => {
  const presentation = validatePresentation({
    layout: "workspace",
    theme: { surface: "dark", accent: "#22d3ee" },
    workspace: { title: "生图", historyPlacement: "rail", historyTitle: "任务历史" },
  });
  const html = renderToStaticMarkup(createElement(ServiceWorkspace, {
    presentation,
    title: "生图",
    form: createElement("div", null, "FIELDS"),
    result: createElement("div", null, "RESULT-AREA"),
    history: createElement("div", null, "RAIL_HISTORY"),
    onSubmit: () => {},
  }));
  assert.match(html, /class="sws is-dark"/);
  assert.match(html, /sws-body has-history-rail/);
  assert.match(html, /sws-history-rail/);
  assert.match(html, /sws-brand/);
  assert.match(html, /IMAGE STUDIO/);
  assert.match(html, /任务历史/);
  assert.match(html, /RAIL_HISTORY/);
  // rail 模式不渲染底部历史 wrapper，避免同一份历史出现两次。
  assert.doesNotMatch(html, /class="sws-history"/);

  // 旧包：只有 legacy dark 标记、没有 surface=dark 时仍保持浅色与底部历史。
  const legacy = renderToStaticMarkup(createElement(ServiceWorkspace, {
    presentation: validatePresentation({ layout: "workspace", theme: { dark: true }, workspace: { title: "普通工具" } }),
    title: "普通工具", form: createElement("div"), result: createElement("div"), history: createElement("div", null, "BOTTOM_HISTORY"), onSubmit: () => {},
  }));
  assert.doesNotMatch(legacy, /is-dark/);
  assert.doesNotMatch(legacy, /sws-brand|IMAGE STUDIO/);
  assert.match(legacy, /sws-history/);
  assert.match(legacy, /BOTTOM_HISTORY/);
});

test("输入舱 class 只用于 rail workspace，普通 workspace 保持原字段容器", () => {
  const rail = renderToStaticMarkup(createElement(ServiceWorkspace, {
    presentation: validatePresentation({
      layout: "workspace",
      theme: { surface: "dark" },
      workspace: { title: "生图", historyPlacement: "rail" },
    }),
    title: "生图",
    form: createElement("div", null, "RAIL_FIELDS"),
    result: createElement("div", null, "RAIL_RESULT"),
    cost: 12,
    onSubmit: () => {},
  }));
  assert.match(rail, /class="sws-fields sws-composer"/);
  assert.match(rail, /RAIL_FIELDS/);
  assert.match(rail, /RAIL_RESULT/);
  assert.match(rail, /sws-price|sws-submit-button/);

  const bottom = renderToStaticMarkup(createElement(ServiceWorkspace, {
    presentation: validatePresentation({ layout: "workspace", workspace: { title: "普通工具" } }),
    title: "普通工具",
    form: createElement("div", null, "BOTTOM_FIELDS"),
    result: createElement("div", null, "BOTTOM_RESULT"),
    onSubmit: () => {},
  }));
  assert.match(bottom, /class="sws-fields"/);
  assert.doesNotMatch(bottom, /sws-composer/);
  assert.match(bottom, /BOTTOM_FIELDS/);
  assert.match(bottom, /BOTTOM_RESULT/);
  assert.match(bottom, /sws-price|sws-submit-button/);
});

test("深色输入舱按字段语义排版，提交区和窄屏历史入口保持可用", async () => {
  const css = await readFile(fileURLToPath(new URL("../styles/service-page.css", import.meta.url)), "utf8");
  const mediaBlock = (query: string) => {
    const start = css.indexOf(query);
    assert.ok(start >= 0, `缺少 ${query}`);
    const next = css.indexOf("@media", start + query.length);
    return css.slice(start, next < 0 ? undefined : next);
  };
  const composerBase = "/* 深色 rail 的输入舱：只按字段语义突出描述和参考图，不依赖字段顺序 */";
  const composerBaseAt = css.indexOf(composerBase);
  assert.ok(composerBaseAt >= 0, "缺少深色输入舱基础规则");
  assert.match(css, /\.sws\.is-dark \.sws-fields\.sws-composer/);
  assert.match(css, /\.sws-composer \[data-field-key="prompt"\]/);
  assert.match(css, /\.sws-composer \[data-field-key="images"\]/);
  assert.match(css, /\.sws\.is-dark \.sws-fields\.sws-composer \[data-field-key="images"\] \.user-media-gallery[\s\S]*?minmax\(112px, 1fr\)/);
  assert.match(css, /\.sws\.is-dark \.sws-submit/);
  assert.match(css, /\.sws-price/);
  assert.match(css, /\.sws-submit-button/);
  assert.ok(css.indexOf("@media (max-width: 650px)") > composerBaseAt, "650px 覆盖规则必须位于 composer 基础规则之后");
  const phone = mediaBlock("@media (max-width: 650px)");
  assert.match(phone, /\.sws\.is-dark \.sws-submit/);
  assert.match(phone, /\.sws-submit-button/);
  assert.match(phone, /\.sws-composer \[data-field-key="prompt"\] \.zclient-textarea[^}]*min-height:\s*156px/);
  assert.match(phone, /\.sws-composer \[data-field-key="images"\] \.user-media-gallery[\s\S]*?grid-template-columns:\s*repeat\(2,/);
  assert.doesNotMatch(phone, /\.sws-fields\.sws-composer[^{}]*\{[^}]*display:\s*none/);
  assert.doesNotMatch(phone, /\.user-media-gallery[^{}]*\{[^}]*display:\s*none/);
});

test("历史侧栏在窄屏保留入口，快捷复用不依赖悬停", async () => {
  const css = await readFile(fileURLToPath(new URL("../styles/service-page.css", import.meta.url)), "utf8");
  const mediaBlock = (query: string) => {
    const start = css.indexOf(query);
    assert.ok(start >= 0, `缺少 ${query}`);
    const next = css.indexOf("@media", start + query.length);
    return css.slice(start, next < 0 ? undefined : next);
  };
  const narrow = mediaBlock("@media (max-width: 980px)");
  assert.match(narrow, /\.sws-history-rail/);
  assert.doesNotMatch(narrow, /\.sws-history-rail[^{]*\{[^}]*display:\s*none/);
  const phone = mediaBlock("@media (max-width: 650px)");
  assert.match(phone, /\.sws-history-quick-apply/);
  assert.match(phone, /\.sws-history-quick-apply[^{]*\{[^}]*opacity:\s*1/);
  assert.match(css, /@media \(hover:\s*none\),\s*\(pointer:\s*coarse\)\s*\{\s*\.sws-history-quick-apply\s*\{\s*opacity:\s*1/);
});
