import assert from "node:assert/strict";
import test from "node:test";
import {
  buildPackageAdminUiUrl,
  countPackageRunsByStatus,
  extractAdminRunPackages,
  filterPackageRuns,
  parseRunsHash,
  type AdminPackageRunSummary,
} from "./adminPackageRuns";

test("extractAdminRunPackages 只提取已启用且声明 adminRuns.enabled 的场景包", () => {
  const list = extractAdminRunPackages([
    {
      packageId: "drama_studio",
      title: "短剧工坊（全链路）",
      enabled: true,
      status: "ok",
      adminRuns: { enabled: true, label: "短剧工坊", description: "短剧任务", uiEntry: "admin-ui/index.html" },
    },
    {
      packageId: "disabled_pkg",
      title: "已禁用包",
      enabled: false,
      status: "disabled",
      adminRuns: { enabled: true, label: "已禁用" },
    },
    {
      packageId: "no_reg_pkg",
      title: "未注册包",
      enabled: true,
      status: "ok",
    },
  ]);
  assert.deepEqual(list, [
    { packageId: "drama_studio", label: "短剧工坊", description: "短剧任务", uiEntry: "admin-ui/index.html" },
  ]);
  assert.equal(
    buildPackageAdminUiUrl("drama_studio", "admin-ui/index.html"),
    "/api/v1/code-packages/drama_studio/admin-ui/index.html?packageId=drama_studio",
  );
});

test("parseRunsHash 正确解析普通运行记录与场景包子菜单路由", () => {
  assert.deepEqual(parseRunsHash("#/runs"), { isRuns: true, packageId: null });
  assert.deepEqual(parseRunsHash("#/runs/package/drama_studio"), { isRuns: true, packageId: "drama_studio" });
  assert.deepEqual(parseRunsHash("#/home"), { isRuns: false, packageId: null });
});

test("countPackageRunsByStatus 与 filterPackageRuns 按状态与关键字过滤", () => {
  const items: AdminPackageRunSummary[] = [
    {
      packageRunId: "pr-1",
      packageId: "drama_studio",
      status: "completed",
      billable: false,
      maxReservedCreditsUnits: 0,
      settledCreditsUnits: 0,
      createdAt: "2026-12-22T01:00:00Z",
      updatedAt: "2026-12-22T01:01:00Z",
      view: {
        title: "我家猫有点大 · 第1集 · s01 · 分段出片",
        subtitle: "分段出片 · 9:16",
        badges: [{ label: "分段出片", tone: "accent" }],
        summaryFields: [{ label: "剧名", value: "我家猫有点大" }],
        sections: [],
      },
    },
    {
      packageRunId: "pr-2",
      packageId: "drama_studio",
      status: "failed",
      billable: false,
      maxReservedCreditsUnits: 0,
      settledCreditsUnits: 0,
      createdAt: "2026-12-22T02:00:00Z",
      updatedAt: "2026-12-22T02:01:00Z",
      view: {
        title: "另一部剧 · 分镜设计",
        subtitle: "分镜拆段",
        badges: [{ label: "分镜设计", tone: "accent" }],
        summaryFields: [],
        sections: [],
      },
    },
  ];
  assert.deepEqual(countPackageRunsByStatus(items), { all: 2, running: 0, completed: 1, failed: 1 });
  assert.equal(filterPackageRuns(items, "completed", "猫").length, 1);
  assert.equal(filterPackageRuns(items, "failed", "猫").length, 0);
});
