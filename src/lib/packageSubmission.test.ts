import assert from "node:assert/strict";
import { jest, test } from "bun:test";
import { AccessApiError, accessApi } from "./accessApi";
import { checkPackageSlot, failureBanner, ownsPackageSlot, pendingPackages, receiptStatus, rejectedPackagePost,
  releasePackageSlot, reservePackageSlot } from "./packageSubmission";

function storageFixture(): Storage {
  const data = new Map<string, string>();
  return { get length() { return data.size; }, key: i => [...data.keys()][i] ?? null,
    getItem: k => data.get(k) ?? null, setItem: (k, v) => { data.set(k, v); },
    removeItem: k => { data.delete(k); }, clear: () => { data.clear(); } };
}
// The actual cross-document lock manager is exercised by the browser smoke.
const session = new AbortController().signal;
const lock = { request: async (_name: string, callback: () => unknown) => callback() } as unknown as LockManager;
const scope = { packageId: "test:service", operation: "submit" } as const;

test("an unresolved operation blocks changed inputs; other users, services and operations keep independent slots", async () => {
  const storage = storageFixture();
  const one = await reservePackageSlot(storage, "one:two", scope, session, lock);
  assert.deepEqual(pendingPackages(storage, "one:two"), [one]);
  await assert.rejects(reservePackageSlot(storage, "one:two", scope, session, lock), /当前输入没有提交/);
  assert.deepEqual(pendingPackages(storage, "one"), []);
  for (const [actor, slot] of [["one", scope], ["one:two", { ...scope, operation: "run_segment" }],
    ["one:two", { ...scope, packageId: "other" }]] as const) {
    assert.notEqual((await reservePackageSlot(storage, actor, slot, session, lock)).runId, one.runId);
  }
  await releasePackageSlot(storage, "one:two", { ...one, runId: crypto.randomUUID() }, session, lock);
  assert.ok(ownsPackageSlot(storage, "one:two", one), "a late response must not clear another intent");
  await releasePackageSlot(storage, "one:two", one, session, lock);
  assert.doesNotThrow(() => checkPackageSlot(storage, "one:two", scope));
  assert.equal(storage.length, 3);
});

test("only exact first-POST pre-admission errors are definite", () => {
  for (const [status, code] of [[400, "INVALID_INPUT_OPTION"], [400, "REQUIRED_INPUT_MISSING"],
    [400, "PACKAGE_INPUT_INVALID"], [402, "CREDIT_INSUFFICIENT"], [403, "PACKAGE_ACCESS_DENIED"]] as const) {
    assert.ok(rejectedPackagePost(new AccessApiError("fixture", status, code)));
  }
  for (const [status, code] of [[0, "RESPONSE_UNKNOWN"], [404, "OBJECT_NOT_FOUND"], [403, "UNKNOWN"],
    [409, "PACKAGE_BUSY"], [429, "RATE_LIMITED"], [500, "CREDIT_INSUFFICIENT"], [502, ""]] as const) {
    assert.equal(rejectedPackagePost(new AccessApiError("fixture", status, code)), false);
  }
  assert.equal(rejectedPackagePost(new Error("untyped")), false);
});

test("accepted does not mean successful; confirmation and partial outcomes stay distinct", () => {
  const base = { packageRunId: "id", packageId: "pkg", title: "Fixture", createdAt: "" };
  for (const [status, stage, label] of [["waiting_confirm", "waiting_confirm", "等你确认"],
    ["completed_with_errors", "completed", "部分完成"], ["failed", "failed", "运行未成功"], ["cancelled", "cancelled", "已取消"]]) {
    assert.equal(receiptStatus({ ...base, status, stage }), label);
  }
});

test("failed runs surface the error code and child run id without leaking raw text", () => {
  const base = { packageRunId: "id", packageId: "pkg", title: "Fixture", createdAt: "", status: "failed", stage: "failed" };
  assert.equal(receiptStatus({ ...base, errorCode: "CODE_EXECUTION_FAILED", errorRunId: "run-child-7" }),
    "运行未成功（失败原因: CODE_EXECUTION_FAILED · 子运行 run-child-7）");
  assert.equal(receiptStatus({ ...base, errorCode: "CODE_EXECUTION_FAILED" }), "运行未成功（失败原因: CODE_EXECUTION_FAILED）");
  assert.equal(receiptStatus({ ...base, errorRunId: "run-child-7" }), "运行未成功（失败原因: 未知 · 子运行 run-child-7）");
  // 非失败状态不显示失败原因
  assert.equal(receiptStatus({ ...base, status: "completed", stage: "completed", errorCode: "X", errorRunId: "r" }), "已完成");
  // 没有结构化诊断时保持原样
  assert.equal(receiptStatus(base), "运行未成功");
  // banner 优先展示「失败原因: code · 子运行 id」，并附可读文案
  assert.equal(
    failureBanner({ ...base, error: "对白标签不完整", errorCode: "CODE_EXECUTION_FAILED", errorRunId: "run-child-7" }),
    "失败原因: CODE_EXECUTION_FAILED · 子运行 run-child-7：对白标签不完整",
  );
  assert.equal(failureBanner({ ...base, error: "普通失败" }), "普通失败");
  assert.equal(failureBanner(base), "运行未成功");
});

test("an unreadable stored ID is never overwritten and raw input is not displayed", async () => {
  const storage = storageFixture();
  await reservePackageSlot(storage, "one", scope, session, lock);
  storage.setItem(storage.key(0)!, "unreadable fixture");
  assert.deepEqual(pendingPackages(storage, "one"), []);
  await assert.rejects(reservePackageSlot(storage, "one", scope, session, lock), /当前输入没有提交/);
  assert.equal(storage.getItem(storage.key(0)!), "unreadable fixture");
});

test("unavailable locking or a cancelled account never reserves an ID", async () => {
  const storage = storageFixture();
  await assert.rejects(reservePackageSlot(storage, "one", scope, session, {} as LockManager), /Web Locks/);
  await assert.rejects(reservePackageSlot(storage, "one", scope, AbortSignal.abort(), lock));
  assert.equal(storage.length, 0);
});

test("an aborted package context's 401 does not sign out the new session; a current 401 still does", async () => {
  const events = new EventTarget(), original = Object.getOwnPropertyDescriptor(globalThis, "window");
  let logouts = 0;
  events.addEventListener("zane-auth-required", () => { logouts++; });
  Object.defineProperty(globalThis, "window", { configurable: true, value: events });
  const fetchSpy = jest.spyOn(globalThis, "fetch").mockImplementation((async () => Response.json({ error: "fixture" }, { status: 401 })) as unknown as typeof fetch);
  try {
    await assert.rejects(accessApi("/fixture", { signal: AbortSignal.abort() }, "fixture-old"), AccessApiError);
    assert.equal(logouts, 0);
    await assert.rejects(accessApi("/fixture", { signal: new AbortController().signal }, "fixture-current"), AccessApiError);
    assert.equal(logouts, 1);
  } finally {
    fetchSpy.mockRestore();
    if (original) Object.defineProperty(globalThis, "window", original);
    else Reflect.deleteProperty(globalThis, "window");
  }
});
