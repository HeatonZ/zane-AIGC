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
