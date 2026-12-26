"""Read-only doctor for the Python/Bun AI contract surface.

Validates that the generated docs/ai-* files are in sync with the backend
OperationRegistry and that the MCP guide resources are present. Never starts a
server and never generates anything.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from backend.contracts.ai_docs import AI_DOCUMENTS, write_or_check
from backend.contracts.package_mcp import _base_tool_definitions
from backend.domains.packages.extensions import get_default_extension_registry

ROOT = Path(__file__).resolve().parents[2]
GUIDE_DIR = ROOT / "backend" / "contracts" / "guide"


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def doctor(root: Path) -> dict[str, object]:
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))
        if not ok:
            failures.append(name)

    check("generated docs are current", write_or_check(root, check=True) == 0)
    openapi = json.loads((root / "docs" / "ai-openapi.json").read_text(encoding="utf-8"))
    operations = openapi.get("x-zane-operations", [])
    audience = openapi.get("x-zane-audience")
    paths = openapi.get("paths", {})
    check("admin contract audience", audience == "admin", str(audience))
    check("non-empty operation catalogue", bool(operations), f"{len(operations)} operations")
    check("non-empty HTTP surface", bool(paths), f"{len(paths)} paths")
    op_ids = [operation.get("opId") for operation in operations]
    check("unique operation ids", len(op_ids) == len(set(op_ids)))
    operations_md = _read_text(root / "docs" / "ai-operations.md")
    operation_headings = set(re.findall(r"^## (\S+)", operations_md, re.MULTILINE))
    missing = [op_id for op_id in op_ids if op_id not in operation_headings]
    check("operation catalogue covers every operation", not missing, ", ".join(missing[:5]))
    tools_md = _read_text(root / "docs" / "ai-tools.md")
    base_tools = _base_tool_definitions(has_credits=True, has_assets=True, has_runs=True)
    operator_names = sorted({name for c in get_default_extension_registry().admin_contributions() for name in c.tool_names})
    mounted_tools = [tool["name"] for tool in base_tools] + operator_names
    missing_tools = [name for name in mounted_tools if name not in tools_md]
    check("MCP tool surface lists every mounted tool", not missing_tools, ", ".join(missing_tools[:5]))
    mcp_tools = sum(1 for operation in operations if operation.get("mcpTool"))
    check("MCP tools are published", mcp_tools > 0, f"{mcp_tools} MCP tools")

    guides = sorted(GUIDE_DIR.glob("*.md"))
    check("MCP guide resources exist", len(guides) >= 4 and all(p.read_text(encoding="utf-8").strip() for p in guides),
          ", ".join(p.name for p in guides))
    for name in ("docs/ai-foundation.md", "docs/ai-operator.md", "docs/ai-operator-changelog.md"):
        text = (root / name).read_text(encoding="utf-8")
        check(f"{name} uses the Bun generator", "bun run docs:ai" in text and "npm run docs:ai" not in text)
    for name in AI_DOCUMENTS:
        if not name.endswith(".md"):
            continue
        text = (root / name).read_text(encoding="utf-8")
        check(f"{name} has no legacy npm command", "npm run docs:ai" not in text)

    summary = {
        "ready": not failures,
        "source": "backend OperationRegistry",
        "operations": len(op_ids),
        "httpPaths": len(paths),
        "mcpTools": mcp_tools,
        "mountedTools": len(mounted_tools),
        "guideResources": len(guides),
        "failures": failures,
        "next": "bun run docs:ai" if failures else "HTTP/MCP 契约与后端一致；未执行生成。",
        "generationExecuted": False,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    return 0 if doctor(args.root.resolve())["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
