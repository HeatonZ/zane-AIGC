"""Generate the versioned AI contract documents from backend/ sources.

The five artifacts under docs/ are generated artifacts: static prose lives in
backend/contracts/guide/, the tool catalogue and OpenAPI document come from the
backend OperationRegistry. Never edit docs/ai-* by hand; run ``bun run docs:ai``.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
GUIDE_DIR = Path(__file__).resolve().parent / "guide"

AI_DOCUMENTS = (
    "docs/ai-foundation.md",
    "docs/ai-operator.md",
    "docs/ai-operator-changelog.md",
    "docs/ai-tools.md",
    "docs/ai-openapi.json",
)

TOOLS_HEADER = (
    "# AI 工具目录\n\n"
    "由 bun run docs:ai 生成；不要直接编辑。参数细节见 ai-openapi.json，流程/恢复见 ai-operator.md。\n\n"
)


def _external_data_dir() -> Path:
    """Pick a stable scratch dir outside source_root, regardless of TMPDIR/TEMP/TMP."""
    candidates = [Path(os.environ[key]) for key in ("TMPDIR", "TEMP", "TMP") if os.environ.get(key)]
    candidates.extend((Path.home() / ".cache", ROOT.parent))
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
    from backend.hotupdate.cancel import CancelRegistry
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


def render_tool_catalogue(registry: Any) -> str:
    """Describe every live backend operation, including its MCP projection."""
    lines = [TOOLS_HEADER.rstrip("\n"), ""]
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


def render_ai_contracts() -> dict[str, str]:
    """Return the five generated documents keyed by their docs/ relative path."""
    from backend.contracts.openapi import export_openapi

    app = _build_admin_app()
    registry = app.state.registry
    # Explicit mapping keeps the document names stable if a new guide is added.
    result: dict[str, str] = {}
    result["docs/ai-foundation.md"] = (GUIDE_DIR / "foundation.md").read_text(encoding="utf-8")
    result["docs/ai-operator.md"] = (GUIDE_DIR / "operator.md").read_text(encoding="utf-8")
    result["docs/ai-operator-changelog.md"] = (GUIDE_DIR / "operator-changelog.md").read_text(encoding="utf-8")
    result["docs/ai-tools.md"] = render_tool_catalogue(registry)
    openapi = export_openapi(app, registry, audience="admin")
    result["docs/ai-openapi.json"] = json.dumps(openapi, ensure_ascii=False, separators=(",", ":")) + "\n"
    return {key: value.replace("\r\n", "\n") for key, value in result.items()}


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
                print(f"AI contract drift: {name}; run bun run docs:ai")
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
