"""Shared run-archive media values and input path resolution."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from backend.core.errors import ApiError


def media_collection(kind: str, filenames: list[str], run_id: Any) -> dict[str, Any]:
    return {
        "kind": "media",
        "__zaneRuntime": "media",
        "mediaKind": kind,
        "items": [
            {
                "id": filename,
                "kind": kind,
                "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/{filename}"},
                "filename": filename,
            }
            for filename in filenames
        ],
    }


def media_items(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        return list(value["items"])
    if isinstance(value, list):
        return value
    return [value]


def resolve_media_files(value: Any, *, kind: str, run_dir: Path, max_items: int) -> list[Path]:
    items = media_items(value)
    if len(items) > max_items:
        raise ApiError(400, "TELA_INVALID_INPUT", f"Tela {kind} 媒体数量超限")
    files: list[Path] = []
    allowed_roots = [(run_dir / "inputs" / "files").resolve(), (run_dir / "outputs" / "media").resolve()]
    for item in items:
        candidate: str | None = None
        item_kind = kind
        if isinstance(item, str):
            candidate = item
        elif isinstance(item, dict):
            item_kind = str(item.get("kind") or item.get("mediaKind") or kind)
            locator = item.get("locator") if isinstance(item.get("locator"), dict) else item
            locator_type = locator.get("type") if isinstance(locator, dict) else None
            if locator_type == "path" and isinstance(locator.get("value"), str):
                candidate = locator["value"]
            elif locator_type == "url" and isinstance(locator.get("value"), str):
                match = re.fullmatch(r"/api/(?:v1|workflows)/runs/([^/]+)/media/([A-Za-z0-9_.-]+)", locator["value"])
                if match and match.group(1) == run_dir.name:
                    candidate = str(run_dir / "outputs" / "media" / match.group(2))
            elif isinstance(item.get("path"), str):
                candidate = item["path"]
            elif isinstance(item.get("url"), str):
                candidate = item["url"]
        if item_kind != kind or not candidate or not Path(candidate).is_absolute():
            raise ApiError(400, "TELA_INVALID_INPUT", f"Tela {kind} 需要本次运行已归档的 {kind} 媒体")
        resolved = Path(candidate).resolve()
        if not any(resolved.is_relative_to(root) for root in allowed_roots) or not resolved.is_file():
            raise ApiError(400, "TELA_INVALID_INPUT", f"Tela {kind} 媒体不在本次运行归档目录内")
        files.append(resolved)
    return files
