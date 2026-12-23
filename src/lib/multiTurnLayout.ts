/**
 * 多轮（短剧）工作台的分组与只读投影：纯函数，不依赖 React，便于单测。
 *
 * 为什么要按字段类型分组而不是按包里的字段名：`workspace.multiTurn.createFields`
 * 只声明「哪些字段属于建集」，没有声明语义分组。若按 key 名硬编码（series/episode_no/
 * series_bible/character_assets…），换一个多轮包就得改前端代码。按声明的字段类型
 * （文本 / 长文 / 选择 / 媒体）分组，任何多轮包都能得到「剧集信息 / 全局设定 /
 * 画面参数 / 资产素材」四块，资产上传自然独立成块。
 */
export type MultiTurnFieldShape = { key: string; label: string; type: string; required?: boolean };

export type MultiTurnCreateGroup<T extends MultiTurnFieldShape> = { id: string; title: string; hint?: string; fields: T[] };

const MEDIA_TYPE = /image|video|audio/;
export type PackageStateSnapshot = { key: string; value: unknown; revision: number };

/** Overlapping reads of the same ledger (for example a segment poll and a finished stage) cannot wind it back. */
export function latestPackageState(previous: PackageStateSnapshot | null, received: PackageStateSnapshot): PackageStateSnapshot {
  return previous?.key === received.key && previous.revision > received.revision ? previous : received;
}

export function episodeActionIdentity(key: string, record: Record<string, unknown> | undefined, fields: string[]) {
  const selected = record && withEpisodeIdentity(key, record);
  if (!selected || fields.some(f => selected[f] == null || !String(selected[f]).trim())
      || (fields.includes("series") && fields.includes("episode_no") && key !== String(selected.series) + " #" + String(selected.episode_no))) {
    throw new Error("所选分集的身份信息缺失或不一致，未提交。请重新选择正确的分集。");
  }
  return Object.fromEntries(fields.map(f => [f, selected[f]]));
}

/** v3.1 summaries may omit episode_no; reconstruct only from this record's matching ledger key. */
export function withEpisodeIdentity(key: string, record: Record<string, unknown>): Record<string, unknown> {
  if (record.episode_no != null && String(record.episode_no).trim()) return record;
  if (typeof record.series !== "string" || !record.series.trim()) return record;
  const prefix = record.series + " #";
  if (!key.startsWith(prefix) || !key.slice(prefix.length).trim()) return record;
  return { ...record, episode_no: key.slice(prefix.length).trim() };
}

/** 建集字段按语义分块：资产上传独立成块，不再是一列长表单。 */
export function groupCreateFields<T extends MultiTurnFieldShape>(fields: T[]): MultiTurnCreateGroup<T>[] {
  const identity = fields.filter(field => !MEDIA_TYPE.test(field.type) && !["textarea", "json", "select", "boolean"].includes(field.type));
  const bible = fields.filter(field => field.type === "textarea" || field.type === "json");
  const look = fields.filter(field => field.type === "select" || field.type === "boolean");
  const assets = fields.filter(field => MEDIA_TYPE.test(field.type));
  return [
    { id: "identity", title: "剧集信息", hint: "剧集名与集号决定这一集的档案位置：同一部剧每集用同一个名字，集号区分第几集。", fields: identity },
    { id: "bible", title: "这一集的全局设定", hint: "写一次，本集每一段都继承；不需要在每一段里重抄。", fields: bible },
    { id: "look", title: "画面参数", hint: "本集统一的画幅与像素；段级不再重复设置。", fields: look },
    { id: "assets", title: "资产素材", hint: "按上传顺序编号，段里用编号引用。资产属于本集，切段不用重复上传。", fields: assets },
  ].filter(group => group.fields.length > 0);
}

const short = (value: string, max = 120) => value.length > max ? value.slice(0, max).trimEnd() + "…" : value;

/** 媒体字段的只读摘要：只报数量，不重复渲染上传控件。 */
function mediaSummary(value: unknown) {
  const items = Array.isArray(value) ? value : value === undefined || value === null || value === "" ? [] : [value];
  return items.length ? `已上传 ${items.length} 个` : "未上传";
}

/**
 * 段工作区的「本段继承本集设定」：把集级字段投影成只读文本。
 * 只读是因为集级设定属于整集，改它应该回建集/集设置，而不是在某一格里悄悄改掉；
 * 空值不占位（媒体字段例外：明确说「未上传」比什么都不显示更清楚）。
 */
