import { useState } from "react";
import { accessApi, jsonBody, type Account } from "../lib/accessApi";

/**
 * 卡密入口：输入卡密后直接登录进入对应服务，不经过二次确认/换卡页。
 * 新卡会自动开通账户并充值，老卡直接回到原账户与项目。
 */
export function CdkLogin({ onSuccess }: { onSuccess: (account: Account, packageId?: string) => void }) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const normalized = code.replace(/[\s-]/g, "").toUpperCase();

  async function enter() {
    if (!normalized) return;
    setBusy(true); setError("");
    try {
      const result = await accessApi<{ user: Account; packageId?: string }>("/api/auth/cdk/login", jsonBody({ code }));
      onSuccess(result.user, result.packageId);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  return <div className="cdk-gate">
    <div className="cdk-brand"><span className="cdk-brand-mark">Z</span><span>Zane Studio</span></div>
    <h1>输入卡密开始创作</h1>
    <p className="studio-muted">用管理员发给你的卡密直接进入，无需注册账号。</p>
    {error && <p className="studio-notice" data-tone="bad" role="alert">{error}</p>}
    <form onSubmit={event => { event.preventDefault(); void enter(); }}>
      <input
        className="cdk-input"
        value={code}
        onChange={event => { setCode(event.target.value); if (error) setError(""); }}
        placeholder="XXXXX-XXXXX-XXXXX-XXXXX"
        aria-label="卡密"
        autoComplete="off"
        autoFocus
        spellCheck={false}
      />
      <button className="svc-cta cdk-submit" type="submit" disabled={busy || !normalized}>
        {busy ? "进入中…" : "进入"}
      </button>
    </form>
    <p className="cdk-hint">卡密就是你的账号：同一张卡再次进入，余额与历史都会保留。请妥善保管。</p>
  </div>;
}
