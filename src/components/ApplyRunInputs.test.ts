import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";

/** 取出 applyRunInputs 函数体：按大括号配平截取，不靠「下一个函数名」猜边界。 */
function functionBody(source: string, signature: string): string {
  const start = source.indexOf(signature);
  assert.ok(start >= 0, `找不到 ${signature}`);
  const braceStart = source.indexOf("{", start);
  let depth = 0;
  for (let index = braceStart; index < source.length; index += 1) {
    const char = source[index];
    if (char === "{") depth += 1;
    else if (char === "}") {
      depth -= 1;
      if (depth === 0) return source.slice(braceStart, index + 1);
    }
  }
  throw new Error(signature + " 函数体没有闭合");
}
const applyRunInputsBody = (source: string) => functionBody(source, "async function applyRunInputs");

test("字段标签带有稳定语义标记，媒体、JSON 和普通字段仍走原渲染路径", async () => {
  const portal = await readFile("src/features/UserPortal.tsx", "utf8");
  const body = functionBody(portal, "function renderMultiTurnField");
  assert.match(body, /data-field-key=\{field\.key\}/);
  assert.match(body, /data-field-type=\{field\.type\}/);
  assert.match(body, /UserMediaInput/);
  assert.match(body, /ServiceJsonField/);
  assert.match(body, /updatePackageValue/);
});

test("工作台就地套用参数：走同一份 reusableInputs 校验，不跳页重开服务", async () => {
  const portal = await readFile("src/features/UserPortal.tsx", "utf8");
  const body = applyRunInputsBody(portal);
  // 必须调用共用的校验函数，而不是自己判断字段是否合法。
  assert.match(portal, /import \{ reusableInputs \} from "\.\.\/lib\/packageRunInputs"/);
  assert.match(body, /reusableInputs\(page\.inputs as never, activePackage\.fields as never\)/);
  // 读的是该次运行的原始输入快照（字段与值都取自提交当时）。
  assert.match(body, /\/api\/v1\/self\/package-runs\/" \+ encodeURIComponent\(packageRunId\) \+ "\/inputs/);
  // 就地填回表单：合并默认值 + 重新预检。
  assert.match(body, /const next = \{ \.\.\.activePackage\.inputDefaults, \.\.\.reusable\.values \}/);
  assert.match(body, /setPackageValues\(next\)/);
  assert.match(body, /refreshEstimate\(next\)/);
  assert.doesNotMatch(body, /openPackage\(/, "就地套用不应重新打开服务（会丢掉当前工作台状态）");
  // 复用了哪些、丢了哪些必须说清楚，不能静默少填。
  assert.match(body, /setNotice\(reusable\.notice\)/);
});

test("结果区与历史侧栏都提供套用入口；读取期间按钮禁用，避免连点重复请求", async () => {
  const portal = await readFile("src/features/UserPortal.tsx", "utf8");
  assert.match(portal, /function workspaceResultActions/);
  assert.match(portal, /套用这次输入/);
  assert.match(portal, /sws-history-quick-apply/);
  assert.match(portal, /disabled=\{Boolean\(reuseBusy\)\}/);
  assert.match(portal, /resultActions=\{workspaceResultActions\(\)\}/);
  const workspace = await readFile("src/components/ServiceWorkspace.tsx", "utf8");
  assert.match(workspace, /resultActions\?: ReactNode/);
  assert.match(workspace, /sws-canvas-actions/);
});

test("历史侧栏包含进行中、已完成与失败任务，并按当前服务过滤", async () => {
  const portal = await readFile("src/features/UserPortal.tsx", "utf8");
  const body = functionBody(portal, "function workspaceHistoryRail");
  // 只展示当前打开服务的历史：packageRuns 是当前用户所有包的运行。
  assert.match(body, /activePackage\??\.packageId/);
  assert.match(body, /filter\(/);
  // 三种状态都进列表，进行中不是「等完成才出现」。
  assert.match(body, /queued/);
  assert.match(body, /running/);
  assert.match(body, /waiting_confirm/);
  assert.match(body, /completed/);
  assert.match(body, /failed|cancelled/);
  // 行、状态、进度、占位与快捷复用使用 ServiceWorkspace 约定的 class。
  assert.match(body, /sws-history-row/);
  assert.match(body, /sws-history-status/);
  assert.match(body, /data-tone=\{tone\}/);
  assert.match(body, /sws-history-progress/);
  assert.match(body, /sws-history-state/);
  assert.match(body, /sws-history-quick-apply/);
  assert.match(body, /HistoryThumb/);
  assert.match(body, /applyRunInputs/);
  // 状态筛选与空态、底部出口。
  assert.match(portal, /HistoryFilter/);
  assert.match(portal, /进行中/);
  assert.match(portal, /已完成/);
  assert.match(portal, /失败/);
  assert.match(body, /sws-history-empty/);
  assert.match(body, /sws-history-more/);
  assert.match(body, /navigateToPage\("results"\)/);
  // 活动/失败/无媒体行不能拿缩略图冒充结果。
  assert.match(body, /stage === "completed"/);
});

test("选中活动任务后继续轮询，历史侧栏有进行中任务时自动刷新", async () => {
  const portal = await readFile("src/features/UserPortal.tsx", "utf8");
  // 轮询不能再依赖「刚刚提交」的 startedAt：从历史里选中的活动任务同样要更新。
  assert.doesNotMatch(portal, /setStartedAt|\[startedAt/);
  assert.match(portal, /if \(!packageRun\) return;/);
  assert.match(portal, /if \(!\["queued", "running", "waiting_confirm"\]\.includes\(packageRun\.status\)\) return;/);
  // 打开服务时清空上一包的结果，避免串包。
  assert.match(portal, /setActivePackage\(detail\);[\s\S]{0,600}?setPackageRun\(undefined\);/);
  // rail 模式：有活动任务时每 3 秒刷新列表，页面隐藏时跳过。
  assert.match(portal, /historyPlacement === "rail"/);
  assert.match(portal, /setInterval\(/);
  assert.match(portal, /3000/);
  assert.match(portal, /document\.hidden/);
});

test("生图只保留描述与参考图：关闭快捷风格入口，结果操作复用选中任务", async () => {
  const portal = await readFile("src/features/UserPortal.tsx", "utf8");
  const fields = functionBody(portal, "function serviceFields");
  assert.match(fields, /showQuickStarts !== false/);
  assert.match(fields, /ServiceQuickStarts/);
  const actions = functionBody(portal, "function workspaceResultActions");
  assert.match(actions, /套用这次输入/);
  // 工作台按 presentation 选择 rail 或原有底部历史。
  assert.match(portal, /historyPlacement === "rail"/);
  assert.match(portal, /history=\{.*workspaceHistoryRail\(\)/);
});

test("套用不改变计费与审核路径：只填表单，不提交也不创建运行", async () => {
  const portal = await readFile("src/features/UserPortal.tsx", "utf8");
  const body = applyRunInputsBody(portal);
  assert.doesNotMatch(body, /submitPackage\(/, "套用参数不应直接提交运行");
  assert.doesNotMatch(body, /\/runs"/, "套用参数不应创建运行");
});
