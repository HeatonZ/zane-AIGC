// Only this local operator view uses the explicit, in-memory credential.
// Changing focus invalidates late HTTP results; an ambiguous submission keeps its request ID.
import { EpisodeReceipt } from "./episode-receipt.mjs";
const receiptState = () => new EpisodeReceipt(window.sessionStorage);
const el = (id) => document.getElementById(id);
const buttons = [...document.querySelectorAll("button[data-op]")];
let epoch = 0, choices = [], current = null, busy = false, preferred = "";
const owner = () => ({ ownerType: el("op-kind").value, ownerId: el("op-owner").value.trim() });
const status = (text) => { el("op-result").textContent = text; };
function options(id, rows, label, value) {
  const select = el(id);
  select.replaceChildren(...rows.map((row) => new Option(label(row), value(row))));
}
function sync() {
  const segment = current?.segments.find((s) => s.segment === el("op-segment").value);
  for (const b of buttons) b.disabled = busy || !current ||
    (b.dataset.op === "produce_segment" && !segment) ||
    (b.dataset.op === "select_take" && !el("op-take").value);
}
function reset() {
  ++epoch; choices = []; current = null; preferred = "";
  for (const id of ["op-episode", "op-segment", "op-take"]) el(id).replaceChildren();
  sync(); status("");
}
for (const id of ["op-owner", "op-kind", "op-key"]) el(id).addEventListener("input", reset);
async function request(path, body) {
  const key = el("op-key").value;
  if (!key || !body.ownerId) throw new Error("请先填记录 ID 和本机分集操作凭据。");
  const r = await fetch("/api/v1/admin/drama-episodes/" + path, {
    method: "POST", credentials: "same-origin", cache: "no-store",
    headers: { "Content-Type": "application/json", "X-Zane-Episode-Key": key },
    body: JSON.stringify(body),
  });
  const data = await r.json();
  if (!r.ok) {
    const err = new Error(data.error?.message || data.message || data.detail?.message || "请求失败，请核对原回执。");
    err.code = data.error?.code || data.detail?.code; throw err;
  }
  return data;
}
function selectSegment() {
  const seg = current?.segments.find((s) => s.segment === el("op-segment").value);
  options("op-take", seg?.completedTakeIds || [], (x) => x === seg.activeTakeId ? x + "（当前）" : x, (x) => x);
  sync();
}
async function inspect() {
  const mine = ++epoch;
  current = null; selectSegment(); sync();
  const entry = choices.find((x) => x.episodeRef === el("op-episode").value);
  if (!entry) return;
  const detail = await request("inspect", {...owner(), episodeKey: entry.episodeKey, episodeRef: entry.episodeRef});
  if (mine !== epoch) return;
  current = detail;
  options("op-segment", detail.segments, (x) => x.segment + " · " + x.status, (x) => x.segment);
  selectSegment();
  status("已读取 " + detail.episodeKey + "。");
}
async function list() {
  const mine = ++epoch, choice = preferred; choices = []; current = null; sync();
  const data = await request("list", owner());
  if (mine !== epoch) return;
  choices = data.items;
  options("op-episode", choices, (x) => x.episodeKey, (x) => x.episodeRef);
  if (!choices.length) { status("该归属下没有可管理的分集。"); return; }
  if (choice) {
    const wanted = choices.find((x) => x.episodeKey === choice);
    // Never silently switch to another episode, even if it has the same title.
    if (!wanted) { el("op-episode").selectedIndex = -1; status("原分集不存在，请重新选择。"); return; }
    el("op-episode").value = wanted.episodeRef;
  }
  await inspect();
}
async function act(action) {
  if (busy || !current) return;
  const miss = current, o = owner(), seg = el("op-segment").value;
  const data = {...o, episodeKey: miss.episodeKey, episodeRef: miss.episodeRef, expectedRevision: miss.revision, action};
  if (action !== "assemble_episode") data.segment = seg;
  if (action === "select_take") data.takeId = el("op-take").value;
  busy = true; sync();
  try {
    const gate = receiptState();
    if (!gate.read() && !window.confirm("确定对 " + o.ownerId + " 的 " + miss.episodeKey + " 执行该操作？生成或合片可能消耗此归属的积分。")) return;
    const slot = await gate.bind(data);
    let receipt;
    try {
      receipt = await request("actions", {...data, expectedRevision:slot.revision, requestId:slot.id});
      if (!receipt.packageRunId || receipt.episodeRef !== miss.episodeRef) throw new Error("回执无法核对，请原样重试。");
    } catch (err) {
      // A later denial cannot prove whether an earlier network-ambiguous request was admitted.
      if (!slot.replay && ["CREDIT_INSUFFICIENT","EPISODE_REVISION_CHANGED","OBJECT_NOT_FOUND",
        "EPISODE_WRITE_REQUIRED","EPISODE_OPERATOR_REQUIRED","EPISODE_OWNER_AUTH_CHANGED"].includes(err.code)) gate.finish(slot.id);
      throw err;
    }
    gate.finish(slot.id);
    status((receipt.replayed ? "已有同一笔任务：" : "任务已接收：") + receipt.packageRunId + "（" + receipt.status + "）。请在运行记录查看结果。");
    current = null;
  } finally { busy = false; sync(); }
}
el("op-list").addEventListener("click", () => { list().catch((e) => status(e.message)); });
el("op-episode").addEventListener("change", () => { inspect().catch((e) => status(e.message)); });
el("op-segment").addEventListener("change", selectSegment);
el("op-take").addEventListener("change", sync);
for (const button of buttons) button.addEventListener("click", () => act(button.dataset.op).catch((e) => status(e.message)));
document.addEventListener("click", (event) => {
  const b = event.target.closest?.("[data-manage-owner]");
  if (!b || busy) return;
  reset();
  const id = b.dataset.manageOwner;
  el("op-kind").value = id.startsWith("card:") ? "card" : "user";
  el("op-owner").value = id.startsWith("card:") ? id.slice(5) : id;
  preferred = b.dataset.manageKey;
  el("operator-panel").open = true;
  el("operator-panel").scrollIntoView({block:"nearest"});
  if (el("op-key").value) list().catch((e) => status(e.message)); else el("op-key").focus();
});
