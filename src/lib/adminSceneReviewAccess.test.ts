import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("admin scene-review entry is gated by the server session, not client role flags", async () => {
  const [app, sidebar, component, routes, root] = await Promise.all([
    readFile("src/App.tsx", "utf8"),
    readFile("src/components/Sidebar.tsx", "utf8"),
    readFile("src/features/AdminSceneReview.tsx", "utf8"),
    readFile("server/api/accessRoutes.ts", "utf8"),
    readFile("src/Application.tsx", "utf8"),
  ]);

  assert.match(root, /user\.role === "admin" && mode === "admin"/, "管理后台本身只从服务端会话账号进入");
  assert.match(sidebar, /page === "sceneReview"/, "管理导航包含场景包审核台入口");
  assert.match(app, /page === "sceneReview" && <AdminSceneReview/, "入口页面只在管理后台 App 内渲染");
  assert.match(component, /\/api\/v1\/admin\/scene-review\/access/, "组件先向服务端核验会话");
  assert.match(component, /result\.user\.role !== "admin"/, "服务端回执的非管理员被组件拒绝");
  assert.match(component, /先从服务端读取当前会话的管理员身份/, "注释说明入口依据服务端会话校验");
  assert.match(component, /function AdminSceneReview\(\{ onBack, onLogout \}/, "组件参数没有可自报管理员身份的字段");
  assert.match(routes, /\/api\/v1\/admin\/scene-review\/access/, "服务端提供会话核验入口");
  assert.match(routes, /authorizeAdmin\(\)/, "服务端核验入口显式要求管理员身份");
});
