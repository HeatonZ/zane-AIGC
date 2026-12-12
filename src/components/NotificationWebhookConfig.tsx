import { Bell, Check, LoaderCircle, RefreshCw, Save, Send, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { loadNotificationWebhook, saveNotificationWebhook, testNotificationWebhook } from "../lib/api";
import type { NotificationWebhookSettings, NotificationWebhookTestResult } from "../types";

/** 事件的中文名与「什么时候会收到」——勾选列表直接用人话解释，避免只看到内部事件名。 */
export const notificationEventLabels: Record<string, string> = {
  "run.queued": "任务进入队列",
  "run.started": "任务开始执行",
  "run.waiting": "等待人工确认",
  "run.completed": "任务完成",
  "run.failed": "任务失败",
  "run.cancelled": "任务取消",
  "run.stale": "任务中断（需续跑）",
  "step.failed": "步骤失败",
  "step.completed_with_errors": "步骤部分失败",
  "review.approve": "审核通过",
  "review.redo": "审核退回",
};

/** 与后端 normalizeNotificationWebhookUrl 同一口径：只校验形状，不做网络探测。 */
export function notificationWebhookUrlError(value: string): string {
  const text = value.trim();
  if (!text) return "";
  if (text.length > 2048) return "地址过长，最多 2048 个字符。";
  if (/[\0\r\n\t]/.test(text)) return "地址不能包含控制字符。";
  let parsed: URL;
  try { parsed = new URL(text); } catch { return "请填写完整的 http(s) 地址，例如 https://discord.com/api/webhooks/…。"; }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return "只支持 http 或 https 地址。";
  if (parsed.username || parsed.password) return "地址不能内嵌用户名或密码。";
  if (parsed.hash) return "地址不能带片段（#）。";
  return "";
}

export function validAggregateSeconds(value: string) {
  const numeric = value.trim() ? Number(value) : NaN;
  return Number.isInteger(numeric) && numeric >= 5 && numeric <= 300;
}

export default function NotificationWebhookConfig() {
  const [snapshot, setSnapshot] = useState<NotificationWebhookSettings | null>(null);
  const [enabled, setEnabled] = useState(false);
  const [url, setUrl] = useState("");
  const [webhookFormat, setWebhookFormat] = useState<NotificationWebhookSettings["webhookFormat"]>("discord");
  const [events, setEvents] = useState<string[]>([]);
  const [aggregateSeconds, setAggregateSeconds] = useState("30");
  const [clearUrl, setClearUrl] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [needsReconcile, setNeedsReconcile] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [testResult, setTestResult] = useState<NotificationWebhookTestResult | null>(null);

  function adopt(current: NotificationWebhookSettings) {
    setSnapshot(current);
    setEnabled(current.enabled);
    setUrl("");
    setWebhookFormat(current.webhookFormat);
    setEvents(current.events);
    setAggregateSeconds(String(current.aggregateSeconds));
    setClearUrl(false);
    setTestResult(null);
    setNeedsReconcile(false);
  }

  async function read() {
    setLoading(true);
    setError("");
    setNotice("");
    try { adopt(await loadNotificationWebhook()); }
    catch (reason) {
      setError(reason instanceof Error ? reason.message : "无法读取通知 Webhook 配置");
      setNeedsReconcile(true);
    } finally { setLoading(false); }
  }
  useEffect(() => { void read(); }, []);

  function toggleEvent(type: string) {
    setEvents(current => current.includes(type) ? current.filter(item => item !== type) : [...current, type]);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!snapshot || needsReconcile || urlError || incomplete || !validAggregateSeconds(aggregateSeconds)) return;
    setSaving(true);
    setError("");
    setNotice("");
    setTestResult(null);
    try {
      const current = await saveNotificationWebhook({
        revision: snapshot.revision,
        enabled: enabled && !clearUrl,
        // 三态：清除 / 替换 / 省略保持。留空且未勾选清除 = 保持已保存地址。
        ...(clearUrl ? { url: "" } : url.trim() ? { url: url.trim() } : {}),
        webhookFormat,
        events,
        aggregateSeconds: Number(aggregateSeconds),
      });
      adopt(current);
      setNotice(current.enabled ? "已保存并启用运行事件通知。" : "已保存配置，运行事件通知已关闭。");
    } catch (reason) {
      // 服务端可能已经提交：禁用写入，先重新读取核对，不重复提交旧请求。
      setNeedsReconcile(true);
      setError((reason instanceof Error ? reason.message : "保存回执未知") + "。请先重新读取配置核对，不要重复提交旧请求。");
    } finally { setSaving(false); }
  }

  async function test() {
    setTesting(true);
    setError("");
    setNotice("");
    setTestResult(null);
    try {
      const result = await testNotificationWebhook();
      setTestResult(result);
      if (result.sent) setNotice("测试消息已发送（HTTP " + result.status + "）。");
      else setError(result.error ?? "目标未接受测试消息。请核对 Webhook 地址和目标平台。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "测试发送失败");
    } finally { setTesting(false); }
  }

  const busy = loading || saving || testing;
  const urlError = clearUrl ? "" : notificationWebhookUrlError(url);
  const hasStoredUrl = Boolean(snapshot?.hasUrl);
  const incomplete = enabled && !clearUrl && ((!url.trim() && !hasStoredUrl) || events.length === 0);
  const delivery = snapshot?.delivery;

  return (
    <form className="connection-settings" onSubmit={save}>
      <div className="connection-section-heading"><div><div><h2>运行事件通知</h2><p>将任务完成、失败和等待审核等事件发送到指定 Webhook。</p></div></div><button type="button" className="button button-outline" onClick={() => void read()} disabled={busy}><RefreshCw size={14} />重新读取配置</button></div>
      <div className="connection-fields">
        <div className="field-group">
          <label className="field-label" htmlFor="notification-webhook-url">Webhook 地址</label>
          <input
            id="notification-webhook-url"
            className="text-input mono-input"
            type="password"
            value={url}
            placeholder={hasStoredUrl ? "填入新地址即可替换" : "https://discord.com/api/webhooks/…"}
            onChange={event => setUrl(event.target.value)}
            disabled={busy || needsReconcile || clearUrl}
            aria-invalid={Boolean(urlError)}
            autoComplete="new-password"
            spellCheck={false}
          />
          {hasStoredUrl && !clearUrl && <small className="field-help">已保存 {snapshot?.urlMasked}。留空沿用该地址。<button type="button" className="text-button danger-text" onClick={() => setClearUrl(true)} disabled={busy || needsReconcile}>清除地址</button></small>}
          {clearUrl && <small className="field-help">保存后清除地址并关闭通知。<button type="button" className="text-button" onClick={() => setClearUrl(false)} disabled={busy}>取消清除</button></small>}
        </div>
        <div className="field-group">
          <label className="field-label" htmlFor="notification-webhook-format">目标平台</label>
          <select id="notification-webhook-format" className="text-input" value={webhookFormat} onChange={event => setWebhookFormat(event.target.value as NotificationWebhookSettings["webhookFormat"])} disabled={busy || needsReconcile}>
            {(snapshot?.formats ?? [{ id: "discord" as const, label: "Discord", maxChars: 1900 }, { id: "generic" as const, label: "通用 JSON", maxChars: 1900 }]).map(format => (
              <option key={format.id} value={format.id}>{format.label}</option>
            ))}
          </select>
        </div>
        <div className="field-group">
          <label className="field-label" htmlFor="notification-webhook-aggregate">聚合窗口（秒）</label>
          <input id="notification-webhook-aggregate" className="text-input" type="number" min={5} max={300} step={1} value={aggregateSeconds} onChange={event => setAggregateSeconds(event.target.value)} disabled={busy || needsReconcile} aria-invalid={!validAggregateSeconds(aggregateSeconds)} />
          <small className="field-help">窗口内的事件合并发送，每条消息最多 {snapshot?.limits?.eventsPerMessage ?? 10} 个事件。</small>
        </div>
      </div>

      <div className="field-group">
        <span className="field-label">通知事件</span>
        <div className="profile-grid">
          {(snapshot?.supportedEvents ?? Object.keys(notificationEventLabels)).map(type => {
            const selected = events.includes(type);
            return <label className={`profile-choice ${selected ? "selected" : ""}`} key={type}>
              <input type="checkbox" checked={selected} onChange={() => toggleEvent(type)} disabled={busy || needsReconcile} />
              <span className="profile-check"><Check size={12} /></span>
              <span className="profile-choice-name">{notificationEventLabels[type] ?? type}</span>
            </label>;
          })}
        </div>
      </div>

      <label className="checkbox-row"><input type="checkbox" checked={enabled && !clearUrl} onChange={event => setEnabled(event.target.checked)} disabled={busy || needsReconcile || clearUrl} />启用运行事件通知</label>
      {incomplete && <div className="notice"><Bell size={15} />启用通知需要 Webhook 地址和至少一个事件。</div>}

      {delivery && <details>
        <summary>投递统计（本进程）</summary>
        <small className="field-help">待发送 {delivery.pendingEvents} 个事件 · 已送达 {delivery.deliveredMessages} 条消息（{delivery.deliveredEvents} 个事件） · 失败 {delivery.failedMessages} 条 · 丢弃 {delivery.droppedEvents} 个事件</small>
        {delivery.lastSuccessAt && <small className="field-help">最近成功 {delivery.lastSuccessAt}</small>}
        {delivery.lastError && <small className="field-help">最近错误 {delivery.lastError}</small>}
      </details>}

      {notice && <div className="notice success-notice"><Check size={15} />{notice}</div>}
      {urlError && <div className="notice error-notice"><X size={15} />{urlError}</div>}
      {!validAggregateSeconds(aggregateSeconds) && <div className="notice error-notice"><X size={15} />聚合窗口必须是 5–300 的整数秒。</div>}
      {error && <div className="notice error-notice"><X size={15} />{error}</div>}
      {testResult && <small className="field-help">测试回执：{testResult.sent ? "已送达" : "未送达"} · HTTP {testResult.status} · {testResult.attemptedAt} · 目标 {testResult.urlMasked}。</small>}

      <div className="connection-form-footer">
        <span>测试消息发送到已保存的 Webhook。</span>
        <div className="footer-actions">
          <button className="button button-outline" type="button" onClick={() => void test()} disabled={busy || needsReconcile || !hasStoredUrl || clearUrl}>{testing ? <LoaderCircle className="spin" size={15} /> : <Send size={15} />}{testing ? "发送中…" : "发送测试消息"}</button>
          <button className="button button-dark" type="submit" disabled={busy || !snapshot || needsReconcile || Boolean(urlError) || incomplete || !validAggregateSeconds(aggregateSeconds)}>{saving ? <LoaderCircle className="spin" size={15} /> : <Save size={15} />}{saving ? "保存中…" : "保存通知配置"}</button>
        </div>
      </div>
    </form>
  );
}
