"""Nested published scene invocation provider (core.scene)."""
from __future__ import annotations
from collections.abc import Awaitable
from collections.abc import Callable

from copy import deepcopy
from typing import Any

from backend.core.errors import ApiError
from backend.engine.contracts import ProviderContext, ProviderOutcome

from .common import _provider_failure


MAX_NESTED_SCENE_DEPTH = 5


def _parse_nested_scene_version(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        text = raw.strip().lower()
        if not text or text == "latest":
            return None
        if text.isdigit():
            parsed = int(text)
            if parsed >= 1:
                return parsed
        raise ApiError(400, "INVALID_SCENE_STEP_CONFIG", "core.scene 的 version 必须留空、为 latest 或正整数")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ApiError(400, "INVALID_SCENE_STEP_CONFIG", "core.scene 的 version 必须留空、为 latest 或正整数")
    return raw


class SceneProvider:
    """Inline nested scene execution reusing the parent run's archive and scheduler."""

    capability_id = "core.scene"
    gpu_mode: GpuMode = "none"
    external_receipt_required = False

    def __init__(
        self,
        *,
        scene_service: Any | None = None,
        subworkflow_runner: Callable[..., Awaitable[ProviderOutcome]] | None = None,
    ) -> None:
        self._scene_service = scene_service
        self._subworkflow_runner = subworkflow_runner

    def bind(
        self,
        *,
        scene_service: Any | None = None,
        subworkflow_runner: Callable[..., Awaitable[ProviderOutcome]] | None = None,
    ) -> None:
        if scene_service is not None:
            self._scene_service = scene_service
        if subworkflow_runner is not None:
            self._subworkflow_runner = subworkflow_runner

    async def validate_config(self, config: dict[str, Any]) -> None:
        scene_id = str(config.get("sceneId") or "").strip()
        if not scene_id:
            raise ApiError(400, "INVALID_SCENE_STEP_CONFIG", "core.scene 必须配置目标 sceneId")
        _parse_nested_scene_version(config.get("version"))

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            await self.validate_config(ctx.config)
            if self._scene_service is None or self._subworkflow_runner is None:
                return _provider_failure("NESTED_SCENE_UNAVAILABLE", "嵌套场景执行器未装配")
            target_scene_id = str(ctx.config["sceneId"]).strip()
            pinned_version = _parse_nested_scene_version(ctx.config.get("version"))
            call_stack = ctx.call_stack or ()
            if target_scene_id in call_stack:
                chain = " -> ".join((*call_stack, target_scene_id))
                return _provider_failure("NESTED_SCENE_CYCLE", f"检测到循环嵌套场景：{chain}")
            if len(call_stack) >= MAX_NESTED_SCENE_DEPTH:
                return _provider_failure(
                    "NESTED_SCENE_DEPTH_EXCEEDED",
                    f"场景嵌套层数超过上限（最多 {MAX_NESTED_SCENE_DEPTH} 层）",
                )
            if pinned_version is not None:
                try:
                    version_detail = await self._scene_service.get_version(target_scene_id, pinned_version)
                except ApiError as err:
                    if err.status_code == 404:
                        return _provider_failure(
                            "NESTED_SCENE_VERSION_NOT_FOUND",
                            f"目标场景 {target_scene_id} 的发布版本 v{pinned_version} 不存在",
                        )
                    raise
            else:
                try:
                    scene_detail = await self._scene_service.get_scene(target_scene_id)
                except ApiError as err:
                    if err.status_code == 404:
                        return _provider_failure("NESTED_SCENE_NOT_FOUND", f"目标场景不存在：{target_scene_id}")
                    raise
                if scene_detail.publishedVersion is None:
                    return _provider_failure(
                        "NESTED_SCENE_NOT_PUBLISHED",
                        f"目标场景「{getattr(scene_detail, 'name', target_scene_id)}」尚未发布，不能被嵌套调用",
                    )
                version_detail = await self._scene_service.get_version(target_scene_id, scene_detail.publishedVersion)

            snapshot = version_detail.snapshot if isinstance(version_detail.snapshot, dict) else {}
            workflow = snapshot.get("workflow") if isinstance(snapshot.get("workflow"), dict) else None
            if not workflow or not isinstance(workflow.get("steps"), list) or not workflow["steps"]:
                return _provider_failure(
                    "INVALID_NESTED_SCENE_SNAPSHOT",
                    f"目标场景 {target_scene_id} v{version_detail.version} 缺少可执行工作流",
                )

            declared_inputs = [f for f in (workflow.get("inputs") or []) if isinstance(f, dict) and f.get("key")]
            declared_keys = {str(f["key"]) for f in declared_inputs}
            child_inputs: dict[str, Any] = {}
            for field in declared_inputs:
                key = str(field["key"])
                if "defaultValue" in field and field["defaultValue"] is not None:
                    child_inputs[key] = deepcopy(field["defaultValue"])
            for key, value in ctx.inputs.items():
                if key in ("item", "carry") and key not in declared_keys:
                    continue
                if value is not None or key not in child_inputs:
                    child_inputs[key] = deepcopy(value)
            for field in declared_inputs:
                key = str(field["key"])
                if field.get("required") and (key not in child_inputs or child_inputs[key] is None or child_inputs[key] == ""):
                    return _provider_failure(
                        "NESTED_SCENE_MISSING_INPUT",
                        f"调用子场景 {target_scene_id} 缺少必填输入：{field.get('label') or key}",
                    )

            return await self._subworkflow_runner(
                run_id=ctx.run_id,
                parent_step_id=ctx.step_id,
                parent_item_key=ctx.item_key,
                target_scene_id=target_scene_id,
                target_version=int(version_detail.version),
                workflow=workflow,
                child_inputs=child_inputs,
                cancel_event=ctx.cancel_event,
                call_stack=(*call_stack, target_scene_id),
            )
        except ApiError as err:
            return _provider_failure(str(err.code), err.message)
