from __future__ import annotations

from pathlib import Path
import unittest

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.input_validation import (
    resolve_action_required_keys,
    validate_package_inputs,
    validate_package_result,
)
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService

PACKAGES_ROOT = Path(__file__).resolve().parents[1] / "scene-packages"


class PackageInputValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fields = [
            {"key": "mode", "type": "select", "required": True, "options": ["fast", "safe"]},
            {"key": "count", "type": "integer", "minimum": 1, "maximum": 4},
            {"key": "amount", "type": "number", "minimum": 0.5, "maximum": 3.0},
            {"key": "enabled", "type": "boolean"},
            {"key": "tags", "type": "array", "minimum": 1, "maximum": 2, "items": {"type": "string"}},
            {"key": "config", "type": "object", "properties": {
                "label": {"type": "string", "minLength": 2, "maxLength": 4},
                "ratio": {"type": "number", "minimum": 0, "maximum": 1},
            }, "required": ["label"]},
            {"key": "description", "type": "textarea", "maximum": 8},
        ]

    def _invalid(self, values: dict, path: str, expected: str, actual: str) -> None:
        with self.assertRaises(ApiError) as caught:
            validate_package_inputs("test_pkg", self.fields, values)
        err = caught.exception
        self.assertEqual(err.code, "PACKAGE_INPUT_INVALID")
        self.assertEqual(err.details["fieldPath"], path)
        self.assertEqual(err.details["expected"], expected)
        self.assertEqual(err.details["actualType"], actual)

    def test_accepts_manifest_values_and_ignores_unknown_key(self) -> None:
        values = {"mode": "fast", "count": 2, "amount": 1.5, "enabled": False,
                  "tags": ["a"], "config": {"label": "ok", "ratio": 0.5}, "mystery": {"x": 1}}
        self.assertEqual(validate_package_inputs("test_pkg", self.fields, values), values)

    def test_rejects_missing_required_and_enum(self) -> None:
        self._invalid({"count": 2}, "inputs.mode", "one of ['fast', 'safe']", "missing")
        self._invalid({"mode": "turbo"}, "inputs.mode", "one of ['fast', 'safe']", "string")

    def test_rejects_type_and_numeric_bounds(self) -> None:
        self._invalid({"mode": "fast", "count": 1.5}, "inputs.count", "integer", "number")
        self._invalid({"mode": "fast", "count": 0}, "inputs.count", "minimum 1", "integer")
        self._invalid({"mode": "fast", "count": 5}, "inputs.count", "maximum 4", "integer")
        self._invalid({"mode": "fast", "amount": "2s"}, "inputs.amount", "number", "string")

    def test_rejects_array_size_and_item_type(self) -> None:
        self._invalid({"mode": "fast", "tags": []}, "inputs.tags", "minimum 1 items", "array")
        self._invalid({"mode": "fast", "tags": ["a", "b", "c"]}, "inputs.tags", "maximum 2 items", "array")
        self._invalid({"mode": "fast", "tags": [1]}, "inputs.tags[0]", "string", "integer")

    def test_rejects_nested_object_required_and_length(self) -> None:
        self._invalid({"mode": "fast", "config": {"ratio": 0.5}}, "inputs.config.label", "string", "missing")
        self._invalid({"mode": "fast", "config": {"label": "x"}}, "inputs.config.label", "minimum 2 characters", "string")
        self._invalid({"mode": "fast", "config": {"label": "ok", "ratio": 2}}, "inputs.config.ratio", "maximum 1", "integer")
        self._invalid({"mode": "fast", "description": "123456789"}, "inputs.description", "maximum 8 characters", "string")

    def test_narrow_legacy_conversion_is_explicit(self) -> None:
        fields = [{"key": "target_seconds", "type": "number", "minimum": 1, "maximum": 30}]
        self.assertEqual(validate_package_inputs("drama_studio", fields, {"target_seconds": "4"}),
                         {"target_seconds": 4})
        self._invalid({"mode": "fast", "amount": "2s"}, "inputs.amount", "number", "string")

    def test_result_envelope_and_declared_outputs(self) -> None:
        self.assertEqual(validate_package_result({"result": {"ok": True}}, []), {"result": {"ok": True}})
        outputs = [{"key": "image", "type": "string", "required": True}]
        self.assertEqual(validate_package_result({"image": "x"}, outputs), {"image": "x"})
        with self.assertRaises(ApiError) as caught:
            validate_package_result({"image": 3}, outputs)
        self.assertEqual(caught.exception.code, "PACKAGE_OUTPUT_INVALID")
        self.assertEqual(caught.exception.details["fieldPath"], "outputs.image")
        with self.assertRaises(ApiError) as caught:
            validate_package_result({"image": object()}, [])
        self.assertEqual(caught.exception.code, "PACKAGE_OUTPUT_INVALID")
        self.assertEqual(caught.exception.details["fieldPath"], "result")


