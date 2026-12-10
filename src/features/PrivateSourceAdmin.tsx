import QwenTtsConfig from "../components/QwenTtsConfig";
import type { Account } from "../lib/accessApi";

type Props = { account: Pick<Account, "displayName" | "role" | "enabled">; onLogout: () => void; onSettingsError: (error: unknown) => boolean };

/** Presentation only: the private Python service authorizes every settings request. */
export default function PrivateSourceAdmin({ account, onLogout, onSettingsError }: Props) {
  return <div className="studio-app"><main className="studio-main studio-stack">
    <header className="studio-head"><h1>私有源码管理台</h1><p>{account.displayName}</p>
      <button type="button" className="button button-outline" onClick={onLogout}>退出登录</button>
    </header>
    {account.enabled && account.role === "admin"
      ? <section className="studio-card"><QwenTtsConfig runnerCheck={false} onRequestError={onSettingsError} /></section>
      : <p role="status">此账号无权访问私有设置。</p>}
  </main></div>;
}
