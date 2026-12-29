"""Stateless expression resolution, condition evaluation, fallback matching, and wire diffing for WorkflowExecutor."""
from __future__ import annotations

from copy import deepcopy

import logging
import re
from typing import Any

from backend.core.errors import ApiError

from .contracts import ExternalReceiptState, ProviderOutcome

MAX_FOR_EACH_CONCURRENCY = 32


def _parse_concurrency_int(raw: Any, *, allow_empty: bool = False) -> int | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None if allow_empty else 1
    if isinstance(raw, bool):
        raise ApiError(400, "INVALID_ITERATION_CONCURRENCY", "for_each 并发数必须为 1–32 的整数")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, float):
        if not raw.is_integer():
            raise ApiError(400, "INVALID_ITERATION_CONCURRENCY", "for_each 并发数必须为 1–32 的整数")
        val = int(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        try:
            parsed = float(text)
        except ValueError as exc:
            raise ApiError(400, "INVALID_ITERATION_CONCURRENCY", "for_each 并发数必须为 1–32 的整数") from exc
        if not parsed.is_integer():
            raise ApiError(400, "INVALID_ITERATION_CONCURRENCY", "for_each 并发数必须为 1–32 的整数")
        val = int(parsed)
    else:
        raise ApiError(400, "INVALID_ITERATION_CONCURRENCY", "for_each 并发数必须为 1–32 的整数")
    if val < 1 or val > MAX_FOR_EACH_CONCURRENCY:
        raise ApiError(400, "INVALID_ITERATION_CONCURRENCY", "for_each 并发数必须为 1–32 的整数")
    return val


def _resolve_for_each_concurrency(
    exec_cfg: dict[str, Any],
    inputs_map: dict[str, Any],
    step_outputs: dict[str, dict[str, Any]],
    *,
    item_count: int,
    has_carry: bool,
) -> int:
    """Resolve effective for_each concurrency across maxConcurrencyRef, maxConcurrency, and itemConcurrency."""
    if has_carry:
        return 1  # Sequential carry propagation preserves deterministic ordering
    ref = exec_cfg.get("maxConcurrencyRef")
    if isinstance(ref, str) and ref.strip():
        resolved = _resolve_ref(ref, inputs_map, step_outputs, None, None)
        parsed = _parse_concurrency_int(resolved, allow_empty=True)
        concurrency = MAX_FOR_EACH_CONCURRENCY if parsed is None else parsed
    elif exec_cfg.get("maxConcurrency") is not None:
        concurrency = _parse_concurrency_int(exec_cfg.get("maxConcurrency")) or 1
    elif exec_cfg.get("itemConcurrency") is not None:
        concurrency = max(1, min(MAX_FOR_EACH_CONCURRENCY, int(exec_cfg.get("itemConcurrency") or 1)))
    else:
        concurrency = 1
    if item_count > 0:
        return min(concurrency, item_count)
    return concurrency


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


