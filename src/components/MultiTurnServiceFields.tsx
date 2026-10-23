import { type ReactNode } from "react";
import { ServiceActionBar } from "./ServicePage";

type Episode = Record<string, unknown> & { segments?: Record<string, { status?: string }> };

/** The stage switch used by the real user portal; only the declared stage's fields are mounted. */
export function MultiTurnServiceFields({ episodes, selectedEpisode, createFields, segmentFields, busy, cost, available, onCreate, onSelect, onSubmit }: {
  episodes: Record<string, Episode>;
  selectedEpisode: string;
  createFields: ReactNode;
  segmentFields: ReactNode;
  busy: boolean;
  cost?: number | null;
  available?: number;
  onCreate: () => void;
  onSelect: (key: string) => void;
  onSubmit: () => void;
}) {
  const keys = Object.keys(episodes);
  const selected = episodes[selectedEpisode] ? selectedEpisode : "";
  return keys.length === 0
    ? <section aria-label="创建剧集">{createFields}<button type="button" disabled={busy} onClick={onCreate}>创建剧集</button></section>
    : <section aria-label="剧集工作区">
      <label>选择剧集<select value={selected} onChange={event => onSelect(event.target.value)}><option value="">请选择</option>{keys.map(key => <option key={key} value={key}>{key}</option>)}</select></label>
      <ul>{keys.map(key => <li key={key}><button type="button" onClick={() => onSelect(key)}>{key}: {Object.entries(episodes[key]?.segments ?? {}).map(([segment, value]) => `${segment} ${value.status ?? "unknown"}`).join(", ") || "尚无分段"}</button></li>)}</ul>
      {selected && <>{segmentFields}<ServiceActionBar busy={busy} cost={cost ?? null} available={available} cta="生成分段" onSubmit={onSubmit} /></>}
    </section>;
}
