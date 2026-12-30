"""Single-step invocation and inline subworkflow execution helpers for WorkflowExecutor."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from backend.core.errors import ApiError
from backend.core.logging import bind_context, log

from .contracts import (
    ExternalReceiptState,
    ProviderContext,
    ProviderOutcome,
    resolve_gpu_mode,
    step_capability_id,
)
from .executor_eval import _cancelled_wait_outcome, _evaluate_condition, _match_step_fallback, _resolve_for_each_concurrency, _resolve_input_entry, _resolve_ref
from .gpu_vram import (
    async_query_free_vram_mb,
    is_gpu_oom_outcome,
    is_skip_yield_enabled,
    resolve_gpu_vram_requirement,
    resolve_vram_headroom_mb,
)
from .queue import StoredRun, _iso
from .scheduler import StepWaitCancelled


class _WorkflowStepExecutionMixin:
    """Mixin providing step item execution and inline subworkflow invocation."""

    async def _invoke_step_item(
        self,
        *,
        run: Any,
        step: dict[str, Any],
        item_key: str,
        resolved_inputs: dict[str, Any],
        cancel_event: asyncio.Event,
        step_outputs: dict[str, dict[str, Any]] | None = None,
        on_running: Callable[[], Awaitable[None]] | None = None,
        call_stack: tuple[str, ...] = (),
    ) -> ProviderOutcome:
        cap_id = step_capability_id(step)
        if cap_id is None:
            log("error", "step.unsupported", stepId=str(step.get("id") or ""), itemKey=item_key)
            return ProviderOutcome(
                status="failed",
                error_code="UNSUPPORTED_CAPABILITY",
                error_message="工作流步骤缺少可执行能力",
                receipt_state=ExternalReceiptState.FAILED,
            )
        provider = self._providers.get(cap_id)
        config = deepcopy(step.get("config") or step.get("capabilityConfig") or {})
        # core.comfyui: workflowFile/bindings live at step level (scene contract), not in capabilityConfig.
        if cap_id == "core.comfyui":
            comfy = step.get("comfyui")
            if isinstance(comfy, dict):
                config["comfyui"] = deepcopy(comfy)
                for key in ("workflowFile", "bindings", "baseUrl", "allowLoopback", "timeoutMinutes", "timeoutSeconds"):
                    if key in comfy and key not in config:
                        config[key] = deepcopy(comfy[key])
        # core.llm: promptTemplate lives at step level (not in capabilityConfig); forward it.
        if cap_id == "core.llm" and "promptTemplate" not in config:
            step_prompt = step.get("promptTemplate")
            if isinstance(step_prompt, str):
                config["promptTemplate"] = step_prompt
        # core.llm skillRef: resolve step/input text references (comma/newline separated)
        # into a single system-instruction block, sent verbatim (frontmatter included).
        skill_ref = config.get("skillRef")
        if isinstance(skill_ref, str) and skill_ref.strip():
            refs = [part.strip() for part in re.split(r"[\n,]+", skill_ref) if part.strip()]
            skill_parts: list[str] = []
            for ref in refs:
                resolved = _resolve_ref(ref, resolved_inputs, step_outputs or {}, None, None)
                if isinstance(resolved, str) and resolved:
                    skill_parts.append(resolved)
            config["_resolvedSkillText"] = "\n".join(skill_parts)
        await provider.validate_config(config)

        async def call_once(attempt_idx: int) -> ProviderOutcome:
            attempt_item_key = item_key if attempt_idx == 0 else f"{item_key}:retry:{attempt_idx}"

            async def run_under_pool(existing_rec=None) -> ProviderOutcome:
                pctx = ProviderContext(
                    run_id=run.run_id,
                    step_id=str(step["id"]),
                    item_key=attempt_item_key,
                    inputs=resolved_inputs,
                    config=config,
                    cancel_event=cancel_event,
                    existing_receipt=existing_rec,
                    output_ports=tuple(step.get("outputs") or []),
                    call_stack=call_stack,
                )
                # Composite nested-scene steps orchestrate child steps inline; each
                # leaf child step acquires its own scheduler permit, so the outer
                # scene wrapper must NOT hold a general permit (prevents deadlock).
                if cap_id == "core.scene":
                    if on_running is not None:
                        await on_running()
                    return await provider.execute(pctx)
                base_url = config.get("baseUrl") if isinstance(config.get("baseUrl"), str) else None
                # The pool is resolved per invocation: a core.code step that declares
                # video_postprocess must hold the exclusive GPU lock even though the
                # adapter itself is a CPU sandbox.
                gpu_mode = resolve_gpu_mode(provider, config)
                vram_req = None
                if gpu_mode != "none":
                    vram_req = await resolve_gpu_vram_requirement(provider, config, resolved_inputs)
                    if vram_req is not None and vram_req.cpu_only:
                        gpu_mode = "none"
                if gpu_mode == "none":
                    async with self._scheduler.acquire_general(cancel_event=cancel_event):
                        if on_running is not None:
                            await on_running()
                        return await provider.execute(pctx)
                async with self._scheduler.acquire_gpu(
                    gpu_mode, base_url=base_url, cancel_event=cancel_event
                ):
                    tela_mgr = self._tela_serve_manager if cap_id != "core.tela" else None
                    comfy_provider = None
                    if cap_id != "core.comfyui":
                        try:
                            comfy_provider = self._providers.get("core.comfyui")
                        except ApiError:
                            comfy_provider = None
                    comfy_yield_fn = getattr(comfy_provider, "yield_gpu", None)

                    async def _yield_gpu(*, yield_tela: bool = True, yield_comfy: bool = True) -> None:
                        if yield_tela and tela_mgr is not None:
                            await tela_mgr.yield_gpu()
                        if yield_comfy and callable(comfy_yield_fn):
                            await comfy_yield_fn()

                    tela_has_stale_peers = (
                        bool(getattr(tela_mgr, "has_stale_peers", lambda: False)())
                        if tela_mgr is not None
                        else False
                    )
                    if tela_mgr is None:
                        tela_has_vram = False
                    elif callable(getattr(tela_mgr, "has_resident_vram", None)):
                        tela_has_vram = bool(tela_mgr.has_resident_vram())
                    else:
                        tela_has_vram = True

                    if not callable(comfy_yield_fn):
                        comfy_has_vram = False
                    elif callable(getattr(comfy_provider, "has_resident_vram", None)):
                        comfy_has_vram = bool(comfy_provider.has_resident_vram())
                    else:
                        comfy_has_vram = True

                    skip_tela_diff_device = False
                    if (
                        tela_mgr is not None
                        and not tela_has_stale_peers
                        and vram_req is not None
                        and vram_req.device is not None
                    ):
                        devices_fn = getattr(tela_mgr, "resident_devices", None)
                        if callable(devices_fn):
                            tela_devs = devices_fn()
                            if (
                                isinstance(tela_devs, set)
                                and len(tela_devs) > 0
                                and vram_req.device not in tela_devs
                            ):
                                skip_tela_diff_device = True

                    skipped_yield = False
                    free_vram_mb: int | None = None
                    need_tela_check = tela_has_vram and not skip_tela_diff_device
                    can_probe_skip = (
                        vram_req is not None
                        and vram_req.allow_skip_yield
                        and vram_req.device is not None
                        and vram_req.required_mb is not None
                        and is_skip_yield_enabled()
                        and not tela_has_stale_peers
                        and (need_tela_check or comfy_has_vram)
                    )
                    if can_probe_skip:
                        headroom_mb = resolve_vram_headroom_mb()
                        threshold_mb = vram_req.required_mb + headroom_mb
                        free_vram_mb = await async_query_free_vram_mb(vram_req.device)
                        if free_vram_mb is not None and free_vram_mb >= threshold_mb:
                            skipped_yield = True
                            log(
                                "info",
                                "gpu.yield_skipped",
                                runId=str(run.run_id),
                                stepId=str(step["id"]),
                                capability=cap_id,
                                label=vram_req.label or cap_id,
                                device=vram_req.device,
                                freeVramMb=free_vram_mb,
                                requiredVramMb=vram_req.required_mb,
                                headroomMb=headroom_mb,
                                thresholdMb=threshold_mb,
                            )
                        else:
                            log(
                                "info",
                                "gpu.yield_required",
                                runId=str(run.run_id),
                                stepId=str(step["id"]),
                                capability=cap_id,
                                label=vram_req.label or cap_id,
                                device=vram_req.device,
                                freeVramMb=free_vram_mb,
                                requiredVramMb=vram_req.required_mb,
                                headroomMb=headroom_mb,
                                thresholdMb=threshold_mb,
                                reason="probe_unavailable" if free_vram_mb is None else "insufficient_vram",
                            )
                            await _yield_gpu(yield_tela=not skip_tela_diff_device, yield_comfy=True)
                    else:
                        await _yield_gpu(yield_tela=not skip_tela_diff_device, yield_comfy=True)

                    if on_running is not None:
                        await on_running()
                    outcome = await provider.execute(pctx)
                    if (
                        skipped_yield
                        and vram_req is not None
                        and vram_req.retry_on_oom
                        and outcome.status == "failed"
                        and not outcome.outcome_unknown
                        and not cancel_event.is_set()
                        and is_gpu_oom_outcome(outcome)
                    ):
                        log(
                            "warn",
                            "gpu.yield_oom_retry",
                            runId=str(run.run_id),
                            stepId=str(step["id"]),
                            capability=cap_id,
                            label=vram_req.label or cap_id,
                            device=vram_req.device,
                            freeVramMb=free_vram_mb,
                            requiredVramMb=vram_req.required_mb,
                            errorCode=outcome.error_code,
                        )
                        await _yield_gpu(yield_tela=True, yield_comfy=True)
                        if not cancel_event.is_set():
                            outcome = await provider.execute(pctx)
                    return outcome
                try:
                    return await run_under_pool()
                except StepWaitCancelled:
                    return _cancelled_wait_outcome()

            won, receipt = await self._store.begin_external_submit(
                run.run_id,
                str(step["id"]),
                attempt_item_key,
                provider=cap_id,
                payload={"inputsHash": len(str(resolved_inputs))},
            )
            if not won:
                log(
                    "info" if receipt.state == ExternalReceiptState.COMPLETED else "warn",
                    "provider.receipt_replayed",
                    stepId=str(step["id"]),
                    itemKey=attempt_item_key,
                    capability=cap_id,
                    receiptState=str(receipt.state),
                )
                # ComfyUI must validate archived outputs before replaying a completed
                # receipt; incomplete legacy receipts need real history polling.
                if receipt.state == ExternalReceiptState.COMPLETED and cap_id != "core.comfyui":
                    return ProviderOutcome(
                        status="completed",
                        outputs=deepcopy(receipt.payload.get("outputs") or {}),
                        external_id=receipt.external_id,
                        receipt_state=ExternalReceiptState.COMPLETED,
                    )
                if receipt.state == ExternalReceiptState.FAILED:
                    return ProviderOutcome(
                        status="failed",
                        external_id=receipt.external_id,
                        outcome_unknown=bool(receipt.payload.get("outcomeUnknown")),
                        error_code=str(receipt.payload.get("errorCode") or "EXTERNAL_FAILED"),
                        error_message=str(receipt.payload.get("errorMessage") or "外部任务失败"),
                        receipt_state=ExternalReceiptState.FAILED,
                    )
                # SUBMITTED / UNKNOWN / SUBMITTING -> poll read-only via existing_receipt, NEVER re-submit blindly
                try:
                    polled = await run_under_pool(receipt)
                except StepWaitCancelled:
                    # Nothing was polled: keep the existing receipt untouched.
                    return _cancelled_wait_outcome()
                polled_state = (
                    ExternalReceiptState.COMPLETED
                    if polled.status == "completed"
                    else (
                        ExternalReceiptState.UNKNOWN
                        if polled.outcome_unknown
                        else (ExternalReceiptState.SUBMITTED if polled.status == "submitted" else ExternalReceiptState.FAILED)
                    )
                )
                await self._store.update_external_receipt(
                    run.run_id,
                    str(step["id"]),
                    attempt_item_key,
                    state=polled_state,
                    external_id=polled.external_id,
                    payload={"outputs": polled.outputs, "outcomeUnknown": polled.outcome_unknown, "errorCode": polled.error_code},
                )
                return polled

            # Winner of begin_external_submit
            try:
                outcome = await run_under_pool()
            except StepWaitCancelled:
                # Cancelled while queued for a permit: the external call never started.
                outcome = _cancelled_wait_outcome()
            next_state = (
                ExternalReceiptState.COMPLETED
                if outcome.status == "completed"
                else (
                    ExternalReceiptState.UNKNOWN
                    if outcome.outcome_unknown
                    else (ExternalReceiptState.SUBMITTED if outcome.status == "submitted" else ExternalReceiptState.FAILED)
                )
            )
            await self._store.update_external_receipt(
                run.run_id,
                str(step["id"]),
                attempt_item_key,
                state=next_state,
                external_id=outcome.external_id,
                payload={
                    "outputs": outcome.outputs,
                    "outcomeUnknown": outcome.outcome_unknown,
                    "errorCode": outcome.error_code,
                    "errorMessage": outcome.error_message,
                },
            )
            return outcome

        retries = max(0, int(((step.get("execution") or {}).get("itemRetries") or 0)))
        attempt = 0
        while True:
            outcome = await call_once(attempt)
            if outcome.status == "completed":
                return outcome
            log(
                "warn",
                "provider.outcome_failed",
                stepId=str(step["id"]),
                itemKey=item_key,
                capability=cap_id,
                attempt=attempt,
                status=outcome.status,
                errorCode=outcome.error_code,
                outcomeUnknown=bool(outcome.outcome_unknown),
            )
            # CRITICAL INVARIANT: outcome_unknown or already-submitted MUST block BOTH retries AND fallback!
            if outcome.outcome_unknown or outcome.status == "submitted":
                return outcome
            if attempt < retries and not cancel_event.is_set():
                attempt += 1
                log("info", "provider.retry", stepId=str(step["id"]), itemKey=item_key, attempt=attempt, maxRetries=retries)
                await asyncio.sleep(0.01 * attempt)
                continue
            break

        # Unambiguous failure -> consider optional fallback step (never allowed on
        # outcome_unknown or after the run was cancelled while waiting for a permit).
        fallback = step.get("fallback") if isinstance(step.get("fallback"), dict) else None
        if not cancel_event.is_set() and fallback and fallback.get("capability"):
            fb_cond = fallback.get("condition") if isinstance(fallback.get("condition"), dict) else None
            if fb_cond is None or _evaluate_condition(fb_cond, resolved_inputs, {}, None, None):
                log(
                    "warn",
                    "provider.fallback",
                    stepId=str(step["id"]),
                    itemKey=item_key,
                    fromCapability=cap_id,
                    toCapability=str(fallback.get("capability")),
                )
                fb_step = {
                    **step,
                    "id": f"{step['id']}__fallback",
                    "capability": fallback["capability"],
                    "config": fallback.get("config") or config,
                    "execution": {},
                    "fallback": None,
                }
                return await self._invoke_step_item(
                    run=run,
                    step=fb_step,
                    item_key=f"{item_key}:fallback",
                    resolved_inputs=resolved_inputs,
                    cancel_event=cancel_event,
                    step_outputs=step_outputs,
                    on_running=on_running,
                    call_stack=call_stack,
                )
        return outcome

    async def execute_inline_subworkflow(
        self,
        *,
        run_id: UUID,
        parent_step_id: str,
        parent_item_key: str,
        target_scene_id: str,
        target_version: int,
        workflow: dict[str, Any],
        child_inputs: dict[str, Any],
        cancel_event: asyncio.Event,
        call_stack: tuple[str, ...],
    ) -> ProviderOutcome:
        """Execute a published child scene inline within the parent run's archive and scheduler."""
        from types import SimpleNamespace

        run_ref = SimpleNamespace(run_id=run_id)
        child_steps = workflow.get("steps") if isinstance(workflow.get("steps"), list) else []
        child_outputs: dict[str, dict[str, Any]] = {}
        child_fallback_targets: set[str] = set()
        safe_item = re.sub(r"[^A-Za-z0-9_.-]", "_", parent_item_key)[:40] or "single"
        log(
            "info",
            "scene.nested.started",
            runId=str(run_id),
            parentStepId=parent_step_id,
            itemKey=parent_item_key,
            targetSceneId=target_scene_id,
            targetVersion=target_version,
            depth=len(call_stack),
        )
        for idx, raw_step in enumerate(child_steps):
            if not isinstance(raw_step, dict) or not raw_step.get("id"):
                continue
            child_sid = str(raw_step["id"])
            if await self._is_cancelled(run_id, cancel_event):
                return ProviderOutcome(
                    status="failed",
                    error_code="RUN_CANCELLED",
                    error_message="任务已取消",
                    receipt_state=ExternalReceiptState.FAILED,
                )
            if child_sid not in child_fallback_targets and not _evaluate_condition(
                raw_step.get("startCondition"), child_inputs, child_outputs, None, None
            ):
                child_outputs[child_sid] = {}
                continue

            scoped_step = {**raw_step, "id": f"{parent_step_id}__{safe_item}__{child_sid}"}
            exec_cfg = raw_step.get("execution") if isinstance(raw_step.get("execution"), dict) else {}
            if exec_cfg.get("mode") == "for_each":
                raw_items = _resolve_ref(exec_cfg.get("sourceRef"), child_inputs, child_outputs, None, None)
                items_list = list(raw_items) if isinstance(raw_items, list) else []
                carry_cfg = exec_cfg.get("carry") if isinstance(exec_cfg.get("carry"), dict) else None
                carry_val = (
                    _resolve_ref(carry_cfg.get("initialSourceRef"), child_inputs, child_outputs, None, None)
                    if carry_cfg
                    else None
                )
                item_outputs_list: list[dict[str, Any]] = []
                concurrency = _resolve_for_each_concurrency(
                    exec_cfg,
                    child_inputs,
                    child_outputs,
                    item_count=len(items_list),
                    has_carry=carry_cfg is not None,
                )

                async def run_nested_item(item_idx: int, item_val: Any, cur_carry: Any) -> ProviderOutcome:
                    if await self._is_cancelled(run_id, cancel_event):
                        return ProviderOutcome(
                            status="failed",
                            error_code="RUN_CANCELLED",
                            error_message="任务已取消",
                            receipt_state=ExternalReceiptState.FAILED,
                        )
                    r_in = {
                        inp["key"]: _resolve_ref(
                            inp.get("sourceRef", inp.get("literalValue")), child_inputs, child_outputs, cur_carry, item_val
                        )
                        for inp in (raw_step.get("inputs") or [])
                        if isinstance(inp, dict) and inp.get("key")
                    }
                    r_in.setdefault("item", deepcopy(item_val))
                    if cur_carry is not None:
                        r_in.setdefault("carry", deepcopy(cur_carry))
                    return await self._invoke_step_item(
                        run=run_ref,
                        step=scoped_step,
                        item_key=f"item:{item_idx}",
                        resolved_inputs=r_in,
                        cancel_event=cancel_event,
                        step_outputs=child_outputs,
                        call_stack=call_stack,
                    )

                if concurrency == 1:
                    for item_idx, item_val in enumerate(items_list):
                        out = await run_nested_item(item_idx, item_val, carry_val)
                        if out.status != "completed":
                            log(
                                "error",
                                "scene.nested.failed",
                                runId=str(run_id),
                                parentStepId=parent_step_id,
                                targetSceneId=target_scene_id,
                                childStepId=child_sid,
                                errorCode=out.error_code or "STEP_FAILED",
                            )
                            return out
                        item_outputs_list.append(deepcopy(out.outputs))
                        if carry_cfg is not None:
                            carry_key = str(carry_cfg.get("outputKey") or "carry")
                            carry_val = out.outputs.get(carry_key, out.outputs)
                else:
                    sem = asyncio.Semaphore(concurrency)

                    async def bounded_nested(i: int, v: Any) -> ProviderOutcome:
                        async with sem:
                            return await run_nested_item(i, v, None)

                    tasks = [asyncio.create_task(bounded_nested(i, value)) for i, value in enumerate(items_list)]
                    try:
                        outcomes = list(await asyncio.gather(*tasks))
                    except (Exception, asyncio.CancelledError):
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                        raise
                    for out in outcomes:
                        if out.status != "completed":
                            log(
                                "error",
                                "scene.nested.failed",
                                runId=str(run_id),
                                parentStepId=parent_step_id,
                                targetSceneId=target_scene_id,
                                childStepId=child_sid,
                                errorCode=out.error_code or "STEP_FAILED",
                            )
                            return out
                        item_outputs_list.append(deepcopy(out.outputs))
                child_outputs[child_sid] = {"items": item_outputs_list}
            else:
                r_in = {
                    inp["key"]: _resolve_ref(
                        inp.get("sourceRef", inp.get("literalValue")), child_inputs, child_outputs, None, None
                    )
                    for inp in (raw_step.get("inputs") or [])
                    if isinstance(inp, dict) and inp.get("key")
                }
                out = await self._invoke_step_item(
                    run=run_ref,
                    step=scoped_step,
                    item_key="single",
                    resolved_inputs=r_in,
                    cancel_event=cancel_event,
                    step_outputs=child_outputs,
                    call_stack=call_stack,
                )
                if out.status != "completed":
                    fb_target = None
                    if not out.outcome_unknown and not cancel_event.is_set():
                        candidate = _match_step_fallback(raw_step, out, child_inputs, child_outputs)
                        if candidate is not None and any(
                            isinstance(later, dict) and str(later.get("id")) == candidate
                            for later in child_steps[idx + 1:]
                        ):
                            fb_target = candidate
                    if fb_target is not None:
                        child_outputs[child_sid] = {}
                        child_fallback_targets.add(fb_target)
                        continue
                    log(
                        "error",
                        "scene.nested.failed",
                        runId=str(run_id),
                        parentStepId=parent_step_id,
                        targetSceneId=target_scene_id,
                        childStepId=child_sid,
                        errorCode=out.error_code or "STEP_FAILED",
                    )
                    return out
                child_outputs[child_sid] = deepcopy(out.outputs)

        projected: dict[str, Any] = {}
        declared_outputs = [o for o in (workflow.get("outputs") or []) if isinstance(o, dict) and o.get("key")]
        for out_def in declared_outputs:
            out_key = str(out_def["key"])
            source_ref = out_def.get("sourceRef")
            val = _resolve_ref(source_ref, child_inputs, child_outputs, None, None)
            if val is None and isinstance(source_ref, str) and source_ref.startswith("step."):
                parts = source_ref.split(".")
                if len(parts) >= 4 and parts[2] == "outputs":
                    ref_sid, ref_key = parts[1], parts[3]
                    ref_outs = child_outputs.get(ref_sid) or {}
                    if isinstance(ref_outs.get("items"), list):
                        collected: list[Any] = []
                        media_kind: str | None = None
                        media_items_flat: list[dict[str, Any]] = []
                        all_media = True
                        for it in ref_outs["items"]:
                            if not isinstance(it, dict) or ref_key not in it:
                                continue
                            iv = it[ref_key]
                            collected.append(deepcopy(iv))
                            if isinstance(iv, dict) and iv.get("__zaneRuntime") == "media" and isinstance(iv.get("items"), list):
                                media_kind = str(iv.get("mediaKind") or media_kind or "image")
                                media_items_flat.extend(deepcopy(iv["items"]))
                            else:
                                all_media = False
                        if collected and all_media and media_kind:
                            val = {
                                "kind": "media",
                                "__zaneRuntime": "media",
                                "mediaKind": media_kind,
                                "items": media_items_flat,
                            }
                        elif collected:
                            val = collected
            if val is not None:
                projected[out_key] = val

        log(
            "info",
            "scene.nested.completed",
            runId=str(run_id),
            parentStepId=parent_step_id,
            itemKey=parent_item_key,
            targetSceneId=target_scene_id,
            targetVersion=target_version,
            outputKeys=len(projected),
        )
        return ProviderOutcome(
            status="completed",
            outputs=projected,
            receipt_state=ExternalReceiptState.COMPLETED,
        )
