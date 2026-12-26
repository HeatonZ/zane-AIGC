"""PostgreSQL owns the writer and admission phase; the host owns live work permits."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal
from uuid import UUID, uuid4

from backend.core.errors import ApiError
from backend.core.logging import log
from backend.domains.settings.repo import RELEASE_HOOK_SETTING_PREFIX


_Phase = Literal["open", "draining", "sealed"]
_OWNER_PROBE_INITIAL_SECONDS = 0.25
_OWNER_PROBE_MAX_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class _State:
    phase: _Phase
    epoch: int
    operation: UUID | None


@dataclass(frozen=True, slots=True, eq=False)
class _ParentPermit:
    run_id: str
    owner_id: str | None


@dataclass(frozen=True, slots=True)
class _ParentPause:
    child_run_id: str | None
    needs_reconciliation: bool = False
    reason: str = "admission_recovery_required"


class WriterProofRejected(RuntimeError):
    """The exact original writer or compatible durable database state is absent."""


class _UnconfirmedAdmission(ApiError):
    """This specific gate stopped work before enqueue/cost reservation."""


def _unknown() -> ApiError:
    return _UnconfirmedAdmission(503, "ADMISSION_STATE_UNAVAILABLE", "无法确认接单状态，已阻止新任务")


def _closed() -> ApiError:
    return ApiError(503, "ADMISSION_DRAINING", "正在等已接任务完成，暂不接收新任务")


def _stale() -> ApiError:
    return ApiError(409, "ADMISSION_STATE_CHANGED", "接单状态已变化，请先重新核对")


class _RecoveryHold(BaseException):
    """A trusted callback cannot proceed; this is not a task failure."""


def format_drain_blockers(report: dict[str, Any]) -> str:
    """Summarize non-zero drain blockers from an admission status report."""
    parts: list[str] = []
    for section in ("work", "inProcess", "traffic"):
        mapping = report.get(section)
        if not isinstance(mapping, dict):
            continue
        for key, value in mapping.items():
            if type(value) is int and value > 0:
                parts.append(f"{section}.{key}={value}")
    return ", ".join(parts) if parts else "unknown"


class AdmissionGate:
    """A stable host's fence; production use requires the launcher's writer proof."""

    def __init__(
        self,
        db: Any,
        *,
        max_gate_wait: float = 60.0,
        production_writer: Any = None,
        pause_enabled: bool = True,
        allow_release_switch: bool = False,
    ) -> None:
        if production_writer is not None and production_writer.db is not db:
            raise ValueError("writer and admission gate must share the runtime database")
        if allow_release_switch and not pause_enabled:
            raise ValueError("release switch requires pause_enabled=True")
        self.db = db
        self.production_writer = production_writer
        self.pause_enabled = pause_enabled
        self.allow_release_switch = allow_release_switch
        self._transition = asyncio.Lock()
        self._closing = False
        self._sealing = False
        if not 0 < max_gate_wait <= 300:
            raise ValueError("invalid gate wait budget")
        self._max_gate_wait = max_gate_wait
        # Managed boot must be explicitly acknowledged. Ownership-only boot has
        # already checked a live writer and an unenrolled database.
        self._uncertain = production_writer is not None and pause_enabled
        self._uncertainty_revision = 0
        self._owner_probe_retry = False
        self._owner_probe_running = False
        self._owner_probe_after = 0.0
        self._owner_probe_delay = _OWNER_PROBE_INITIAL_SECONDS
        self._recovered = asyncio.Event()
        if not self._uncertain:
            self._recovered.set()
        self._parent_waits: dict[_ParentPermit, _ParentPause] = {}
        self._preparations = 0
        self._claims = 0
        self._parents: dict[str, _ParentPermit] = {}

    def _mark_uncertain(self, *, owner_read_retry: bool = False) -> None:
        if (owner_read_retry and self.production_writer is not None and not self.pause_enabled
                and (not self._uncertain or self._owner_probe_retry)):
            if not self._uncertain:
                self._owner_probe_after = monotonic() + self._owner_probe_delay
            self._owner_probe_retry = True
        else:
            # Do not relabel a confirmed loss or ambiguous write as a transient read failure.
            self._owner_probe_retry = False
        self._uncertain = True
        self._uncertainty_revision += 1
        self._recovered.clear()

    def _confirm_recovery(self) -> None:
        self._uncertain = False
        self._owner_probe_retry = False
        self._owner_probe_delay = _OWNER_PROBE_INITIAL_SECONDS
        self._recovered.set()

    def _mark_read_uncertain(self, exc: Exception) -> None:
        self._mark_uncertain(owner_read_retry=not isinstance(exc, WriterProofRejected))

    async def recheck_ownership(self) -> None:
        """Only resolve an ordinary read failure by re-proving the same lease."""
        if (not self._owner_probe_retry or self._owner_probe_running
                or monotonic() < self._owner_probe_after):
            return
        self._owner_probe_running = True
        observed = self._uncertainty_revision
        try:
            async with self.db.read_only_tx() as cursor:
                # The exact original PID/start and database state must still match.
                # Never acquire a lease here.
                await self.production_writer.prove_unenrolled(cursor, read_only=True)
        except Exception as exc:
            self._mark_read_uncertain(exc)
            self._owner_probe_delay = min(self._owner_probe_delay * 2, _OWNER_PROBE_MAX_SECONDS)
            self._owner_probe_after = monotonic() + self._owner_probe_delay
        else:
            if observed == self._uncertainty_revision and self._owner_probe_retry:
                self._confirm_recovery()
                log("info", "admission.original_writer_reconfirmed")
        finally:
            self._owner_probe_running = False

    @property
    def uncertain(self) -> bool:
        return self._uncertain

    async def _state(self, cursor: Any, lock: str = "") -> _State:
        try:
            if self.production_writer is not None and not self.pause_enabled:
                await self.production_writer.prove_unenrolled(cursor, read_only=not lock)
                return _State("open", 0, None)
            # Only fixed internal callers supply the lock mode.
            await cursor.execute(
                "SELECT phase, epoch, operation_id FROM release_work_admission WHERE singleton" + lock
            )
            row = await cursor.fetchone()
            phase, epoch, operation = row
            if phase not in ("open", "draining", "sealed") or type(epoch) is not int or epoch < 0:
                raise ValueError("invalid row")
            operation = None if operation is None else UUID(str(operation))
            if (phase == "open") != (operation is None):
                raise ValueError("invalid operation")
            if self.production_writer is not None:
                await self.production_writer.prove(cursor)
        except Exception as exc:
            self._mark_read_uncertain(exc)
            raise _unknown() from None
        return _State(phase, epoch, operation)

    async def check_production_boot(self, cursor: Any, *, enabled: bool) -> _State:
        if self.production_writer is None:
            raise RuntimeError("a production writer is required")
        state = await self._state(cursor, " FOR UPDATE")
        if state.epoch == 0 and state.phase != "open":
            raise _unknown()
        if not enabled and state.epoch != 0:
            raise RuntimeError("this database is enrolled: retain the production pause-only launch flag")
        return state

    async def enroll_production(self) -> None:
        """Keep already-enrolled phases; enroll a verified first boot."""
        async with self.db.write_tx() as cursor:
            if not self.pause_enabled or self.production_writer is None:
                raise _unknown()
            await self.production_writer.lock_foundation(cursor, exclusive=True)
            state = await self.check_production_boot(cursor, enabled=True)
            if self.allow_release_switch:
                if state.epoch == 0:
                    await self._store(cursor, _State("open", 1, None))
                    self._confirm_recovery()
                elif state.phase == "open":
                    self._confirm_recovery()
                # When restarting mid-drain or sealed, keep uncertain=True and
                # refuse to reopen automatically until an operator confirms state.
                return
            if state.epoch == 0:
                # The epoch records enrollment. Omitting the flag cannot bypass it.
                await self._store(cursor, _State("draining", 1, uuid4()))



    async def require_release_writer(self) -> None:
        if self.production_writer is None:
            return
        await self.recheck_ownership()
        if self._uncertain:
            raise _unknown()
        # The legacy path remains available only while its exact writer is alive.
        report = await self.status()
        if report["unconfirmed"]:
            raise _unknown()


    def _counts(self) -> dict[str, int]:
        return {"preparations": self._preparations, "claims": self._claims, "parents": len(self._parents)}

    def recovery_status(self) -> dict[str, Any]:
        return {"waitingParents": len(self._parent_waits),
                "action": "/admission/confirm-observed" if self._uncertain else None}


    def _report(self, state: _State) -> dict[str, Any]:
        return {
            "phase": state.phase, "epoch": state.epoch,
            "operationId": str(state.operation) if state.operation is not None else None,
            "unconfirmed": self._uncertain, "inProcess": self._counts(),
            "recovery": self.recovery_status(),
        }

    @staticmethod
    def _checked_activity(activity: Callable[[], dict[str, int]]) -> dict[str, int]:
        counts = activity()
        if (set(counts) != {"activeRequests", "activeWorkers", "dispatcherTasks"}
                or any(type(n) is not int or n < 0 for n in counts.values())):
            raise RuntimeError("in-process drain evidence is unknown")
        return counts

    async def status(self, *, activity: Callable[[], dict[str, int]] | None = None) -> dict[str, Any]:
        try:
            async with self.db.read_only_tx() as cursor:
                state = await self._state(cursor)
                if activity is not None:
                    await cursor.execute(
                        """
                        SELECT
                            (SELECT count(*) FROM runs
                             WHERE status IS NULL OR status NOT IN ('completed','failed','cancelled','stale')),
                            (SELECT count(*) FROM runs WHERE status = 'waiting'),
                            (SELECT count(*) FROM code_package_runs
                             WHERE status IS NULL OR status NOT IN ('completed','failed')),
                            (SELECT count(*) FROM external_task_receipts
                             WHERE state IS NULL OR state NOT IN ('completed','failed')),
                            (SELECT count(*) FROM system_settings WHERE starts_with(setting_key, %s))
                        """,
                        (RELEASE_HOOK_SETTING_PREFIX,),
                    )
                    work = await cursor.fetchone()
                    if work is None or len(work) != 5 or any(type(n) is not int or n < 0 for n in work):
                        raise RuntimeError("database drain evidence is unknown")
            report = self._report(state)
            if activity is not None:
                report["work"] = dict(zip(("runs", "waitingRuns", "packages", "externalReceipts", "packageHooks"), work))
                report["traffic"] = self._checked_activity(activity)
            return report
        except _UnconfirmedAdmission:
            raise  # _state already classified the original error
        except Exception as exc:
            self._mark_read_uncertain(exc)
            raise _unknown() from None

    def _check_parent(self, permit: object, run_id: str | None, owner_id: str | None) -> None:
        if run_id is None or self._parents.get(run_id) is not permit or not isinstance(permit, _ParentPermit) or permit.owner_id != owner_id:
            raise ApiError(403, "ADMISSION_PARENT_REQUIRED", "该子任务没有正在执行的父任务许可")

    @asynccontextmanager
    async def preparation(
        self, *, parent: object | None = None, run_id: str | None = None, owner_id: str | None = None,
    ) -> AsyncIterator[None]:
        self._preparations += 1  # before the first await
        try:
            await self.recheck_ownership()
            if self._uncertain:
                raise _unknown()
            if parent is not None:
                self._check_parent(parent, run_id, owner_id)
            else:
                if self._closing or self._sealing:
                    raise _closed()
                state = await self.status()
                if state["unconfirmed"]:
                    raise _unknown()
                if state["phase"] != "open":
                    raise _closed()
            yield
        finally:
            self._preparations -= 1

    def register_parent(self, run_id: str, owner_id: str | None) -> object:
        # Only after the repository committed the parent and before scheduling its worker.
        if run_id in self._parents:
            raise RuntimeError("already registered package run")
        permit = _ParentPermit(run_id, owner_id)
        self._parents[run_id] = permit
        return permit

    @asynccontextmanager
    async def durable_hook(self) -> AsyncIterator[None]:
        """Preserve the original active hook even if its writer session is lost."""
        if self.production_writer is None:
            yield
            return
        receipt = RELEASE_HOOK_SETTING_PREFIX + uuid4().hex
        try:
            async with self.db.write_tx() as cursor:
                await self.require_submission(cursor)
                await cursor.execute(
                    "INSERT INTO system_settings (setting_key,value_jsonb) VALUES (%s, '{}'::jsonb)",
                    (receipt,),
                )
        except ApiError:
            raise
        except BaseException as exc:
            self._mark_uncertain()  # The insert may have committed. Never launch the hook here.
            if not isinstance(exc, Exception):
                raise
            raise _unknown() from None
        # Do not clear on a cancelled or unacknowledged worker. Another launcher
        # can seal only after the original terminal outcome has been confirmed.
        yield
        try:
            async with self.db.write_tx() as cursor:
                # This is finalizing earlier accepted work, not permitting a hook.
                # Clear only this callback's private receipt.
                await cursor.execute(
                    "DELETE FROM system_settings WHERE setting_key = %s RETURNING setting_key",
                    (receipt,),
                )
                if await cursor.fetchone() != (receipt,):
                    raise RuntimeError("hook receipt was not confirmed")
        except Exception as exc:
            self._mark_uncertain()
            # Preserve the confirmed hook response rather than telling clients to retry it.
            log("warn", "package.hook.admission_receipt_cleanup_unconfirmed", errorType=type(exc).__name__)

    def release_parent(self, permit: object) -> None:
        if isinstance(permit, _ParentPermit) and self._parents.get(permit.run_id) is permit:
            del self._parents[permit.run_id]
            self._parent_waits.pop(permit, None)

    def parent_wait(self, permit: object) -> dict[str, str | None] | None:
        if not isinstance(permit, _ParentPermit) or permit not in self._parent_waits:
            return None
        pause = self._parent_waits[permit]
        return {"reason": pause.reason, "childRunId": pause.child_run_id, "action": "reconcile_original_run"}

    def hold_parent(
        self, permit: object, *, child_run_id: str | None, reason: str = "admission_recovery_required",
    ) -> None:
        if not isinstance(permit, _ParentPermit) or self._parents.get(permit.run_id) is not permit:
            raise RuntimeError("missing parent admission")
        self._parent_waits[permit] = _ParentPause(child_run_id, needs_reconciliation=True, reason=reason)
        raise _RecoveryHold() from None

    def claimable_parents(self) -> list[str]:
        return [p.run_id for p in self._parents.values() if p not in self._parent_waits]

    def cancel_requestable_parent(self, run_id: str) -> bool:
        """True when a local generation still holds a live permit without a reconciliation hold."""
        permit = self._parents.get(run_id)
        if permit is None:
            return False
        pause = self._parent_waits.get(permit)
        return pause is None or not pause.needs_reconciliation

    def can_claim(self, protected_parent_id: str | None) -> bool:
        if self._uncertain or self._sealing:
            return False
        if protected_parent_id is None:
            return True
        parent = self._parents.get(protected_parent_id)
        return parent is not None and parent not in self._parent_waits

    def hold_required(self, exc: BaseException, permit: object, *, explicit_cancel: bool) -> bool:
        pause = self._parent_waits.get(permit) if isinstance(permit, _ParentPermit) else None
        return pause is not None and (not explicit_cancel or pause.needs_reconciliation) and (
            isinstance(exc, (_RecoveryHold, asyncio.CancelledError))
            or getattr(exc, "code", None) in ("CODE_TIMEOUT", "PACKAGE_RUN_TIMEOUT")
        )

    async def wait_for_parent(
        self, permit: object, *, package_run_id: str, owner_id: str | None, child_run_id: str | None,
    ) -> None:
        self._check_parent(permit, package_run_id, owner_id)
        if not self._uncertain:
            return
        assert isinstance(permit, _ParentPermit)
        self._parent_waits[permit] = _ParentPause(child_run_id)
        try:
            async with asyncio.timeout(self._max_gate_wait):
                while self._uncertain:
                    await self._recovered.wait()
            self._check_parent(permit, package_run_id, owner_id)
        except TimeoutError:
            self.hold_parent(permit, child_run_id=child_run_id)
        else:
            self._parent_waits.pop(permit, None)

    def allows_waiting_after_rejection(self, exc: ApiError) -> bool:
        # Only this gate refuses before child enqueue; do not retry a driver/commit error.
        return isinstance(exc, _UnconfirmedAdmission)

    @contextmanager
    def claiming(self) -> Iterator[bool]:
        if self._sealing or self._uncertain:
            yield False
            return
        self._claims += 1
        try:
            yield True
        finally:
            self._claims -= 1

    async def require_submission(
        self, cursor: Any, *, parent: object | None = None,
        package_run_id: str | None = None, owner_id: str | None = None,
    ) -> None:
        # This lock conflicts with the phase UPDATE and lasts through reservation and enqueue.
        state = await self._state(cursor, " FOR SHARE")
        if self._uncertain:
            raise _unknown()
        if parent is None:
            if state.phase != "open" or self._closing or self._sealing:
                raise _closed()
            return
        self._check_parent(parent, package_run_id, owner_id)
        if state.phase == "sealed":
            raise _closed()
        try:
            await cursor.execute(
                """
                SELECT 1 FROM code_package_runs
                WHERE package_run_id = %s AND owner_user_id IS NOT DISTINCT FROM %s
                  AND status = 'running' FOR SHARE
                """,
                (package_run_id, owner_id),
            )
            persisted_parent = await cursor.fetchone()
        except Exception as exc:
            self._mark_read_uncertain(exc)
            raise _unknown() from None
        if self._uncertain:
            raise _unknown()
        if persisted_parent is None:
            raise ApiError(403, "ADMISSION_PARENT_REQUIRED", "父任务已结束或归属不符")

    async def allow_claim(self, cursor: Any) -> bool:
        if self._uncertain or self._sealing:
            return False
        state = await self._state(cursor, " FOR SHARE")
        return not (self._uncertain or self._sealing) and state.phase != "sealed"

    async def _store(self, cur: Any, state: _State) -> _State:
        try:
            await cur.execute(
                """
                UPDATE release_work_admission SET phase = %s, epoch = %s, operation_id = %s
                WHERE singleton RETURNING epoch
                """,
                (state.phase, state.epoch, state.operation),
            )
            if (await cur.fetchone())[0] != state.epoch:
                raise RuntimeError("update not acknowledged")
        except Exception:
            self._mark_uncertain()
            raise _unknown() from None
        return state

    async def begin(self, operation: UUID, expected_epoch: int) -> dict[str, Any]:
        async with self._transition:
            if self._uncertain:
                raise _unknown()
            self._closing = True
            try:
                async with self.db.write_tx() as cur:
                    state = await self._state(cur, " FOR UPDATE")
                    if state.phase != "open" or state.epoch != expected_epoch:
                        raise _stale()
                    state = await self._store(cur, _State("draining", state.epoch + 1, operation))
            except ApiError:
                raise
            except BaseException as exc:
                self._mark_uncertain()
                if not isinstance(exc, Exception):
                    raise
                raise _unknown() from None
            finally:
                self._closing = False
            return self._report(state)

    async def seal(
        self, operation: UUID, expected_epoch: int, *, workers: Callable[[], int],
        activity: Callable[[], dict[str, int]] | None = None,
    ) -> dict[str, Any]:
        async with self._transition:
            if self._uncertain:
                raise _unknown()
            self._sealing = True
            try:
                async with self.db.write_tx() as cur:
                    state = await self._state(cur, " FOR UPDATE")
                    if state.phase != "draining" or state.epoch != expected_epoch or state.operation != operation:
                        raise _stale()
                    await cur.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM runs WHERE status IS NULL
                            OR status NOT IN ('completed', 'failed', 'cancelled', 'stale')
                        ), EXISTS (
                            SELECT 1 FROM code_package_runs WHERE status IS NULL
                            OR status NOT IN ('completed', 'failed')
                        ), EXISTS (
                            SELECT 1 FROM external_task_receipts
                            WHERE state IS NULL OR state NOT IN ('completed', 'failed')
                        ), EXISTS (
                            SELECT 1 FROM system_settings WHERE starts_with(setting_key, %s)
                        )
                        """,
                        (RELEASE_HOOK_SETTING_PREFIX,),
                    )
                    blocked = await cur.fetchone()
                    active_workers = workers()
                    if self.production_writer is not None and activity is None:
                        raise RuntimeError("production seal requires host activity evidence")
                    active_traffic = bool(activity and any(self._checked_activity(activity).values()))
                    if (blocked is None or len(blocked) != 4 or any(type(x) is not bool for x in blocked)
                            or type(active_workers) is not int or active_workers < 0):
                        self._mark_uncertain()
                        raise _unknown()
                    if any(blocked) or any(self._counts().values()) or active_workers or active_traffic:
                        raise ApiError(409, "ADMISSION_NOT_DRAINED", "还有准备、执行、结算或待审核工作，暂不切换")
                    state = await self._store(cur, _State("sealed", state.epoch + 1, operation))
            except ApiError:
                raise
            except BaseException as exc:
                self._mark_uncertain()
                if not isinstance(exc, Exception):
                    raise
                raise _unknown() from None
            finally:
                self._sealing = False
            return self._report(state)

    async def reopen(self, operation: UUID, expected_epoch: int) -> dict[str, Any]:
        """Explicit recovery/abort against an observed matching epoch; no version changes here."""
        async with self._transition:
            if self._uncertain:
                raise _unknown()
            try:
                async with self.db.write_tx() as cur:
                    state = await self._state(cur, " FOR UPDATE")
                    if state.phase == "open" or state.epoch != expected_epoch or state.operation != operation:
                        raise _stale()
                    state = await self._store(cur, _State("open", state.epoch + 1, None))
            except ApiError:
                raise
            except BaseException as exc:
                self._mark_uncertain()
                if not isinstance(exc, Exception):
                    raise
                raise _unknown() from None
            return self._report(state)

    async def confirm_observed(
        self, *, epoch: int, phase: _Phase, operation: UUID | None,
        expected_source_sha: str, current_source_sha: Callable[[], str],
    ) -> dict[str, Any]:
        """Explicitly clear doubt while preserving the exact durable phase and epoch."""
        async with self._transition:
            uncertainty_revision = self._uncertainty_revision
            try:
                async with self.db.write_tx() as cur:
                    state = await self._state(cur, " FOR UPDATE")
                    if state != _State(phase, epoch, operation) or current_source_sha() != expected_source_sha:
                        raise _stale()
            except ApiError:
                raise
            except BaseException as exc:
                self._mark_uncertain()
                if not isinstance(exc, Exception):
                    raise
                raise _unknown() from None
            if self._uncertainty_revision != uncertainty_revision:
                raise _unknown()
            self._confirm_recovery()
            return self._report(state)