import { useEffect, useState } from "react";
import { accessApi, type Account } from "../lib/accessApi";
import UserPortal from "./UserPortal";

type VerifiedSceneReviewSession = {
  allowed: true;
  user: Account;
  nextAction: string;
};

/**
 * 管理面板里的场景包审核台入口。
 *
 * 先从服务端读取当前会话的管理员身份；只有服务端明确返回 allowed 且角色为 admin 才渲染
 * 用户工作台。组件不接收 isAdmin/admin 之类的前端标记，也不从 hash/query 推断权限。
 */
export default function AdminSceneReview({ onBack, onLogout }: { onBack: () => void; onLogout: () => void }) {
  const [verified, setVerified] = useState<VerifiedSceneReviewSession>();
  const [error, setError] = useState("");

  useEffect(() => {
    let stopped = false;
    void (async () => {
      try {
        const result = await accessApi<VerifiedSceneReviewSession>("/api/v1/admin/scene-review/access");
        if (stopped) return;
        if (!result.allowed || result.user.role !== "admin") {
          setError("当前会话不是管理员，无法打开场景包审核台。");
          return;
        }
        setVerified(result);
      } catch (caught) {
        if (!stopped) setError((caught as Error).message || "管理员会话校验失败。");
      }
    })();
    return () => { stopped = true; };
  }, []);

  if (error) return <section className="access-card">
    <h2>无法打开场景包审核台</h2>
    <p className="studio-notice" data-tone="bad" role="alert">{error}</p>
    <button type="button" className="button button-outline" onClick={onBack}>返回管理后台</button>
  </section>;

  if (!verified) return <div className="page-loading">正在校验管理员会话…</div>;

  return <div className="scene-review-shell">
    <div className="scene-review-toolbar">
      <button type="button" className="button button-outline" onClick={onBack}>返回管理后台</button>
    </div>
    <UserPortal key={verified.user.id} user={verified.user} onLogout={onLogout} />
  </div>;
}
