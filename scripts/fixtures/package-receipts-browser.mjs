// Runs in an isolated browser profile. The iframe loads the real /app entry bundle.
let frame = document.querySelector("iframe");
const doc = () => frame.contentDocument;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const passed = [], posts = [], reads = [], rows = new Map();
const check = (condition, message) => { if (!condition) throw Error(message); };
const wait = async (fn, message) => {
  const start = Date.now();
  do { const value = fn(); if (value) return value; await sleep(20); } while (Date.now() - start < 6500);
  throw Error(message + " | " + (doc()?.body?.innerText || "").slice(0, 500));
};
const btn = label => [...doc().querySelectorAll("button")].find(node => node.textContent.trim() === label && !node.disabled);
const click = async label => (await wait(() => btn(label), "Missing button: " + label)).click();
const text = () => doc()?.body?.innerText || "";
const slots = () => Object.entries(localStorage).filter(([key]) => key.startsWith("zane-studio:package-intent:"));
const reply = (data, status = 200) => Response.json(data, { status });
let actor = "fixture-a", post = "lost", lookup = "missing", gotRead, gotPost;
let selectedActor = actor;
let delayedContext, failHistoryReadFor, catalogue, catalogueDetail;
function delayContext401(who, route) {
  const started = Promise.withResolvers(), release = Promise.withResolvers();
  delayedContext = { who, route, started, release };
  return { started: started.promise, release: release.resolve };
}
const products = ["studio", "legacy", "episodes"].map(id => ({ packageId: id, title: "Fixture " + id,
  source: id === "legacy" ? "config" : "code", ...(id === "legacy" ? { versionId: "published-test-version" } : {}),
  version: "1", itemCount: 1, fields: [], inputDefaults: { prompt: "fixture-draft-not-for-storage" }, steps: [],
  presentation: id === "legacy" ? {} : { layout: "workspace", workspace: id === "episodes" ?
    { multiTurn: { stateKey: "episodes", identityFields: ["series", "episode_no"], createFields: [], segmentFields: ["segment"], results: { keyField: "segment" } } } : {} } }));
const episodeState = { key: "episodes", revision: 1, value: { episodes: { "test #1": { series: "test", episode_no: "1",
  segments: { S1: { status: "completed", activeTakeId: "take-2", takes: [{ takeId: "take-1", status: "completed" }, { takeId: "take-2", status: "completed" }] } } } } } };
const record = (id, pkg) => ({ packageRunId: id, packageId: pkg, status: "waiting_confirm", stage: "waiting_confirm",
  title: "Fixture " + pkg, createdAt: "2000-01-01T00:00:00Z", progress: { total: 1, completed: 0, current: 1 } });
