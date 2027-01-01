"""SSE streaming, run media reading, and wake subscription mixin for RunService."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
from pathlib import Path
from typing import Any
from uuid import UUID

from backend.contracts.registry import OperationResult

from backend.core.errors import ApiError
from backend.core.media import serve_media_file
from backend.core.mime import detect_media_mime_type
from backend.core.security import Principal, resolve_contained_path
from backend.engine.executor import _resolve_ref, diff_run_wire
from backend.engine.queue import ACTIVE_RUN_STATUSES, RunStore, StoredRun

from .asset_media import (
    MAX_CROSS_RUN_AUDIO_BYTES,
    MAX_CROSS_RUN_IMAGE_BYTES,
    MAX_CROSS_RUN_VIDEO_BYTES,
)
from .models import (
    CreateSubscriptionEnvelope,
    CreateSubscriptionRequest,
    RunEventItem,
    RunEventListResponse,
    RunSubscriptionResponse,
    SubscriptionListResponse,
)
from .service_helpers import (
    _iter_snapshot_output_entries,
    _parse_run_uuid,
    _to_run_response,
    _to_sub_response,
    _to_wire_shape,
)


class _RunStreamMediaMixin:
    _store: RunStore
    _media_root: Path
    _heartbeat: float

    async def list_events(self, run_id_raw: str, *, owner_scope: str | None = None, after_sequence: int = -1, limit: int = 200) -> RunEventListResponse:
        existing = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        lim = self._parse_limit(limit, max_val=500)
        evts = await self._store.list_events(existing.run_id, after_sequence=after_sequence, limit=lim)
        return RunEventListResponse(
            runId=str(existing.run_id),
            events=[RunEventItem(sequence=e.sequence, eventType=e.event_type, payload=e.payload, createdAt=e.created_at) for e in evts],
        )

    def subscribe_run(self, run_id: UUID | str) -> Any | None:
        subscribe = getattr(self._store, "subscribe_run", None)
        if not callable(subscribe):
            return None
        uid = run_id if isinstance(run_id, UUID) else UUID(str(run_id))
        return subscribe(uid)

    async def stream_run_sse(
        self,
        run_id_raw: str,
        *,
        owner_scope: str | None = None,
        poll_interval_seconds: float = 0.05,
        fallback_poll_seconds: float = 5.0,
    ) -> AsyncIterator[bytes]:
        initial = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        prev_wire = _to_wire_shape(initial)
        yield f"event: snapshot\ndata: {json.dumps(prev_wire, ensure_ascii=False)}\n\n".encode("utf-8")

        if initial.status not in ACTIVE_RUN_STATUSES or initial.status == "waiting":
            yield f"event: done\ndata: {json.dumps({'status': initial.status, 'revision': initial.revision})}\n\n".encode("utf-8")
            return

        last_rev = initial.revision
        sub = self.subscribe_run(initial.run_id)
        if sub is not None:
            async with sub as run_event:
                while True:
                    run_event.clear()
                    cur = await self._store.get_run(initial.run_id)
                    if cur is None:
                        yield f"event: done\ndata: {json.dumps({'status': 'missing'})}\n\n".encode("utf-8")
                        return
                    if cur.revision != last_rev:
                        next_wire = _to_wire_shape(cur)
                        ops = diff_run_wire(prev_wire, next_wire)
                        if ops:
                            yield f"event: delta\ndata: {json.dumps({'revision': cur.revision, 'ops': ops}, ensure_ascii=False)}\n\n".encode("utf-8")
                        prev_wire = next_wire
                        last_rev = cur.revision
                    if cur.status not in ACTIVE_RUN_STATUSES or cur.status == "waiting":
                        yield f"event: done\ndata: {json.dumps({'status': cur.status, 'revision': cur.revision})}\n\n".encode("utf-8")
                        return
                    try:
                        await asyncio.wait_for(run_event.wait(), timeout=fallback_poll_seconds)
                    except asyncio.TimeoutError:
                        pass
            return

        while True:
            await asyncio.sleep(poll_interval_seconds)
            cur = await self._store.get_run(initial.run_id)
            if cur is None:
                yield f"event: done\ndata: {json.dumps({'status': 'missing'})}\n\n".encode("utf-8")
                return
            if cur.revision != last_rev:
                next_wire = _to_wire_shape(cur)
                ops = diff_run_wire(prev_wire, next_wire)
                if ops:
                    yield f"event: delta\ndata: {json.dumps({'revision': cur.revision, 'ops': ops}, ensure_ascii=False)}\n\n".encode("utf-8")
                prev_wire = next_wire
                last_rev = cur.revision
            if cur.status not in ACTIVE_RUN_STATUSES or cur.status == "waiting":
                yield f"event: done\ndata: {json.dumps({'status': cur.status, 'revision': cur.revision})}\n\n".encode("utf-8")
                return

    async def stream_run_delta_v1_sse(
        self,
        run_id_raw: str,
        *,
        owner_scope: str | None = None,
        poll_interval_seconds: float = 0.25,
        fallback_poll_seconds: float = 5.0,
    ) -> AsyncIterator[bytes]:
        initial = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)

        def _frame(row: StoredRun) -> bytes:
            payload = {
                "format": "delta-v1",
                "event": {"runId": str(row.run_id), "type": "run.snapshot"},
                "run": _to_run_response(row).model_dump(mode="json"),
            }
            return f"id: {max(1, row.revision)}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")

        yield _frame(initial)
        if initial.status not in ACTIVE_RUN_STATUSES:
            return
        last_rev = initial.revision
        sub = self.subscribe_run(initial.run_id)
        if sub is not None:
            async with sub as run_event:
                while True:
                    run_event.clear()
                    cur = await self._store.get_run(initial.run_id)
                    if cur is None:
                        return
                    if cur.revision != last_rev:
                        last_rev = cur.revision
                        yield _frame(cur)
                    if cur.status not in ACTIVE_RUN_STATUSES:
                        return
                    try:
                        await asyncio.wait_for(run_event.wait(), timeout=fallback_poll_seconds)
                    except asyncio.TimeoutError:
                        pass
            return

        while True:
            await asyncio.sleep(poll_interval_seconds)
            cur = await self._store.get_run(initial.run_id)
            if cur is None:
                return
            if cur.revision != last_rev:
                last_rev = cur.revision
                yield _frame(cur)
            if cur.status not in ACTIVE_RUN_STATUSES:
                return

    async def _read_cross_run_image_bytes(
        self,
        src_run_id: str,
        filename: str,
        *,
        owner_scope: str | None,
    ) -> tuple[bytes, str]:
        return await self._read_cross_run_media_bytes(
            src_run_id, filename, owner_scope=owner_scope, expected_kind="image"
        )

    async def _read_cross_run_media_bytes(
        self,
        src_run_id: str,
        filename: str,
        *,
        owner_scope: str | None,
        expected_kind: str = "image",
    ) -> tuple[bytes, str]:
        row = await self._require_owned_run(src_run_id, owner_scope=owner_scope)
        clean_name = filename.strip()
        if not clean_name or "/" in clean_name or "\\" in clean_name or clean_name in (".", "..") or "\0" in clean_name:
            raise ApiError(400, "INVALID_MEDIA_REFERENCE", "跨运行媒体文件名无效")
        if expected_kind not in ("image", "audio", "video"):
            raise ApiError(400, "INVALID_MEDIA_REFERENCE", f"不支持的跨运行媒体类型：{expected_kind}")
        kind_label = {"image": "图片", "audio": "音频", "video": "视频"}[expected_kind]
        if not detect_media_mime_type(None, clean_name).startswith(f"{expected_kind}/"):
            raise ApiError(400, "INVALID_MEDIA_REFERENCE", f"跨运行媒体不是支持的{kind_label}类型：{clean_name}")
        roots: list[Path] = []
        art = row.snapshot.get("artifacts") if isinstance(row.snapshot.get("artifacts"), dict) else {}
        if not art and isinstance(row.submission.get("artifacts"), dict):
            art = row.submission["artifacts"]
        art_dir = str(art.get("directory") or "").strip() if isinstance(art, dict) else ""
        if art_dir:
            roots.append(Path(art_dir))
        if row.project_key and row.project_key != "default":
            roots.append(Path(row.project_key) / ".zane" / "runs" / str(row.run_id))
        conf_dir = await self._configured_project_directory()
        if conf_dir:
            roots.append(Path(conf_dir) / ".zane" / "runs" / str(row.run_id))
        if self._data_dir is not None:
            roots.append(self._data_dir / "runs" / str(row.run_id))

        target: Path | None = None
        for root in roots:
            if not root.exists():
                continue
            for rel in (f"outputs/media/{clean_name}", f"inputs/files/{clean_name}", f"media/{clean_name}", clean_name):
                try:
                    cand = resolve_contained_path(root, rel)
                except ApiError:
                    continue
                if cand.is_file():
                    target = cand
                    break
            if target is not None:
                break
        if target is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", f"跨运行参考{kind_label}文件不存在")
        max_bytes = {
            "image": MAX_CROSS_RUN_IMAGE_BYTES,
            "audio": MAX_CROSS_RUN_AUDIO_BYTES,
            "video": MAX_CROSS_RUN_VIDEO_BYTES,
        }[expected_kind]
        too_large_code = "IMAGE_TOO_LARGE" if expected_kind == "image" else "MEDIA_TOO_LARGE"
        max_mb = max(1, max_bytes // (1024 * 1024))
        try:
            size = target.stat().st_size
            if size > max_bytes:
                raise ApiError(413, too_large_code, f"跨运行参考{kind_label}超过 {max_mb}MB 上限")
            return target.read_bytes(), clean_name
        except ApiError:
            raise
        except OSError as exc:
            raise ApiError(502, "RUN_MEDIA_UNREADABLE", f"跨运行参考{kind_label}不可读") from exc
            raise
        except OSError as exc:
            raise ApiError(502, "RUN_MEDIA_UNREADABLE", "跨运行参考图片不可读") from exc

    async def read_run_media(
        self,
        run_id_raw: str,
        filename: str,
        *,
        owner_scope: str | None = None,
        range_header: str | None = None,
        if_none_match: str | None = None,
        cache_control: str | None = None,
        method: str = "GET",
        preview_width: int | None = None,
    ) -> OperationResult:
        row = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        clean_name = filename.strip()
        if not clean_name or "/" in clean_name or "\\" in clean_name or clean_name in (".", "..") or "\0" in clean_name:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "文件名无效")
        roots: list[Path] = []
        art = row.snapshot.get("artifacts") if isinstance(row.snapshot.get("artifacts"), dict) else {}
        if not art and isinstance(row.submission.get("artifacts"), dict):
            art = row.submission["artifacts"]
        art_dir = str(art.get("directory") or "").strip() if isinstance(art, dict) else ""
        if art_dir:
            roots.append(Path(art_dir))
        if row.project_key and row.project_key != "default":
            roots.append(Path(row.project_key) / ".zane" / "runs" / str(row.run_id))
        conf_dir = await self._configured_project_directory()
        if conf_dir:
            roots.append(Path(conf_dir) / ".zane" / "runs" / str(row.run_id))
        if self._data_dir is not None:
            roots.append(self._data_dir / "runs" / str(row.run_id))

        target: Path | None = None
        for root in roots:
            if not root.exists():
                continue
            for rel in (f"outputs/media/{clean_name}", f"media/{clean_name}", clean_name):
                cand = resolve_contained_path(root, rel)
                if cand.is_file():
                    target = cand
                    break
            if target is not None:
                break
        if target is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "运行媒体文件不存在")
        return serve_media_file(
            target,
            filename_hints=(clean_name,),
            range_header=range_header,
            if_none_match=if_none_match,
            cache_control=cache_control,
            method=method,
            preview_width=preview_width,
            immutable_cache=True,
        )

    @staticmethod
    def _collect_media_leaves(value: Any, out: list[str]) -> None:
        if isinstance(value, list):
            for item in value:
                _RunStreamMediaMixin._collect_media_leaves(item, out)
        elif isinstance(value, dict):
            if value.get("__zaneRuntime") == "media" and isinstance(value.get("items"), list):
                _RunStreamMediaMixin._collect_media_leaves(value["items"], out)
                return
            file_rel = value.get("file") or value.get("url") or value.get("path") or value.get("filename")
            if isinstance(file_rel, str) and file_rel.strip():
                out.append(file_rel.strip())
                return
            for sub in value.values():
                _RunStreamMediaMixin._collect_media_leaves(sub, out)
        elif isinstance(value, str) and value.strip():
            out.append(value.strip())

    async def read_run_output_media(
        self,
        run_id_raw: str,
        *,
        output_key: str,
        media_index: int = 0,
        step_id: str | None = None,
        item_index: int | None = None,
        owner_scope: str | None = None,
        range_header: str | None = None,
        if_none_match: str | None = None,
        cache_control: str | None = None,
        cache_control: str | None = None,
        method: str = "GET",
        preview_width: int | None = None,
    ) -> OperationResult:
        if media_index < 0:
            raise ApiError(400, "INVALID_REQUEST", "mediaIndex 不能为负数")
        target_val: Any = None
        snap = row.snapshot if isinstance(row.snapshot, dict) else {}
        if step_id:
            step_states = snap.get("stepStates") if isinstance(snap.get("stepStates"), dict) else {}
            step_state = step_states.get(step_id) if isinstance(step_states.get(step_id), dict) else None
            if step_state is not None:
                if item_index is not None:
                    items = step_state.get("items") if isinstance(step_state.get("items"), list) else []
                    item = items[item_index] if 0 <= item_index < len(items) and isinstance(items[item_index], dict) else None
                    if item is not None and isinstance(item.get("outputs"), dict):
                        target_val = item["outputs"].get(output_key)
                else:
                    outputs = step_state.get("outputs") if isinstance(step_state.get("outputs"), dict) else {}
                    target_val = outputs.get(output_key)
            for st in snap.get("steps") or []:
                if isinstance(st, dict) and st.get("stepId") == step_id:
                    if item_index is not None and isinstance(st.get("items"), list) and 0 <= item_index < len(st["items"]):
                        item = st["items"][item_index]
                        if isinstance(item, dict) and isinstance(item.get("outputs"), dict):
                            target_val = item["outputs"].get(output_key)
                    elif isinstance(st.get("outputs"), dict):
                        target_val = st["outputs"].get(output_key)
                    break
        if target_val is None:
            for key, value in _iter_snapshot_output_entries(snap):
                if key == step_id and isinstance(value, dict):
                    target_val = value.get(output_key)
                    if target_val is not None:
                        break
                elif key == output_key or key.endswith("/" + output_key):
                    target_val = value
                    break
        leaves: list[str] = []
        if target_val is not None:
            self._collect_media_leaves(target_val, leaves)
        if media_index >= len(leaves):
            raise ApiError(404, "OBJECT_NOT_FOUND", "输出媒体不存在")
        leaf = leaves[media_index].replace("\\", "/")
        fname = leaf.rsplit("/", 1)[-1].split("?", 1)[0]
        return await self.read_run_media(
            run_id_raw,
            fname,
            owner_scope=owner_scope,
            range_header=range_header,
            if_none_match=if_none_match,
            cache_control=cache_control,
            cache_control=cache_control,
            method=method,
            preview_width=preview_width,
        )
    async def create_subscription(self, req: CreateSubscriptionRequest, *, principal: Principal) -> CreateSubscriptionEnvelope:
        created, sub = await self._store.create_subscription(
            subscription_id=req.subscriptionId.strip(),
            owner_user_id=principal.user_id,
            project_key=req.projectKey.strip(),
            run_kind=req.runKind.strip(),
            run_id=req.runId.strip(),
            statuses=list(req.statuses),
            context=req.context,
        )
        return CreateSubscriptionEnvelope(created=created, subscription=_to_sub_response(sub))

    async def list_subscriptions(self, *, owner_user_id: str, limit: int = 20) -> SubscriptionListResponse:
        lim = self._parse_limit(limit)
        subs = await self._store.list_subscriptions(owner_user_id, limit=lim)
        return SubscriptionListResponse(items=[_to_sub_response(s) for s in subs])

    async def cancel_subscription(self, subscription_id: str, *, owner_user_id: str, revision: int) -> RunSubscriptionResponse:
        if revision < 1:
            raise ApiError(400, "INVALID_REQUEST", "revision 必须为正整数")
        sub = await self._store.cancel_subscription(subscription_id, owner_user_id=owner_user_id, expected_revision=revision)
        return _to_sub_response(sub)
