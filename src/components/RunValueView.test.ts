import assert from "node:assert/strict";
import { test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import RunValueView, { labelForKey } from "./RunValueView";

function render(value: unknown, type?: string) {
  return renderToStaticMarkup(createElement(RunValueView, { value, type }));
}

test("JSON 字符串解析成带标签的字段而不是原样输出", () => {
  const html = render("{\"mode\":\"Ref2VA\",\"items\":[{\"seconds\":5}]}", "text");
  assert.match(html, /模式/);
  assert.match(html, /Ref2VA/);
  assert.match(html, /项目/);
  assert.match(html, /共 1 项/);
  assert.doesNotMatch(html, /\{&quot;mode|\{"mode/);
});

test("嵌套对象里的 JSON 字符串也会解析", () => {
  const html = render({ request: "{\"seed\":7,\"prompt\":\"hello\"}" });
  assert.match(html, /请求内容/);
  assert.match(html, /随机种子/);
  assert.match(html, /提示词/);
  assert.doesNotMatch(html, /\{&quot;seed|\{"seed/);
});

test("长文本默认折叠并给出字数", () => {
  const html = render("x".repeat(2000), "text");
  assert.match(html, /展开全文（2000 字）/);
  assert.doesNotMatch(html, /x{1500}/);
});

test("文本里的字面量换行转义按换行显示", () => {
  const html = render("第一行\\n第二行", "text");
  assert.ok(html.includes("第一行\n第二行"));
});

test("常见字段名有中文标签", () => {
  assert.equal(labelForKey("prompt"), "提示词");
  assert.equal(labelForKey("shots"), "分镜");
  assert.equal(labelForKey("request"), "请求内容");
});
