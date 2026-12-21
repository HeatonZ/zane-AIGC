"""Workflow execution orchestrator, delta-v1 wire diffing, external receipt guard, and review/cancel flow."""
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
    ProviderRegistry,
    resolve_gpu_mode,
    step_capability_id,
)
from .queue import RunStore, StoredRun, _iso
from .scheduler import ResourceScheduler, StepWaitCancelled

from backend.hotupdate.cancel import CancelRegistry


LEASE_RENEW_INTERVAL_SECONDS = 10.0
LEASE_RENEW_LEASE_SECONDS = 30


def _cancelled_wait_outcome() -> ProviderOutcome:
    """Run was cancelled while its step waited for a pool permit; nothing ran."""
    return ProviderOutcome(
        status="failed",
        outputs={},
        outcome_unknown=False,
        error_code="RUN_CANCELLED",
        error_message="运行已取消",
        receipt_state=ExternalReceiptState.FAILED,
    )


logger = logging.getLogger(__name__)


def diff_run_wire(before: dict[str, Any], after: dict[str, Any]) -> list[list[Any]]:
    """Produce the canonical delta-v1 JSON wire ops for run streaming."""
    if before.get("runId") != after.get("runId"):
        raise ValueError("Run identity changed during delta diff")
    changes: list[list[Any]] = []

    def diff_fields(path: list[Any], prev: dict[str, Any], nxt: dict[str, Any], exclude: set[str]) -> None:
        for key in sorted(set(prev.keys()) | set(nxt.keys())):
            if key in exclude:
                continue
            p_val = prev.get(key)
            n_val = nxt.get(key)
            if key in prev and key not in nxt:
                changes.append([[*path, key], "drop"])
            elif key not in prev or p_val != n_val:
                changes.append([[*path, key], "set", deepcopy(n_val)])

    def diff_array(
        path: list[Any],
        prev: list[dict[str, Any]],
        nxt: list[dict[str, Any]],
        id_key: str,
        on_match: Any,
    ) -> None:
        for idx, n_item in enumerate(nxt):
            p = [*path, idx]
            if idx >= len(prev) or prev[idx].get(id_key) != n_item.get(id_key):
                changes.append([p, "set", deepcopy(n_item)])
            else:
                on_match(p, prev[idx], n_item)
        if len(nxt) < len(prev):
            changes.append([path, "trim", len(nxt)])

    diff_fields([], before, after, {"steps", "runId"})
    b_steps = before.get("steps") if isinstance(before.get("steps"), list) else []
    a_steps = after.get("steps") if isinstance(after.get("steps"), list) else []

    def on_step(p: list[Any], ps: dict[str, Any], ns: dict[str, Any]) -> None:
        both_items = isinstance(ps.get("items"), list) and isinstance(ns.get("items"), list)
        excl = {"stepId", "items"} if both_items else {"stepId"}
        diff_fields(p, ps, ns, excl)
        if both_items:
            diff_array(
                [*p, "items"],
                ps["items"],
                ns["items"],
                "index",
                lambda ip, pi, ni: diff_fields(ip, pi, ni, {"index"}),
            )

    diff_array(["steps"], b_steps, a_steps, "stepId", on_step)
    return changes


def _resolve_ref(expr: Any, inputs_map: dict[str, Any], step_outputs: dict[str, dict[str, Any]], carry: Any, item_val: Any) -> Any:
    if not isinstance(expr, str):
        return expr
    text = expr.strip()
    if text in ("item", "iteration.item"):
        return deepcopy(item_val)
    if text.startswith("iteration.item.") or text.startswith("item."):
        rel = text[len("iteration.item."):] if text.startswith("iteration.item.") else text[len("item."):]
        cur: Any = item_val
        for seg in rel.split("."):
            if isinstance(cur, dict) and seg in cur:
                cur = cur[seg]
            else:
                return None
        return deepcopy(cur)
    if text in ("carry", "iteration.previous"):
        return deepcopy(carry)
    if text == "iteration.hasPrevious":
        return carry is not None
    if text.startswith("input."):
        return deepcopy(inputs_map.get(text[6:]))
    if text.startswith("step."):
        parts = text.split(".")
        # step.<step_id>.outputs.<key> or step.<step_id>.<key>
        sid = parts[1] if len(parts) > 1 else ""
        outs = step_outputs.get(sid) or {}
        if len(parts) >= 4 and parts[2] == "outputs":
            return deepcopy(outs.get(parts[3]))
        if len(parts) >= 3:
            return deepcopy(outs.get(parts[2]))
    return expr


_CONDITION_OPERATOR_ALIASES = {
    "eq": "eq",
    "equals": "eq",
    "neq": "neq",
    "not_equals": "neq",
    "empty": "empty",
    "is_empty": "empty",
    "not_empty": "not_empty",
    "is_not_empty": "not_empty",
    "truthy": "truthy",
    "gt": "gt",
    "greater_than": "gt",
    "gte": "gte",
    "greater_or_equal": "gte",
    "lt": "lt",
    "less_than": "lt",
    "lte": "lte",
    "less_than_or_equal": "lte",
    "less_or_equal": "lte",
    "contains": "contains",
    "not_contains": "not_contains",
}


def _condition_is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _coerce_condition_right(left: Any, right: Any) -> Any:
    """Coerce literal right values by left type, matching the scene condition DSL."""
    if isinstance(left, bool):
        if isinstance(right, bool):
            return right
        if isinstance(right, str):
            return right.strip().lower() == "true"
        return bool(right)
    if isinstance(left, (int, float)) and not isinstance(left, bool):
        if isinstance(right, (int, float)):
            return right
        try:
            return float(right)
        except (TypeError, ValueError):
            return right
    return right