class ActionScopedRequiredKeysTests(unittest.IsolatedAsyncioTestCase):
    """`required` is form-level; the action catalog decides which fields this call must send."""

    async def asyncSetUp(self) -> None:
        self.service = CodePackageService(MemoryPackageRepo(), packages_root=PACKAGES_ROOT)
        admin = Principal(user_id="u-admin", username="Admin", role="admin", enabled=True)
        self.packages = {p.packageId: p for p in (await self.service.list_admin_packages()).packages}

    def test_manifest_wide_required_does_not_leak_into_action_scoped_calls(self) -> None:
        # drama_studio marks series/ratio/mp required as form fields, but assemble_episode
        # never accepts ratio/mp; only the columns the action declares can be required.
        summ = self.packages["drama_studio"]
        self.assertEqual(resolve_action_required_keys(summ, "assemble_episode"), ("series", "episode_no"))
        self.assertNotIn("ratio", resolve_action_required_keys(summ, "assemble_episode"))
        self.assertEqual(resolve_action_required_keys(summ, "delete_series"), ("series",))
        self.assertEqual(resolve_action_required_keys(summ, "manage_assets"), ("series",))
        # An action outside the declared catalog is the package's own business.
        self.assertEqual(resolve_action_required_keys(summ, "not_a_declared_action"), ())

    def test_single_action_package_keeps_manifest_required(self) -> None:
        self.assertEqual(resolve_action_required_keys(self.packages["ai_image"], None), ("prompt",))

    def test_resolver_matches_the_mcp_action_projection_for_every_real_action(self) -> None:
        from backend.contracts.package_mcp_projection import _project_package_actions

        checked = 0
        for package_id, summ in self.packages.items():
            for act in _project_package_actions(summ):
                with self.subTest(package=package_id, action=act.action, tool=act.tool_name):
                    self.assertEqual(
                        tuple(resolve_action_required_keys(summ, act.action)),
                        tuple(act.required_fields),
                    )
                    self.assertTrue(set(act.required_fields) <= set(act.allowed_fields))
                    checked += 1
        self.assertGreaterEqual(checked, 30)

    def test_internal_operator_retake_payload_stays_outside_the_contract(self) -> None:
        # admin_act_on_owner_episode(retake=...) forwards `brief`/`director_notes` as structured
        # objects for textarea fields (SegmentRetake.native_inputs), so the manifest contract is
        # opt-in on the two external entry paths and is not applied to that ledger-driven caller.
        summ = self.packages["drama_studio"]
        payload = {"series": "S", "episode_no": "1", "segment": "1",
                   "brief": {"summary": "雨夜"}, "_operator_retake_refs": {}}
        with self.assertRaises(ApiError) as caught:
            validate_package_inputs("drama_studio", summ.inputs, payload,
                                    required_keys=resolve_action_required_keys(summ, "run_segment"))
        self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        self.assertEqual(caught.exception.details["fieldPath"], "inputs.brief")
        self.assertEqual(caught.exception.details["actualType"], "object")

    def test_action_scoped_validation_accepts_and_rejects_the_same_payloads_as_mcp(self) -> None:
        summ = self.packages["drama_studio"]
        required = resolve_action_required_keys(summ, "assemble_episode")
        self.assertEqual(
            validate_package_inputs("drama_studio", summ.inputs, {"series": "S", "episode_no": "1",
                                                                 "auto_subtitles": False}, required_keys=required),
            {"series": "S", "episode_no": "1", "auto_subtitles": False},
        )
        with self.assertRaises(ApiError) as caught:
            validate_package_inputs("drama_studio", summ.inputs, {"series": "S"}, required_keys=required)
        self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        self.assertEqual(caught.exception.details["fieldPath"], "inputs.episode_no")
        self.assertEqual(caught.exception.details["actualType"], "missing")


class _RecordingWorker:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.payload: object = {"result": {"outputs": {"ok": True}}}

    async def invoke(self, method: str, params: dict, *, timeout_seconds: float, callbacks) -> object:
        self.calls.append({"method": method, "params": params})
        return self.payload


