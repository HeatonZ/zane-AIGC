import { useState } from "react";
import { Maximize2, Play } from "lucide-react";
import { useProtectedMedia } from "../lib/mediaPreview";
import MediaDownloadButton from "./MediaDownloadButton";
import { MediaLightbox } from "./MediaLightbox";

/**
 * 单张图/视频/音频缩略图，按需加载（进入视口才取字节）。
 * 视觉作用域由调用方决定：管理端 studio-shot、客户端 zclient-shot，
 * 否则客户端会引用到只存在于管理端样式里的类名，缩略图退化成无样式方块。
 *
 * zoomable：图片可点击查看原图（原始字节 + 真实像素尺寸）。画布上的图是 512 预览，
 * 不提供这个入口时客户会以为成品就是 512。
 * 视频默认不自动下载字节，点击播放后再加载，避免画廊一次把带宽打满。
 */
export function RecentShot({ url, kind, label, className = "studio-shot", zoomable = false, videoControls = false, downloadable = false }: {
  url: string; kind: "image" | "video" | "audio"; label: string; className?: string; zoomable?: boolean; videoControls?: boolean; downloadable?: boolean;
}) {
  const [videoArmed, setVideoArmed] = useState(false);
  const media = useProtectedMedia(kind === "video" && !videoArmed ? undefined : url, kind);
  const [zoom, setZoom] = useState(false);
  const canZoom = zoomable && kind === "image" && Boolean(media.source);
  const waitingVideoClick = kind === "video" && !videoArmed;
  const isLoading = !waitingVideoClick && !media.error && !media.source;
  const loadingLabel = kind === "video" ? "视频加载中…" : kind === "audio" ? "音频加载中…" : "图片加载中…";
  const figureClass = [
    className,
    isLoading ? "is-loading" : "",
    kind === "video" && videoControls ? "is-video" : "",
    kind === "audio" ? "is-audio" : "",
  ].filter(Boolean).join(" ");
  return <>
    <figure className={figureClass} ref={node => media.holder(node)}>
      {waitingVideoClick
        ? <button
            type="button"
            className={`${className}-loading`}
            style={{ width: "100%", height: "100%", minHeight: 110, border: 0, cursor: "pointer", background: "rgba(15, 23, 42, 0.72)", color: "#e2e8f0" }}
            onClick={() => setVideoArmed(true)}
            title="点击加载并播放视频（节省网络流量）"
          >
            <Play size={22} />
            <span className={`${className}-loading-text`}>点击加载视频</span>
          </button>
        : media.error
        ? <div className={`${className}-fallback`} onClick={media.retry} role="button" tabIndex={0}>{media.error}</div>
        : isLoading
          ? <div className={`${className}-loading`} role="status" aria-live="polite" aria-label={loadingLabel}>
              <span className={`${className}-spinner`} aria-hidden="true" />
              <span className={`${className}-loading-text`}>{loadingLabel}</span>
            </div>
          : kind === "video"
            ? <video src={media.source} controls={videoControls || videoArmed} autoPlay={videoArmed} muted={!videoControls && !videoArmed} playsInline preload="metadata" />
            : kind === "audio"
              ? <audio src={media.source} controls preload="none" />
              : <img src={media.source} alt={label} loading="lazy" decoding="async"
                  role={canZoom ? "button" : undefined}
                  tabIndex={canZoom ? 0 : undefined}
                  title={canZoom ? "点击查看原图（原始分辨率）" : undefined}
                  onClick={() => { if (canZoom) setZoom(true); }}
                  onKeyDown={event => { if (canZoom && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); setZoom(true); } }} />}
      {canZoom && <span className={`${className}-zoom`} aria-hidden="true"><Maximize2 size={12} />看原图</span>}
      <figcaption className={`${className}-caption`}>
        <span>{label}</span>
        {downloadable && <MediaDownloadButton url={url} kind={kind} fallback={label || (kind === "video" ? "视频" : kind === "audio" ? "音频" : "图片")} className={`${className}-download`} />}
      </figcaption>
    </figure>
    {zoom && <MediaLightbox url={url} kind="image" label={label} onClose={() => setZoom(false)} />}
  </>;
}
