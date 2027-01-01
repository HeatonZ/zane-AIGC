"""Restricted Bun JS code sandbox provider (core.code)."""
from __future__ import annotations
from collections.abc import Awaitable
from collections.abc import Callable
import subprocess

from typing import Any

from backend.core.errors import ApiError
from backend.engine.contracts import ProviderContext, ProviderOutcome

from .common import _provider_failure, _safe_provider_message
from .image_process import (
    HOST_FILLED_PORTS as _IMAGE_PROCESS_HOST_PORTS,
    REQUIRED_OUTPUT_PORTS as _IMAGE_PROCESS_REQUIRED_PORTS,
    ImageProcessHost,
    parse_image_process_declaration,
)
from .video_postproc import (
    HOST_FILLED_PORTS as _VIDEO_POSTPROC_HOST_PORTS,
    VideoPostprocessHost,
    parse_video_postproc_declaration,
    parse_video_postproc_plan,
)


class CodeWorkerProvider:
    """Adapter hosting inline code execution via isolated restricted Bun JS Worker.

    A step that declares the `video_postprocess` or `image_process` host
    operation still runs its sandbox code to produce the plan, but the host
    then owns the media outputs and fills the declared ports itself.
    """

    capability_id = "core.code"
    gpu_mode: GpuMode = "none"
    external_receipt_required = False

    def __init__(
        self,
        runner: Callable[[ProviderContext], Awaitable[ProviderOutcome]] | None = None,
        *,
        js_worker: Any | None = None,
        video_postprocess: VideoPostprocessHost | None = None,
        image_process: ImageProcessHost | None = None,
    ) -> None:
        self._runner = runner
        self._js_worker = js_worker
        self._video_postprocess = video_postprocess
        self._image_process = image_process

    def gpu_mode_for(self, config: dict[str, Any]) -> GpuMode:
        """Only RelayVSR inference escalates to the exclusive GPU lock.

        Plain code and host-side image processing stay on the CPU pool; a
        malformed or conflicting declaration stays on the CPU pool and fails
        validation before any process starts.
        """
        try:
            video_declaration = parse_video_postproc_declaration(config.get("videoPostprocess"))
            image_declaration = parse_image_process_declaration(config.get("imageProcess"))
        except ApiError:
            return self.gpu_mode
        if image_declaration is not None or video_declaration is None:
            return self.gpu_mode
        return "exclusive"

    async def validate_config(self, config: dict[str, Any]) -> None:
        # Rejects a malformed declaration before the step reaches the GPU queue.
        video_declaration = parse_video_postproc_declaration(config.get("videoPostprocess"))
        image_declaration = parse_image_process_declaration(config.get("imageProcess"))
        if video_declaration is not None and image_declaration is not None:
            raise ApiError(400, "INVALID_CODE_CONFIG", "videoPostprocess 与 imageProcess 不可同时声明")
        if self._js_worker is not None:
            code = config.get("code")
            if not isinstance(code, str) or not code.strip():
                raise ApiError(400, "INVALID_CODE_CONFIG", "core.code 必须提供非空 JavaScript 代码体")

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            video_declaration = parse_video_postproc_declaration(ctx.config.get("videoPostprocess"))
            image_declaration = parse_image_process_declaration(ctx.config.get("imageProcess"))
        except ApiError as err:
            return _provider_failure(str(err.code), str(err.message))
        if video_declaration is not None and image_declaration is not None:
            return _provider_failure("INVALID_CODE_CONFIG", "videoPostprocess 与 imageProcess 不可同时声明")
        if image_declaration is not None:
            return await self._execute_image_process(ctx, image_declaration)
        if video_declaration is not None:
            return await self._execute_video_postprocess(ctx, video_declaration)
        if self._runner is not None:
            return await self._runner(ctx)
        if self._js_worker is not None and isinstance(ctx.config.get("code"), str):
            from backend.js_worker.client import JsWorkerError

            try:
                return ProviderOutcome(status="completed", outputs=await self._invoke_code(ctx))
            except JsWorkerError as werr:
                return ProviderOutcome(
                    status="failed",
                    outcome_unknown=False,
                    error_code=werr.code,
                    error_message=werr.message,
                )
        return _provider_failure("CODE_WORKER_UNAVAILABLE", "JS worker 未装配，无法执行代码步骤")

    async def _execute_video_postprocess(self, ctx: ProviderContext, declaration: dict[str, Any]) -> ProviderOutcome:
        from backend.js_worker.client import JsWorkerError

        if declaration.get("version") != 2:
            return _provider_failure(
                "VIDEO_POSTPROC_VALIDATION_BLOCKED",
                "旧 v1 RelayVSR 计划因本机蓝屏事件永久停用；请显式迁移到 v2 RelayVSR",
            )
        ports = {
            str(port.get("key")): str(port.get("type"))
            for port in ctx.output_ports
            if isinstance(port, dict) and port.get("key")
        }
        if ports.get("plan") != "json":
            return _provider_failure("INVALID_CODE_CONFIG", "video_postprocess 需要声明 plan（json）输出端口")
        for media_port in ("interpolated", "upscaled"):
            if media_port in ports and ports[media_port] != "video_list":
                return _provider_failure(
                    "INVALID_CODE_CONFIG",
                    f"video_postprocess 需要声明 {media_port}（video_list）输出端口",
                )
        if "interpolated" not in ports and "upscaled" not in ports:
            return _provider_failure(
                "INVALID_CODE_CONFIG",
                "video_postprocess 需要声明 interpolated（video_list）或 upscaled（video_list）输出端口",
            )
        if self._js_worker is None or not isinstance(ctx.config.get("code"), str):
            return _provider_failure("CODE_WORKER_UNAVAILABLE", "JS worker 未装配，无法执行代码步骤")
        if self._video_postprocess is None:
            return _provider_failure("VIDEO_POSTPROC_NOT_CONFIGURED", "视频后处理宿主未装配")
        try:
            outputs = await self._invoke_code(ctx, host_filled_ports=_VIDEO_POSTPROC_HOST_PORTS)
            if "plan" not in outputs:
                raise JsWorkerError("INVALID_CODE_OUTPUT", "video_postprocess 代码必须返回 plan")
            parsed_plan = parse_video_postproc_plan(outputs["plan"])
            mode = parsed_plan["mode"]
            if mode in ("both", "interpolate") and ports.get("interpolated") != "video_list":
                return _provider_failure("INVALID_CODE_CONFIG", "video_postprocess 需要声明 interpolated（video_list）输出端口")
            if mode in ("both", "upscale") and ports.get("upscaled") != "video_list":
                return _provider_failure("INVALID_CODE_CONFIG", "video_postprocess 需要声明 upscaled（video_list）输出端口")
            interpolated, upscaled = await self._video_postprocess.execute(ctx, declaration, outputs["plan"])
        except JsWorkerError as werr:
            return ProviderOutcome(
                status="failed",
                outcome_unknown=False,
                error_code=werr.code,
                error_message=werr.message,
            )
        except TelaServeUnavailable as err:
            return _provider_failure(err.code, err.message, outcome_unknown=err.outcome_unknown)
        except ApiError as err:
            return _provider_failure(str(err.code), str(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("VIDEO_POSTPROC_PROCESS_FAILED", _safe_provider_message(err))
        if interpolated is not None:
            outputs["interpolated"] = interpolated
        if upscaled is not None:
            outputs["upscaled"] = upscaled
        return ProviderOutcome(status="completed", outputs=outputs)

    async def _execute_image_process(self, ctx: ProviderContext, declaration: dict[str, Any]) -> ProviderOutcome:
        from backend.js_worker.client import JsWorkerError

        ports = {
            str(port.get("key")): str(port.get("type"))
            for port in ctx.output_ports
            if isinstance(port, dict) and port.get("key")
        }
        for key, expected in _IMAGE_PROCESS_REQUIRED_PORTS:
            if ports.get(key) != expected:
                return _provider_failure("INVALID_CODE_CONFIG", f"imageProcess 需要声明 {key}（{expected}）输出端口")
        if self._js_worker is None or not isinstance(ctx.config.get("code"), str):
            return _provider_failure("CODE_WORKER_UNAVAILABLE", "JS worker 未装配，无法执行代码步骤")
        if self._image_process is None:
            return _provider_failure("IMAGE_PROCESS_NOT_CONFIGURED", "图片处理宿主未装配")
        try:
            outputs = await self._invoke_code(ctx, host_filled_ports=_IMAGE_PROCESS_HOST_PORTS)
            if "plan" not in outputs:
                raise JsWorkerError("INVALID_CODE_OUTPUT", "imageProcess 代码必须返回 plan")
            outputs["images"] = await self._image_process.execute(ctx, declaration, outputs["plan"])
        except JsWorkerError as werr:
            return ProviderOutcome(
                status="failed",
                outcome_unknown=False,
                error_code=werr.code,
                error_message=werr.message,
            )
        except ApiError as err:
            return _provider_failure(str(err.code), str(err.message), outcome_unknown=err.outcome == "unknown")
        except (OSError, ValueError, TypeError) as err:
            return _provider_failure("IMAGE_PROCESS_FAILED", _safe_provider_message(err))
        return ProviderOutcome(status="completed", outputs=outputs)

    async def _invoke_code(
        self, ctx: ProviderContext, *, host_filled_ports: frozenset[str] = frozenset()
    ) -> dict[str, Any]:
        """Run the sandbox and normalize its media selections back into runtime media."""
        from backend.js_worker.client import JsWorkerError

        fa_cfg = ctx.config.get("fileAccess") if isinstance(ctx.config.get("fileAccess"), dict) else {}
        le_cfg = ctx.config.get("localExport") if isinstance(ctx.config.get("localExport"), dict) else {}
        raw_timeout = int(ctx.config.get("timeoutMs") or 5000)
        clamped_ms = max(200, min(60000, raw_timeout))
        media_by_filename: dict[str, tuple[str, dict[str, Any]]] = {}
        worker_inputs = dict(ctx.inputs)
        for key, value in ctx.inputs.items():
            if not isinstance(value, dict) or value.get("__zaneRuntime") != "media" or not isinstance(value.get("items"), list):
                continue
            names: list[str] = []
            for item in value["items"]:
                if isinstance(item, dict) and isinstance(item.get("filename"), str):
                    names.append(item["filename"])
                    media_by_filename[item["filename"]] = (str(value.get("mediaKind") or item.get("kind")), item)
            # Legacy code selects/reorders filename arrays, never arbitrary host paths.
            worker_inputs[key] = names
        res = await self._js_worker.invoke(
            "eval_code",
            {
                "code": ctx.config["code"],
                "inputs": worker_inputs,
                "timeoutMs": clamped_ms,
                "fileAccessEnabled": bool(fa_cfg.get("enabled")),
                "localExportEnabled": bool(le_cfg.get("enabled")),
                "localExportPlanKey": str(le_cfg.get("planKey") or "exportPlan"),
            },
            timeout_seconds=(clamped_ms / 1000.0) + 3.0,
            cancel_event=ctx.cancel_event,
        )
        outputs = dict(res.get("outputs") or {})
        media_ports = {
            port["key"]: str(port["type"]).removesuffix("_list")
            for port in ctx.output_ports if isinstance(port, dict) and port.get("key")
            and port.get("type") in {"image_list", "video_list", "audio_list"}
        }
        for key, value in list(outputs.items()):
            kind = media_ports.get(key)
            selected = value.get("items") if isinstance(value, dict) and value.get("__zaneRuntime") == "media" else value
            if not isinstance(selected, list):
                if kind:
                    raise JsWorkerError("INVALID_CODE_OUTPUT", "媒体输出必须为已声明输入的文件名数组")
                continue
            names = [item.get("filename") if isinstance(item, dict) else item for item in selected]
            if kind is None and names and all(isinstance(name, str) and name in media_by_filename for name in names):
                kinds = {media_by_filename[name][0] for name in names}
                if len(kinds) == 1:
                    kind = next(iter(kinds))
            if kind is None:
                continue
            if any(not isinstance(name, str) or name not in media_by_filename or media_by_filename[name][0] != kind for name in names):
                raise JsWorkerError("INVALID_CODE_OUTPUT", "媒体输出引用未授权的文件或媒体类型不符")
            outputs[key] = {
                "kind": "media", "__zaneRuntime": "media", "mediaKind": kind,
                "items": [media_by_filename[name][1] for name in names],
            }
        # Declared host operations fill their own media ports; the sandbox never owes them.
        for key in media_ports:
            if key not in outputs and key not in host_filled_ports:
                raise JsWorkerError("INVALID_CODE_OUTPUT", "缺少声明的媒体输出")
        return outputs
