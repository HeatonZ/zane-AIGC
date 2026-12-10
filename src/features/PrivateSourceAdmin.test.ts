import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import PrivateSourceAdmin from "./PrivateSourceAdmin.js";
import { ApiError } from "../lib/api.js";
import { gateAfterLogout, gateAfterSettingsError, PrivateSourceGate } from "./PrivateSourceSession.js";

test("私有设置仅向已启用的管理员呈现受限表单，其他账号仍能退出", () => {
  const render = (role: "admin" | "user", enabled: boolean) => renderToStaticMarkup(createElement(PrivateSourceAdmin, {
    account: { displayName: "测试账号", role, enabled }, onLogout: () => {}, onSettingsError: () => false,
  }));
  const admin = render("admin", true);
  assert.match(admin, /重新读取/);
  assert.match(admin, /仅保存配置，不检查或运行模型/);
  for (const denied of [render("user", true), render("admin", false)]) {
    assert.match(denied, /无权访问/);
    assert.match(denied, /退出登录/);
    assert.doesNotMatch(denied, /<form\b|重新读取/);
  }
});

const gate = (page: ReturnType<typeof gateAfterLogout>) =>
  renderToStaticMarkup(createElement(PrivateSourceGate, { page, onLogin: () => {} }));

test("退出必须有明确回执：即使 HTTP 成功，模糊正文也只显示人工核对", () => {
  assert.match(gate(gateAfterLogout({ loggedOut: true })), /name="password"/);
  for (const value of [null, {}, { loggedOut: false }, { loggedOut: "true" }]) {
    const html = gate(gateAfterLogout(value));
    assert.match(html, /未能确认退出结果/);
    assert.doesNotMatch(html, /<form\b|connection-settings|重新读取/);
  }
});

test("设置请求失权即撤下原管理表单，版本冲突和一般写入错误不是身份变化", () => {
  for (const [status, code] of [[401, "AUTH_REQUIRED"], [401, "ACCOUNT_DISABLED"], [403, "ADMIN_REQUIRED"], [409, "IDENTITY_CHANGED"]] as const) {
    const page = gateAfterSettingsError(new ApiError(code, status, code));
    assert.ok(page);
    assert.doesNotMatch(gate(page), /connection-settings|重新读取|保存 Qwen3-TTS 设置/);
    assert.match(gate(page), status === 401 ? /会话已失效/ : /重新确认身份/);
  }
  for (const [status, code] of [[403, "INVALID_REQUEST_ORIGIN"], [409, "RESOURCE_REVISION_CONFLICT"], [503, "QWEN_TTS_WRITE_UNCONFIRMED"]] as const)
    assert.equal(gateAfterSettingsError(new ApiError(code, status, code)), undefined);
});
