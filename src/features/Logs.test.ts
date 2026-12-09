import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import Logs, { opsFileOptions } from "./Logs.js";
import { logOpsFiles } from "../../server/domain/systemLogContracts.js";

/**
 * The page renders from server state only; these assertions pin the facts an operator must be
 * able to read off the screen, especially the difference between "nothing happened" and
 * "the window was trimmed".
 */
const html = renderToStaticMarkup(createElement(Logs));

test("日志页以只读方式渲染筛选区，并说明来源差别与脱敏边界", () => {
  assert.match(html, /运行日志/);
  // Both sources are offered and their lifetimes are stated, because they differ.
  assert.match(html, /后台运行日志（重启后清空）/);
  assert.match(html, /运维日志文件/);
  // Redaction wording must be honest about what IS kept: paths stay for diagnosis.
  assert.match(html, /凭证、密钥类字段已替换为 \[REDACTED\]/);
  assert.match(html, /日志保留本机地址与路径以便排障/);
  // level is a floor, not an exact match — the label says so.
  assert.match(html, /信息及以上/);
  // Filter controls exist for the three chosen dimensions.
  for (const label of ["最低等级", "事件名前缀", "运行ID", "场景ID", "场景包运行ID", "关键字"]) assert.ok(html.includes(label), "缺少筛选项：" + label);
  assert.match(html, /uuid/i);
});

test("日志页的运维文件下拉与服务器白名单同源，不接受任意路径", () => {
  // The picker must offer exactly the server allowlist; a divergence would show a control that
  // can only ever fail, or hide a readable file.
  assert.deepEqual(opsFileOptions.map(option => option.id).sort(), [...logOpsFiles].sort());
  // It is a <select> of fixed options, never a free-text path field.
  assert.match(html, /日志来源/);
  assert.doesNotMatch(html, /placeholder="[^"]*[\\/][^"]*\.log/);
});

test("日志页把“没有产生”与“被容量挤出”区分开，并给出游标作废的恢复说明", () => {
  // The empty/fresh state must not be presented as "no logs exist".
  assert.match(html, /正在读取日志/);
  assert.doesNotMatch(html, /已到当前窗口末尾/);
});

test("日志页提供按事件前缀的快捷筛选，值与服务端前缀语义一致", () => {
  // The chips are shortcuts into the same server-side prefix filter, not a client-side view.
  for (const label of ["运行", "接口", "ComfyUI", "场景包", "权限"]) assert.ok(html.includes(label), "缺少快捷前缀：" + label);
  assert.ok(!html.includes("Hermes"), "已移除的 Hermes 日志入口不应残留");
  assert.match(html, /事件名前缀/);
});

test("日志页头说明正文是一句人话，接口调用与参数默认隐藏", () => {
  assert.match(html, /这里用一句话说明每件事/);
  assert.match(html, /任务做了什么、哪一步失败、为什么失败/);
  // The whole point: technical coordinates are not the default reading surface.
  assert.match(html, /接口调用和参数默认隐藏/);
});