export function inheritedItems<T extends MultiTurnFieldShape>(fields: T[], record: Record<string, unknown> | undefined): Array<{ label: string; value: string }> {
  if (!record) return [];
  return fields.flatMap(field => {
    const value = record[field.key];
    if (MEDIA_TYPE.test(field.type)) return [{ label: field.label, value: mediaSummary(value) }];
    if (value === undefined || value === null || value === "") return [];
    if (typeof value === "string") return [{ label: field.label, value: short(value) }];
    if (Array.isArray(value)) return [{ label: field.label, value: `${value.length} 项` }];
    return [{ label: field.label, value: short(String(value)) }];
  });
}
/** 建剧字段按语义分块：剧名、全局设定（整剧只配一次）、画面参数、资产素材。 */
export function groupSeriesFields<T extends MultiTurnFieldShape>(fields: T[]): MultiTurnCreateGroup<T>[] {
  const identity = fields.filter(field => !MEDIA_TYPE.test(field.type) && !["textarea", "json", "select", "boolean"].includes(field.type));
  const bible = fields.filter(field => field.type === "textarea" || field.type === "json");
  const look = fields.filter(field => field.type === "select" || field.type === "boolean");
  const assets = fields.filter(field => MEDIA_TYPE.test(field.type));
  return [
    { id: "identity", title: "剧名", hint: "先给这部剧起个名字；后续新建每一集都会归属在这部剧下。", fields: identity },
    { id: "bible", title: "全局设定（全剧只配一次）", hint: "世界观、画风与核心角色设定写一次即可，后续新建集与各分段自动继承。", fields: bible },
    { id: "look", title: "默认画面与题材", hint: "整部剧统一的画幅、像素与题材模板，新建集时自动沿用。", fields: look },
    { id: "assets", title: "全剧资产素材", hint: "角色/场景/道具参考图与音色；一次上传，整部剧各集通用。", fields: assets },
  ].filter(group => group.fields.length > 0);
}

export type SeriesEpisodeEntry = {
  key: string;
  episodeNo: string;
  label: string;
  record: Record<string, unknown>;
};

export type SeriesGroup = {
  series: string;
  record?: Record<string, unknown>;
  episodes: SeriesEpisodeEntry[];
};

/** 将剧级档案与分集记录归组为「剧 → 集」两层树，兼容旧数据里只有 episodes 没有 series 字典的场景。 */
export function groupEpisodesBySeries(
  seriesMap: Record<string, Record<string, unknown>> | undefined,
  episodes: Record<string, Record<string, unknown>> | undefined,
): SeriesGroup[] {
  const order: string[] = [];
  const bySeries = new Map<string, SeriesGroup>();
  const ensure = (name: string, record?: Record<string, unknown>) => {
    if (!bySeries.has(name)) {
      order.push(name);
      bySeries.set(name, { series: name, record, episodes: [] });
    } else if (record && !bySeries.get(name)!.record) {
      bySeries.get(name)!.record = record;
    }
    return bySeries.get(name)!;
  };

  for (const [name, rec] of Object.entries(seriesMap ?? {})) {
    if (!name.trim()) continue;
    ensure(name, rec);
  }
  for (const [key, ep] of Object.entries(episodes ?? {})) {
    const rawSeries = typeof ep?.series === "string" && ep.series.trim()
      ? ep.series.trim()
      : key.includes(" #") ? key.slice(0, key.lastIndexOf(" #")).trim() : key;
    const rawNo = ep?.episode_no !== undefined && ep?.episode_no !== null && String(ep.episode_no).trim()
      ? String(ep.episode_no).trim()
      : key.includes(" #") ? key.slice(key.lastIndexOf(" #") + 2).trim() : "1";
    const group = ensure(rawSeries);
    group.episodes.push({
      key,
      episodeNo: rawNo,
      label: typeof ep?.label === "string" && ep.label.trim() ? ep.label.trim() : `第 ${rawNo} 集`,
      record: ep,
    });
  }
  for (const group of bySeries.values()) {
    group.episodes.sort((a, b) => a.episodeNo.localeCompare(b.episodeNo, "en", { numeric: true }));
  }
  return order.map(name => bySeries.get(name)!);
}

/** 根据某部剧已有的集号，自动推算下一集默认集号（例如已有 1、2 → 返回 "3"）。 */
export function nextEpisodeNumber(episodes: SeriesEpisodeEntry[]): string {
  let max = 0;
  for (const ep of episodes) {
    const num = Number.parseInt(ep.episodeNo, 10);
    if (Number.isFinite(num) && num > max) max = num;
  }
  return String(max + 1);
}

