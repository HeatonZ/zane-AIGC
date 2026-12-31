import { useEffect, useRef, useState } from "react";
import { RecentShot } from "../../components/RecentShot";
import { accessApi } from "../../lib/accessApi";
import type { Shot } from "./types";

/**
 * 历史缩略图：只取该次运行的第一张图，用于底部历史条。
 * 复用结果接口但不整页渲染，避免历史条把每次运行的产出全拉一遍。
 */
export function HistoryThumb({ packageRunId, label }: { packageRunId: string; label: string }) {
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let stopped = false;
    setUrl("");
    setFailed(false);
    void (async () => {
      try {
        const data = await accessApi<{ items?: Array<{ media: Array<{ url: string; kind: string }> }> }>(
          "/api/v1/self/package-runs/" + encodeURIComponent(packageRunId) + "/outputs",
        );
        const first = (data.items ?? []).flatMap(item => item.media).find(media => media.kind === "image" || media.kind === "video");
        if (!stopped) { if (first) setUrl(first.url); else setFailed(true); }
      } catch { if (!stopped) setFailed(true); }
    })();
    return () => { stopped = true; };
  }, [packageRunId]);
  if (failed) return <span className="sws-history-placeholder" aria-hidden="true">·</span>;
  if (!url) return <span className="sws-history-placeholder is-loading" role="status" aria-label="正在加载缩略图"><span className="zclient-spinner is-sm" aria-hidden="true" /></span>;
  return <RecentShot url={url} kind="image" label={label} className="zclient-shot" zoomable />;
}

/**
 * 结果画廊：读服务级产出（服务端已按包内顺序聚合各步媒体，不暴露子运行）。
 * 与「作品」页共用同一份读取逻辑，避免两处渲染不一致。
 */
export function ServiceResultGallery({ packageRunId, emptyHint, live, videoControls }: { packageRunId: string; emptyHint?: string; live?: boolean; videoControls?: boolean }) {
  const [shots, setShots] = useState<Shot[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const loaded = useRef("");
  useEffect(() => {
    // 结果还在跑时不能只读一次：首次读到空就上锁，会把「稍后出来的图」永久挡在门外。
    // 只有拿到非空产出才停止轮询；运行中按短间隔重试。
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const pull = async () => {
      try {
        const data = await accessApi<{ items?: Array<{ index: number; media: Array<{ url: string; kind: "image" | "video" | "audio" }> }> }>(
          "/api/v1/self/package-runs/" + encodeURIComponent(packageRunId) + "/outputs",
        );
        const next = (data.items ?? []).flatMap(item => item.media.map((media, index) => ({
          key: item.index + ":" + index,
          url: media.url,
          kind: media.kind,
          label: media.kind === "video" ? "视频成片" : media.kind === "audio" ? "音频" : "产出",
        })));
        setShots(next);
        setError("");
        setLoading(false);
        if (!next.length && live) timer = setTimeout(pull, 3000);
      } catch {
        if (!cancelled) { setError("结果暂时读取不到"); setLoading(false); }
      }
    };
    if (loaded.current !== packageRunId) {
      loaded.current = packageRunId;
      setShots([]);
      setError("");
      setLoading(true);
    }
    void pull();
    return () => { cancelled = true; if (timer) clearTimeout(timer); };
  }, [packageRunId, live]);
  if (error) return <div className="zclient-empty"><div>{error}</div></div>;
  if (loading && !shots.length) {
    return (
      <div className="zclient-empty zclient-empty-loading" role="status" aria-live="polite">
        <span className="zclient-spinner" aria-hidden="true" />
        <div>正在加载结果…</div>
      </div>
    );
  }
  if (!shots.length) {
    return (
      <div className={live ? "zclient-empty zclient-empty-loading" : "zclient-empty"} role={live ? "status" : undefined} aria-live={live ? "polite" : undefined}>
        {live && <span className="zclient-spinner" aria-hidden="true" />}
        <div>{emptyHint ?? "还在生成中，稍后刷新"}</div>
      </div>
    );
  }
  return <div className="zclient-gallery">{shots.map(shot => <RecentShot key={shot.key} url={shot.url} kind={shot.kind} label={shot.label} className="zclient-shot" zoomable downloadable videoControls={videoControls} />)}</div>;
}
