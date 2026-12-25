import { Suspense, lazy, useEffect, useState } from "react";
import App from "./App";
const UserPortal = lazy(() => import("./features/UserPortal"));
import ErrorBoundary from "./components/ErrorBoundary";
import { accessApi, setCurrentActor, type Account } from "./lib/accessApi";
import { CdkLogin } from "./components/CdkLogin";

export default function Application() {
  const [publicOnly, setPublicOnly] = useState(false);
  const [user, setUser] = useState<Account>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [mode, setMode] = useState<"admin" | "user">("admin");
  const [cdkAvailable, setCdkAvailable] = useState(false);
  // 卡密绑定的服务：登录后直接进入，不再让用户挑选。
  const [entryPackageId, setEntryPackageId] = useState<string | undefined>();

  function accept(account: Account, forceUserOnly = publicOnly) {
    const nextMode = forceUserOnly
      ? "user"
      : (account.role === "admin" && window.location.pathname !== "/app" ? "admin" : "user");
    setError(""); setCurrentActor(account.id); setUser(account); setMode(nextMode);
    const hash = window.location.hash || "";
    const preservedHash = nextMode === "admin"
      ? (hash.startsWith("#/") ? hash : "")
      : (hash.startsWith("#") && !hash.startsWith("#/") ? hash : "");
    window.history.replaceState(null, "", (nextMode === "admin" ? "/admin" : "/app") + preservedHash);
  }

  // 会话恢复：hash 里带着绑定服务时继续直达（刷新不丢）。
  useEffect(() => {
    const match = /(?:^#|&)service=([^&]+)/.exec(window.location.hash);
    if (match) setEntryPackageId(decodeURIComponent(match[1]));
  }, []);

  useEffect(() => {
    let stopped = false;
    setCurrentActor("");
    void (async () => {
      try {
        const status = await accessApi<{ initialized: boolean; entryMode?: "full" | "user-only" | "cdk_only"; cdkLogin?: boolean }>("/api/auth/status");
        if (stopped) return;
        const isUserOnly = status.entryMode === "user-only" || status.entryMode === "cdk_only";
        setPublicOnly(isUserOnly);
        setCdkAvailable(Boolean(status.cdkLogin ?? status.entryMode === "cdk_only"));
        try {
          const result = await accessApi<{ user: Account }>("/api/v1/self/account");
          if (!stopped) accept(result.user, isUserOnly);
        } catch (e) {
          if (!stopped && (e as { status?: number }).status !== 401) setError((e as Error).message);
        }
      } catch (e) { if (!stopped) setError((e as Error).message); }
      finally { if (!stopped) setLoading(false); }
    })();
    const invalid = () => { setUser(undefined); setCurrentActor(""); };
    window.addEventListener("zane-auth-required", invalid);
    return () => { stopped = true; window.removeEventListener("zane-auth-required", invalid); };
  }, []);

  async function logout() {
    if (publicOnly) {
      try { await accessApi("/api/v1/self/logout", { method: "POST" }); } catch { /* 会话失效时同样清理前端状态 */ }
      setUser(undefined); setCurrentActor(""); setEntryPackageId(undefined); setError("");
      window.history.replaceState(null, "", "/app");
      return;
    }
    // 管理端全开放、无账号可退：直接刷新工作台。
    window.location.reload();
  }

  if (loading) return <div className="studio-app studio-app-centered"><div className="studio-muted">正在连接…</div></div>;
  if (user) return <>
    {error && <p role="alert" className="studio-notice" data-tone="bad">{error}</p>}
    {user.role === "admin" && mode === "admin"
      ? <ErrorBoundary label="管理后台"><App key={user.id} userId={user.id} /></ErrorBoundary>
      : <ErrorBoundary label="用户工作台">
          <Suspense fallback={<div className="studio-app studio-app-centered"><div className="studio-muted">正在加载…</div></div>}>
            <UserPortal key={user.id} user={user} entryPackageId={entryPackageId} onLogout={() => void logout()} onAdmin={user.role === "admin" && !publicOnly ? () => { setMode("admin"); window.history.replaceState(null, "", "/admin"); } : undefined} />
          </Suspense>
        </ErrorBoundary>}
  </>;

  // ── 公网用户入口：仅支持卡密作为独立凭证与余额载体。 ──
  if (publicOnly) {
    if (cdkAvailable) return <div className="studio-app studio-app-centered">
      <CdkLogin onSuccess={(account, packageId) => { setError(""); setEntryPackageId(packageId); accept(account, true); }} />
    </div>;
    return <div className="studio-app studio-app-centered">
      <div className="cdk-gate"><h1>入口暂未开放</h1><p className="studio-muted">请联系管理员获取卡密。</p>
        {error && <p className="studio-notice" data-tone="bad">{error}</p>}
      </div>
    </div>;
  }

  // ── 本地/局域网管理端全开放，无账号密码登录；若未连上后端则提示重试。 ──
  return <div className="studio-app studio-app-centered">
    <div className="cdk-gate">
      <div className="cdk-brand"><span className="cdk-brand-mark">Z</span><span>Zane Studio 管理端</span></div>
      <h1>无法连接本机管理端</h1>
      <p className="studio-muted">管理端仅面向本机与局域网全开放，无需账号密码。</p>
      {error && <p className="studio-notice" data-tone="bad" role="alert">{error}</p>}
      <button className="svc-cta" style={{ width: "100%" }} onClick={() => window.location.reload()}>重新连接</button>
    </div>
  </div>;
}