class HttpStartRouteContractTests(unittest.IsolatedAsyncioTestCase):
    """The HTTP start route and the MCP tool dispatch must reach the same verdict."""

    async def asyncSetUp(self) -> None:
        import tempfile

        import httpx

        from backend.app import create_app
        from backend.core.config import BackendSettings
        from backend.domains.credits.repo import MemoryCreditRepo
        from backend.domains.credits.service import CreditService

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="zane_pkg_input_")))
        self.credit_repo = MemoryCreditRepo()
        self.credit_service = CreditService(self.credit_repo)
        await self.credit_repo.apply_delta(
            user_id="u-1", delta_units=5000, kind="adjustment", ref_type="test", ref_id="u-1",
            idempotency_key="seed-u-1", actor_user_id=None, note="seed",
        )
        self.pkg_repo = MemoryPackageRepo(credit_repo=self.credit_repo)
        self.worker = _RecordingWorker()
        self.service = CodePackageService(
            self.pkg_repo, packages_root=PACKAGES_ROOT, js_worker=self.worker,  # type: ignore[arg-type]
        )
        self.principal = Principal("u-1", "Portal User", "user", True, package_ids=("drama_studio", "ai_image"))
        settings = BackendSettings(source_root=PACKAGES_ROOT.parent, data_dir=self.root, release_id="test-rel")

        async def resolve_principal(_request):
            return self.principal

        app = create_app(
            settings,
            auth_resolver=resolve_principal,
            credit_service=self.credit_service,
            package_service=self.service,
            public_user_only=False,
            is_public_entry=False,
            local_only=False,
        )
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://portal.test")
        )

    async def _start(self, package_id: str, body: dict) -> "httpx.Response":
        return await self.client.post(f"/api/v1/self/packages/{package_id}/runs", json=body)

    async def test_http_start_rejects_invalid_input_without_creating_anything(self) -> None:
        response = await self._start(
            "drama_studio",
            {"packageRunId": "http-bad-1", "action": "assemble_episode", "inputs": {"series": "S"}},
        )
        self.assertEqual(response.status_code, 400, response.text)
        payload = response.json()
        self.assertEqual(payload["code"], "PACKAGE_INPUT_INVALID")
        self.assertEqual(payload["details"]["fieldPath"], "inputs.episode_no")
        self.assertEqual(payload["details"]["actualType"], "missing")
        # Nothing was created, nothing was reserved, no worker call happened.
        self.assertEqual(self.pkg_repo._runs, {})
        self.assertEqual(self.worker.calls, [])
        balance = await self.credit_service.balance("u-1")
        self.assertEqual(balance.reserved or 0, 0)

    async def test_http_start_accepts_the_action_scoped_required_set(self) -> None:
        response = await self._start(
            "drama_studio",
            {"packageRunId": "http-ok-1", "action": "assemble_episode",
             "inputs": {"series": "S", "episode_no": "1", "auto_subtitles": False}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("http-ok-1", self.pkg_repo._runs)
        self.assertEqual(len(self.worker.calls), 1)

    async def test_result_envelope_is_enforced_on_the_run_path(self) -> None:
        # A worker that returns a non-object payload fails the run with the structured
        # output code instead of being recorded as a completed run.
        self.worker.payload = ["not", "an", "object"]
        response = await self._start(
            "ai_image", {"packageRunId": "out-bad-1", "inputs": {"prompt": "cat"}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["status"], "failed", payload)
        self.assertEqual(payload["snapshot"]["error"]["code"], "PACKAGE_OUTPUT_INVALID")

        # A result that cannot be serialised is rejected the same way.
        self.worker.payload = {"result": {"outputs": {"blob": object()}}}
        response = await self._start(
            "ai_image", {"packageRunId": "out-bad-2", "inputs": {"prompt": "cat"}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["status"], "failed", payload)
        self.assertEqual(payload["snapshot"]["error"]["code"], "PACKAGE_OUTPUT_INVALID")

        # The legacy shape without `result` still completes when no outputs are declared.
        self.worker.payload = {"outputs": {}}
        response = await self._start(
            "ai_image", {"packageRunId": "out-legacy-1", "inputs": {"prompt": "cat"}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "completed")

    async def test_http_and_mcp_report_the_same_verdict_for_the_same_payload(self) -> None:
        bad_inputs = {"series": "S", "episode_no": "1", "auto_subtitles": "no"}
        http_response = await self._start(
            "drama_studio", {"packageRunId": "http-bad-2", "action": "assemble_episode", "inputs": bad_inputs},
        )
        self.assertEqual(http_response.status_code, 400, http_response.text)
        http_payload = http_response.json()

        rpc = await self.client.post(
            "/mcp/packages/drama_studio",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": "assemble_episode", "arguments": {**bad_inputs, "clientRequestId": "mcp-bad-2"}}},
        )
        self.assertEqual(rpc.status_code, 200, rpc.text)
        mcp_payload = rpc.json()["result"]["structuredContent"]
        self.assertTrue(rpc.json()["result"]["isError"], mcp_payload)
        self.assertEqual(mcp_payload["error"]["code"], http_payload["code"])
        self.assertEqual(mcp_payload["error"]["details"], http_payload["details"])
        self.assertEqual(mcp_payload["error"]["details"]["fieldPath"], "inputs.auto_subtitles")
        self.assertEqual(mcp_payload["error"]["details"]["actualType"], "string")


if __name__ == "__main__":
    unittest.main()
