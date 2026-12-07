import { useEffect, useState, type FormEvent } from "react";
import { createMcpServer, deleteMcpServer, discoverMcpTools, loadMcpServers, updateMcpServer } from "../lib/api";
import type { McpServer } from "../types";

/** 系统 MCP 服务配置（集成连接）。只编辑 URL 与令牌环境变量名，令牌值永不进入页面状态。
 *  工具发现是只读的 initialize/tools/list，不调用工具、不生成、不计费。 */

interface Draft {
  serverId: string;
  name: string;
  url: string;
  tokenEnv: string;
  enabled: boolean;
  /** 显式清除已保存的令牌环境变量名；留空输入框本身表示「保持原值」。 */
  clearToken: boolean;
}

function draftFrom(server?: McpServer): Draft {
  return {
    serverId: server?.serverId ?? "mcp-" + crypto.randomUUID(),
    name: server?.name ?? "",
    url: server?.url ?? "",
    tokenEnv: server?.tokenEnv ?? "",
    enabled: server?.enabled ?? false,
    clearToken: false,
  };
}

function urlError(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return "请填写 MCP 服务地址";
  let parsed: URL;
  try { parsed = new URL(trimmed); }
  catch { return "请填写完整的 http(s) 地址，例如 http://127.0.0.1:3425/mcp/magpie/image"; }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "只支持 http 或 https";
  if (parsed.username || parsed.password) return "地址不能内嵌用户名或密码；令牌请改用环境变量名";
  if (parsed.search || parsed.hash) return "地址不能带查询串或片段";
  return "";
}

function tokenEnvError(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return "";
  return /^[A-Z][A-Z0-9_]{0,127}$/.test(trimmed) ? "" : "只能使用大写字母、数字和下划线，且以字母开头";
}

