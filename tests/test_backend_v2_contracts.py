"""Focused regression coverage for PR #74 V2 workspace/webhook contract fixes."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core.errors import ApiError
from backend.domains.scenes.repo import MemorySceneRepo
from backend.domains.scenes.service import SceneService
from backend.domains.settings.repo import MemorySettingsRepo
from backend.domains.settings.system_service import (
    NotificationWebhookUpdateRequest,
    SystemSettingsService,
)


def _scene_meta(title: str) -> dict[str, object]:
    return {
        "id": "scene-1",
        "title": title,
        "shortTitle": "S1",
        "summary": "",
        "description": "",
        "cover": "/basic-image-layout.svg",
        "accent": "green",
        "stages": [],
    }


def _workflow(name: str) -> dict[str, object]:
    return {"id": "wf-1", "sceneId": "scene-1", "name": name, "inputs": [], "outputs": [], "steps": []}


def _version(version_id: str, label: str, published_at: str, title: str, workflow_name: str) -> dict[str, object]:
    return {
        "id": version_id,
        "version": label,
        "publishedAt": published_at,
        "scene": _scene_meta(title),
        "workflow": _workflow(workflow_name),
        "optionPresets": [{"id": "preset-1", "name": "Preset", "values": {"seed": 7}}],
        "publication": {"draftContentHash": label},
    }


class V2ContractTest(unittest.TestCase):
    def test_scene_version_record_is_persisted_and_projected(self) -> None:
        async def run() -> None:
            repo = MemorySceneRepo()
            service = SceneService(repo)
            scene_id = "scene-1"
            await repo.create_scene(scene_id, "Scene A", 0, {"scene": _scene_meta("Scene A"), "workflow": _workflow("wf-v1")})

            base = {
                "format": "zane-studio.workspace/v1",
                "revision": 1,
                "scenes": [_scene_meta("Scene A")],
                "workflows": {scene_id: _workflow("wf-v1")},
                "optionPresets": [],
                "drafts": [],
                "sceneVersions": {},
            }
            version = _version("pub-1", "abcd1234", "2026-12-12T10:00:00.000Z", "Published Snapshot", "wf-published")
            desired = deepcopy(base)
            desired["revision"] = 2
            desired["scenes"] = [_scene_meta("Scene A v2")]
            desired["workflows"] = {scene_id: _workflow("wf-v2")}
            desired["sceneVersions"] = {scene_id: {"publishedVersionId": "pub-1", "versions": [version]}}

            result = await service.merge_workspace(base, desired)
            workspace = result.workspace or {}

            row = await repo.get_version(scene_id, 1)
            self.assertIsNotNone(row)
            assert row is not None
            self.assertEqual(row.publication_id, "pub-1")
            self.assertEqual(row.snapshot["version"], "abcd1234")
            self.assertEqual(row.snapshot["scene"]["title"], "Published Snapshot")
            self.assertEqual(row.snapshot["workflow"]["name"], "wf-published")
            self.assertEqual(row.snapshot["optionPresets"][0]["values"], {"seed": 7})
            self.assertEqual(row.published_at, "2026-12-12T10:00:00.000Z")

            record = workspace["sceneVersions"][scene_id]
            self.assertEqual(record["publishedVersionId"], "pub-1")
            self.assertEqual(len(record["versions"]), 1)
            self.assertEqual(record["versions"][0]["version"], "abcd1234")
            self.assertEqual(record["versions"][0]["publishedAt"], "2026-12-12T10:00:00.000Z")
            self.assertEqual(record["versions"][0]["publication"]["draftContentHash"], "abcd1234")
            current = await repo.get_scene(scene_id)
            assert current is not None
            self.assertEqual(current.draft["scene"]["title"], "Scene A v2")
            self.assertEqual(current.draft["workflow"]["name"], "wf-v2")

        asyncio.run(run())

    def test_workflow_only_diff_is_applied(self) -> None:
        async def run() -> None:
            repo = MemorySceneRepo()
            service = SceneService(repo)
            scene_id = "scene-1"
            await repo.create_scene(scene_id, "Scene A", 0, {"scene": _scene_meta("Scene A"), "workflow": _workflow("wf-v1")})

            base = {
                "format": "zane-studio.workspace/v1",
                "revision": 1,
                "scenes": [_scene_meta("Scene A")],
                "workflows": {scene_id: _workflow("wf-v1")},
                "optionPresets": [],
                "drafts": [],
                "sceneVersions": {},
            }
            desired = deepcopy(base)
            desired["workflows"] = {scene_id: _workflow("wf-v3")}
            await service.merge_workspace(base, desired)

            scene = await repo.get_scene(scene_id)
            self.assertIsNotNone(scene)
            assert scene is not None
            self.assertEqual(scene.draft["workflow"]["name"], "wf-v3")
            self.assertEqual(scene.draft["scene"]["title"], "Scene A")

        asyncio.run(run())

    def test_sequential_publishes_and_rollback_pointer_rejected(self) -> None:
        async def run() -> None:
            repo = MemorySceneRepo()
            service = SceneService(repo)
            scene_id = "scene-1"
            await repo.create_scene(scene_id, "Scene A", 0, {"scene": _scene_meta("Scene A"), "workflow": _workflow("wf-v1")})
            base = {
                "format": "zane-studio.workspace/v1",
                "revision": 1,
                "scenes": [_scene_meta("Scene A")],
                "workflows": {scene_id: _workflow("wf-v1")},
                "optionPresets": [],
                "drafts": [],
                "sceneVersions": {},
            }
            first = {
                "id": "pub-1",
                "version": "aaaa1111",
                "publishedAt": "2026-12-12T10:00:00.000Z",
                "scene": _scene_meta("Scene A"),
                "workflow": _workflow("wf-v1"),
                "optionPresets": [],
            }
            desired = deepcopy(base)
            desired["sceneVersions"] = {scene_id: {"publishedVersionId": "pub-1", "versions": [first]}}
            merged = await service.merge_workspace(base, desired)

            second = deepcopy(first)
            second.update({"id": "pub-2", "version": "bbbb2222", "publishedAt": "2026-12-12T11:00:00.000Z"})
            desired2 = deepcopy(merged.workspace or {})
            desired2["sceneVersions"][scene_id]["versions"] = [first, second]
            desired2["sceneVersions"][scene_id]["publishedVersionId"] = "pub-2"
            merged2 = await service.merge_workspace(merged.workspace or {}, desired2)
            self.assertEqual((merged2.workspace or {})["sceneVersions"][scene_id]["publishedVersionId"], "pub-2")

            third = deepcopy(first)
            third.update({"id": "pub-3", "version": "cccc3333", "publishedAt": "2026-12-12T12:00:00.000Z"})
            desired3 = deepcopy(merged2.workspace or {})
            desired3["sceneVersions"][scene_id]["versions"] = [first, second, third]
            desired3["sceneVersions"][scene_id]["publishedVersionId"] = "pub-3"
            merged3 = await service.merge_workspace(merged2.workspace or {}, desired3)
            self.assertEqual((merged3.workspace or {})["sceneVersions"][scene_id]["publishedVersionId"], "pub-3")

            rollback = deepcopy(merged3.workspace or {})
            rollback["scenes"] = [_scene_meta("Should not be written")]
            rollback["sceneVersions"][scene_id]["publishedVersionId"] = "pub-1"
            with self.assertRaises(ApiError) as raised:
                await service.merge_workspace(merged3.workspace or {}, rollback)
            self.assertEqual(raised.exception.code, "UNSUPPORTED_PUBLICATION_POINTER")
            self.assertEqual(raised.exception.status_code, 400)

            scene = await repo.get_scene(scene_id)
            assert scene is not None
            self.assertEqual(scene.draft["scene"]["title"], "Scene A")
            self.assertEqual(len(await repo.list_versions(scene_id, limit=10, after_version=None)), 3)

        asyncio.run(run())

    def test_webhook_contract_bounds_and_legacy_clamp(self) -> None:
        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                repo = MemorySettingsRepo()
                service = SystemSettingsService(repo, data_dir=Path(tmp))
                initial = await service.get_webhook()
                self.assertEqual(initial["scope"], "system")
                self.assertEqual(initial["limits"]["maxAggregateSeconds"], 300)
                self.assertEqual(initial["limits"]["minAggregateSeconds"], 5)
                self.assertEqual(initial["limits"]["eventsPerMessage"], 10)
                self.assertEqual(initial["limits"]["maxPendingEvents"], 200)
                self.assertEqual(initial["limits"]["messageChars"], 1900)
                self.assertIn("delivery", initial)
                self.assertIn("storageNotice", initial)
                self.assertEqual(initial["nextAction"], "update_with_revision")
                self.assertIn("run.stale", initial["supportedEvents"])
                self.assertNotIn("package_run.completed", initial["supportedEvents"])

                for invalid in (4, 301):
                    with self.assertRaises(ValidationError):
                        NotificationWebhookUpdateRequest(revision=0, aggregateSeconds=invalid)

                low = await service.update_webhook(NotificationWebhookUpdateRequest(revision=0, aggregateSeconds=5))
                self.assertEqual(low["aggregateSeconds"], 5)
                high = await service.update_webhook(NotificationWebhookUpdateRequest(revision=low["revision"], aggregateSeconds=300))
                self.assertEqual(high["aggregateSeconds"], 300)

                with self.assertRaises(ApiError):
                    await service.update_webhook(
                        NotificationWebhookUpdateRequest(revision=high["revision"], events=["not.an.event"])
                    )

                with patch("backend.domains.settings.system_service.validate_public_http_url", return_value=[]):
                    with self.assertRaises(ApiError) as enabled_without_url:
                        await service.update_webhook(
                            NotificationWebhookUpdateRequest(revision=high["revision"], enabled=True, events=["run.completed"])
                        )
                    self.assertEqual(enabled_without_url.exception.code, "INVALID_NOTIFICATION_WEBHOOK_REQUEST")
                    with self.assertRaises(ApiError) as enabled_without_events:
                        await service.update_webhook(
                            NotificationWebhookUpdateRequest(
                                revision=high["revision"], url="https://example.com/hook", enabled=True, events=[]
                            )
                        )
                    self.assertEqual(enabled_without_events.exception.code, "INVALID_NOTIFICATION_WEBHOOK_REQUEST")
                    enabled = await service.update_webhook(
                        NotificationWebhookUpdateRequest(
                            revision=high["revision"], url="https://example.com/hook", enabled=True, events=["run.completed"]
                        )
                    )
                    self.assertTrue(enabled["enabled"])
                    self.assertTrue(enabled["hasUrl"])
                    cleared = await service.update_webhook(
                        NotificationWebhookUpdateRequest(revision=enabled["revision"], url="")
                    )
                    self.assertFalse(cleared["enabled"])
                    self.assertFalse(cleared["hasUrl"])

                await repo.put_checked(
                    "notification-webhook",
                    cleared["revision"],
                    {
                        "enabled": False,
                        "url": "",
                        "webhookFormat": "generic",
                        "events": ["package_run.completed", "run.completed"],
                        "aggregateSeconds": 3600,
                    },
                )
                clamped = await service.get_webhook()
                self.assertEqual(clamped["aggregateSeconds"], 30)
                self.assertEqual(clamped["events"], ["run.completed"])

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
