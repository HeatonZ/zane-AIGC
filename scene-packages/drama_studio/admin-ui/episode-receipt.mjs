// One network-ambiguous operation per management tab. Store opaque hashes only, never a card/key.
const SLOT = "zane.drama.operator.pending.v1";
export class EpisodeReceipt {
  constructor(storage) { this.storage = storage; }
  read() {
    const raw = this.storage.getItem(SLOT);
    if (raw === null) return null;
    let v;
    try { v = JSON.parse(raw); } catch { /* fail closed */ }
    if (!v || !/^[0-9a-f]{64}$/.test(v.binding) ||
        !/^[0-9a-f-]{36}$/.test(v.id) || !Number.isSafeInteger(v.revision) || v.revision < 1) {
      throw new Error("本标签页有一条未核实的回执，请先核对管理运行记录，不要再次提交。");
    }
    return v;
  }
  async bind(data) {
    // Revision is saved independently so a retry after reload uses the original request.
    const identity = [data.ownerType,data.ownerId,data.episodeKey,data.episodeRef,data.action,data.segment ?? null,data.takeId ?? null];
    const bytes = await crypto.subtle.digest("SHA-256",new TextEncoder().encode(JSON.stringify(identity)));
    const binding = [...new Uint8Array(bytes)].map(x => x.toString(16).padStart(2,"0")).join("");
    const before = this.read();
    if (before && before.binding !== binding) {
      throw new Error("已有提交结果不明。请先选回原卡券、分集和操作，原样核对，不会再生成一次。");
    }
    if (before) return { ...before, replay: true };
    const value = { binding, id: crypto.randomUUID(), revision:data.expectedRevision };
    this.storage.setItem(SLOT,JSON.stringify(value)); // Must persist BEFORE sending any billed request.
    return { ...value, replay:false };
  }
  finish(id) {
    if (this.read()?.id !== id) throw new Error("回执编号已变更，请先核对运行记录。");
    this.storage.removeItem(SLOT);
  }
}
