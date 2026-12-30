"""Host capabilities backed by published workflows and owner-scoped archives."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import time
from typing import Any
from urllib.parse import quote, unquote, urlencode
from uuid import UUID, uuid4
from weakref import WeakValueDictionary
from zipfile import ZipFile

from backend.contracts.registry import OperationResult
from backend.core.error_text import extract_error_code
from backend.core.errors import ApiError
from backend.core.logging import log
from backend.core.media import SECURITY_MEDIA_HEADERS, detect_media_mime_type, serve_media_file
from backend.core.security import Principal, resolve_contained_path
from backend.domains.assets.service import AssetService, MAX_REFERENCE_IMAGE_BYTES
from backend.domains.runs.asset_media import _LEGACY_IMAGE_KEYS
from backend.domains.runs.models import CancelRunRequest, RunDetailResponse, SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.domains.scenes.service import SceneService
from backend.engine.queue import RunSubmissionUnconfirmed
from backend.engine.archived_media import media_collection, media_items
from backend.engine.providers.video_postproc import run_process

from .extensions import ExtensionRegistry, get_default_extension_registry
from .frame_extract import final_ref, frame_args
from .repo import PackageRepository
from .service import PackageExecution

_ARCHIVE_URL = re.compile(r"/api/(?:v1/(?:self/)?|workflows/)runs/([^/]+)/media/([^/?#]+)")
_ASSET_MEDIA_URL = re.compile(r"^/api/v1/(?:self/)?assets/([^/?#]+)/versions/(\d+)/media(?:\?.*)?$")
_MEDIA_KINDS = {"image", "video", "audio"}
_SCENE_TIMEOUT_SECONDS = 2100
_USER_RUN_LIMIT_RETRY_DELAY_SECONDS = 2.0
_EXPORT_LIMIT_BYTES = 2 * 1024 * 1024 * 1024
_EXPORT_MEDIA_LIMIT = 200
_EXPORT_FILENAME = "story-edit-package.zip"
_COMPOSE_TIMEOUT_SECONDS = 1200
_VIDEO_QC_TIMEOUT_SECONDS = 180
_PACKAGE_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_MEDIA_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".tif", ".tiff", ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus"}
from .media.qc_and_storyboard import (
    _crop_and_fit_canvas,
    _find_divider_spans,
    _flag_enabled,
    _media_input,
    _parse_fps,
    detect_storyboard_panel_boxes,
    parse_video_qc_output,
)
from .media.runtime_episode import EpisodeComposeMixin
from .media.runtime_media_ops import MediaOpsMixin

_SILENCE_END_RE = re.compile(r"silence_end:\s*(?P<end>[0-9.]+)\s*\|\s*silence_duration:\s*(?P<dur>[0-9.]+)")


class PackageRuntime(EpisodeComposeMixin, MediaOpsMixin):
    def __init__(self, scenes: SceneService, runs: RunService, assets: AssetService,
                 packages: PackageRepository, *, data_dir: Path, video_postproc: Any = None,
                 admission_gate: Any | None = None,
                 extensions: ExtensionRegistry | None = None) -> None:
        self._extensions = extensions if extensions is not None else get_default_extension_registry()
        self._scenes = scenes
        self._runs = runs
        self._assets = assets
        self._packages = packages
        self._video_postproc = video_postproc
        self._admission_gate = admission_gate
        self._run_root = (data_dir / "runs").resolve()
        self._export_root = (data_dir / "package-exports").resolve()
        self._audio_ticket_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()
        self._concat_lock = asyncio.Lock()

    async def _workflow(self, entry: dict[str, str]) -> tuple[int, str, dict[str, Any]]:
        target_version_id = str(entry["versionId"]).strip()
        follow_latest = target_version_id.lower() == "latest"
        cursor = None
        while True:
            try:
                page = await self._scenes.list_versions(entry["sceneId"], limit=100, cursor=cursor)
            except ApiError as error:
                if error.status_code == 404:
                    raise ApiError(404, "SCENE_VERSION_NOT_FOUND", "没有找到绑定的发布场景版本") from error
                raise
            if follow_latest:
                if not page.items:
                    raise ApiError(404, "SCENE_VERSION_NOT_FOUND", "没有找到绑定的发布场景版本")
                latest = max(page.items, key=lambda item: item.version)
                detail = await self._scenes.get_version(entry["sceneId"], latest.version)
                workflow = detail.snapshot.get("workflow")
                if not isinstance(workflow, dict) or not workflow.get("steps"):
                    raise ApiError(409, "INVALID_SCENE_VERSION", "发布快照缺少可执行工作流")
                return latest.version, latest.publicationId, workflow
            for version in page.items:
                if version.publicationId == target_version_id:
                    detail = await self._scenes.get_version(entry["sceneId"], version.version)
                    workflow = detail.snapshot.get("workflow")
                    if not isinstance(workflow, dict) or not workflow.get("steps"):
                        raise ApiError(409, "INVALID_SCENE_VERSION", "发布快照缺少可执行工作流")
                    return version.version, version.publicationId, workflow
            cursor = page.nextCursor
            if cursor is None:
                raise ApiError(404, "SCENE_VERSION_NOT_FOUND", "没有找到绑定的发布场景版本")

    async def run_scene(self, entry: dict[str, str], payload: dict[str, Any],
                        execution: PackageExecution) -> dict[str, Any]:
        if execution.package_run_id is None:
            raise ApiError(403, "PACKAGE_RUN_REQUIRED", "仅场景包运行可提交子运行")
        permit = execution.release_parent_permit
        gate = self._admission_gate if permit is not None else None

        async def wait_for_admission(child_run_id: str | None, timeout: asyncio.Timeout | None = None) -> None:
            assert gate is not None
            if not gate.uncertain:
                return
            deadline = timeout.when() if timeout is not None else None
            loop = asyncio.get_running_loop()
            if deadline is not None:
                remaining = max(0.0, deadline - loop.time())
                timeout.reschedule(None)
            try:
                await gate.wait_for_parent(
                    permit, package_run_id=execution.package_run_id, owner_id=execution.owner_user_id,
                    child_run_id=child_run_id,
                )
            finally:
                if deadline is not None:
                    timeout.reschedule(loop.time() + remaining)

        if gate is not None:
            await wait_for_admission(None)
        if execution.is_cancel_requested is not None and execution.is_cancel_requested():
            raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消")
        version, resolved_version_id, workflow = await self._workflow(entry)
        inputs = payload.get("inputValues")
        if not isinstance(inputs, dict):
            raise ApiError(400, "INVALID_REQUEST", "场景输入必须为对象")
        inputs = dict(inputs)
        media_keys: dict[str, str | None] = {key: "image" for key in set(_LEGACY_IMAGE_KEYS) & inputs.keys()}
        for field in workflow.get("inputs") or []:
            if isinstance(field, dict) and field.get("key") in inputs:
                kind = str(field.get("type", "")).removesuffix("_list")
                if kind in _MEDIA_KINDS:
                    media_keys[field["key"]] = kind
        run_id = str(uuid4())
        for key, expected_kind in media_keys.items():
            inputs[key] = await self._resolve_media_input(
                inputs[key], key=key, expected_kind=expected_kind,
                target_run_id=run_id, execution=execution,
            )
        # 只读 fileAccess 已受限于源码根（用于读取 skills/ 等提示词技能），仅拦截任意本地导出。
        if any(isinstance(step, dict) and isinstance(step.get("capabilityConfig"), dict)
               and _flag_enabled(step["capabilityConfig"].get("localExport"))
               for step in workflow.get("steps") or []):
            raise ApiError(403, "PACKAGE_FILE_ACCESS_DENIED", "场景包子运行不得启用主机任意导出")
        run = None
        try:
            async with asyncio.timeout(_SCENE_TIMEOUT_SECONDS) as scene_timeout:
                grant = execution.episode_child_admission
                request = SubmitRunRequest(runId=run_id, sceneId=entry["sceneId"], sceneVersion=version,
                                           runTitle=str(payload.get("title") or "")[:200],
                                           workflow=workflow, inputValues=inputs)
                limit_retries = 0
                while run is None:
                    if gate is not None:
                        await wait_for_admission(None, scene_timeout)
                    if grant is not None:
                        # Resolution and an admission pause can suspend long after acceptance.
                        await grant.verify(execution.owner_user_id, execution.package_run_id)
                    try:
                        run = await self._runs.submit_run(
                            request, owner_user_id=execution.owner_user_id,
                            enforce_user_cap=bool(
                                execution.principal
                                and (grant is not None or getattr(execution.principal, "role", None) != "admin")
                            ),
                            principal=execution.principal, package_run_id=execution.package_run_id,
                            **({"episode_admission": grant} if grant is not None else {}),
                            **({"release_parent_permit": permit} if permit is not None else {}),
                        )
                    except RunSubmissionUnconfirmed as exc:
                        if gate is None or str(exc.run_id) != run_id:
                            raise
                        gate.hold_parent(permit, child_run_id=run_id, reason="child_submission_unconfirmed")
                    except ApiError as exc:
                        if exc.code == "USER_RUN_LIMIT_REACHED":
                            if execution.is_cancel_requested is not None and execution.is_cancel_requested():
                                raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消") from exc
                            if limit_retries == 0:
                                log(
                                    "warn",
                                    "package.run.user_limit_wait",
                                    packageId=execution.package_id,
                                    packageRunId=execution.package_run_id,
                                    sceneId=entry["sceneId"],
                                )
                            delay = min(
                                max(_USER_RUN_LIMIT_RETRY_DELAY_SECONDS, 15.0),
                                _USER_RUN_LIMIT_RETRY_DELAY_SECONDS * (2 ** min(limit_retries, 3)),
                            )
                            limit_retries += 1
                            await asyncio.sleep(delay)
                            if execution.is_cancel_requested is not None and execution.is_cancel_requested():
                                raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消") from exc
                            continue
                        if gate is None or not gate.allows_waiting_after_rejection(exc):
                            raise
                        # Only an exact pre-write refusal may retry, using the original UUID.
                        await wait_for_admission(None, scene_timeout)
                sub_factory = getattr(self._runs, "subscribe_run", None)
                sub_ctx = sub_factory(UUID(run_id)) if callable(sub_factory) else None
                if sub_ctx is not None:
                    async with sub_ctx as run_event:
                        last_db_check = 0.0
                        while run.status in ("queued", "running", "cancelling"):
                            if execution.is_cancel_requested is not None and execution.is_cancel_requested():
                                await self._cancel(run_id, execution)
                                raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消")
                            if gate is not None and run.status == "queued" and gate.uncertain:
                                await wait_for_admission(run_id, scene_timeout)
                                run_event.clear()
                                run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
                                last_db_check = time.monotonic()
                                continue
                            now = time.monotonic()
                            if last_db_check == 0.0 or run_event.is_set() or (now - last_db_check) >= 5.0:
                                run_event.clear()
                                run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
                                last_db_check = time.monotonic()
                                if run.status not in ("queued", "running", "cancelling"):
                                    break
                            try:
                                await asyncio.wait_for(run_event.wait(), timeout=0.25)
                            except asyncio.TimeoutError:
                                pass
                else:
                    while run.status in ("queued", "running", "cancelling"):
                        if execution.is_cancel_requested is not None and execution.is_cancel_requested():
                            await self._cancel(run_id, execution)
                            raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消")
                        if gate is not None and run.status == "queued" and gate.uncertain:
                            await wait_for_admission(run_id, scene_timeout)
                            run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
                            continue
                        await asyncio.sleep(0.25)
                        run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
                if run.status == "waiting":
                    await self._cancel(run_id, execution)
                    raise ApiError(409, "PACKAGE_SCENE_REVIEW_REQUIRED", "绑定场景需要人工审核，已取消子运行")
        except (TimeoutError, asyncio.CancelledError) as exc:
            explicit_cancel = execution.is_cancel_requested is not None and execution.is_cancel_requested()
            if gate is not None:
                if gate.parent_wait(permit) is not None:
                    # Teardown during a recovery wait has not authorized cancellation.
                    if explicit_cancel and run is not None:
                        try:
                            await self._cancel(run_id, execution, missing_ok=False)
                        except (Exception, asyncio.CancelledError):
                            gate.hold_parent(permit, child_run_id=run_id)
                    raise
                if not explicit_cancel and gate.uncertain and run is not None and run.status == "queued":
                    # The scene timer or worker teardown raced the next queued poll.
                    gate.hold_parent(permit, child_run_id=run_id)
            await self._cancel(run_id, execution)
            if isinstance(exc, TimeoutError):
                raise ApiError(504, "PACKAGE_SCENE_TIMEOUT", "等待场景子运行超时") from exc
            raise
        if execution.is_cancel_requested is not None and execution.is_cancel_requested():
            await self._cancel(run_id, execution)
            raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消")
        run_snap = getattr(run, "snapshot", None)
        error_code = extract_error_code(run_snap.get("error")) if isinstance(run_snap, dict) else None
        degraded_steps: list[dict[str, Any]] = []
        if run.status == "completed":
            for step in getattr(run, "steps", None) or []:
                if not isinstance(step, dict) or step.get("status") != "failed":
                    continue
                step_err = step.get("error")
                step_err_msg = step_err if isinstance(step_err, str) else (
                    step.get("errorMessage") or (step_err.get("message") if isinstance(step_err, dict) else None)
                )
                step_err_code = step.get("errorCode") or (
                    step_err.get("code") if isinstance(step_err, dict) else extract_error_code(step_err_msg)
                )
                degraded_steps.append({
                    "stepId": step.get("stepId") or step.get("id") or "",
                    "errorCode": step_err_code,
                    "errorMessage": str(step_err_msg or "")[:240],
                })
        result_payload: dict[str, Any] = {
            "runId": run.runId,
            "sceneId": run.sceneId,
            "versionId": resolved_version_id,
            "status": run.status,
            "error": run.error,
            "errorCode": error_code,
            "outputs": self._outputs(run) if run.status == "completed" else [],
        }
        if degraded_steps:
            log(
                "warn",
                "package.run.child_degraded",
                packageId=execution.package_id,
                packageRunId=execution.package_run_id,
                runId=run.runId,
                sceneId=run.sceneId,
                failedStepIds=[item["stepId"] for item in degraded_steps],
            )
            reject_degraded = (
                payload.get("rejectDegradedFallback") is True
                or inputs.get("allow_local_fallback") is False
            )
            if reject_degraded:
                raise ApiError(
                    502,
                    "UPSTREAM_DEGRADED_FALLBACK_REJECTED",
                    "上游主生图通道失败并触发了本机降级，已按配置拒绝静默降级",
                    details={"degradedSteps": degraded_steps},
                )
            result_payload["degraded"] = True
            result_payload["degradedSteps"] = degraded_steps
        if run.status == "failed":
            run_steps = getattr(run, "steps", None) or []
            completed_step_ids = [
                str(s.get("stepId") or s.get("id"))
                for s in run_steps
                if isinstance(s, dict) and s.get("status") == "completed" and (s.get("stepId") or s.get("id"))
            ]
            failed_step_ids = [
                str(s.get("stepId") or s.get("id"))
                for s in run_steps
                if isinstance(s, dict) and s.get("status") == "failed" and (s.get("stepId") or s.get("id"))
            ]
            if completed_step_ids and failed_step_ids:
                result_payload["rerunHint"] = {
                    "runId": run.runId,
                    "targetStepIds": failed_step_ids,
                    "reusableStepCount": len(completed_step_ids),
                    "action": "plan_run_rerun",
                }
        return result_payload

    async def _cancel(self, run_id: str, execution: PackageExecution, *, missing_ok: bool = True) -> None:
        try:
            await self._runs.cancel_run(run_id, CancelRunRequest(reason="package_execution_stopped"),
                                        owner_scope=execution.owner_user_id)
        except ApiError as error:
            if not missing_ok or error.status_code != 404:
                raise

    def _archive_file(self, value: Any, run_id: str, kind: str) -> Path | None:
        if isinstance(value, dict):
            locator = value.get("locator")
            value = locator.get("value") if isinstance(locator, dict) and locator.get("type") == "url" else value.get("url")
        match = _ARCHIVE_URL.fullmatch(value) if isinstance(value, str) else None
        if match is None or match[1] != run_id:
            return None
        name = unquote(match[2])
        if not name or name in {".", ".."} or any(c in name for c in '/\\:\x00'):
            return None
        try:
            root = resolve_contained_path(self._run_root, f"{run_id}/outputs/media")
            path = resolve_contained_path(root, name)
        except ApiError:
            return None
        return path if path.is_file() and detect_media_mime_type(None, name).startswith(f"{kind}/") else None

    async def _resolve_media_input(
        self,
        value: Any,
        *,
        key: str,
        expected_kind: str | None,
        target_run_id: str,
        execution: PackageExecution,
    ) -> Any:
        if value is None or value == "":
            return value
        if isinstance(value, list):
            return [
                await self._resolve_media_input(
                    item, key=key, expected_kind=expected_kind,
                    target_run_id=target_run_id, execution=execution,
                )
                for item in value
            ]
        if isinstance(value, dict):
            asset_id, version = value.get("assetId"), value.get("assetVersion")
            if isinstance(asset_id, str) and asset_id and type(version) is int and version > 0:
                return {"assetId": asset_id, "assetVersion": version}
            has_locator = any(k in value for k in ("locator", "path", "url", "dataUrl"))
            if (
                isinstance(asset_id, str)
                and asset_id.strip()
                and not has_locator
                and ("assetVersion" not in value or version is None)
                and execution.owner_user_id is not None
                and hasattr(self._assets, "find_owned_summary")
            ):
                summary = await self._assets.find_owned_summary(
                    asset_id.strip(), owner_user_id=execution.owner_user_id
                )
                if summary is not None and not summary.archived and int(summary.currentVersion or 0) >= 1:
                    return {"assetId": summary.assetId, "assetVersion": int(summary.currentVersion)}
        if isinstance(value, str):
            asset_match = _ASSET_MEDIA_URL.fullmatch(value.strip())
            if asset_match is not None and int(asset_match.group(2)) > 0:
                return {"assetId": unquote(asset_match.group(1)), "assetVersion": int(asset_match.group(2))}
            match = _ARCHIVE_URL.fullmatch(value)
            if match is not None:
                src_run = await self._source_run(match[1], execution)
                kinds = [expected_kind] if expected_kind in _MEDIA_KINDS else ["image", "video", "audio"]
                src_path: Path | None = None
                actual_kind: str | None = None
                for candidate_kind in kinds:
                    found = self._archive_file(value, src_run.runId, candidate_kind)
                    if found is not None:
                        src_path = found
                        actual_kind = candidate_kind
                        break
                if src_path is None or actual_kind is None:
                    raise ApiError(404, "OBJECT_NOT_FOUND", f"{key} 指向的归档媒体不存在")
                approved = {
                    self._archive_file(url, src_run.runId, actual_kind)
                    for output in self._outputs(src_run)
                    if output["type"] == f"{actual_kind}_list"
                    for url in output["value"]
                }
                if src_path not in approved:
                    raise ApiError(404, "OBJECT_NOT_FOUND", f"{key} 指向的归档媒体未授权")
                target_dir = resolve_contained_path(self._run_root, f"{target_run_id}/outputs/media")
                target_dir.mkdir(parents=True, exist_ok=True)
                dest_path = resolve_contained_path(target_dir, src_path.name)
                if not dest_path.exists():
                    shutil.copy2(src_path, dest_path)
                return media_collection(actual_kind, [dest_path.name], target_run_id)["items"][0]
        return _media_input(value, key)

    def _archive_url_for(self, run: RunDetailResponse, path: Path) -> str:
        prefix = f"/api/v1/self/runs/{run.runId}/media/" if run.ownerUserId else f"/api/v1/runs/{run.runId}/media/"
        return f"{prefix}{quote(path.name)}"

    def _outputs(self, run: RunDetailResponse) -> list[dict[str, Any]]:
        result = []
        workflow = run.workflow or {}
        for step in workflow.get("steps", []):
            if not isinstance(step, dict):
                continue
            step_id = step.get("id") or step.get("stepId")
            values = next((entry["value"] for entry in run.outputs if entry["key"] == step_id), None)
            if not isinstance(values, dict):
                continue
            ports = {p.get("key"): p.get("type") for p in (step.get("outputs") or []) if isinstance(p, dict)}
            for key, value in values.items():
                port_type = str(ports.get(key) or "")
                kind = port_type.removesuffix("_list")
                if kind not in _MEDIA_KINDS and isinstance(value, dict):
                    kind = value.get("mediaKind")
                if kind in _MEDIA_KINDS:
                    urls: list[str] = []
                    for item in media_items(value):
                        path = self._archive_file(item, run.runId, kind)
                        if path is not None:
                            url = self._archive_url_for(run, path)
                            if url not in urls:
                                urls.append(url)
                    if urls:
                        result.append({"key": key, "stepId": step_id, "type": f"{kind}_list", "value": urls})
                    continue
                if isinstance(value, list) and value and all(isinstance(entry, dict) for entry in value):
                    grouped: dict[tuple[str, str], list[str]] = {}
                    for entry in value:
                        for inner_key, inner_val in entry.items():
                            if not isinstance(inner_val, dict):
                                continue
                            inner_kind = inner_val.get("mediaKind")
                            if inner_kind not in _MEDIA_KINDS:
                                continue
                            bucket = grouped.setdefault((inner_key, inner_kind), [])
                            for item in media_items(inner_val):
                                path = self._archive_file(item, run.runId, inner_kind)
                                if path is not None:
                                    url = self._archive_url_for(run, path)
                                    if url not in bucket:
                                        bucket.append(url)
                    if grouped:
                        for (inner_key, inner_kind), urls in grouped.items():
                            if urls:
                                result.append({"key": inner_key, "stepId": step_id, "type": f"{inner_kind}_list", "value": urls})
                        continue
                if isinstance(value, str) and port_type in {"text", "string", "markdown"}:
                    result.append({"key": key, "stepId": step_id, "type": "text", "value": value})
                elif isinstance(value, (dict, list)) and (
                    port_type in {"json", "object", "array"}
                    or (not port_type and not (isinstance(value, dict) and value.get("__zaneRuntime") == "media"))
                ):
                    result.append({"key": key, "stepId": step_id, "type": "json", "value": value})
        return result

    async def _source_run(self, run_id: str, execution: PackageExecution) -> RunDetailResponse:
        run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
        parent = await self._packages.get_package_run(run.packageRunId) if run.packageRunId else None
        if (run.status != "completed" or run.ownerUserId != execution.owner_user_id or parent is None
                or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id):
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包产物不存在")
        return run
    async def save_asset(self, request: Any, _media: Any, execution: PackageExecution) -> dict[str, Any]:
        source = request.get("source") if isinstance(request, dict) else None
        contract = self._extensions.for_package(execution.package_id)
        if contract is None or not contract.asset_save or not isinstance(source, dict):
            raise ApiError(400, "INVALID_ASSET_REFERENCE", "需要已归档的来源媒体")
        run_id, key, index = source.get("runId"), source.get("outputKey"), source.get("mediaIndex", 0)
        if not isinstance(run_id, str) or not isinstance(key, str) or type(index) is not int or index < 0:
            raise ApiError(400, "INVALID_ASSET_REFERENCE", "来源媒体引用无效")
        run = await self._source_run(run_id, execution)
        outputs = self._outputs(run)
        size_limits = {
            "image": MAX_REFERENCE_IMAGE_BYTES,
            "audio": 100 * 1024 * 1024,
            "video": 512 * 1024 * 1024,
        }
        kind_labels = {"image": "图片", "audio": "音频", "video": "视频"}
        requested_kind = str(request.get("kind") or "").strip().lower()
        preferred_kinds = (
            (requested_kind,) if requested_kind in size_limits
            else ("image", "audio", "video")
        )
        all_approved = list(dict.fromkeys(
            url for output in outputs if output["type"] in {"image_list", "audio_list", "video_list"}
            for url in output["value"]
        ))
        chosen_url: str | None = None
        resolved_kind: str | None = None
        if isinstance(_media, str) and _media in all_approved:
            chosen_url = _media
            for output in outputs:
                if output["type"] in {"image_list", "audio_list", "video_list"} and _media in output["value"]:
                    resolved_kind = output["type"].removesuffix("_list")
                    break
        else:
            key_batches: list[tuple[str, list[str]]] = [
                (output["type"].removesuffix("_list"), list(dict.fromkeys(output["value"])))
                for output in outputs
                if output["key"] == key
                and output["type"] in {"image_list", "audio_list", "video_list"}
                and output["value"]
                and output["type"].removesuffix("_list") in preferred_kinds
            ]
            if not key_batches:
                key_batches = [
                    (output["type"].removesuffix("_list"), list(dict.fromkeys(output["value"])))
                    for output in outputs
                    if output["type"] in {"image_list", "audio_list", "video_list"}
                    and output["value"]
                    and output["type"].removesuffix("_list") in preferred_kinds
                ]
            if key_batches:
                resolved_kind, urls = key_batches[-1]
                chosen_url = urls[index] if index < len(urls) else None
        if resolved_kind not in size_limits:
            resolved_kind = requested_kind if requested_kind in size_limits else "image"
        kind_label = kind_labels[resolved_kind]
        max_bytes = size_limits[resolved_kind]
        path = self._archive_file(chosen_url, run.runId, resolved_kind) if chosen_url else None
        if path is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", f"来源{kind_label}不存在")
        with path.open("rb") as file:
            content = file.read(max_bytes + 1)
        if len(content) > max_bytes:
            mb = max(1, max_bytes // (1024 * 1024))
            raise ApiError(413, "ASSET_MEDIA_TOO_LARGE", f"来源{kind_label}超过 {mb}MB")
        req_asset_id = request.get("assetId") if isinstance(request.get("assetId"), str) and request.get("assetId").strip() else None
        req_revision = request.get("revision") if type(request.get("revision")) is int else None
        for attempt in range(3):
            try:
                saved = await self._assets.upload_asset(
                    raw_bytes=content, raw_filename_header=path.name, asset_id=req_asset_id,
                    name=str(request.get("name") or path.name), kind=resolved_kind, project=execution.package_id,
                    owner_user_id=execution.owner_user_id, expected_revision=req_revision, enforce_quota=False,
                )
                return {"reference": saved.reference}
            except ApiError as exc:
                if (
                    exc.code != "ASSET_REVISION_CONFLICT"
                    or not req_asset_id
                    or attempt >= 2
                    or execution.owner_user_id is None
                    or not hasattr(self._assets, "find_owned_summary")
                ):
                    raise
                refreshed = await self._assets.find_owned_summary(
                    req_asset_id, owner_user_id=execution.owner_user_id
                )
                if refreshed is None:
                    raise
                req_revision = int(refreshed.revision)

    async def _export_source(self, source: Any, kind: str, execution: PackageExecution) -> tuple[bytes, str]:
        match = _ARCHIVE_URL.fullmatch(source) if isinstance(source, str) else None
        if match is None:
            raise ApiError(400, "INVALID_EXPORT_SOURCE", "仅接受本人同包归档链接或固定版本图片素材")
        run = await self._source_run(match[1], execution)
        path = self._archive_file(source, run.runId, kind)
        approved = {url for output in self._outputs(run) if output["type"] == f"{kind}_list"
                    for url in output["value"]}
        if path is None or not any(self._archive_file(url, run.runId, kind) == path for url in approved):
            raise ApiError(404, "OBJECT_NOT_FOUND", "导出来源不是已归档产物")
        if path.stat().st_size > _EXPORT_LIMIT_BYTES:
            raise ApiError(413, "EXPORT_TOO_LARGE", "导出媒体超过 512MB")
        return path.read_bytes(), path.suffix.lower()

    def _export_path(self, package_run_id: str, filename: str = _EXPORT_FILENAME) -> Path:
        if not _PACKAGE_RUN_ID.fullmatch(package_run_id):
            raise ApiError(400, "INVALID_REQUEST", "场景包运行 ID 无效")
        return resolve_contained_path(self._export_root, f"{package_run_id}/{filename}")

    async def _ffmpeg_path(self) -> str:
        if self._video_postproc is not None:
            try:
                settings = await self._video_postproc.read()
            except Exception:
                settings = {}
            probe = str((settings or {}).get("ffprobePath") or "")
            if probe:
                for name in ("ffmpeg.exe", "ffmpeg"):
                    candidate = Path(probe).with_name(name)
                    if candidate.is_file():
                        return str(candidate)
        resolved = os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg")
        if resolved:
            return resolved
    async def _probe_media_info(self, video_path: Path) -> dict[str, Any]:
        ffprobe = await self._ffprobe_path()
        code, stdout, _stderr = await run_process(
            [
                ffprobe, "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(video_path),
            ],
            cwd=video_path.parent,
            timeout_seconds=20,
        )
        if code != 0 or not stdout:
            return {}
        try:
            return json.loads(stdout.decode("utf-8", "replace"))
        except Exception:
            return {}

    async def _run_video_qc(
        self, video_path: Path, work_dir: Path, *, skip_freeze_detect: bool = False
    ) -> dict[str, Any] | None:
        try:
            ffmpeg = await self._ffmpeg_path()
            probe_data: dict[str, Any] | None = None
            try:
                probe_data = await self._probe_media_info(video_path) or None
            except Exception:
                probe_data = None
            vf_filter = (
                "blackdetect=d=0.25:pix_th=0.10"
                if skip_freeze_detect
                else "blackdetect=d=0.25:pix_th=0.10,freezedetect=n=0.003:d=0.6"
            )
            _q_code, _q_out, q_err = await run_process(
                [
                    ffmpeg, "-nostdin", "-hide_banner", "-v", "info",
                    "-i", str(video_path),
                    "-vf", vf_filter,
                    "-af", "volumedetect,silencedetect=n=-40dB:d=1.5",
                    "-f", "null", "-",
                ],
                cwd=work_dir,
                timeout_seconds=_VIDEO_QC_TIMEOUT_SECONDS,
            )
            return parse_video_qc_output(q_err.decode("utf-8", "replace"), probe_data)
        except Exception:
            return None

    async def write_export(self, plan: dict[str, Any], execution: PackageExecution) -> dict[str, Any]:
        if not isinstance(plan, dict) or execution.package_run_id is None:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "导出需要有效场景包运行")
        contract = self._extensions.for_package(execution.package_id)
        kind = plan.get("kind")
        if contract is None or kind not in contract.export_kinds:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "未支持的场景包导出计划")
        handlers = {
            "video-keyframes": self._extract_video_keyframes,
            "split-storyboard-panels": self._split_storyboard_panels,
            "concat-segment-clips": self._concat_segment_clips,
        }
        handler = handlers.get(kind) if isinstance(kind, str) else None
        if handler is not None:
            return await handler(plan, execution)
        extension_handler = contract.export_handlers.get(kind) if isinstance(kind, str) else None
        if extension_handler is not None:
            return await extension_handler(self, plan, execution)
        if kind != "story-timeline":
            raise ApiError(400, "INVALID_EXPORT_PLAN", "未支持的场景包导出计划")
        parent = await self._packages.get_package_run(execution.package_run_id)
        if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
        sources = plan.get("images")
        if not isinstance(sources, list) or not 1 <= len(sources) <= _EXPORT_MEDIA_LIMIT:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "需要 1 至 200 张图片")
        texts = {"subtitles.srt": plan.get("srt"), "timeline.fcpxml": plan.get("fcpxml")}
        if any(not isinstance(value, str) or not value or len(value.encode("utf-8")) > 1024 * 1024
               for value in texts.values()):
            raise ApiError(400, "INVALID_EXPORT_PLAN", "字幕或时间线为空或超过 1MB")
        entries = {name: value.encode("utf-8") for name, value in texts.items()}
        total = sum(map(len, entries.values()))
        for index, source in enumerate(sources):
            content, suffix = await self._export_source(source, "image", execution)
            if suffix not in _MEDIA_SUFFIXES:
                raise ApiError(400, "INVALID_EXPORT_SOURCE", "导出媒体格式不支持")
            entries[f"image-{index + 1}{suffix}"] = content
            total += len(content)
            if total > _EXPORT_LIMIT_BYTES:
                raise ApiError(413, "EXPORT_TOO_LARGE", "导出总大小超过 512MB")
        if plan.get("audio"):
            content, suffix = await self._export_source(plan["audio"], "audio", execution)
            if suffix not in _MEDIA_SUFFIXES or total + len(content) > _EXPORT_LIMIT_BYTES:
                raise ApiError(413, "EXPORT_TOO_LARGE", "旁白格式不支持或导出超过 512MB")
            entries[f"narration{suffix}"] = content
        target = self._export_path(execution.package_run_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with ZipFile(target, "w") as archive:
                for name, content in entries.items():
                    archive.writestr(name, content)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        url = f"/api/v1/self/packages/{execution.package_id}/runs/{execution.package_run_id}/export"
        return {"srt": {"path": "subtitles.srt"}, "fcpxml": {"path": "timeline.fcpxml"},
                "bundle": {"path": url}, "entries": list(entries)}

    async def read_export(
        self,
        package_id: str,
        package_run_id: str,
        principal: Principal,
        *,
        range_header: str | None = None,
        if_none_match: str | None = None,
        cache_control: str | None = None,
        method: str = "GET",
        file: str | None = None,
    ) -> OperationResult:
        parent = await self._packages.get_package_run(package_run_id)
        if (parent is None or parent.status != "completed" or parent.package_id != package_id
                or (principal.role != "admin" and parent.owner_user_id != principal.user_id)):
            raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")

        def _serve(path: Path, media_type: str, filename: str, disposition: str) -> OperationResult:
            st = path.stat()
            res = serve_media_file(
                path,
                declared_mime=media_type,
                filename_hints=(filename,),
                sha256_hint=f"{st.st_mtime_ns:x}{st.st_size:x}".ljust(16, "0"),
                range_header=range_header,
                if_none_match=if_none_match,
                cache_control=cache_control,
                method=method,
            )
            headers = {**(res.headers or {}), "Content-Disposition": f'{disposition}; filename="{filename}"'}
            if media_type.startswith(("video/", "audio/")):
                headers["Content-Security-Policy"] = "default-src 'none'; media-src 'self'; style-src 'unsafe-inline'"
            return OperationResult(
                status_code=res.status_code,
                headers=headers,
                raw_body=res.raw_body,
                media_type=res.media_type,
            )

        if file is not None:
            if file not in ("editing_plan_v1.json", "edit_result.json", "episode.otio", "animatic.mp4") and re.fullmatch(
                r"editing_media/[A-Za-z0-9][A-Za-z0-9._-]{0,127}", file
            ) is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")
            path = resolve_contained_path(self._export_path(package_run_id).parent, file)
            if not path.is_file():
                raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")
            media_type = (
                "application/json" if file in ("editing_plan_v1.json", "edit_result.json", "episode.otio")
                else detect_media_mime_type(None, path.name)
            )
            disposition = "inline" if media_type.startswith(("video/", "audio/")) else "attachment"
            return _serve(path, media_type, path.name, disposition)

        contract = self._extensions.for_package(package_id)
        if contract is not None and contract.export_video_filename is not None:
            video_path = self._export_path(package_run_id, contract.export_video_filename)
            if video_path.is_file():
                return _serve(video_path, "video/mp4", contract.export_video_filename, "inline")
            if contract.export_strict_video:
                raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")
        path = self._export_path(package_run_id)
        if not path.is_file():
            raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")
        return _serve(path, "application/zip", _EXPORT_FILENAME, "attachment")
