"""Trusted create-only authorization descriptor and generic atomic ledger creation."""
from __future__ import annotations

import unittest

from backend.core.errors import ApiError
from backend.domains.packages.repo import MemoryPackageRepo

PACKAGE = "drama_studio"
OWNER = "card:sample-a"


class _ActiveCredit:
    async def active_package_for_code_id(self, code_id: str, now: str) -> str:
        return PACKAGE


def _audit(owner: str, action: str) -> dict[str, str]:
    return {"actorUserId": "operator", "targetOwnerId": owner, "episodeRef": "ref", "action": action}


def _descriptor(
    *,
    owner: str = OWNER,
    action: str = "create_series",
    target_key: str | None = None,
    index_key: str | None = None,
    index_revision: int = 0,
    guard_key: str | None = None,
    guard_revision: int | None = None,
    provenance_field: str = "createdByOperatorRun",
    package_id: str = PACKAGE,
) -> dict[str, object]:
    return {
        "version": 1,
        "packageId": package_id,
        "ownerId": owner,
        "action": action,
        "targetKey": target_key or f"{owner}/series_target",
        "indexKey": index_key or f"{owner}/episode-state",
        "indexRevision": index_revision,
        "guardKey": guard_key,
        "guardRevision": guard_revision,
        "provenanceField": provenance_field,
        "free": True,
    }


async def _setup_run(
    repo: MemoryPackageRepo,
    *,
    run_id: str,
    audit: dict[str, str],
    descriptor: dict[str, object] | None,
    input_action: str | None = None,
) -> None:
    snapshot: dict[str, object] = {
        "operatorAction": audit,
        "title": "fixture",
        "inputs": {"action": input_action or audit["action"]},
        "logs": [],
    }
    if descriptor is not None:
        snapshot["creationAuthorization"] = descriptor
    await repo.create_package_run(
        package_run_id=run_id,
        package_id=PACKAGE,
        owner_user_id=audit["targetOwnerId"],
        billable=False,
        max_reserved_credits=0,
        snapshot=snapshot,
    )


async def _commit(
    repo: MemoryPackageRepo,
    *,
    run_id: str,
    owner: str,
    action: str,
    target_key: str,
    index_key: str,
    index_revision: int = 0,
    guard_key: str | None = None,
    guard_revision: int | None = None,
    provenance_field: str = "createdByOperatorRun",
    completion_descriptor: dict[str, object] | None = None,
):
    run = await repo.get_package_run(run_id)
    completion = {
        "operatorAction": _audit(owner, action),
        "creationCommitted": {"targetKey": target_key, "runId": run_id},
        "creationAuthorization": (completion_descriptor if completion_descriptor is not None
                                   else run.snapshot.get("creationAuthorization")),
        "result": {"ok": True},
    }
    return await repo.create_private_ledger(
        PACKAGE,
        owner_id=owner,
        run_id=run_id,
        completion=completion,
        target_key=target_key,
        target_value={provenance_field: run_id, "value": 1},
        index_key=index_key,
        index_revision=index_revision,
        index_value={"schemaVersion": 3, "items": {target_key: 1}},
        guard_key=guard_key,
        guard_revision=guard_revision,
    )


class CreationAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.repo = MemoryPackageRepo(credit_repo=_ActiveCredit())

    async def test_drama_descriptor_commits_atomic_ledger(self) -> None:
        run_id, target, index = "run-drama", f"{OWNER}/series_a", f"{OWNER}/episode-state"
        audit = _audit(OWNER, "create_series")
        await _setup_run(self.repo, run_id=run_id, audit=audit,
                         descriptor=_descriptor(target_key=target, index_key=index))
        row = await _commit(self.repo, run_id=run_id, owner=OWNER, action="create_series",
                            target_key=target, index_key=index)
        self.assertEqual(row.status, "completed")
        saved_target = await self.repo.kv_get(PACKAGE, target)
        self.assertEqual(saved_target.value["createdByOperatorRun"], run_id)
        self.assertEqual((await self.repo.kv_get(PACKAGE, index)).revision, 1)

    async def test_descriptor_is_bound_to_audit_and_accepted_inputs(self) -> None:
        owner, run_id = OWNER, "run-binding"
        audit = _audit(owner, "create_series")
        descriptor = _descriptor(action="create_episode")
        with self.assertRaises(ApiError):
            await _setup_run(self.repo, run_id=run_id, audit=audit, descriptor=descriptor)
        with self.assertRaises(ApiError):
            await _setup_run(self.repo, run_id=run_id, audit=audit,
                             descriptor=_descriptor(), input_action="delete_series")
        self.assertIsNone(await self.repo.get_package_run(run_id))

    async def test_custom_business_descriptor_is_supported(self) -> None:
        owner, run_id = "card:board-owner", "run-board"
        target, index = f"{owner}/board_b", f"{owner}/board-state"
        audit = _audit(owner, "create_board")
        await _setup_run(
            self.repo, run_id=run_id, audit=audit,
            descriptor=_descriptor(owner=owner, action="create_board", target_key=target, index_key=index),
        )
        row = await _commit(self.repo, run_id=run_id, owner=owner, action="create_board",
                            target_key=target, index_key=index)
        self.assertEqual(row.status, "completed")
        self.assertEqual((await self.repo.kv_get(PACKAGE, target)).value["createdByOperatorRun"], run_id)
        self.assertEqual((await self.repo.kv_get(PACKAGE, index)).revision, 1)

    async def test_missing_descriptor_is_rejected_without_writes(self) -> None:
        run_id, target, index = "run-missing", f"{OWNER}/series_a", f"{OWNER}/episode-state"
        audit = _audit(OWNER, "create_series")
        await _setup_run(self.repo, run_id=run_id, audit=audit, descriptor=None)
        with self.assertRaises(ApiError) as ctx:
            await _commit(self.repo, run_id=run_id, owner=OWNER, action="create_series",
                          target_key=target, index_key=index)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIsNone(await self.repo.kv_get(PACKAGE, target))
        self.assertEqual((await self.repo.get_package_run(run_id)).status, "running")

    async def test_unknown_action_without_descriptor_is_rejected(self) -> None:
        run_id, target, index = "run-unknown", f"{OWNER}/series_a", f"{OWNER}/episode-state"
        audit = _audit(OWNER, "delete_series")
        await _setup_run(self.repo, run_id=run_id, audit=audit, descriptor=None)
        with self.assertRaises(ApiError) as ctx:
            await _commit(self.repo, run_id=run_id, owner=OWNER, action="delete_series",
                          target_key=target, index_key=index)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIsNone(await self.repo.kv_get(PACKAGE, target))

    async def test_malformed_or_unscoped_descriptor_rejected_at_run_acceptance(self) -> None:
        audit = _audit(OWNER, "create_series")
        cases = {
            "missing-version": {k: v for k, v in _descriptor().items() if k != "version"},
            "extra-field": {**_descriptor(), "allowedActions": ["create_series"]},
            "not-free": {**_descriptor(), "free": False},
            "foreign-owner": _descriptor(owner="card:other"),
            "unscoped-target": _descriptor(target_key="card:other/series_a"),
            "unscoped-index": _descriptor(index_key="card:other/episode-state"),
            "guard-without-revision": _descriptor(guard_key=f"{OWNER}/series_g"),
            "empty-provenance": _descriptor(provenance_field=""),
        }
        for name, descriptor in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(ApiError):
                    await _setup_run(self.repo, run_id=f"run-{name}", audit=audit, descriptor=descriptor)

    async def test_forged_descriptor_action_or_target_is_rejected_at_commit(self) -> None:
        audit = _audit(OWNER, "create_series")
        target, index = f"{OWNER}/series_a", f"{OWNER}/episode-state"
        for name, descriptor in {
            "wrong-target": _descriptor(target_key=f"{OWNER}/series_other", index_key=index),
            "wrong-index": _descriptor(target_key=target, index_key=f"{OWNER}/other-state"),
            "wrong-provenance": _descriptor(target_key=target, index_key=index, provenance_field="createdBy"),
        }.items():
            with self.subTest(name=name):
                run_id = f"run-{name}"
                await _setup_run(self.repo, run_id=run_id, audit=audit, descriptor=descriptor)
                with self.assertRaises(ApiError) as ctx:
                    await _commit(self.repo, run_id=run_id, owner=OWNER, action="create_series",
                                  target_key=target, index_key=index)
                self.assertEqual(ctx.exception.status_code, 409)
                self.assertIsNone(await self.repo.kv_get(PACKAGE, target))
                self.assertEqual((await self.repo.get_package_run(run_id)).status, "running")

    async def test_forged_completion_descriptor_is_rejected(self) -> None:
        run_id, target, index = "run-completion-forged", f"{OWNER}/series_a", f"{OWNER}/episode-state"
        audit = _audit(OWNER, "create_series")
        descriptor = _descriptor(target_key=target, index_key=index)
        await _setup_run(self.repo, run_id=run_id, audit=audit, descriptor=descriptor)
        with self.assertRaises(ApiError) as ctx:
            await _commit(
                self.repo, run_id=run_id, owner=OWNER, action="create_series",
                target_key=target, index_key=index,
                completion_descriptor={**descriptor, "provenanceField": "forged"},
            )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIsNone(await self.repo.kv_get(PACKAGE, target))
        self.assertEqual((await self.repo.get_package_run(run_id)).status, "running")

    async def test_cross_owner_run_is_rejected(self) -> None:
        run_id, target, index = "run-cross", f"{OWNER}/series_a", f"{OWNER}/episode-state"
        audit = _audit(OWNER, "create_series")
        await _setup_run(self.repo, run_id=run_id, audit=audit,
                         descriptor=_descriptor(target_key=target, index_key=index))
        foreign = "card:sample-b"
        with self.assertRaises(ApiError) as ctx:
            await _commit(self.repo, run_id=run_id, owner=foreign, action="create_series",
                          target_key=f"{foreign}/series_a", index_key=f"{foreign}/episode-state")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIsNone(await self.repo.kv_get(PACKAGE, target))

    async def test_index_cas_conflict_writes_nothing(self) -> None:
        run_id, target, index = "run-cas", f"{OWNER}/series_a", f"{OWNER}/episode-state"
        audit = _audit(OWNER, "create_series")
        await self.repo.kv_set(PACKAGE, index, expected_revision=0, value={"items": {}})
        await _setup_run(self.repo, run_id=run_id, audit=audit,
                         descriptor=_descriptor(target_key=target, index_key=index, index_revision=1))
        await self.repo.kv_set(PACKAGE, index, expected_revision=1, value={"items": {"changed": True}})
        with self.assertRaises(ApiError) as ctx:
            await _commit(self.repo, run_id=run_id, owner=OWNER, action="create_series",
                          target_key=target, index_key=index, index_revision=1)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIsNone(await self.repo.kv_get(PACKAGE, target))
        self.assertEqual((await self.repo.kv_get(PACKAGE, index)).revision, 2)
        self.assertEqual((await self.repo.get_package_run(run_id)).status, "running")

    async def test_guard_cas_conflict_and_replay_rejected(self) -> None:
        owner = OWNER
        audit = _audit(owner, "create_episode")
        target, index, guard = f"{owner}/ep_a", f"{owner}/episode-state", f"{owner}/series_s"
        run_id = "run-guard"
        await self.repo.kv_set(PACKAGE, guard, expected_revision=0, value={"series": "S"})
        await _setup_run(
            self.repo, run_id=run_id, audit=audit,
            descriptor=_descriptor(action="create_episode", target_key=target, index_key=index,
                                   guard_key=guard, guard_revision=1),
        )
        await self.repo.kv_set(PACKAGE, guard, expected_revision=1, value={"series": "S", "updated": 1})
        with self.assertRaises(ApiError) as ctx:
            await _commit(self.repo, run_id=run_id, owner=owner, action="create_episode",
                          target_key=target, index_key=index, guard_key=guard, guard_revision=1)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIsNone(await self.repo.kv_get(PACKAGE, target))

        run_id2 = "run-replay"
        await _setup_run(
            self.repo, run_id=run_id2, audit=audit,
            descriptor=_descriptor(action="create_episode", target_key=target, index_key=index,
                                   guard_key=guard, guard_revision=2),
        )
        done = await _commit(self.repo, run_id=run_id2, owner=owner, action="create_episode",
                             target_key=target, index_key=index, guard_key=guard, guard_revision=2)
        with self.assertRaises(ApiError) as replay:
            await _commit(self.repo, run_id=run_id2, owner=owner, action="create_episode",
                          target_key=target, index_key=index, guard_key=guard, guard_revision=2)
        self.assertEqual(replay.exception.status_code, 409)
        self.assertEqual((await self.repo.get_package_run(run_id2)).revision, done.revision)
        self.assertEqual((await self.repo.kv_get(PACKAGE, target)).revision, 1)
        self.assertEqual((await self.repo.kv_get(PACKAGE, index)).revision, 1)


if __name__ == "__main__":
    unittest.main()
