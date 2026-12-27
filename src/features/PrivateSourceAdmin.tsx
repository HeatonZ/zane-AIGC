import type { Account } from "../lib/accessApi";

type Props = { account: Pick<Account, "displayName" | "role" | "enabled">; onLogout: () => void };

/** Presentation only: the private Python service authorizes every settings request. */
export default function PrivateSourceAdmin({ account, onLogout }: Props) {
  return <div className="studio-app"><main className="studio-main studio-stack">
    <header className="studio-head"><h1>私有源码管理台</h1><p>{account.displayName}</p>
      <button type="button" className="button button-outline" onClick={onLogout}>退出登录</button>
    </header>
    {account.enabled && account.role === "admin"
      ? <section className="studio-card"><p role="status">当前无可在此维护的语音配置。</p></section>
      : <p role="status">此账号无权访问私有设置。</p>}
  </main></div>;
}
