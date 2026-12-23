"""Opt-in admission fence. PostgreSQL owns the phase; the host owns live work permits."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from backend.core.errors import ApiError


_Phase = Literal["open", "draining", "sealed"]


@dataclass(frozen=True, slots=True)
class _State:
    phase: _Phase
    epoch: int
    operation: UUID | None


@dataclass(frozen=True, slots=True, eq=False)
class _ParentPermit:
    run_id: str
    owner_id: str | None


def _unknown() -> ApiError:
    return ApiError(503, "ADMISSION_STATE_UNAVAILABLE", "无法确认接单状态，已阻止新任务")


def _closed() -> ApiError:
    return ApiError(503, "ADMISSION_DRAINING", "正在等已接任务完成，暂不接收新任务")


def _stale() -> ApiError:
    return ApiError(409, "ADMISSION_STATE_CHANGED", "接单状态已变化，请先重新核对")


class AdmissionGate:
    """A single stable host's fence, never constructed by the default launcher."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self._transition = asyncio.Lock()
        self._closing = False
        self._sealing = False
        self._uncertain = False
        self._preparations = 0
        self._claims = 0
        self._parents: dict[str, _ParentPermit] = {}

    async def _state(self, cursor: Any, lock: str = "") -> _State:
        try:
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
        except Exception:
            self._uncertain = True
            raise _unknown() from None
        return _State(phase, epoch, operation)

    def _counts(self) -> dict[str, int]:
        return {"preparations": self._preparations, "claims": self._claims, "parents": len(self._parents)}

    def _report(self, state: _State) -> dict[str, Any]:
        return {
            "phase": state.phase, "epoch": state.epoch,
            "operationId": str(state.operation) if state.operation is not None else None,
            "unconfirmed": self._uncertain, "inProcess": self._counts(),
        }

    async def status(self) -> dict[str, Any]:
        try:
            async with self.db.read_only_tx() as cursor:
                state = await self._state(cursor)
        except Exception:
            self._uncertain = True
            raise _unknown() from None
        return self._report(state)

    def _check_parent(self, permit: object, run_id: str | None, owner_id: str | None) -> None:
        if run_id is None or self._parents.get(run_id) is not permit or not isinstance(permit, _ParentPermit) or permit.owner_id != owner_id:
            raise ApiError(403, "ADMISSION_PARENT_REQUIRED", "该子任务没有正在执行的父任务许可")

    @asynccontextmanager
    async def preparation(
        self, *, parent: object | None = None, run_id: str | None = None, owner_id: str | None = None,
    ) -> AsyncIterator[None]:
        self._preparations += 1  # before the first await
        try:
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

    def release_parent(self, permit: object) -> None:
        if isinstance(permit, _ParentPermit) and self._parents.get(permit.run_id) is permit:
            del self._parents[permit.run_id]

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
        await cursor.execute(
            """
            SELECT 1 FROM code_package_runs
            WHERE package_run_id = %s AND owner_user_id IS NOT DISTINCT FROM %s
              AND status = 'running' FOR SHARE
            """,
            (package_run_id, owner_id),
        )
        if await cursor.fetchone() is None:
            raise ApiError(403, "ADMISSION_PARENT_REQUIRED", "父任务已结束或归属不符")

    async def allow_claim(self, cursor: Any) -> bool:
        if self._uncertain or self._sealing:
            return False
        return (await self._state(cursor, " FOR SHARE")).phase != "sealed"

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
            self._uncertain = True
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
                self._uncertain = True
                if not isinstance(exc, Exception):
                    raise
                raise _unknown() from None
            finally:
                self._closing = False
            return self._report(state)

    async def seal(
        self, operation: UUID, expected_epoch: int, *, workers: Callable[[], int],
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
                        )
                        """
                    )
                    blocked = await cur.fetchone()
                    active_workers = workers()
                    if (blocked is None or len(blocked) != 3 or any(type(x) is not bool for x in blocked)
                            or type(active_workers) is not int or active_workers < 0):
                        self._uncertain = True
                        raise _unknown()
                    if any(blocked) or any(self._counts().values()) or active_workers:
                        raise ApiError(409, "ADMISSION_NOT_DRAINED", "还有准备、执行、结算或待审核工作，暂不切换")
                    state = await self._store(cur, _State("sealed", state.epoch + 1, operation))
            except ApiError:
                raise
            except BaseException as exc:
                self._uncertain = True
                if not isinstance(exc, Exception):
                    raise
                raise _unknown() from None
            finally:
                self._sealing = False
            return self._report(state)

    async def reopen(self, operation: UUID, expected_epoch: int) -> dict[str, Any]:
        """Explicit recovery/abort against an observed matching epoch; no version changes here."""
        async with self._transition:
            try:
                async with self.db.write_tx() as cur:
                    state = await self._state(cur, " FOR UPDATE")
                    if state.phase == "open" or state.epoch != expected_epoch or state.operation != operation:
                        raise _stale()
                    state = await self._store(cur, _State("open", state.epoch + 1, None))
            except ApiError:
                raise
            except BaseException as exc:
                self._uncertain = True
                if not isinstance(exc, Exception):
                    raise
                raise _unknown() from None
            self._uncertain = False  # only after exact acknowledgement of commit
            return self._report(state)
