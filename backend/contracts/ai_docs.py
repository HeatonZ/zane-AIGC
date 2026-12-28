"""Generate the versioned AI contract documents from backend/ sources.

The six artifacts under docs/ are generated artifacts: static prose lives in
backend/contracts/guide/, the MCP tool surface and the per-operation catalogue
come from the backend code and OperationRegistry. Never edit docs/ai-* by hand;
run ``bun run docs:ai``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any
ROOT = Path(__file__).resolve().parents[2]
GUIDE_DIR = Path(__file__).resolve().parent / "guide"

AI_DOCUMENTS = (
    "docs/ai-foundation.md",
    "docs/ai-operator.md",
    "docs/ai-operator-changelog.md",
    "docs/ai-tools.md",
    "docs/ai-operations.md",
    "docs/ai-openapi.json",
)

OPERATIONS_HEADER = (
    "# HTTP 操作目录（含 MCP 投影）\n\n"
    "由 bun run docs:ai 生成；不要直接编辑。这里逐个列出后端 OperationRegistry 的 HTTP 操作及其 `MCP：` 投影字段；"
    "真正挂载的 MCP 工具面见 ai-tools.md，请求/响应参数见 ai-openapi.json。\n\n"
)

TOOLS_HEADER = (
    "# MCP 工具面\n\n"
    "由 bun run docs:ai 生成；不要直接编辑。这里只列服务器实际挂载的 MCP 入口与工具；"
    "全部 HTTP 操作（含 MCP 投影）见 ai-operations.md，请求/响应参数见 ai-openapi.json。\n\n"
)


def _external_data_dir() -> Path:
    """Pick a stable scratch dir outside source_root, regardless of TMPDIR/TEMP/TMP."""
    candidates = [Path(os.environ[key]) for key in ("TMPDIR", "TEMP", "TMP") if os.environ.get(key)]
    try:
        candidates.append(Path.home() / ".cache")
    except RuntimeError:
        # Restricted/sandboxed shells (e.g. Windows without USERPROFILE/HOME)
        # cannot resolve Path.home(); fall through to ROOT.parent.
        pass
    candidates.append(ROOT.parent)
    source = ROOT.resolve()
    for candidate in candidates:
        base = candidate.resolve()
        if base == source or base.is_relative_to(source):
            continue
        try:
            (base / "zane-ai-contract-export").mkdir(parents=True, exist_ok=True)
            return base / "zane-ai-contract-export"
        except OSError:
            continue
    raise RuntimeError("无法在 source_root 之外找到临时目录；请将 TMPDIR/TEMP/TMP 指向仓库外部目录。")


def _build_admin_app() -> Any:
    """Build the real admin ASGI app in memory; no services or network are started."""
    from backend.core.config import BackendSettings
    from backend.domains.credits.repo import MemoryCreditRepo
    from backend.engine.queue import MemoryRunStore
    from backend.engine.scheduler import ResourceScheduler
    from backend.engine.cancel import CancelRegistry
    from backend.runtime.build import GenerationBuildContext, build_apps, build_services

    data_dir = _external_data_dir()
    settings = BackendSettings(source_root=ROOT, data_dir=data_dir, release_id="contract-export")
    context = GenerationBuildContext(
        settings=settings,
        generation_settings=settings,
        db=None,
        run_store=MemoryRunStore(credit_repo=MemoryCreditRepo()),
        scheduler=ResourceScheduler(),
        cancel_registry=CancelRegistry(),
        data_dir=data_dir,
        packages_root=None,
        assets_root=None,
        bun_executable=None,
        static_proxy=None,
        frontend_ready=False,
        secure_cookies=False,
        trusted_origin=None,
    )
    services = build_services(context)
    admin_app, _public_app = build_apps(context, services, manage_worker_lifecycle=False)
    return admin_app


def render_operation_catalogue(registry: Any) -> str:
    """Describe every live backend operation, including its MCP projection."""
    lines = [OPERATIONS_HEADER.rstrip("\n"), ""]
    for op in registry.operations:
        lines.extend(
            [
                f"## {op.op_id}",
                "",
                f"{op.method} {op.path}",
                "",
                f"- 权限：`{op.access}`",
                f"- MCP：`{op.mcp_tool or '-'}`",
                f"- 幂等：`{op.idempotency or '-'}`",
                "",
                op.summary,
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def _table_cell(value: object) -> str:
    """Collapse text to a single table cell so generated tables stay parseable."""
    return " ".join(str(value or "-").split()).replace("|", "\\|")


def _contribution_doc_note(contribution: Any) -> str:
    """Return the contribution's own note without its markdown table decoration."""
    return str(getattr(contribution, "doc_note", "") or "").strip().rstrip("|").rstrip()