window.mockApi = async (path, init = {}) => {
  const url = new URL(path, location.href), p = url.pathname, who = new Headers(init.headers).get("X-Zane-Actor");
  if (url.origin !== location.origin || !p.startsWith("/api/")) throw Error("Unexpected fixture request");
  if (p === "/api/auth/status") return reply({ initialized: true, entryMode: "full" });
  if (p === "/api/v1/self/account" || p === "/api/auth/login") return reply({ user: { id: actor, role: "user", displayName: "Fixture" } });
  if (p === "/api/v1/self/runtime-release") return reply({ releaseId: "fixture" });
  if (p === "/api/v1/self/credits") return reply({ balance: 10, reserved: 0, available: 10 });
  if (p === "/api/v1/self/packages") return catalogue ? catalogue(who, url.searchParams.get("cursor"), init.signal) : reply({ packages: products });
  if (p === "/api/v1/self/package-runs" && failHistoryReadFor && who === failHistoryReadFor) {
    failHistoryReadFor = undefined;
    return reply({ error: "fixture history unavailable" }, 503);
  }
  if (p === "/api/v1/self/runs" || p === "/api/v1/self/package-runs") return reply({ items: [], hasMore: false });
  const pkg = /^\/api\/v1\/self\/packages\/([^/]+)(?:\/(runs|state|prepare))?$/.exec(p);
  if (pkg) {
    const item = products.find(item => item.packageId === pkg[1]);
    if (!pkg[2]) return catalogueDetail ? catalogueDetail(init.signal) : reply(item);
    if (delayedContext?.who === who && delayedContext.route === pkg[2]) {
      const gate = delayedContext; delayedContext = undefined;
      gate.started.resolve(); await gate.release.promise;
      return reply({}, 401);
    }
    if (pkg[2] === "state") return reply(episodeState);
    if (pkg[2] === "prepare") return reply({ costPlan: { total: 1 } });
    const body = JSON.parse(init.body), id = body.packageRunId;
    if (!slots().some(([, value]) => value === id)) throw Error("No durable ID before POST");
    posts.push({ id, who, pkg: pkg[1], body });
    const r = record(id, pkg[1]); rows.set(who + "/" + id, r);
    if (post === "lost") throw new TypeError("fixture: lost acknowledgement");
    if (post === "gateway") return reply({}, 503);
    if (post === "unreadable") return new Response("unreadable", { status: 202 });
    if (post === "busy") return reply({ code: "PACKAGE_BUSY" }, 409);
    if (post === "reject") return reply({ code: "CREDIT_INSUFFICIENT", error: "fixture: credit rejected" }, 402);
    if (post === "mismatch") return reply({ created: false, packageRun: { ...r, packageRunId: "different" } }, 202);
    if (post === "deferred") await new Promise(resolve => { gotPost = resolve; });
    return reply({ created: true, packageRun: r }, 202);
  }
  // Only the history listing fails: the accepted result can still read its own input snapshot.
  const inputs = /^\/api\/v1\/self\/package-runs\/([^/]+)\/inputs$/.exec(p);
  if (inputs) {
    check(!init.method || init.method === "GET", "Input snapshot read used a write");
    const row = rows.get(who + "/" + inputs[1]);
    if (!row) return reply({ code: "OBJECT_NOT_FOUND" }, 404);
    return reply({ packageRunId: row.packageRunId, packageId: row.packageId, versionId: "published-test-version",
      runId: row.packageRunId, revision: "fixture-inputs-1", total: 0, inputs: [], hasMore: false });
  }
  const detail = /^\/api\/v1\/self\/package-runs\/([^/]+)$/.exec(p);
  if (detail) {
    check(!init.method || init.method === "GET", "Receipt read used a write");
    const id = detail[1], row = rows.get(who + "/" + id);
    reads.push({ who, id });
    if (lookup === "missing" || !row) return reply({ code: "OBJECT_NOT_FOUND" }, 404);
    if (lookup === "forbidden") return reply({}, 403);
    if (lookup === "unreadable") return new Response("unreadable", { status: 200 });
    if (lookup === "deferred-unauthorized") {
      await new Promise(resolve => { gotRead = resolve; });
      return reply({}, 401);
    }
    if (lookup === "unauthorized") return reply({}, 401);
    if (lookup === "mismatch") return reply({ ...row, packageId: "another" });
    if (lookup === "deferred") await new Promise(resolve => { gotRead = resolve; });
    return reply(row);
  }
  return reply({ code: "FIXTURE_NOT_FOUND" }, 404);
};
async function open(who, pkg = "studio") {
  actor = who;
  const old = frame.contentDocument;
  // The query forces a document reload even if only the service hash changes.
  frame.src = "/app?fixture=" + Math.random() + "#service=" + pkg;
  await wait(() => frame.contentDocument !== old && text().includes("Fixture " + pkg), "Workstation did not mount: " + pkg);
}
async function switchAccount(next) {
  frame.contentWindow.dispatchEvent(new frame.contentWindow.Event("zane-auth-required"));
  await wait(() => btn("登录"), "No sign-in screen"); actor = next;
  doc().querySelector("form").dispatchEvent(new frame.contentWindow.Event("submit", { bubbles: true, cancelable: true }));
  await wait(() => doc().querySelector(".zclient-main") && !btn("登录"), "New account not mounted");
}
const confirm = async (label = "开始生成") => { await click(label); await click("确认提交"); };
const pending = () => wait(() => btn("查询原提交"), "No pending receipt with a read-only action");
const pass = name => passed.push(name);
try {
  await open(actor);
  await click("开始生成"); await click("取消"); await wait(() => btn("开始生成"), "Cancellation left busy");
  check(!posts.length && !slots().length, "Cancellation wrote an intent");
  await confirm(); await pending();
  const first = posts[0];
  check(posts.length === 1 && first.who === actor && reads.some(r => r.id === first.id), "Lost receipt not reconciled by original ID");
  check(slots().length === 1 && slots()[0][1] === first.id && !JSON.stringify(slots()).includes("fixture-draft"), "Payload persisted");
  await click("开始生成"); await wait(() => text().includes("当前输入没有提交"), "Repeat form allowed");
  check(posts.length === 1, "Duplicate from same form"); pass("lost response and double click: one POST, ID only");

  await open("fixture-b"); check(!text().includes("回执待确认") && !reads.some(r => r.who === actor && r.id === first.id), "Cross-account receipt");
  post = "ok"; await confirm(); await wait(() => posts.length === 2 && btn("开始生成"), "Independent account could not submit");
  check(posts[1].who === "fixture-b" && posts[1].id !== first.id && slots().length === 1, "Account scopes not isolated");
  lookup = "mismatch"; await open(selectedActor); await pending();
  check(slots().some(([, id]) => id === first.id), "Wrong package cleared original receipt");
  lookup = "deferred"; await click("查询原提交"); await wait(() => gotRead, "Read was not issued");
  check(slots().length === 1, "Deferred read cleared too early"); gotRead();
  await wait(() => text().includes("等你确认") && btn("查看这次运行"), "Waiting for confirmation was mislabeled");
  check(posts.length === 2 && slots().length === 0, "Readback wrote another run");
  pass("reload, account isolation, wrong/deferred GET and eventual status");

  await open(selectedActor, "legacy"); post = "reject";
  await confirm(); await wait(() => text().includes("credit rejected"), "Definitive rejection not shown");
  check(!slots().length && posts[2].body.versionId === "published-test-version", "Legacy rejection did not release slot");
  post = "deferred"; await confirm(); await wait(() => gotPost, "Expected deferred POST");
  const fourth = posts[3]; check(fourth.id !== posts[2].id && slots()[0][1] === fourth.id, "Fresh confirmed intent did not get new ID");
  failHistoryReadFor = actor; gotPost();
  await wait(() => !slots().length && text().includes("我的作品") && text().includes("已提交成功，列表刷新失败"), "Accepted result confused with failed history refresh");
  // The input component renders inside a collapsed details section; innerText omits its contents.
  await wait(() => doc().querySelector('.business-inputs .run-empty-state')?.textContent.includes("这个服务没有输入字段"), "Accepted run input snapshot did not load");
  check(posts.length === 4, "History refresh sent another POST: " + posts.length);
  const alertsAfterAcceptance = [...doc().querySelectorAll('[role="alert"]')].map(el => el.textContent.trim());
  check(!alertsAfterAcceptance.length, "History failure appeared as rejection: " + alertsAfterAcceptance.join(" | "));
  pass("legacy product: rejection, published version and accepted receipt despite subsequent history failure");

  await open(selectedActor);
  const proto = frame.contentWindow.Storage.prototype, original = proto.setItem;
  proto.setItem = function(k, v) { if (k.includes("package-intent:")) throw new frame.contentWindow.DOMException("storage unavailable", "QuotaExceededError"); return original.call(this, k, v); };
  await confirm(); await wait(() => text().includes("本次没有发送"), "No storage failure message");
  check(posts.length === 4, "POST despite storage failure"); proto.setItem = original;
  pass("storage failure stops before POST");

  await open("fixture-multiturn", "episodes");
  lookup = "missing"; post = "busy";
  (await wait(() => doc().querySelector("[data-episode-key]"), "Missing episode")).click();
  (await wait(() => doc().querySelector("[data-segment-key='S1']"), "Missing segment")).click();
  await confirm("出这一段"); await pending();
  check(posts.at(-1).body.inputValues.action === "run_segment" && slots().length === 1, "Segment missing its own intent");
  post = "mismatch"; await click("设为当前"); await wait(() => slots().length === 2 && text().includes("切换版本"), "Mismatched accepted take was cleared");
  check(posts.at(-1).body.inputValues.action === "select_take", "Take path not verified");
  await click("+ 新建剧集"); post = "lost"; await click("创建剧集");
  await wait(() => slots().length === 3 && text().includes("「创建剧集」回执待确认"), "Missing create-episode recovery");
  check(posts.at(-1).body.action === "create_episode" && posts.length === 7, "Episode paths duplicated or merged");
  check(slots().every(([k, v]) => !k.includes("take-1") && !k.includes("S1") && /^[\da-f-]{36}$/i.test(v)), "Multiturn data persisted");
  pass("episode creation, segment continuation and take selection: separate receipts; busy/invalid responses retained");
  lookup = "ok"; await open("fixture-multiturn", "episodes");
  await wait(() => doc().querySelectorAll('[aria-label="服务提交回执"] [aria-label^="复制编号"]').length === 3, "Lost one of several known receipts");
  check(!slots().length && posts.length === 7, "Restoring multiple receipts sent a second order");

  for (const [writeMode, readMode] of [["gateway", "forbidden"], ["unreadable", "unreadable"]]) {
    post = writeMode; lookup = readMode; await open("fixture-" + writeMode); const before = posts.length;
    await confirm(); await pending();
    check(posts.length === before + 1 && slots().length === 1, "Ambiguous receipt did not retain exactly one ID");
    lookup = "ok"; await click("查询原提交"); await wait(() => btn("查看这次运行"), "Eventual readback not shown");
    check(posts.length === before + 1 && !slots().length, "Retried a failed write");
  }
  pass("5xx, unreadable 202/200 and forbidden GET remain read-only; multiple receipts preserved");

  post = "lost"; lookup = "deferred-unauthorized"; gotRead = undefined;
  await open("fixture-before-switch"); await confirm(); await wait(() => gotRead, "No delayed lookup");
  const oldId = posts.at(-1).id;
  // Real same-document account transition while the first account's GET is unresolved.
  await switchAccount("fixture-after-switch");
  await wait(() => btn("开始生成"), "New account not mounted"); gotRead(); await sleep(100);
  check(btn("开始生成") && !text().includes("回执待确认") && slots().some(([, id]) => id === oldId), "Late 401 disrupted the new account");
  check(!reads.some(r => r.who === actor && r.id === oldId), "Reconciled under another account");
  lookup = "unauthorized"; await confirm(); await wait(() => btn("登录"), "A current 401 must still require sign-in");
  pass("stale 401 cannot sign out the new account; current 401 still requires login");

  lookup = "ok"; post = "ok";
  await open("fixture-prepare-old");
  const prepares = posts.length, delayedPrepare = delayContext401(actor, "prepare");
  await click("开始生成"); await delayedPrepare.started;
  await switchAccount("fixture-prepare-new"); delayedPrepare.release(); await sleep(100);
  check(btn("开始生成") && !btn("确认提交") && posts.length === prepares, "An old prepare logged out the next user or continued submission");

  await open("fixture-state-old", "episodes");
  (await wait(() => doc().querySelector("[data-episode-key]"), "Missing fixture episode")).click();
  (await wait(() => doc().querySelector("[data-segment-key='S1']"), "Missing fixture segment")).click();
  const states = posts.length, delayedState = delayContext401(actor, "state");
  await confirm("出这一段"); await delayedState.started;
  await switchAccount("fixture-state-new"); delayedState.release(); await sleep(100);
  check(doc().querySelector(".zclient-main") && !btn("登录") && posts.length === states + 1, "An old post-acceptance state refresh logged out the next user or resubmitted");
  pass("old account's prepare/state 401 cannot log out the new account or trigger another submission");

  const one = frame, two = document.createElement("iframe");
  document.body.append(two);
  const user = "fixture-two-documents";
  const from = posts.length;
  lookup = "missing"; post = "deferred"; gotPost = undefined;
  await open(user); await click("开始生成"); await wait(() => btn("确认提交"), "First confirmation");
  frame = two; await open(user); await click("开始生成"); await wait(() => btn("确认提交"), "Second confirmation");
  const confirmTwo = btn("确认提交"); frame = one; btn("确认提交").click(); confirmTwo.click();
  await wait(() => gotPost, "No shared-scope submission");
  await wait(() => [one,two].some(el => el.contentDocument.body.innerText.includes("当前输入没有提交")), "Second document did not block");
  check(posts.length === from + 1, "Two concurrent confirmations posted twice");
  // Release the single POST as accepted. A subsequent explicit intent is independent.
  gotPost(); await wait(() => !slots().some(([k]) => k.includes(user)), "Confirmed slot not released");
  post = "lost"; await confirm(); await pending(); const prev = posts.at(-1).id;
  lookup = "deferred"; gotRead = undefined; await click("查询原提交"); await wait(() => gotRead, "Missing delayed old GET");
  frame = two; await pending(); lookup = "ok"; await click("查询原提交");
  await wait(() => btn("查看这次运行"), "Sibling did not reconcile old ID");
  lookup = "missing"; await confirm(); await pending(); const fresh = posts.at(-1).id;
  check(fresh !== prev, "Expected fresh, explicitly confirmed intent");
  gotRead(); await sleep(120);
  check(slots().some(([, id]) => id === fresh) && posts.length === from + 3, "Late release erased or reissued the new intent");
  pass("two same-origin workbenches: one overlapping POST, stale read cannot erase a fresh reservation");

  await open("fixture-no-locks");
  Object.defineProperty(frame.contentWindow.navigator, "locks", { configurable: true, value: undefined });
  const before = posts.length; await confirm();
  await wait(() => text().includes("Web Locks") && text().includes("本次没有发送"), "No explicit fallback");
  check(posts.length === before, "Submitted without shared locks");
  pass("unsupported shared locking stops before any POST");

  // Real directory: an opaque cursor may overlap the last visible row when the catalogue changes.
  const cards = () => [...doc().querySelectorAll("button.scard")];
  const firstPage = Array.from({ length: 50 }, (_, i) => ({ ...products[0], packageId: "row-" + i, title: "Row " + i }));
  const cursors = [], more = Promise.withResolvers();
  catalogue = (who, cursor) => {
    cursors.push(cursor);
    if (!cursor) return reply({ packages: firstPage, total: 51, nextCursor: "next+/=", hasMore: true });
    check(cursor === "next+/=", "Opaque catalogue cursor changed");
    if (cursors.length === 2) return reply({ error: "fixture retry" }, 503);
    return more.promise;
  };
  actor = "directory-wide"; frame.src = "/app?directory=wide";
  await wait(() => cards().length === 50, "First catalogue page missing");
  check(cursors.length === 1, "Duplicate or eager first catalogue fetch");
  await click("加载更多服务"); await wait(() => text().includes("fixture retry"), "Next-page failure hidden");
  check(cards().length === 50, "Failed page cleared the directory");
  const loadMore = btn("加载更多服务"); loadMore.click(); loadMore.click();
  await wait(() => cursors.length === 3, "Retry did not read exactly one page");
  more.resolve(reply({ packages: [firstPage.at(-1), products[1]], total: 51, hasMore: false }));
  await wait(() => cards().length === 51, "The 51st distinct service did not appear");
  check(cursors.length === 3 && !btn("加载更多服务") && cards().at(-1).textContent.includes(products[1].title), "Order, deduplication or terminal cursor lost");
  cards().at(-1).click(); await wait(() => !cards().length && text().includes(products[1].title), "Cannot open service 51");
  pass("51st authorized service, bounded first request, retry, in-flight click and overlapping page");

  // A stale 401 must not sign out the next account. A real singleton still auto-enters only once.
  const stale = Promise.withResolvers(); let oldSignal;
  catalogue = (who, cursor, signal) => {
    if (who === "directory-wide") { oldSignal = signal; return stale.promise; }
    return reply({ packages: [products[0]], total: 1, hasMore: false });
  };
  await click("作品"); await wait(() => text().includes("我的作品"), "Did not leave the directory");
  await click("服务"); await wait(() => oldSignal, "Directory request is not cancellable");
  await switchAccount("directory-solo"); await wait(() => btn("开始生成"), "Singleton not opened");
  stale.resolve(reply({}, 401)); await sleep(100);
  check(oldSignal.aborted && btn("开始生成"), "Old directory response signed out the new account");
  await click("服务"); await wait(() => cards().length === 1, "Cannot return to a single-service directory");
  check(!btn("加载更多服务") && !btn("登录"), "Singleton directory incorrectly paginated or signed out");
  pass("aborted old account read and single-service auto-entry/back");
  catalogue = () => reply({ packages: [products[1]], total: 2, hasMore: true, nextCursor: "partial" });
  await switchAccount("directory-partial"); await wait(() => btn("加载更多服务"), "Partial singleton page not accessible");
  await sleep(80); check(cards().length === 1 && btn("加载更多服务"), "Nonterminal singleton auto-opened");

  const lateDetail = Promise.withResolvers(); let detailSignal;
  catalogue = () => reply({ packages: [products[0]], total: 1, hasMore: false });
  catalogueDetail = signal => { detailSignal = signal; return lateDetail.promise; };
  await switchAccount("directory-auto-nav"); await wait(() => detailSignal, "Auto-entry is not cancellable");
  await click("作品"); await wait(() => text().includes("我的作品"), "Results navigation lost");
  lateDetail.resolve(reply(products[0])); await sleep(100);
  check(detailSignal.aborted && text().includes("我的作品"), "Late auto-entry reopened a service after leaving");
  pass("partial singleton stays navigable; late automatic detail cannot override navigation");
  await fetch("/report", { method: "POST", body: JSON.stringify({ ok: true, passed }) });
} catch (error) {
  await fetch("/report", { method: "POST", body: JSON.stringify({ ok: false, error: passed.join("; ") + "\n" + error.stack }) });
}
