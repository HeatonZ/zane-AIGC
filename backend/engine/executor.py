"""Workflow execution orchestrator, delta-v1 wire diffing, external receipt guard, and review/cancel flow."""
from __future__ import annotations

import asyncio
import logging
import os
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

from .cancel import CancelRegistry


LEASE_RENEW_INTERVAL_SECONDS = 10.0
LEASE_RENEW_LEASE_SECONDS = 30


from .executor_eval import (
    _cancelled_wait_outcome,
    _coerce_condition_right,
    _compare_condition,
    _condition_is_empty,
    _evaluate_condition,
    _match_step_fallback,
    _resolve_for_each_concurrency,
    _resolve_input_entry,
    _resolve_ref,
    diff_run_wire,
)
from .executor_step import _WorkflowStepExecutionMixin


class WorkflowExecutor(_WorkflowStepExecutionMixin):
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
                step_states_final = finished.snapshot.get("stepStates") if isinstance(finished.snapshot, dict) else None
                skipped_count = (
                    sum(1 for st in step_states_final.values() if isinstance(st, dict) and st.get("status") == "skipped")
                    if isinstance(step_states_final, dict)
                    else 0
                )
                extra_fields: dict[str, Any] = {"skippedStepCount": skipped_count} if skipped_count > 0 else {}
                log(
                    "info" if finished.status == "completed" else "warn",
                    terminal_event,
                    status=str(finished.status),
                    settledCredits=finished.settled_credits,
                    outputCount=finished.output_count,
                    durationMs=round((time.monotonic() - started) * 1000, 1),
                    **extra_fields,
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
                    if os.environ.get("ZANE_LOG_SKIPPED_STEPS", "").strip().lower() in {"1", "true", "yes", "on"}:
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
                    concurrency = _resolve_for_each_concurrency(
                        exec_cfg,
                        inputs_map,
                        step_outputs,
                        item_count=len(items_list),
                        has_carry=carry_cfg is not None,
                    )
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