def render_mcp_tools(registry: Any | None = None) -> str:
    """Describe only the MCP endpoints and tools the server actually mounts.

    Base tools come from ``package_mcp._base_tool_definitions``; each extension
    admin contribution is rendered as its own endpoint section so operator tools
    are never regrouped under another business's endpoint. Tool summaries still
    come from the live OperationRegistry, keyed by MCP tool name.
    """
    from backend.contracts.package_mcp import _base_tool_definitions
    from backend.domains.packages.extensions import get_default_extension_registry

    base_tools = _base_tool_definitions(has_credits=True, has_assets=True, has_runs=True)
    contributions = get_default_extension_registry().admin_contributions()
    admin_rows = [
        f"| `POST {c.endpoint}` | `{c.doc_source}` | {len(c.tool_names)} |" + c.doc_note
        for c in contributions
    ]
    summaries: dict[str, str] = {}
    if registry is not None:
        summaries = {op.mcp_tool: op.summary for op in registry.operations if op.mcp_tool}
    lines = [
        TOOLS_HEADER.rstrip("\n"),
        "",
        "## 入口",
        "",
        "| 入口 | 工具来源 | 当前工具数 | 说明 |",
        "| --- | --- | --- | --- |",
        f"| `POST /mcp` | `package_mcp._base_tool_definitions` | {len(base_tools)} |"
        " 账号基础工具；账号只解析出唯一可用场景包时，同一路径改为直接服务该包的工具集 |",
        "| `POST /mcp/packages/{package_id}` | 该包 `package.json` 的 `zaneScenePackage.mcp.actions[].toolName` |"
        " 按包动态 | 场景包工具；包在运行时安装，用 `list_packages` 或 `zane://packages` 读取当前账号的包与工具名 |",
        *admin_rows,
        "",
        f"## `POST /mcp` 基础工具（{len(base_tools)}）",
        "",
        "| 工具 | 读/写 | 说明 |",
        "| --- | --- | --- |",
    ]
    for tool in base_tools:
        read_only = (tool.get("annotations") or {}).get("readOnlyHint")
        lines.append(
            f"| `{tool['name']}` | {'read' if read_only else 'write'} | {_table_cell(tool.get('description'))} |"
        )
    for contribution in contributions:
        note = _contribution_doc_note(contribution)
        lines.extend(
            [
                "",
                f"## `POST {contribution.endpoint}` 运营工具（{len(contribution.tool_names)}）",
                "",
            ]
        )
        if note:
            lines.extend([note, ""])
        lines.extend(["| 工具 | 说明 |", "| --- | --- |"])
        for name in sorted(contribution.tool_names):
            lines.append(f"| `{name}` | {_table_cell(summaries.get(name))} |")
    lines.extend(
        [
            "",
            "## `POST /mcp/packages/{package_id}` 场景包工具（按包动态）",
            "",
            "场景包在运行时安装，工具清单由包内 `package.json` 的 `zaneScenePackage.mcp.actions[].toolName` 决定，"
            "因此这里不固定列出。接入时先用 `list_packages` 工具或 `zane://packages` 资源读取当前账号可用的包、"
            "`/mcp/packages/{package_id}` 路径与工具名；改名或新增动作以已安装包为准。",
            "",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def render_ai_contracts() -> dict[str, str]:
    """Return the six generated documents keyed by their docs/ relative path."""
    from backend.contracts.openapi import export_openapi

    app = _build_admin_app()
    registry = app.state.registry
    # Explicit mapping keeps the document names stable if a new guide is added.
    result: dict[str, str] = {}
    result["docs/ai-foundation.md"] = (GUIDE_DIR / "foundation.md").read_text(encoding="utf-8")
    result["docs/ai-operator.md"] = (GUIDE_DIR / "operator.md").read_text(encoding="utf-8")
    result["docs/ai-operator-changelog.md"] = (GUIDE_DIR / "operator-changelog.md").read_text(encoding="utf-8")
    result["docs/ai-tools.md"] = render_mcp_tools(registry)
    result["docs/ai-operations.md"] = render_operation_catalogue(registry)
    openapi = export_openapi(app, registry, audience="admin")
    result["docs/ai-openapi.json"] = json.dumps(openapi, ensure_ascii=False, separators=(",", ":")) + "\n"
    return {key: value.replace("\r\n", "\n") for key, value in result.items()}


_OP_HEADING_RE = re.compile(r"^## (\S+)", re.MULTILINE)
_TOOL_ROW_RE = re.compile(r"^\| `([A-Za-z0-9_.-]+)` \|", re.MULTILINE)
_GUIDE_DOC_NAMES = frozenset(
    {
        "docs/ai-foundation.md",
        "docs/ai-operator.md",
        "docs/ai-operator-changelog.md",
    }
)


def _format_id_list(values: list[str], *, limit: int = 8) -> str:
    if len(values) <= limit:
        return ", ".join(values)
    head = ", ".join(values[:limit])
    return f"{head} ... (+{len(values) - limit})"


def _summarize_drift(name: str, actual: str, expected: str) -> str:
    """Return a concise semantic summary of why a generated contract artifact drifted."""
    if not actual:
        return "文件缺失"
    if name in _GUIDE_DOC_NAMES:
        return "静态指南与 backend/contracts/guide/ 不一致"
    if name == "docs/ai-openapi.json":
        try:
            actual_doc = json.loads(actual)
            expected_doc = json.loads(expected)
        except json.JSONDecodeError:
            return "OpenAPI JSON 无法解析"
        if not isinstance(actual_doc, dict) or not isinstance(expected_doc, dict):
            return "OpenAPI 顶层结构变化"
        actual_ops = {
            str(item.get("opId")): item
            for item in actual_doc.get("x-zane-operations", [])
            if isinstance(item, dict) and item.get("opId")
        }
        expected_ops = {
            str(item.get("opId")): item
            for item in expected_doc.get("x-zane-operations", [])
            if isinstance(item, dict) and item.get("opId")
        }
        added_ops = sorted(expected_ops.keys() - actual_ops.keys())
        removed_ops = sorted(actual_ops.keys() - expected_ops.keys())
        changed_ops = sorted(
            op_id for op_id in (actual_ops.keys() & expected_ops.keys()) if actual_ops[op_id] != expected_ops[op_id]
        )
        parts: list[str] = []
        if added_ops:
            parts.append(f"+opId[{_format_id_list(added_ops)}]")
        if removed_ops:
            parts.append(f"-opId[{_format_id_list(removed_ops)}]")
        if changed_ops:
            parts.append(f"~opId[{_format_id_list(changed_ops)}]")
        actual_paths = set((actual_doc.get("paths") or {}).keys())
        expected_paths = set((expected_doc.get("paths") or {}).keys())
        added_paths = sorted(expected_paths - actual_paths)
        removed_paths = sorted(actual_paths - expected_paths)
        if added_paths:
            parts.append(f"+path[{_format_id_list(added_paths, limit=5)}]")
        if removed_paths:
            parts.append(f"-path[{_format_id_list(removed_paths, limit=5)}]")
        return "; ".join(parts) if parts else "schema/组件定义或元数据变化"
    if name == "docs/ai-operations.md":
        actual_ops = set(_OP_HEADING_RE.findall(actual))
        expected_ops = set(_OP_HEADING_RE.findall(expected))
        added = sorted(expected_ops - actual_ops)
        removed = sorted(actual_ops - expected_ops)
        parts = []
        if added:
            parts.append(f"+op[{_format_id_list(added)}]")
        if removed:
            parts.append(f"-op[{_format_id_list(removed)}]")
        return "; ".join(parts) if parts else "操作摘要或顺序变化"
    if name == "docs/ai-tools.md":
        actual_tools = set(_TOOL_ROW_RE.findall(actual))
        expected_tools = set(_TOOL_ROW_RE.findall(expected))
        added = sorted(expected_tools - actual_tools)
        removed = sorted(actual_tools - expected_tools)
        parts = []
        if added:
            parts.append(f"+tool[{_format_id_list(added)}]")
        if removed:
            parts.append(f"-tool[{_format_id_list(removed)}]")
        return "; ".join(parts) if parts else "工具说明或入口表格变化"
    return "内容不一致"


def write_or_check(root: Path, *, check: bool) -> bool:
    """Write all generated documents, or return True when any document drifted."""
    contracts = render_ai_contracts()
    drift = False
    for name in AI_DOCUMENTS:
        target = root / name
        expected = contracts[name]
        if check:
            actual = target.read_text(encoding="utf-8").replace("\r\n", "\n") if target.exists() else ""
            if actual != expected:
                summary = _summarize_drift(name, actual, expected)
                print(f"AI contract drift: {name} ({summary}); run bun run docs:ai (or bun run check:fast:fix)")
                drift = True
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(expected, encoding="utf-8", newline="\n")
            print(f"Generated {name}")
    return drift

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate AI contract documents from backend sources.")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root holding docs/")
    parser.add_argument("--check", action="store_true", help="fail on drift without writing")
    args = parser.parse_args(argv)
    return 1 if write_or_check(args.root.resolve(), check=args.check) else 0


if __name__ == "__main__":
    raise SystemExit(main())