def _compare_condition(left: Any, canonical_op: str, right: Any) -> bool:
    if canonical_op == "eq":
        return left == right
    if canonical_op == "neq":
        return left != right
    if canonical_op == "truthy":
        return bool(left)
    if canonical_op == "empty":
        return _condition_is_empty(left)
    if canonical_op == "not_empty":
        return not _condition_is_empty(left)
    if canonical_op == "contains":
        try:
            return right in left  # type: ignore[operator]
        except TypeError:
            return False
    if canonical_op == "not_contains":
        try:
            return right not in left  # type: ignore[operator]
        except TypeError:
            return False
    if canonical_op in ("gt", "gte", "lt", "lte"):
        pair: tuple[Any, Any]
        try:
            pair = (float(left), float(right))
        except (TypeError, ValueError):
            pair = (left, right)
        try:
            if canonical_op == "gt":
                return bool(pair[0] > pair[1])
            if canonical_op == "gte":
                return bool(pair[0] >= pair[1])
            if canonical_op == "lt":
                return bool(pair[0] < pair[1])
            return bool(pair[0] <= pair[1])
        except TypeError:
            return False
    return left == right


def _resolve_input_entry(
    inp: dict[str, Any],
    inputs_map: dict[str, Any],
    step_outputs: dict[str, dict[str, Any]],
    carry: Any,
    item_val: Any,
) -> Any:
    if inp.get("valueSource") == "literal":
        return inp.get("literalValue")
    src = inp.get("sourceRef")
    if src is None or src == "":
        return inp.get("literalValue")
    return _resolve_ref(src, inputs_map, step_outputs, carry, item_val)


def _evaluate_condition(cond: dict[str, Any] | None, inputs_map: dict[str, Any], step_outputs: dict[str, dict[str, Any]], carry: Any, item_val: Any) -> bool:
    if not isinstance(cond, dict):
        return True
    all_of = cond.get("allOf")
    if isinstance(all_of, list) and all_of:
        return all(_evaluate_condition(sub, inputs_map, step_outputs, carry, item_val) for sub in all_of)
    rules = cond.get("rules")
    if not isinstance(rules, list) or not rules:
        return True
    mode = cond.get("mode") if cond.get("mode") is not None else cond.get("match")
    outcomes: list[bool] = []
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        left = (
            rule.get("leftValue")
            if rule.get("leftValueSource") == "literal"
            else _resolve_ref(rule.get("leftRef"), inputs_map, step_outputs, carry, item_val)
        )
        raw_op = str(rule.get("operator", "eq"))
        canonical_op = _CONDITION_OPERATOR_ALIASES.get(raw_op, raw_op)
        right = (
            _resolve_ref(rule.get("rightRef"), inputs_map, step_outputs, carry, item_val)
            if rule.get("valueSource") == "reference"
            else rule.get("rightValue", "")
        )
        if raw_op in ("equals", "not_equals"):
            right = _coerce_condition_right(left, right)
        outcomes.append(_compare_condition(left, canonical_op, right))
    if not outcomes:
        return True
    return any(outcomes) if mode == "any" else all(outcomes)


def _match_step_fallback(
    step: dict[str, Any],
    outcome: "ProviderOutcome",
    inputs_map: dict[str, Any],
    step_outputs: dict[str, dict[str, Any]],
) -> str | None:
    """Return the stepId fallback target for a definite, error-code-matched failure (per stepFallback contract)."""
    fallback = step.get("fallback") if isinstance(step.get("fallback"), dict) else None
    if fallback is None or fallback.get("capability"):
        return None
    target = fallback.get("stepId")
    if not isinstance(target, str) or not target or target == str(step.get("id")):
        return None
    if fallback.get("on") != "definite_failure" or outcome.outcome_unknown:
        return None
    codes = fallback.get("errorCodes")
    if not isinstance(codes, list) or not codes:
        return None
    if str(outcome.error_code or "") not in {str(code) for code in codes}:
        return None
    condition = fallback.get("condition")
    if condition is not None and not _evaluate_condition(condition, inputs_map, step_outputs, None, None):
        return None
    return target


