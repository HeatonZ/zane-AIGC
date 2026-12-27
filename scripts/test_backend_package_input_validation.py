from __future__ import annotations

import json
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
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", fields, {"target_seconds": " 4 "})
        self._invalid({"mode": "fast", "amount": "2s"}, "inputs.amount", "number", "string")

    def test_generic_numeric_strings_are_not_coerced(self) -> None:
        self._invalid({"mode": "fast", "amount": "2"}, "inputs.amount", "number", "string")
        for package, key in [("test_pkg", "target_seconds"), ("drama_studio", "amount")]:
            with self.subTest(package=package, key=key), self.assertRaises(ApiError):
                validate_package_inputs(package, [{"key": key, "type": "number"}], {key: "4"})
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", [{"key": "config", "type": "object", "properties": {
                "target_seconds": {"type": "number"}}}], {"config": {"target_seconds": "4"}})

    def test_optional_explicit_null_and_blank_are_not_missing(self) -> None:
        for kind in ["number", "integer", "boolean", "object", "array", "json", "select", "image_list"]:
            fields = [{"key": "value", "type": kind, "options": ["ok"]}]
            self.assertEqual(validate_package_inputs("test_pkg", fields, {}), {})
            for value in [None, "", " "]:
                with self.subTest(kind=kind, value=value):
                    with self.assertRaises(ApiError) as caught:
                        validate_package_inputs("test_pkg", fields, {"value": value})
                    self.assertEqual(caught.exception.details["actualType"], "null" if value is None else "string")
        for value in [None, "", " "]:
            with self.subTest(nested=value), self.assertRaises(ApiError):
                validate_package_inputs("test_pkg", self.fields, {"mode": "fast", "config": {"label": "ok", "ratio": value}})
        # Blank optional text remains valid unless its enum/length says otherwise.
        self.assertEqual(validate_package_inputs("test_pkg", [{"key": "s", "type": "string"}], {"s": ""}), {"s": ""})

    def test_json_strings_only_on_verified_dialogue_input(self) -> None:
        field = [{"key": "dialogue", "type": "json", "maxItems": 1}]
        self.assertEqual(validate_package_inputs("drama_studio", field, {"dialogue": "[]"}), {"dialogue": "[]"})
        for package, key in [("test_pkg", "dialogue"), ("drama_studio", "unverified")]:
            with self.subTest(package=package, key=key), self.assertRaises(ApiError):
                validate_package_inputs(package, [{"key": key, "type": "json"}], {key: "[]"})
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", field, {"dialogue": "[1,2]"})
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", [{"key": "cfg", "type": "object", "properties": {
                "dialogue": {"type": "json"}}}], {"cfg": {"dialogue": "[]"}})

    def test_untyped_fields_keep_values_and_apply_declared_constraints(self) -> None:
        fields = [{"key": "v"}]
        self.assertEqual(validate_package_inputs("test_pkg", [{"key": "v", "type": []}], {"v": False}), {"v": False})
        for value in [None, False, 2, "", [], {}]:
            with self.subTest(value=value):
                self.assertEqual(validate_package_inputs("test_pkg", fields, {"v": value}), {"v": value})
        for spec, value in [({"enum": [1]}, True), ({"minimum": 2}, 1), ({"maxLength": 1}, "ab"),
                            ({"maxItems": 1}, [1, 2]), ({"properties": {"n": {"type": "number"}}}, {"n": "2"}),
                            ({"items": {"type": "integer"}}, ["2"])]:
            with self.subTest(spec=spec), self.assertRaises(ApiError):
                validate_package_inputs("test_pkg", [{"key": "v", **spec}], {"v": value})

    def test_enum_preserves_json_type_identity(self) -> None:
        for allowed in [False, True, 0, 1, 1.5, "x", None]:
            fields = [{"key": "v", "enum": [allowed]}]
            self.assertEqual(validate_package_inputs("test_pkg", fields, {"v": allowed}), {"v": allowed})
            wrong = int(allowed) if isinstance(allowed, bool) else (True if allowed == 1 else "wrong")
            with self.subTest(allowed=allowed), self.assertRaises(ApiError):
                validate_package_inputs("test_pkg", fields, {"v": wrong})
        self.assertEqual(validate_package_inputs("test_pkg", [{"key": "v", "enum": [1]}], {"v": 1.0}), {"v": 1.0})

    def test_recursive_bounds_and_finite_json_numbers(self) -> None:
        field = [{"key": "cfg", "type": "object", "properties": {
            "rows": {"type": "array", "minItems": 1, "maxItems": 2, "items": {"type": "object",
                "required": ["n"], "properties": {"n": {"type": "number", "min": 1, "max": 2},
                "s": {"type": "string", "minLength": 1, "maxLength": 2}}}}}}]
        valid = {"cfg": {"rows": [{"n": 1, "s": "ok"}]}}
        self.assertEqual(validate_package_inputs("test_pkg", field, valid), valid)
        for rows in [[], [{"n": 0}], [{"n": 3}], [{}], [{"n": 1, "s": ""}], [{"n": 1, "s": "abc"}],
                     [{"n": 1}] * 3, [{"n": None}], [{"n": "2"}]]:
            with self.subTest(rows=rows), self.assertRaises(ApiError):
                validate_package_inputs("test_pkg", field, {"cfg": {"rows": rows}})
        for kind in ["number", "integer", "json", "object", "array"]:
            for number in [float("nan"), float("inf"), float("-inf")]:
                value = {"n": number} if kind in ["json", "object"] else [number] if kind == "array" else number
                with self.subTest(kind=kind, number=number), self.assertRaises(ApiError):
                    validate_package_inputs("test_pkg", [{"key": "v", "type": kind}], {"v": value})

    def test_ratio_shorthand_requires_allowlist_and_unique_exact_token(self) -> None:
        for package, key in [("drama_studio", "ratio"), ("story_video", "ratio"), ("story_video", "cover_ratio")]:
            fields = [{"key": key, "type": "select", "options": ["16:9 (Widescreen)", "9:16 (Portrait)"]}]
            with self.subTest(package=package, key=key):
                self.assertEqual(validate_package_inputs(package, fields, {key: "16:9"}), {key: "16:9 (Widescreen)"})
                for value in ["16", "16:", "16:90", " 16:9", "unknown"]:
                    with self.subTest(value=value), self.assertRaises(ApiError):
                        validate_package_inputs(package, fields, {key: value})
        for package, key in [("test_pkg", "ratio"), ("drama_studio", "cover_ratio")]:
            with self.subTest(package=package, key=key), self.assertRaises(ApiError):
                validate_package_inputs(package, [{"key": key, "type": "select", "options": ["16:9 (Wide)"]}], {key: "16:9"})
        with self.assertRaises(ApiError):
            validate_package_inputs("story_video", [{"key": "ratio", "type": "select", "options": [
                "16:9 (A)", "16:9 (B)"]}], {"ratio": "16:9"})

    def test_outputs_never_use_input_coercions(self) -> None:
        for kind, value in [("number", "4"), ("json", "[]"), ("number", None), ("number", " "),
                            ("number", float("nan"))]:
            with self.subTest(kind=kind, value=value):
                with self.assertRaises(ApiError) as caught:
                    validate_package_result({"target_seconds": value}, [{"key": "target_seconds", "type": kind, "required": False}])
                self.assertEqual(caught.exception.code, "PACKAGE_OUTPUT_INVALID")
        self.assertEqual(validate_package_result({}, [{"key": "n", "type": "number", "required": False}]), {})

    def test_worker_protocol_requires_serializable_envelope_and_result(self) -> None:
        from backend.domains.packages.input_validation import validate_package_worker_output
        for value in [{}, {"result": None}, {"result": []}, {"result": {}, "extra": object()},
                      {"result": {}, "extra": float("nan")}]:
            with self.subTest(value=value):
                with self.assertRaises(ApiError) as caught:
                    validate_package_worker_output(value, [])
                self.assertEqual(caught.exception.code, "PACKAGE_OUTPUT_INVALID")
        self.assertEqual(validate_package_worker_output({"result": {}}, []), {"result": {}})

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
        # Unknown catalog actions must not bypass pre-admission required validation.
        with self.assertRaises(ApiError) as caught:
            resolve_action_required_keys(summ, "not_a_declared_action")
        self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        self.assertEqual(resolve_action_required_keys(summ, None), ("series", "episode_no", "segment"))
        self.assertEqual(resolve_action_required_keys(summ, "rebuild_episode"), ("series", "episode_no"))
        for action in [[], {"action": "x"}, 3]:
            with self.subTest(action=action):
                with self.assertRaises(ApiError) as caught:
                    resolve_action_required_keys(summ, action)  # type: ignore[arg-type]
                self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")

    def test_native_aliases_keep_manifest_scope_and_story_default(self) -> None:
        summ = self.packages["drama_studio"]
        for alias, required in [("adapt_source", ("series", "idea")),
                                ("audit_story", ("series", "episode_no")),
                                ("design_plan", ("series", "episode_no")),
                                ("design_visual_assets", ("series", "ratio")),
                                ("produce_segment", ("series", "episode_no", "segment"))]:
            with self.subTest(alias=alias):
                self.assertEqual(resolve_action_required_keys(summ, alias), required)
        self.assertEqual(resolve_action_required_keys(self.packages["story_video"], None), ())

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
        # Internal ledger calls keep their existing contract scope. SegmentRetake actually
        # constrains brief/director_notes to strings; this object is an invalid external input,
        # not evidence that the real operator emits objects.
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

        # run_package's real worker protocol always includes result; missing is invalid.
        self.worker.payload = {"outputs": {}}
        response = await self._start(
            "ai_image", {"packageRunId": "out-legacy-1", "inputs": {"prompt": "cat"}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "failed")
        self.assertEqual(response.json()["snapshot"]["error"]["code"], "PACKAGE_OUTPUT_INVALID")

    async def test_admin_and_user_invalid_matrix_is_pre_admission(self) -> None:
        from unittest.mock import AsyncMock, patch
        matrix = [({}, None), ({"series": "S"}, "rebuild_episode"), ({}, "totally_unknown"),
                  ({"series": "S"}, "assemble_episode"),
                  ({"series": "S", "episode_no": "1", "original_volume": " "}, "assemble_episode"),
                  ({"series": "S", "episode_no": "1", "original_volume": ""}, "assemble_episode"),
                  ({"series": "S", "episode_no": "1", "original_volume": None}, "assemble_episode"),
                  ({"series": "S", "episode_no": "1", "auto_subtitles": "no"}, "assemble_episode")]
        for role in ["user", "admin"]:
            self.principal = Principal("u-1", "Test", role, True, package_ids=("drama_studio", "ai_image"))
            url = "/api/v1/code-packages/drama_studio/runs" if role == "admin" else "/api/v1/self/packages/drama_studio/runs"
            for index, (inputs, action) in enumerate(matrix):
                with self.subTest(role=role, index=index), patch.object(
                    self.service, "_ensure_orphans_recovered", new_callable=AsyncMock,
                    wraps=self.service._ensure_orphans_recovered,
                ) as sweep:
                    response = await self.client.post(url, json={"packageRunId": f"bad-{role}-{index}", "inputs": inputs, "action": action})
                    self.assertEqual(response.status_code, 400, response.text)
                    self.assertEqual(response.json()["code"], "PACKAGE_INPUT_INVALID")
                    self.assertEqual(self.pkg_repo._runs, {})
                    self.assertEqual(self.worker.calls, [])
                    balance = await self.credit_service.balance("u-1")
                    self.assertEqual(balance.reserved or 0, 0)
                    self.assertEqual(balance.balance, 50)
                    sweep.assert_not_called()

    async def test_default_alias_and_admin_legal_neighbors(self) -> None:
        for role in ["admin", "user"]:
            self.principal = Principal("u-1", "Test", role, True, package_ids=("drama_studio",))
            url = "/api/v1/code-packages/drama_studio/runs" if role == "admin" else "/api/v1/self/packages/drama_studio/runs"
            for index, (action, inputs) in enumerate([
                (None, {"series": "S", "episode_no": "1", "segment": "1", "target_seconds": "4", "dialogue": "[]"}),
                ("rebuild_episode", {"series": "S", "episode_no": "1"}),
                ("assemble_episode", {"series": "S", "episode_no": "1"}),
            ]):
                with self.subTest(role=role, action=action):
                    response = await self.client.post(url, json={"packageRunId": f"legal-{role}-{index}", "action": action, "inputs": inputs})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["status"], "completed", response.text)
        sent = self.worker.calls[0]["params"]["inputs"]
        self.assertEqual(sent["target_seconds"], 4)
        self.assertEqual(sent["dialogue"], "[]")

    async def test_mcp_explicit_null_keeps_actual_type_and_no_side_effects(self) -> None:
        rpc = await self.client.post("/mcp/packages/drama_studio", json={
            "jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "assemble_episode", "arguments": {
                "series": "S", "episode_no": "1", "auto_subtitles": None}}})
        payload = rpc.json()["result"]["structuredContent"]
        self.assertTrue(rpc.json()["result"]["isError"], payload)
        self.assertEqual(payload["error"]["details"]["actualType"], "null")
        self.assertEqual(self.pkg_repo._runs, {})
        self.assertEqual(self.worker.calls, [])

    async def test_disk_manifest_outputs_fail_with_safe_snapshot_and_mcp_details(self) -> None:
        from backend.contracts.package_mcp import _run_result_envelope
        from backend.domains.packages.models import StartPackageRunRequest
        root = self.root / "packages"
        package = root / "output_fixture"
        package.mkdir(parents=True)
        (package / "index.mjs").write_text("export default () => ({run: () => ({})});", encoding="utf-8")
        (package / "package.json").write_text(json.dumps({"zaneScenePackage": {
            "entry": "index.mjs", "inputs": [], "outputs": [{"key": "n", "type": "number"}],
            "mcp": {"enabled": True, "toolName": "output_fixture"}}}), encoding="utf-8")
        service = CodePackageService(self.pkg_repo, packages_root=root, js_worker=self.worker)
        self.worker.payload = {"result": {"outputs": {"n": "4"}}}
        result = await service.start_run("output_fixture", StartPackageRunRequest(packageRunId="disk-output"),
            principal=Principal("u-1", "Test", "admin", True), enforce_package_acl=False, enforce_input_contract=True)
        self.assertEqual(result.status, "failed")
        err = result.snapshot["error"]
        self.assertEqual(err["code"], "PACKAGE_OUTPUT_INVALID")
        self.assertEqual(err["details"]["fieldPath"], "outputs.n")
        self.assertEqual(err["details"]["actualType"], "string")
        self.assertEqual(err["outcome"], "failed")
        self.assertEqual(err["recovery"], "check_package_executor")
        body, is_error = _run_result_envelope(result.model_dump(mode="json"), "rid")
        self.assertTrue(is_error)
        self.assertEqual(body["error"], err)
        # Fixture changes alone must change the loaded result contract, not an injected manifest.
        self.worker.payload = {"result": {"outputs": {"n": 4}}}
        legal = await service.start_run("output_fixture", StartPackageRunRequest(packageRunId="disk-legal"),
            principal=Principal("u-1", "Test", "admin", True), enforce_package_acl=False, enforce_input_contract=True)
        self.assertEqual(legal.status, "completed")
        self.assertEqual(legal.snapshot["result"], {"outputs": {"n": 4}})

    async def test_mcp_never_passes_arbitrary_error_details(self) -> None:
        from unittest.mock import AsyncMock, patch
        for code, details in [("SOME_OTHER_ERROR", {"password": "secret"}),
                              ("PACKAGE_INPUT_INVALID", {"fieldPath": "inputs.x", "actualType": "string",
                                                         "password": "secret", "expected": "secret"})]:
            with self.subTest(code=code), patch.object(self.service, "start_run", new_callable=AsyncMock) as start:
                start.side_effect = ApiError(400, code, "fixture", details=details)
                rpc = await self.client.post("/mcp/packages/ai_image", json={"jsonrpc": "2.0", "id": 4,
                    "method": "tools/call", "params": {"name": "generate_image", "arguments": {"prompt": "cat"}}})
                error = rpc.json()["result"]["structuredContent"]["error"]
                self.assertNotIn("secret", json.dumps(error))
                if code == "SOME_OTHER_ERROR":
                    self.assertNotIn("details", error)
                else:
                    self.assertEqual(error["details"], {"fieldPath": "inputs.x", "actualType": "string"})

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
