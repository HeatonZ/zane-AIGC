import { LogOut, X } from "lucide-react";
import type { Account } from "../../lib/accessApi";
import { formatPoints } from "../../lib/contracts/creditUnits";
import { ledgerKindLabel, type CreditsSummary, type LedgerEntry } from "./types";

interface AccountModalProps {
  user: Account;
  credits: CreditsSummary | null;
  ledger: LedgerEntry[];
  onClose: () => void;
  onLogout: () => void;
  onAdmin?: () => void;
}

export function AccountModal({ user, credits, ledger, onClose, onLogout, onAdmin }: AccountModalProps) {
  return (
    <div className="zclient-modal-backdrop" role="dialog" aria-modal="true" aria-label="账户与积分" onClick={onClose}>
      <div className="zclient-modal" onClick={event => event.stopPropagation()}>
        <div className="zclient-row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2 style={{ margin: 0 }}>{user.displayName}</h2>
            <small>{user.username}</small>
          </div>
          <button type="button" className="zclient-icon-button" aria-label="关闭" onClick={onClose}><X size={18} /></button>
        </div>

        <section className="zclient-section">
          <h3>积分</h3>
          {credits?.unlimited ? <div className="zclient-metrics">
            <div className="zclient-metric"><strong>无限</strong><small>管理员额度</small></div>
          </div> : <div className="zclient-metrics">
            <div className="zclient-metric"><strong>{credits ? formatPoints(credits.balance) : "—"}</strong><small>总余额</small></div>
            <div className="zclient-metric"><strong>{credits ? formatPoints(credits.reserved) : "—"}</strong><small>进行中占用</small></div>
          </div>}
          <p className="zclient-muted">{credits?.unlimited ? "管理员账号享有无限额度，运行场景与场景包不扣除积分。" : "按上限预扣、按成功产出结算；失败、跳过与取消的部分自动退回，不会事后补扣。"}</p>
        </section>

        {ledger.length > 0 && <section className="zclient-section">
          <h3>积分记录</h3>
          <ul className="zclient-list">{ledger.map(entry => <li key={entry.entryId} className="zclient-list-item" style={{ cursor: "default" }}>
            <span className="zclient-list-main">
              <strong className="zclient-list-title">{entry.note || ledgerKindLabel(entry.kind)}</strong>
              <small>{new Date(entry.createdAt).toLocaleString("zh-CN")}</small>
            </span>
            <span className="zclient-pill" data-tone={entry.delta >= 0 ? "good" : undefined}>{entry.delta >= 0 ? "+" : ""}{formatPoints(entry.delta)}</span>
          </li>)}</ul>
        </section>}

        <div className="zclient-row" style={{ justifyContent: "flex-end" }}>
          {onAdmin && <button type="button" className="zclient-btn zclient-btn-ghost" onClick={() => { onClose(); onAdmin(); }}>返回管理后台</button>}
          <button type="button" className="zclient-btn" onClick={() => { onClose(); onLogout(); }}><LogOut size={15} />退出登录</button>
        </div>
      </div>
    </div>
  );
}
