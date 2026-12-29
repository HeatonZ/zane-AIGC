import type { MultiTurnInheritedItem } from "./helpers";

/** 将继承设定拆分为紧凑规格胶囊（画幅/像素/题材/资产数）与长文本区块（世界观/画风）。 */
export function InheritedSpecList({ items }: { items: MultiTurnInheritedItem[] }) {
  const pills = items.filter(item => item.value.length <= 34 && !item.value.includes("\n"));
  const blocks = items.filter(item => item.value.length > 34 || item.value.includes("\n"));
  return (
    <div className="mtw-spec-wrap">
      {pills.length > 0 && (
        <div className="mtw-spec-pills">
          {pills.map(item => (
            <div key={item.label} className="mtw-spec-pill">
              <span className="mtw-spec-label">{item.label}</span>
              <strong className="mtw-spec-val">{item.value}</strong>
            </div>
          ))}
        </div>
      )}
      {blocks.length > 0 && (
        <dl className="mtw-spec-blocks">
          {blocks.map(item => (
            <div key={item.label} className="mtw-spec-block">
              <dt>{item.label}</dt>
              <dd>{item.value}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

export function StatusDot({ status }: { status?: string }) {
  const tone = status === "completed" ? "done" : status === "running" ? "running" : status === "failed" ? "failed" : "pending";
  return <span className={`mtw-dot is-${tone}`} aria-hidden="true" />;
}