class WorkflowExecutor:
    """Executes one claimed workflow run with external receipt guards, review pauses, carry, and GPU scheduling."""

    def __init__(
        self,
        store: RunStore,
        providers: ProviderRegistry,
        scheduler: ResourceScheduler,
        cancel_registry: CancelRegistry | None = None,
        tela_serve_manager: Any | None = None,
    ) -> None:
        self._tela_serve_manager = tela_serve_manager
        self._store = store
        self._providers = providers
        self._scheduler = scheduler
        self._cancel_registry = cancel_registry or CancelRegistry()
        self._active_cancels: dict[UUID, asyncio.Event] = {}
        try:
            scene_provider = self._providers.get("core.scene")
            bind = getattr(scene_provider, "bind", None)
            if callable(bind):
                bind(subworkflow_runner=self.execute_inline_subworkflow)
        except ApiError:
            pass

    def signal_cancel(self, run_id: UUID) -> None:
        self._cancel_registry.signal(run_id)
        # Backward-compatible fallback for callers holding a reference to the
        # executor's own event rather than the shared registry.
        evt = self._active_cancels.get(run_id)
        if evt is not None:
            evt.set()

    async def _is_cancelled(self, run_id: UUID, cancel_event: asyncio.Event) -> bool:
        if cancel_event.is_set():
            return True
        latest = await self._store.get_run(run_id)
        if latest is not None and latest.status in ("cancelling", "cancelled"):
            cancel_event.set()
            return True
        return False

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
                if gpu_mode == "none":
                    async with self._scheduler.acquire_general(cancel_event=cancel_event):
                        if on_running is not None:
                            await on_running()
                        return await provider.execute(pctx)
                async with self._scheduler.acquire_gpu(
                    gpu_mode, base_url=base_url, cancel_event=cancel_event
                ):
                    if self._tela_serve_manager is not None and cap_id != "core.tela":
                        await self._tela_serve_manager.yield_gpu()
                    if cap_id != "core.comfyui":
                        try:
                            comfy_provider = self._providers.get("core.comfyui")
                        except ApiError:
                            comfy_provider = None
                        yield_fn = getattr(comfy_provider, "yield_gpu", None)
                        if callable(yield_fn):
                            await yield_fn()
                    if on_running is not None:
                        await on_running()
                    return await provider.execute(pctx)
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
                for item_idx, item_val in enumerate(items_list):
                    if await self._is_cancelled(run_id, cancel_event):
                        return ProviderOutcome(
                            status="failed",
                            error_code="RUN_CANCELLED",
                            error_message="任务已取消",
                            receipt_state=ExternalReceiptState.FAILED,
                        )
                    r_in = {
                        inp["key"]: _resolve_ref(
                            inp.get("sourceRef", inp.get("literalValue")), child_inputs, child_outputs, carry_val, item_val
                        )
                        for inp in (raw_step.get("inputs") or [])
                        if isinstance(inp, dict) and inp.get("key")
                    }
                    r_in.setdefault("item", deepcopy(item_val))
                    if carry_val is not None:
                        r_in.setdefault("carry", deepcopy(carry_val))
                    out = await self._invoke_step_item(
                        run=run_ref,
                        step=scoped_step,
                        item_key=f"item:{item_idx}",
                        resolved_inputs=r_in,
                        cancel_event=cancel_event,
                        step_outputs=child_outputs,
                        call_stack=call_stack,
                    )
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
    async def _keep_lease_alive(
        self,
        run_id: UUID,
        claim_token: UUID,
        *,
        cancel_event: asyncio.Event,
        interval_seconds: float | None = None,
        lease_seconds: int = LEASE_RENEW_LEASE_SECONDS,
    ) -> None:
        """Renew a claimed run while long external providers are in flight."""
        interval = LEASE_RENEW_INTERVAL_SECONDS if interval_seconds is None else interval_seconds
        while True:
            await asyncio.sleep(interval)
            if cancel_event.is_set():
                return
            try:
                await self._store.renew_lease(run_id, claim_token, lease_seconds)
            except asyncio.CancelledError:
                raise
            except ApiError as exc:
                if getattr(exc, "code", None) == "RUN_LEASE_LOST":
                    # Finalization or takeover is surfaced by the next store operation.
                    return
                log("warn", "run.lease_renew_failed", runId=str(run_id), code=getattr(exc, "code", None))
            except Exception as exc:
                # A transient DB/network failure must not permanently disable renewals.
                log("warn", "run.lease_renew_failed", runId=str(run_id), errorType=type(exc).__name__)

    async def execute_claimed(self, claimed_run: StoredRun) -> StoredRun:
        """Execute a claimed run until completion, waiting review pause, cancellation, or failure."""
        claim_token = claimed_run.claim_token
        assert claim_token is not None
        cancel_event = self._cancel_registry.event(claimed_run.run_id)
        heartbeat: asyncio.Task[None] | None = None
        try:
            self._active_cancels[claimed_run.run_id] = cancel_event
            heartbeat = asyncio.create_task(
                self._keep_lease_alive(
                    claimed_run.run_id,
                    claim_token,
                    cancel_event=cancel_event,
                )
            )
            with bind_context(
                runId=str(claimed_run.run_id),
                sceneId=claimed_run.scene_id,
                packageRunId=claimed_run.package_run_id,
            ):
                started = time.monotonic()
                log(
                    "info",
                    "run.claimed",
                    projectKey=claimed_run.project_key,
                    sceneVersion=claimed_run.scene_version,
                    stepCount=claimed_run.step_count,
                    resumedFromRunId=str(claimed_run.resumed_from_run_id) if claimed_run.resumed_from_run_id else None,
                    rerunFromRunId=str(claimed_run.rerun_from_run_id) if claimed_run.rerun_from_run_id else None,
                )
                finished = await self._execute_claimed(claimed_run, cancel_event)
                # Terminal run events reuse the vocabulary the design doc and the admin
                # page already classify: run.completed / run.failed / run.cancelled.
                terminal_event = {
                    "completed": "run.completed",
                    "cancelled": "run.cancelled",
                }.get(str(finished.status), "run.failed")
                log(
                    "info" if finished.status == "completed" else "warn",
                    terminal_event,
                    status=str(finished.status),
                    settledCredits=finished.settled_credits,
                    outputCount=finished.output_count,
                    durationMs=round((time.monotonic() - started) * 1000, 1),
                )
                return finished
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            self._active_cancels.pop(claimed_run.run_id, None)
            self._cancel_registry.clear(claimed_run.run_id)
            if self._tela_serve_manager is not None:
                self._tela_serve_manager.task_finished()

    async def _execute_claimed(
        self,
        claimed_run: StoredRun,
        cancel_event: asyncio.Event,
    ) -> StoredRun:
        claim_token = claimed_run.claim_token
        assert claim_token is not None

        snapshot = deepcopy(claimed_run.snapshot)
        workflow = snapshot.get("workflow") if isinstance(snapshot.get("workflow"), dict) else {}
        steps = workflow.get("steps") if isinstance(workflow.get("steps"), list) else []
        inputs_map = dict((claimed_run.submission.get("inputValues") or {}))
        root_scene_id = str(claimed_run.scene_id or workflow.get("sceneId") or "").strip()
        root_call_stack: tuple[str, ...] = (root_scene_id,) if root_scene_id else ()
        step_states: dict[str, dict[str, Any]] = dict(snapshot.get("stepStates") or {})
        reused_step_ids = set(str(x) for x in (snapshot.get("reusedStepIds") or []))
        resolved_reviews = dict(snapshot.get("resolvedReviews") or {})
        # Steps promoted by a stepId fallback run regardless of their normal startCondition.
        fallback_targets: set[str] = set(str(x) for x in (snapshot.get("fallbackTargets") or []))
        item_fallback_targets: set[tuple[str, int]] = {
            (str(pair[0]), int(pair[1]))
            for pair in (snapshot.get("itemFallbackTargets") or [])
            if isinstance(pair, (list, tuple)) and len(pair) == 2
        }
        scope_steps: dict[str, set[str]] = {}
        for st_def in steps:
            if not isinstance(st_def, dict) or not st_def.get("id"):
                continue
            ex = st_def.get("execution") if isinstance(st_def.get("execution"), dict) else {}
            sc = ex.get("itemScope")
            if isinstance(sc, str) and sc.strip():
                scope_steps.setdefault(sc.strip(), set()).add(str(st_def["id"]))
        item_step_outputs: dict[str, dict[int, dict[str, Any]]] = {}
        for prev_sid, prev_st in step_states.items():
            if not isinstance(prev_st, dict) or not isinstance(prev_st.get("items"), list):
                continue
            per_item: dict[int, dict[str, Any]] = {}
            for it in prev_st["items"]:
                if isinstance(it, dict) and "index" in it:
                    per_item[int(it["index"])] = dict(it.get("outputs") or {})
            if per_item:
                item_step_outputs[prev_sid] = per_item

        # Run timing: startedAt is written once on the first claim and preserved across
        # review pauses/resumes; duration is measured with a monotonic clock.
        started_dt = datetime.now(timezone.utc)
        snapshot["startedAt"] = str(snapshot.get("startedAt") or _iso(started_dt))
        start_monotonic = time.monotonic()

        step_outputs: dict[str, dict[str, Any]] = {
            sid: dict(st.get("outputs") or {}) for sid, st in step_states.items() if st.get("status") == "completed"
        }
        charged_units = int(snapshot.get("chargedUnits") or 0)
        total_output_count = 0
        step_indices = {
            str(step["id"]): idx for idx, step in enumerate(steps) if isinstance(step, dict) and step.get("id")
        }

        def stamp_finished() -> None:
            finished_dt = datetime.now(timezone.utc)
            snapshot["finishedAt"] = _iso(finished_dt)
            snapshot["durationMs"] = max(0, int((time.monotonic() - start_monotonic) * 1000))

        # Step/item timing is persisted through save_progress (the only owned progress
        # write). A step starts only once the scheduler permit is actually held, so
        # queue wait time never leaks into its duration. Timing state is local until
        # the callback fires; interrupted steps are re-timed from a fresh monotonic
        # start instead of inheriting an older attempt's startedAt.
        step_timers: dict[str, float] = {}
        item_timers: dict[tuple[str, int], float] = {}
        active_item_slots: dict[str, dict[int, dict[str, Any]]] = {}
        timing_lock = asyncio.Lock()

        def clear_timing(state: dict[str, Any]) -> dict[str, Any]:
            cleared = dict(state)
            for key in ("startedAt", "finishedAt", "durationMs"):
                cleared.pop(key, None)
            return cleared

        def stamp_start(state: dict[str, Any]) -> tuple[str, float]:
            monotonic = time.monotonic()
            started_at = _iso(datetime.now(timezone.utc))
            state["startedAt"] = started_at
            state.pop("finishedAt", None)
            state.pop("durationMs", None)
            return started_at, monotonic

        def stamp_finish(state: dict[str, Any], monotonic: float) -> None:
            if "finishedAt" in state and "durationMs" in state:
                return
            state["finishedAt"] = _iso(datetime.now(timezone.utc))
            state["durationMs"] = max(0, int((time.monotonic() - monotonic) * 1000))

        def ordered_items(slots: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
            return [slots[index] for index in sorted(slots)]

        async def persist_step(
            sid: str,
            *,
            step_status: str,
            event_type: str,
            event_payload: dict[str, Any],
        ) -> None:
            # Caller must hold timing_lock so the persisted snapshot is a coherent
            # view of the step/item timers at this point in the execution.
            snapshot["stepStates"] = step_states
            await self._store.save_progress(
                claimed_run.run_id,
                claim_token,
                step_id=sid,
                step_index=step_indices.get(sid, 0),
                step_status=step_status,
                step_snapshot=deepcopy(step_states.get(sid) or {}),
                run_snapshot=deepcopy(snapshot),
                event_type=event_type,
                event_payload=deepcopy(event_payload),
            )

        async def start_timers(
            sid: str,
            *,
            item_slots: dict[int, dict[str, Any]] | None = None,
            item_index: int | None = None,
        ) -> None:
            async with timing_lock:
                if sid not in step_timers:
                    state = dict(step_states.get(sid) or {"stepId": sid})
                    state["status"] = "running"
                    started_at, monotonic = stamp_start(state)
                    step_states[sid] = state
                    step_timers[sid] = monotonic
                    await persist_step(
                        sid,
                        step_status="running",
                        event_type="step.started",
                        event_payload={"stepId": sid, "startedAt": started_at},
                    )
                if item_slots is not None and item_index is not None and (sid, item_index) not in item_timers:
                    item = dict(item_slots.get(item_index) or {"index": item_index})
                    item["status"] = "running"
                    started_at, monotonic = stamp_start(item)
                    item_slots[item_index] = item
                    item_timers[(sid, item_index)] = monotonic
                    active_item_slots[sid] = item_slots
                    step_states[sid]["items"] = ordered_items(item_slots)
                    await persist_step(
                        sid,
                        step_status="running",
                        event_type="step.item.started",
                        event_payload={"stepId": sid, "itemIndex": item_index, "startedAt": started_at},
                    )

        def freeze_timers(sid: str) -> None:
            state = step_states.get(sid)
            if state is not None and sid in step_timers:
                stamp_finish(state, step_timers[sid])
            slots = active_item_slots.get(sid) or {}
            for item_index in sorted(slots):
                key = (sid, item_index)
                if key in item_timers:
                    stamp_finish(slots[item_index], item_timers[key])
            if slots:
                step_states.setdefault(sid, {"stepId": sid})["items"] = ordered_items(slots)

        def close_interrupted_step(sid: str, status: str) -> None:
            step_states[sid]["status"] = status
            for item in active_item_slots.get(sid, {}).values():
                if item["status"] == "running":
                    item["status"] = status
            freeze_timers(sid)

        async def persist_final(
            sid: str,
            *,
            step_status: str,
            event_type: str,
            event_payload: dict[str, Any],
        ) -> None:
            async with timing_lock:
                freeze_timers(sid)
                snapshot["chargedUnits"] = charged_units
                await persist_step(
                    sid,
                    step_status=step_status,
                    event_type=event_type,
                    event_payload=event_payload,
                )

        try:
            for idx, step in enumerate(steps):
                if not isinstance(step, dict) or not step.get("id"):
                    continue
                sid = str(step["id"])

                if await self._is_cancelled(claimed_run.run_id, cancel_event):
                    snapshot["stepStates"] = step_states
                    snapshot["chargedUnits"] = charged_units
                    stamp_finished()
                    return await self._store.finalize_run(
                        claimed_run.run_id,
                        claim_token,
                        status="cancelled",
                        actual_charged_credits=charged_units,
                        output_count=total_output_count,
                        run_snapshot=snapshot,
                    )

                existing_state = step_states.get(sid) or {}
                if existing_state.get("status") == "completed":
                    step_outputs[sid] = dict(existing_state.get("outputs") or {})
                    total_output_count += len(step_outputs[sid])
                    continue

                if existing_state.get("status") == "failed" and existing_state.get("fallbackStepId"):
                    # Already failed into a fallback before an interruption: don't re-run this step.
                    step_outputs[sid] = {}
                    fallback_targets.add(str(existing_state["fallbackStepId"]))
                    continue

                if sid in reused_step_ids and existing_state.get("outputs") is not None:
                    # Reused step from rerunPlanner — billable=False (never re-charged)
                    step_outputs[sid] = dict(existing_state.get("outputs") or {})
                    step_states[sid] = {**existing_state, "status": "completed", "reused": True}
                    total_output_count += len(step_outputs[sid])
                    continue

                # Human-in-the-loop review pause step
                if step.get("kind") == "review" or step.get("review") is True:
                    rev_id = str(step.get("reviewId") or f"rev:{sid}")
                    approval = resolved_reviews.get(rev_id)
                    if approval and approval.get("decision") == "approve":
                        approved_outs = dict(approval.get("overrides") or {"approved": True})
                        step_outputs[sid] = approved_outs
                        step_states[sid] = clear_timing({"stepId": sid, "status": "completed", "outputs": approved_outs})
                        snapshot["stepStates"] = step_states
                        await self._store.save_progress(
                            claimed_run.run_id,
                            claim_token,
                            step_id=sid,
                            step_index=idx,
                            step_status="completed",
                            step_snapshot=step_states[sid],
                            run_snapshot=snapshot,
                            event_type="step.completed",
                            event_payload={"stepId": sid, "outputs": approved_outs},
                        )
                        continue
                    step_states[sid] = clear_timing({"stepId": sid, "status": "waiting", "reviewId": rev_id})
                    snapshot["stepStates"] = step_states
                    snapshot["chargedUnits"] = charged_units
                    log("info", "run.review.waiting", stepId=sid, reviewId=rev_id, stepIndex=idx)
                    return await self._store.enter_waiting(
                        claimed_run.run_id,
                        claim_token,
                        review_id=rev_id,
                        step_id=sid,
                        step_index=idx,
                        step_snapshot=step_states[sid],
                        run_snapshot=snapshot,
                    )

                exec_cfg = step.get("execution") if isinstance(step.get("execution"), dict) else {}
                item_scope = str(exec_cfg.get("itemScope") or "").strip() if exec_cfg.get("mode") == "for_each" else ""
                if not item_scope and sid not in fallback_targets and not _evaluate_condition(step.get("startCondition"), inputs_map, step_outputs, None, None):
                    log("info", "step.skipped", stepId=sid, stepIndex=idx, reason="startCondition")
                    step_states[sid] = clear_timing({"stepId": sid, "status": "skipped", "outputs": {}})
                    step_outputs[sid] = {}
                    snapshot["stepStates"] = step_states
                    await self._store.save_progress(
                        claimed_run.run_id,
                        claim_token,
                        step_id=sid,
                        step_index=idx,
                        step_status="skipped",
                        step_snapshot=step_states[sid],
                        run_snapshot=snapshot,
                        event_type="step.skipped",
                        event_payload={"stepId": sid},
                    )
                    continue
                unit_cost = max(0, int(step.get("unitCredits") or 0))
                log(
                    "info",
                    "step.started",
                    stepId=sid,
                    stepIndex=idx,
                    capability=step_capability_id(step),
                    mode=str(exec_cfg.get("mode") or "single"),
                    unitCredits=unit_cost,
                )
                # A new execution attempt discards any start/finish previously persisted
                # for an interrupted step. Reused steps/items were skipped above and keep
                # their original timings.
                step_states[sid] = clear_timing(step_states.get(sid) or {"stepId": sid})
                if exec_cfg.get("mode") == "for_each":
                    raw_items = _resolve_ref(exec_cfg.get("sourceRef"), inputs_map, step_outputs, None, None)
                    items_list = list(raw_items) if isinstance(raw_items, list) else []
                    carry_cfg = exec_cfg.get("carry") if isinstance(exec_cfg.get("carry"), dict) else None
                    carry_val = (
                        _resolve_ref(carry_cfg.get("initialSourceRef"), inputs_map, step_outputs, None, None)
                        if carry_cfg
                        else None
                    )
                    prior_items = list(existing_state.get("items") or [])
                    prior_by_idx = {int(it["index"]): it for it in prior_items if isinstance(it, dict) and "index" in it}
                    item_results: list[dict[str, Any]] = []
                    concurrency = max(1, int(exec_cfg.get("itemConcurrency") or 1))
                    if carry_cfg is not None:
                        concurrency = 1  # Sequential carry propagation preserves deterministic ordering
                    log(
                        "info",
                        "step.items_resolved",
                        stepId=sid,
                        itemCount=len(items_list),
                        concurrency=concurrency,
                        carry=carry_cfg is not None,
                    )
                    # Completed items from an interrupted run are reused verbatim,
                    # including their original timing; only fresh attempts get timers.
                    item_slots: dict[int, dict[str, Any]] = {}
                    for prior in prior_items:
                        if not isinstance(prior, dict) or "index" not in prior:
                            continue
                        prior_index = int(prior["index"])
                        if 0 <= prior_index < len(items_list) and prior.get("status") == "completed":
                            item_slots[prior_index] = deepcopy(prior)
                    active_item_slots[sid] = item_slots
                    step_states[sid]["items"] = ordered_items(item_slots)

                    async def finish_item(item_idx: int, result: dict[str, Any]) -> dict[str, Any]:
                        nonlocal charged_units
                        async with timing_lock:
                            key = (sid, item_idx)
                            if key in item_timers:
                                result["startedAt"] = item_slots[item_idx]["startedAt"]
                                stamp_finish(result, item_timers[key])
                            if result.get("charged"):
                                charged_units += unit_cost
                                snapshot["chargedUnits"] = charged_units
                            item_slots[item_idx] = result
                            step_states[sid]["items"] = ordered_items(item_slots)
                            status = str(result.get("status") or "completed")
                            event_type = {
                                "completed": "step.item.completed",
                                "failed": "step.item.failed",
                                "cancelled": "step.item.cancelled",
                                "skipped": "step.item.skipped",
                            }.get(status, "step.item.completed")
                            payload: dict[str, Any] = {"stepId": sid, "itemIndex": item_idx, "status": status}
                            if "durationMs" in result:
                                payload["durationMs"] = result["durationMs"]
                            await persist_step(
                                sid,
                                step_status="running",
                                event_type=event_type,
                                event_payload=payload,
                            )
                        return result

                    async def run_one(item_idx: int, item_val: Any, cur_carry: Any) -> dict[str, Any]:
                        prev_item = prior_by_idx.get(item_idx)
                        if prev_item and prev_item.get("status") == "completed":
                            return deepcopy(prev_item)
                        if await self._is_cancelled(claimed_run.run_id, cancel_event):
                            return await finish_item(
                                item_idx, {"index": item_idx, "status": "cancelled", "outputs": {}}
                            )
                        if prev_item and (prev_item.get("status") == "skipped" or prev_item.get("fallbackStepId")):
                            if prev_item.get("fallbackStepId"):
                                item_fallback_targets.add((str(prev_item["fallbackStepId"]), item_idx))
                            return deepcopy(prev_item)
                        local_step_outputs = step_outputs
                        if item_scope:
                            local_step_outputs = dict(step_outputs)
                            for peer_sid in scope_steps.get(item_scope, ()):
                                if peer_sid in item_step_outputs:
                                    local_step_outputs[peer_sid] = item_step_outputs[peer_sid].get(item_idx, {})
                            if (sid, item_idx) not in item_fallback_targets and not _evaluate_condition(
                                step.get("startCondition"), inputs_map, local_step_outputs, cur_carry, item_val
                            ):
                                return await finish_item(item_idx, {"index": item_idx, "status": "skipped", "outputs": {}})
                        r_in = {
                            inp["key"]: _resolve_input_entry(inp, inputs_map, local_step_outputs, cur_carry, item_val)
                            for inp in (step.get("inputs") or [])
                            if isinstance(inp, dict) and inp.get("key")
                        }
                        r_in.setdefault("item", deepcopy(item_val))
                        if cur_carry is not None:
                            r_in.setdefault("carry", deepcopy(cur_carry))

                        async def on_item_running() -> None:
                            await start_timers(sid, item_slots=item_slots, item_index=item_idx)

                        out = await self._invoke_step_item(
                            run=claimed_run,
                            step=step,
                            item_key=f"item:{item_idx}",
                            resolved_inputs=r_in,
                            cancel_event=cancel_event,
                            step_outputs=local_step_outputs,
                            on_running=on_item_running,
                            call_stack=root_call_stack,
                        )
                        if out.status != "completed":
                            fb_target: str | None = None
                            if item_scope and not cancel_event.is_set():
                                candidate = _match_step_fallback(step, out, inputs_map, local_step_outputs)
                                if candidate and candidate in step_indices and step_indices[candidate] > idx:
                                    fb_target = candidate
                            if fb_target is not None:
                                item_fallback_targets.add((fb_target, item_idx))
                                snapshot["itemFallbackTargets"] = sorted([list(p) for p in item_fallback_targets])
                                log(
                                    "warn",
                                    "step.item.fallback",
                                    stepId=str(step["id"]),
                                    itemIndex=item_idx,
                                    errorCode=out.error_code,
                                    fallbackStepId=fb_target,
                                )
                                return await finish_item(item_idx, {
                                    "index": item_idx,
                                    "status": "failed",
                                    "fallbackStepId": fb_target,
                                    "errorCode": out.error_code,
                                    "errorMessage": out.error_message,
                                    "outputs": {},
                                })
                            log(
                                "warn" if out.status == "submitted" else "error",
                                "step.item.failed",
                                stepId=str(step["id"]),
                                itemIndex=item_idx,
                                itemKey=f"item:{item_idx}",
                                status=out.status,
                                errorCode=out.error_code,
                                # Scrubbed, clipped summary: without it the page can only
                                # show a code, and "why" is the whole point of the row.
                                errorSummary=f"步骤执行失败（{out.error_code or 'STEP_FAILED'}）",
                                outcomeUnknown=bool(out.outcome_unknown),
                            )
                            return await finish_item(item_idx, {
                                "index": item_idx,
                                "status": "cancelled" if cancel_event.is_set() else "failed",
                                "errorCode": out.error_code,
                                "errorMessage": out.error_message,
                                "outcomeUnknown": out.outcome_unknown,
                            })
                        return await finish_item(item_idx, {
                            "index": item_idx,
                            "status": "completed",
                            "outputs": out.outputs,
                            "charged": True,
                        })

                    if concurrency == 1:
                        for item_idx, item_val in enumerate(items_list):
                            res_it = await run_one(item_idx, item_val, carry_val)
                            item_results.append(res_it)
                            if res_it["status"] not in ("completed", "skipped") and not res_it.get("fallbackStepId"):
                                break
                            if carry_cfg is not None and res_it["status"] == "completed":
                                carry_key = str(carry_cfg.get("outputKey") or "carry")
                                carry_val = (res_it.get("outputs") or {}).get(carry_key, res_it.get("outputs"))
                    else:
                        sem = asyncio.Semaphore(concurrency)

                        async def bounded(i: int, v: Any) -> dict[str, Any]:
                            async with sem:
                                return await run_one(i, v, None)

                        tasks = [asyncio.create_task(bounded(i, value)) for i, value in enumerate(items_list)]
                        try:
                            item_results = list(await asyncio.gather(*tasks))
                        except (Exception, asyncio.CancelledError):
                            for task in tasks:
                                task.cancel()
                            await asyncio.gather(*tasks, return_exceptions=True)
                            raise

                    if item_scope:
                        item_step_outputs[sid] = {
                            int(it["index"]): dict(it.get("outputs") or {})
                            for it in item_results
                            if isinstance(it, dict) and "index" in it
                        }
                    failed_it = next(
                        (r for r in item_results if r["status"] not in ("completed", "skipped") and not r.get("fallbackStepId")),
                        None,
                    )
                    if failed_it is not None:
                        log(
                            "error",
                            "step.failed",
                            stepId=sid,
                            stepIndex=idx,
                            status=failed_it["status"],
                            errorCode=failed_it.get("errorCode") or "STEP_FAILED",
                            errorSummary=f"逐项执行失败（{failed_it.get('errorCode') or 'STEP_FAILED'}）",
                            itemIndex=failed_it.get("index"),
                            outcomeUnknown=bool(failed_it.get("outcomeUnknown")),
                        )
                        current = dict(step_states.get(sid) or {"stepId": sid})
                        current.update({"status": failed_it["status"], "items": ordered_items(item_slots)})
                        step_states[sid] = current
                        snapshot["stepStates"] = step_states
                        snapshot["chargedUnits"] = charged_units
                        term_status: Any = "cancelled" if (failed_it["status"] == "cancelled" or cancel_event.is_set()) else "failed"
                        term_event = "step.cancelled" if term_status == "cancelled" else "step.failed"
                        await persist_final(
                            sid,
                            step_status=str(failed_it["status"]),
                            event_type=term_event,
                            event_payload={
                                "stepId": sid,
                                "status": failed_it["status"],
                                "itemIndex": failed_it.get("index"),
                                "errorCode": failed_it.get("errorCode") or "STEP_FAILED",
                            },
                        )
                        stamp_finished()
                        return await self._store.finalize_run(
                            claimed_run.run_id,
                            claim_token,
                            status=term_status,
                            actual_charged_credits=charged_units,
                            output_count=total_output_count,
                            run_snapshot=snapshot,
                            error_payload={
                                "stepId": sid,
                                "code": failed_it.get("errorCode") or "STEP_FAILED",
                                "message": failed_it.get("errorMessage") or "步骤子项执行失败",
                                "outcomeUnknown": bool(failed_it.get("outcomeUnknown")),
                            },
                        )

                    all_skipped = bool(item_results) and all(it.get("status") == "skipped" for it in item_results)
                    if all_skipped:
                        step_outputs[sid] = {}
                        step_states[sid] = clear_timing({"stepId": sid, "status": "skipped", "outputs": {}, "items": ordered_items(item_slots)})
                        snapshot["stepStates"] = step_states
                        await self._store.save_progress(
                            claimed_run.run_id,
                            claim_token,
                            step_id=sid,
                            step_index=idx,
                            step_status="skipped",
                            step_snapshot=step_states[sid],
                            run_snapshot=snapshot,
                            event_type="step.skipped",
                            event_payload={"stepId": sid},
                        )
                        continue
                    agg_outs = {"items": [it.get("outputs") or {} for it in item_results]}
                    step_outputs[sid] = agg_outs
                    current = dict(step_states.get(sid) or {"stepId": sid})
                    current.update({"status": "completed", "outputs": agg_outs, "items": ordered_items(item_slots)})
                    step_states[sid] = current
                else:
                    r_in = {
                        inp["key"]: _resolve_input_entry(inp, inputs_map, step_outputs, None, None)
                        for inp in (step.get("inputs") or [])
                        if isinstance(inp, dict) and inp.get("key")
                    }

                    async def on_step_running() -> None:
                        await start_timers(sid)

                    out = await self._invoke_step_item(
                        run=claimed_run,
                        step=step,
                        item_key="single",
                        resolved_inputs=r_in,
                        cancel_event=cancel_event,
                        step_outputs=step_outputs,
                        on_running=on_step_running,
                        call_stack=root_call_stack,
                    )
                    if out.status != "completed":
                        log(
                            "error",
                            "step.failed",
                            stepId=sid,
                            stepIndex=idx,
                            status=out.status,
                            errorCode=out.error_code or "STEP_FAILED",
                            errorSummary=f"步骤执行失败（{out.error_code or 'STEP_FAILED'}）",
                            outcomeUnknown=bool(out.outcome_unknown),
                        )
                        fb_target = None
                        if not out.outcome_unknown and not cancel_event.is_set():
                            candidate = _match_step_fallback(step, out, inputs_map, step_outputs)
                            if candidate is not None and any(
                                isinstance(later, dict) and str(later.get("id")) == candidate
                                for later in steps[idx + 1:]
                            ):
                                fb_target = candidate
                        if fb_target is not None:
                            # Keep this step failed with empty outputs, then let the later target run in order.
                            current = dict(step_states.get(sid) or {"stepId": sid})
                            current.update({
                                "status": "failed",
                                "fallbackStepId": fb_target,
                                "outputs": {},
                                "outcomeUnknown": False,
                            })
                            step_states[sid] = current
                            step_outputs[sid] = {}
                            fallback_targets.add(fb_target)
                            snapshot["stepStates"] = step_states
                            snapshot["fallbackTargets"] = sorted(fallback_targets)
                            await persist_final(
                                sid,
                                step_status="failed",
                                event_type="step.failed",
                                event_payload={
                                    "stepId": sid,
                                    "fallbackStepId": fb_target,
                                    "code": out.error_code or "STEP_FAILED",
                                    "message": out.error_message or "步骤执行失败",
                                },
                            )
                            continue
                        current = dict(step_states.get(sid) or {"stepId": sid})
                        term = "cancelled" if cancel_event.is_set() else "failed"
                        current.update({"status": term, "outcomeUnknown": out.outcome_unknown})
                        step_states[sid] = current
                        snapshot["stepStates"] = step_states
                        await persist_final(
                            sid,
                            step_status=term,
                            event_type="step.cancelled" if term == "cancelled" else "step.failed",
                            event_payload={
                                "stepId": sid,
                                "code": out.error_code or "STEP_FAILED",
                                "message": out.error_message or "步骤执行失败",
                                "outcomeUnknown": out.outcome_unknown,
                            },
                        )
                        stamp_finished()
                        return await self._store.finalize_run(
                            claimed_run.run_id,
                            claim_token,
                            status=term,  # type: ignore[arg-type]
                            actual_charged_credits=charged_units,
                            output_count=total_output_count,
                            run_snapshot=snapshot,
                            error_payload={
                                "stepId": sid,
                                "code": out.error_code or "STEP_FAILED",
                                "message": out.error_message or "步骤执行失败",
                                "outcomeUnknown": out.outcome_unknown,
                            },
                        )
                    charged_units += unit_cost
                    step_outputs[sid] = deepcopy(out.outputs)
                    current = dict(step_states.get(sid) or {"stepId": sid})
                    current.update({"status": "completed", "outputs": deepcopy(out.outputs)})
                    step_states[sid] = current

                total_output_count += len(step_outputs[sid])
                snapshot["stepStates"] = step_states
                snapshot["chargedUnits"] = charged_units
                log(
                    "info",
                    "step.completed",
                    stepId=sid,
                    stepIndex=idx,
                    outputKeys=len(step_outputs[sid]),
                    chargedUnits=unit_cost,
                )
                await persist_final(
                    sid,
                    step_status="completed",
                    event_type="step.completed",
                    event_payload={"stepId": sid, "outputs": step_outputs[sid]},
                )

            snapshot["outputs"] = [
                {"key": step_id, "value": deepcopy(outputs)}
                for step_id, outputs in step_outputs.items()
            ]
            snapshot["chargedUnits"] = charged_units
            stamp_finished()
            return await self._store.finalize_run(
                claimed_run.run_id,
                claim_token,
                status="completed",
                actual_charged_credits=charged_units,
                output_count=total_output_count,
                run_snapshot=snapshot,
            )
        except asyncio.CancelledError:
            log("warn", "run.cancelled", chargedUnits=charged_units)
            async with timing_lock:
                open_sids = [s for s in step_timers if "finishedAt" not in (step_states.get(s) or {})]
                snapshot["chargedUnits"] = charged_units
                for open_sid in open_sids:
                    close_interrupted_step(open_sid, "cancelled")
                    try:
                        await persist_step(
                            open_sid,
                            step_status="cancelled",
                            event_type="step.cancelled",
                            event_payload={"stepId": open_sid, "code": "RUN_CANCELLED"},
                        )
                    except ApiError:
                        # A lost lease is reported by finalize_run below; cleanup must
                        # not mask the cancellation being unwound.
                        pass
            stamp_finished()
            return await self._store.finalize_run(
                claimed_run.run_id,
                claim_token,
                status="cancelled",
                actual_charged_credits=charged_units,
                output_count=total_output_count,
                run_snapshot=snapshot,
                error_payload={"code": "RUN_CANCELLED", "message": "运行已取消"},
            )
        except Exception as exc:
            log(
                "error",
                "run.failed",
                errorType=type(exc).__name__,
                code=getattr(exc, "code", None),
                chargedUnits=charged_units,
            )
            async with timing_lock:
                open_sids = [s for s in step_timers if "finishedAt" not in (step_states.get(s) or {})]
                snapshot["chargedUnits"] = charged_units
                for open_sid in open_sids:
                    close_interrupted_step(open_sid, "failed")
                    try:
                        await persist_step(
                            open_sid,
                            step_status="failed",
                            event_type="step.failed",
                            event_payload={"stepId": open_sid, "code": str(getattr(exc, "code", "EXECUTOR_ERROR"))},
                        )
                    except ApiError:
                        pass
            try:
                stamp_finished()
                return await self._store.finalize_run(
                    claimed_run.run_id,
                    claim_token,
                    status="failed",
                    actual_charged_credits=charged_units,
                    output_count=total_output_count,
                    run_snapshot=snapshot,
                    error_payload={"code": str(getattr(exc, "code", "EXECUTOR_ERROR")), "message": str(exc)},
                )
            except Exception:
                raise exc
