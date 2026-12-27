import assert from "node:assert/strict";
import { test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import SceneSelectionOptions from "./SceneSelectionOptions";
const render = (props: Parameters<typeof SceneSelectionOptions>[0]) => renderToStaticMarkup(createElement("select", { value: props.scenes.some(item => item.id === props.selectedId) ? props.selectedId : "", onChange: () => {} }, createElement(SceneSelectionOptions, props)));
test("全空只有一个可读禁用选项，不留空白或旧场景选项", () => {
  const html = render({ scenes: [], selectedId: "retired" });
  assert.equal((html.match(/<option/g) ?? []).length, 1);
  assert.match(html, /没有可执行场景/);
  assert.match(html, /disabled/);
  assert.doesNotMatch(html, /value="retired"/);
});
test("有可用项时旧选择用禁用提示代替，不假装已选第一个", () => {
  const html = render({ scenes: [{ id: "good", title: "可用场景" }], selectedId: "retired" });
  assert.match(html, /当前场景不可执行/);
  assert.match(html, /value="good"/);
  assert.doesNotMatch(html, /value="retired"/);
});
test("加载失败优先展示原因，不把旧目录当成可用目录", () => {
  assert.match(render({ scenes: [], notice: "能力目录读取失败" }), /能力目录读取失败/);
});
test("合法选择只包含实际场景，可选占位提示非空白", () => {
  const html = render({ scenes: [{ id: "good", title: "可用场景" }], selectedId: "good" });
  assert.equal((html.match(/<option/g) ?? []).length, 1);
  assert.match(html, /可用场景/);
  assert.match(render({ scenes: [{ id: "good", title: "可用场景" }], placeholder: "选择子场景" }), /选择子场景/);
});
