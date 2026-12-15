import { useEffect, useState } from "react";
import { listOwnVideos, type OwnVideo } from "../lib/ownVideo";
import { runDate } from "../lib/runDetails";
import MediaDownloadButton from "./MediaDownloadButton";
import { ProtectedMediaPreview } from "./UserMediaInput";

function VideoCard({ video, userId }: { video: OwnVideo; userId: string }) {
  const [copy, setCopy] = useState("");
  async function copyPrompt() {
    if (!video.prompt) return;
    try { await navigator.clipboard.writeText(video.prompt); setCopy("已复制"); }
    catch { setCopy("请选中文本手动复制"); }
  }
  return <>
    <div className="zclient-video-preview">
      <ProtectedMediaPreview url={video.url} kind="video" label="生成视频" userId={userId} />
    </div>
    <MediaDownloadButton url={video.url} filename={video.url.split("/").at(-1)} kind="video" fallback="生成视频" className="zclient-btn" />
    <details className="zclient-steps" open>
      <summary>H3 视频提示词</summary>
      {video.prompt ? <>
        <pre className="zclient-video-prompt">{video.prompt}</pre>
        <button type="button" className="zclient-btn" onClick={() => void copyPrompt()}>复制提示词</button>
        <span role="status">{copy}</span>
      </> : <p className="zclient-muted">没有可核对的 H3 视频提示词。</p>}
    </details>
  </>;
}

export default function OwnVideoResults({ userId, selected }: { userId: string; selected?: OwnVideo }) {
  const [videos, setVideos] = useState<OwnVideo[]>([]);
  const [choice, setChoice] = useState("");
  const [request, setRequest] = useState<{ cursor?: string }>({});
  const [next, setNext] = useState<string>();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setNext(undefined);
    setFailed(false);
    void listOwnVideos(userId, controller.signal, request.cursor).then(page => {
      if (controller.signal.aborted) return;
      setVideos(previous => [...new Map([...previous, ...page.videos].map(v => [v.id, v])).values()]);
      setNext(page.next);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [userId, request]);

  const options = selected ? [selected, ...videos.filter(v => v.id !== selected.id)] : videos;
  const current = options.find(video => video.id === choice) ?? options[0];
  if (!current && !next && !failed) return null;
  return <section className="zclient-card" aria-label="我的 AI 视频">
    <h2>我的 AI 视频</h2>
    {current && <>
      {options.length > 1
        ? <select className="zclient-input" aria-label="选择 AI 视频" value={current.id} onChange={e => setChoice(e.target.value)}>
          {options.map((v, index) => <option key={v.id} value={v.id}>视频 {index + 1} · {runDate(v.createdAt)}</option>)}
        </select>
        : <p className="zclient-muted">{runDate(current.createdAt)}</p>}
      <VideoCard key={current.id} video={current} userId={userId} />
    </>}
    {failed && <p role="alert">视频作品暂时读取不到。<button type="button" className="zclient-btn" onClick={() => setRequest({ ...request })}>重试</button></p>}
    {next && <button type="button" className="zclient-btn" onClick={() => setRequest({ cursor: next })}>查看更多视频</button>}
  </section>;
}
