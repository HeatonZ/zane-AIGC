import { useEffect, useRef, useState, type FormEvent } from "react";
import { accessApi, AccessApiError, jsonBody, setCurrentActor, type Account } from "../lib/accessApi";
import { ApiError } from "../lib/api";
import PrivateSourceAdmin from "./PrivateSourceAdmin";

type User = Pick<Account, "id" | "displayName" | "role" | "enabled">;
type Gate = { kind: "waiting" | "unavailable" | "login"; message?: string };
type Page = Gate | { kind: "account"; user: User };
const notAvailable: Gate = { kind: "unavailable", message: "私有身份服务尚未就绪。请检查源码启动配置后刷新。" };
const expired: Gate = { kind: "login", message: "会话已失效，请重新登录。" };
export function gateAfterLogout(receipt: unknown): Gate {
  return receipt !== null && typeof receipt === "object" && Object.hasOwn(receipt, "loggedOut") && (receipt as { loggedOut?: unknown }).loggedOut === true
    ? { kind: "login" } : { kind: "unavailable", message: "未能确认退出结果，请刷新本页核对会话。" };
}
export function gateAfterSettingsError(error: unknown): Gate | undefined {
  if (!(error instanceof ApiError)) return;
  if (error.status === 401) return expired;
  if ((error.status === 403 && error.code === "ADMIN_REQUIRED") || (error.status === 409 && error.code === "IDENTITY_CHANGED"))
    return { kind: "unavailable", message: "账号或权限已变更。请刷新本页重新确认身份。" };
}

export default function PrivateSourceSession() {
  const [page, setPage] = useState<Page>({ kind: "waiting" });
  const epoch = useRef(0), submitting = useRef(false);

  function accept(user: User | undefined) {
    if (!user || typeof user.id !== "string" || !user.id || typeof user.displayName !== "string"
        || typeof user.enabled !== "boolean" || (user.role !== "admin" && user.role !== "user")) throw Error("无效的会话回执");
    setCurrentActor(user.id);
    setPage({ kind: "account", user });
  }
  function clear(next: Page) {
    epoch.current++; submitting.current = false; setCurrentActor(""); setPage(next);
  }
  useEffect(() => {
    const abort = new AbortController(), n = ++epoch.current, options = { signal: abort.signal };
    setCurrentActor("");
    void (async () => {
      let initialized = false;
      try {
        const status = await accessApi<{ entryMode?: string; initialized?: boolean }>("/api/auth/status", options, "");
        if (epoch.current !== n) return;
        if (status?.entryMode !== "full" || typeof status.initialized !== "boolean") { setPage(notAvailable); return; }
        if (!status.initialized) { setPage({ kind: "unavailable", message: "尚未初始化。请先离线配置私有账号，再刷新本页。" }); return; }
        initialized = true;
        const { user } = await accessApi<{ user: User }>("/api/v1/self/account", options, "");
        if (epoch.current === n) accept(user);
      } catch (e) {
        if (epoch.current === n) setPage(initialized && e instanceof AccessApiError && e.status === 401 ? { kind: "login" } : notAvailable);
      }
    })();
    return () => { epoch.current++; abort.abort(); setCurrentActor(""); };
  }, []);

  async function submit(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (submitting.current) return;
    const fields = event ? new FormData(event.currentTarget) : undefined;
    const n = ++epoch.current; submitting.current = true; setPage({ kind: "waiting" });
    try {
      if (fields) {
        const { user } = await accessApi<{ user: User }>("/api/auth/login", jsonBody({
          username: fields.get("username"), password: fields.get("password"),
        }), "");
        if (epoch.current === n) accept(user);
      } else {
        const receipt = await accessApi<unknown>("/api/v1/self/logout", jsonBody({}));
        if (epoch.current === n) clear(gateAfterLogout(receipt));
      }
    } catch (e) {
      if (epoch.current === n) clear(!fields && e instanceof AccessApiError && e.status === 401 ? expired
        : fields && e instanceof AccessApiError && [400, 401, 403, 429].includes(e.status)
        ? { kind: "login", message: e.message }
        : { kind: "unavailable", message: `未能确认${fields ? "登录" : "退出"}结果，请刷新本页核对会话。` });
    } finally { if (epoch.current === n) submitting.current = false; }
  }

  if (page.kind === "account") {
    const owner = epoch.current;
    return <PrivateSourceAdmin key={page.user.id} account={page.user} onLogout={() => void submit()} onSettingsError={error => {
      const next = gateAfterSettingsError(error);
      if (next && epoch.current === owner) clear(next); // A late request from an old session cannot clear a new one.
      return !!next;
    }} />;
  }
  return <PrivateSourceGate page={page} onLogin={event => void submit(event)} />;
}

export function PrivateSourceGate({ page, onLogin }: { page: Gate; onLogin: (event: FormEvent<HTMLFormElement>) => void }) {
  return <main className="studio-app studio-app-centered">{page.kind === "login"
    ? <form className="cdk-gate" onSubmit={onLogin}>
        <h1>私有源码管理台登录</h1>
        <label className="cdk-field">用户名<input name="username" className="text-input" autoComplete="username" required /></label>
        <label className="cdk-field">密码<input name="password" className="text-input" type="password" autoComplete="current-password" required /></label>
        {page.message && <p role="alert">{page.message}</p>}
        <button type="submit" className="button button-dark">登录</button>
      </form>
    : <section className="cdk-gate"><h1>私有源码管理台</h1><p role="status">{page.message ?? "正在确认会话…"}</p></section>}
  </main>;
}
