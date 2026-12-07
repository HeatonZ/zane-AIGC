import { ChevronDown, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { loadMcpServers } from "../lib/api";
import type { JsonValue, McpServer, WorkflowStepDefinition } from "../types";

/** core.mcp_tool 的服务与工具选择：直接读写 capabilityConfig.connectionId / toolName。
 *  目录读取失败是建议性的（仍可手填），只有执行时才要求服务可达。 */
export default function McpToolStepConfig({ step, onChange, onOpenConnections }: { step: WorkflowStepDefinition; onChange(step: WorkflowStepDefinition): void; onOpenConnections(): void }) {
  const [servers, setServers] = useState<McpServer[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const connectionId = String(step.capabilityConfig?.connectionId ?? "");
  const toolName = String(step.capabilityConfig?.toolName ?? "");
  const selected = servers.find((server) => server.serverId === connectionId);
  const tool = selected?.tools.find((item) => item.name === toolName);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    loadMcpServers({ limit: 100 })
      .then((page) => { if (!controller.signal.aborted) { setServers(page.servers); setLoading(false); } })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        setServers([]);
        setLoading(false);
        setError(reason instanceof Error ? reason.message : "无法读取 MCP 服务目录");
      });
    return () => controller.abort();
  }, [refresh]);

  function write(config: Record<string, JsonValue>) {
    onChange({ ...step, capabilityConfig: { ...(step.capabilityConfig ?? {}), ...config } });
  }

  return <div className="designer-subsection capability-config">
    <div className="designer-subsection-heading"><div><h3>MCP 服务与工具</h3><p>从系统配置的服务里选择工具；参数与输出映射在下方能力配置中填写。</p></div>
      <button className="text-button" type="button" disabled={loading} onClick={() => setRefresh((current) => current + 1)}>{loading ? "读取中…" : <><RefreshCw size={12} /> 重新读取</>}</button>
    </div>
    <div className="step-profile-row">
      <label className="field-group"><span className="field-label">MCP 服务</span>
        <div className="select-wrap"><select className="text-input" value={connectionId} onChange={(event) => write({ connectionId: event.target.value, ...(event.target.value !== connectionId ? { toolName: "" } : {}) })} aria-label="MCP 服务">
          <option value="">选择服务</option>
          {!selected && connectionId && <option value={connectionId}>{connectionId}（未在当前目录中）</option>}
          {servers.map((server) => <option key={server.serverId} value={server.serverId}>{server.name || server.serverId}{server.enabled ? "" : " · 已关闭"}{server.tools.length ? "" : " · 未发现工具"}</option>)}
        </select><ChevronDown size={13} /></div>
      </label>
      <label className="field-group"><span className="field-label">工具</span>
        <div className="select-wrap"><select className="text-input" value={toolName} onChange={(event) => write({ toolName: event.target.value })} aria-label="MCP 工具">
          <option value="">选择工具</option>
          {!tool && toolName && <option value={toolName}>{toolName}（未登记）</option>}
          {(selected?.tools ?? []).map((item) => <option key={item.name} value={item.name}>{item.title && item.title !== item.name ? item.name + " · " + item.title : item.name}</option>)}
        </select><ChevronDown size={13} /></div>
      </label>
    </div>
    {error && <div className="designer-profile-error">{error}（仍可手工填写 connectionId 与 toolName；只有执行时才需要该服务可达）</div>}
    {selected && !selected.enabled && <div className="designer-profile-error">该服务当前是关闭状态，执行会明确失败；到「集成连接 → MCP 服务」启用。</div>}
    {selected && !selected.tools.length && <div className="designer-profile-error">还没有工具目录：先在<a href="#" onClick={(event) => { event.preventDefault(); onOpenConnections(); }}>集成连接</a>里点「发现工具」。</div>}
    {tool?.description && <small className="field-help">{tool.description}</small>}
    {tool?.inputSchema && <details className="capability-config-field"><summary>工具输入 schema（声明步骤输入后可在 arguments 里用 {`{{输入key}}`} 引用）</summary><pre className="mcp-tool-schema">{JSON.stringify(tool.inputSchema, null, 2)}</pre></details>}
  </div>;
}