export default function McpServersConfig() {
  const [servers, setServers] = useState<McpServer[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [draft, setDraft] = useState<Draft>(() => draftFrom());
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [needsReconcile, setNeedsReconcile] = useState(false);

  const selected = servers.find((server) => server.serverId === selectedId);

  function select(server?: McpServer) {
    setSelectedId(server?.serverId ?? "");
    setDraft(draftFrom(server));
    setNeedsReconcile(false);
    setError("");
    setNotice("");
  }

  async function refresh(preferred?: string) {
    const list = await loadMcpServers({ limit: 100 });
    setServers(list.servers);
    const next = preferred ? list.servers.find((server) => server.serverId === preferred) : undefined;
    if (next) select(next);
    else if (!list.servers.length) select();
    else if (preferred) setSelectedId(preferred);
    return list;
  }

  useEffect(() => {
    refresh()
      .then((list) => { if (list.servers.length) select(list.servers[0]); })
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "无法读取 MCP 服务目录"))
      .finally(() => setLoading(false));
  }, []);

  async function save(event: FormEvent) {
    event.preventDefault();
    const invalidUrl = urlError(draft.url);
    const invalidEnv = tokenEnvError(draft.tokenEnv);
    if (invalidUrl || invalidEnv || !draft.name.trim()) {
      setError(invalidUrl || invalidEnv || "请填写显示名");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const tokenEnv = draft.clearToken ? "" : draft.tokenEnv.trim();
      const saved = selected
        ? await updateMcpServer(selected.serverId, { revision: selected.revision, name: draft.name, url: draft.url, ...(tokenEnv || draft.clearToken ? { tokenEnv } : {}), enabled: draft.enabled })
        : await createMcpServer({ serverId: draft.serverId, name: draft.name, url: draft.url, tokenEnv: tokenEnv || undefined, enabled: draft.enabled });
      setNotice(selected ? "MCP 服务已保存。地址或令牌变化后请重新发现工具。" : "MCP 服务已创建。接下来发现工具，步骤里才能选择它。");
      setNeedsReconcile(false);
      await refresh(saved.serverId);
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "保存失败";
      setError(message);
      if (/409|revision|冲突|已存在/.test(message)) setNeedsReconcile(true);
    } finally {
      setBusy(false);
    }
  }

  async function discover() {
    if (!selected) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await discoverMcpTools(selected.serverId);
      setNotice(`工具发现完成：${result.tools.length} 个工具（${result.protocolVersion}）。发现只读取目录，没有调用任何工具。`);
      await refresh(selected.serverId);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "工具发现失败");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!selected) return;
    if (!window.confirm(`删除 MCP 服务「${selected.name || selected.serverId}」？只删除配置与工具缓存，不删除历史运行或上游数据。`)) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await deleteMcpServer(selected.serverId, selected.revision);
      setNotice("MCP 服务已删除。");
      select();
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "删除失败");
      setNeedsReconcile(true);
    } finally {
      setBusy(false);
    }
  }

  const invalidUrl = urlError(draft.url);
  const invalidEnv = tokenEnvError(draft.tokenEnv);

  return <section className="settings-card direct-llm-config">
    <div className="settings-card-heading">
      <div><div className="eyebrow"><span className="eyebrow-line" />MCP SERVICES</div><h2>MCP 服务</h2><p>系统级 Streamable HTTP MCP 连接与工具目录。本机/内网地址可用（例如 Magpie <code>http://127.0.0.1:3425/mcp/magpie/image</code>）；只保存令牌环境变量名，令牌值不落库、不回显。</p></div>
      <button className="button button-outline" type="button" disabled={busy || loading} onClick={() => select()}>新建服务</button>
    </div>
    {loading ? <div className="settings-empty">正在读取 MCP 服务…</div> : <>
      <div className="step-profile-row">
        <div className="field-group">
          <label className="field-label" htmlFor="mcp-server-select">服务（{servers.length}）</label>
          <div className="select-wrap"><select id="mcp-server-select" value={selectedId} onChange={(event) => { const found = servers.find((server) => server.serverId === event.target.value); if (found) select(found); else select(); }} disabled={busy}>
            {!selectedId && <option value="">新服务</option>}
            {servers.map((server) => <option key={server.serverId} value={server.serverId}>{server.name || server.serverId}{server.enabled ? " · 已启用" : " · 已关闭"}</option>)}
          </select></div>
        </div>
        <div className="field-group">
          <label className="field-label" htmlFor="mcp-server-name">显示名</label>
          <input id="mcp-server-name" className="text-input" value={draft.name} placeholder="例如 Magpie 图像" onChange={(event) => setDraft((current) => ({ ...current, name: event.target.value }))} disabled={busy || needsReconcile} />
        </div>
      </div>
      <form onSubmit={save}>
        <div className="field-group">
          <label className="field-label" htmlFor="mcp-server-url">Streamable HTTP 地址</label>
          <input id="mcp-server-url" className="text-input mono-input" value={draft.url} placeholder="http://127.0.0.1:3425/mcp/magpie/image" onChange={(event) => setDraft((current) => ({ ...current, url: event.target.value }))} disabled={busy || needsReconcile} aria-invalid={Boolean(invalidUrl)} spellCheck={false} />
          {invalidUrl ? <small role="alert">{invalidUrl}</small> : <small>允许本机/内网/回环；拒绝 URL 内嵌凭据、查询串与片段。</small>}
        </div>
        <div className="step-profile-row">
          <div className="field-group">
            <label className="field-label" htmlFor="mcp-server-token-env">令牌环境变量名（可选）</label>
            <input id="mcp-server-token-env" className="text-input mono-input" value={draft.tokenEnv} placeholder="MAGPIE_MCP_TOKEN" onChange={(event) => setDraft((current) => ({ ...current, tokenEnv: event.target.value }))} disabled={busy || needsReconcile} aria-invalid={Boolean(invalidEnv)} autoComplete="off" spellCheck={false} />
            {invalidEnv ? <small role="alert">{invalidEnv}</small> : <small>只保存变量名；执行时从工作台服务进程环境读取 Bearer 令牌。本机 Magpie 通常留空。</small>}
            {selected && selected.hasToken && <label className="checkbox-row"><input type="checkbox" checked={draft.clearToken} onChange={(event) => setDraft((current) => ({ ...current, clearToken: event.target.checked, tokenEnv: event.target.checked ? "" : current.tokenEnv }))} disabled={busy || needsReconcile} /> 清除已保存的变量名（输入框留空表示保持）</label>}
          </div>
          <div className="field-group">
            <label className="field-label" htmlFor="mcp-server-id">服务 ID</label>
            <input id="mcp-server-id" className="text-input mono-input" value={draft.serverId} onChange={(event) => setDraft((current) => ({ ...current, serverId: event.target.value }))} disabled={Boolean(selected) || busy || needsReconcile} spellCheck={false} />
            <small>创建时生成并固定；409 后先读取同一 ID 对账，不换 ID 重建。</small>
          </div>
        </div>
        <label className="checkbox-row"><input type="checkbox" checked={draft.enabled} onChange={(event) => setDraft((current) => ({ ...current, enabled: event.target.checked }))} disabled={busy || needsReconcile} /> 启用（步骤可选此服务）</label>
        {selected && <div className="direct-llm-credential-note">
          <span>工具目录：{selected.tools.length} 个{selected.toolsFetchedAt ? ` · ${new Date(selected.toolsFetchedAt).toLocaleString()}` : " · 尚未发现"}</span>
          <span>{selected.hasToken ? selected.tokenAvailable ? "令牌环境变量已就绪" : "令牌环境变量尚未在工作台进程中设置" : "未配置令牌"}</span>
        </div>}
        {needsReconcile && <div className="designer-profile-error">保存状态未知或 revision 已变化：请先重新读取该服务再决定，不自动重放写入。</div>}
        <div className="direct-llm-provider-actions">
          <button className="button button-dark" type="submit" disabled={busy || needsReconcile}>{busy ? "处理中…" : selected ? "保存修改" : "创建服务"}</button>
          {selected && <button className="button button-outline" type="button" disabled={busy} onClick={discover}>发现工具</button>}
          {selected && <button className="button button-outline" type="button" disabled={busy} onClick={remove}>删除</button>}
        </div>
      </form>
      {error && <div className="notice error" role="alert">{error}</div>}
      {notice && <div className="notice success-notice" role="status">{notice}</div>}
      {selected && selected.tools.length > 0 && <div className="mcp-tool-list">
        <h3>已发现工具</h3>
        <p>步骤里选择 <code>core.mcp_tool</code>，填入服务 ID 与工具名；参数与输出映射见下方工具输入 schema。</p>
        {selected.tools.map((tool) => <details className="mcp-tool-row" key={tool.name}>
          <summary><strong>{tool.name}</strong>{tool.title && tool.title !== tool.name ? <span>{tool.title}</span> : null}{tool.annotations?.readOnlyHint ? <em>只读</em> : tool.annotations?.openWorldHint ? <em>外部</em> : null}</summary>
          {tool.description && <p>{tool.description}</p>}
          {tool.inputSchema && <pre className="mcp-tool-schema">{JSON.stringify(tool.inputSchema, null, 2)}</pre>}
        </details>)}
      </div>}
    </>}
  </section>;
}
