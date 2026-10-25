import { type ReactNode } from "react";
import { ServiceActionBar } from "./ServicePage";

type Segment = { status?: string };
type Episode = Record<string, unknown> & { segments?: Record<string, Segment> };

/**
 * 段级输入的作用域计算：只取本包声明的段级字段。
 * 切集时没有 record → 段号清空、其余回到默认值，绝不沿用上一集的段号/画面/简述；
 * 选中某段时用该段已记下的值回填，段号固定为所选的段。
 */
export function segmentScopeValues({ defaults, segmentFields, keyField, record }: {
  defaults: Record<string, unknown>;
  segmentFields: string[];
  keyField: string;
  record?: Record<string, unknown>;
}): Record<string, unknown> {
  const base = Object.fromEntries(segmentFields.filter(field => defaults[field] !== undefined).map(field => [field, defaults[field]]));
  const scopedRecord = Object.fromEntries(segmentFields
    .filter(field => record?.[field] !== undefined)
    .map(field => [field, record![field]]));
  return { ...base, ...scopedRecord, [keyField]: String(record?.[keyField] ?? "") };
}

/** The stage switch used by the real user portal; only the declared stage's fields are mounted. */
export function MultiTurnServiceFields({ episodes, selectedEpisode, selectedSegment, createFields, segmentFields, busy, cost, available, onCreate, onNewEpisode, onSelect, onSelectSegment, onNewSegment, onSubmit }: {
  episodes: Record<string, Episode>;
  selectedEpisode: string;
  selectedSegment: string;
  createFields: ReactNode;
  segmentFields: ReactNode;
  busy: boolean;
  cost?: number | null;
  available?: number;
  onCreate: () => void;
  onNewEpisode: () => void;
  onSelect: (key: string) => void;
  onSelectSegment: (key: string) => void;
  onNewSegment: () => void;
  onSubmit: () => void;
}) {
  const keys = Object.keys(episodes);
  const selected = episodes[selectedEpisode] ? selectedEpisode : "";
  const segments = selected ? Object.entries(episodes[selected]?.segments ?? {}) : [];
  if (keys.length === 0) {
    return <section aria-label="创建剧集" data-multiturn-stage="episode-create">
      <h2>创建新剧集</h2>{createFields}
      <button type="button" disabled={busy} onClick={onCreate}>创建剧集</button>
    </section>;
  }
  return <section aria-label="短剧剧集与分段工作区" data-multiturn-stage="workspace">
    <header className="zclient-row">
      <div><h2>剧集</h2><p className="zclient-muted">先选择一集，再在本集时间线中选择或新建分段。</p></div>
      <button type="button" disabled={busy} onClick={onNewEpisode}>创建新剧集</button>
    </header>
    <label>选择剧集<select aria-label="选择剧集" value={selected} onChange={event => onSelect(event.target.value)}><option value="">请选择</option>{keys.map(key => <option key={key} value={key}>{key}</option>)}</select></label>
    <section aria-label="剧集全局设定" data-multiturn-stage="episode-settings">
      <h3>{createFields ? "新建剧集的全局设定" : "本集全局设定"}</h3>
      {createFields ? <>
        {createFields}
        <button type="button" disabled={busy} onClick={onCreate}>保存并创建新剧集</button>
      </> : <p className="zclient-muted">本集设定、资产与画幅参数已保存；如需建立另一集，请点击“创建新剧集”。</p>}
    </section>
    {selected && <section aria-label="分段时间线" data-multiturn-stage="segments" data-episode={selected}>
      <header className="zclient-row"><h3>本集分段</h3><button type="button" disabled={busy} onClick={onNewSegment}>新建分段</button></header>
      {segments.length ? <ul>{segments.map(([key, value]) => <li key={key}>
        <button type="button" aria-pressed={selectedSegment === key} data-segment-key={key} onClick={() => onSelectSegment(key)}>{key} {value.status ?? "待处理"}</button>
      </li>)}</ul> : <p className="zclient-muted">本集还没有已提交的分段。</p>}
      {selectedSegment && <div data-selected-segment={selectedSegment}><h3>当前分段：{selectedSegment}</h3>{segmentFields}<ServiceActionBar busy={busy} cost={cost ?? null} available={available} cta="生成分段" onSubmit={onSubmit} /></div>}
    </section>}
  </section>;
}
