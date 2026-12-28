from __future__ import annotations

import json
from pathlib import Path
import unittest

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.extensions import get_default_extension_registry
from backend.domains.packages.input_validation import (
    resolve_action_required_keys,
    validate_package_inputs,
    validate_package_result,
)
from backend.domains.packages.models import StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService

PACKAGES_ROOT = Path(__file__).resolve().parents[1] / "scene-packages"


def _policy_for(package_id: str):
    contract = get_default_extension_registry().for_package(package_id)
    return contract.input_compatibility if contract is not None else None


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
        policy = _policy_for("drama_studio")
        self.assertEqual(validate_package_inputs("drama_studio", fields, {"target_seconds": "4"}, policy=policy),
                         {"target_seconds": 4})
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", fields, {"target_seconds": " 4 "}, policy=policy)
        self._invalid({"mode": "fast", "amount": "2s"}, "inputs.amount", "number", "string")

    def test_generic_numeric_strings_are_not_coerced(self) -> None:
        self._invalid({"mode": "fast", "amount": "2"}, "inputs.amount", "number", "string")
        for package, key in [("test_pkg", "target_seconds"), ("drama_studio", "amount")]:
            with self.subTest(package=package, key=key), self.assertRaises(ApiError):
                validate_package_inputs(package, [{"key": key, "type": "number"}], {key: "4"},
                                        policy=_policy_for(package))
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", [{"key": "config", "type": "object", "properties": {
                "target_seconds": {"type": "number"}}}], {"config": {"target_seconds": "4"}},
                policy=_policy_for("drama_studio"))

    def test_r3_optional_defaults_preserve_only_declared_legacy_wire_forms(self) -> None:
        fields = [
            {"key": "auto_j_cut_sec", "type": "number", "defaultValue": 0},
            {"key": "export_backend", "type": "select", "options": ["ffmpeg", "concat"], "defaultValue": "concat"},
        ]
        for value in (0, 0.2, 1, 2, "0", "0.2", " 0.2 ", "bogus", "NaN", None, "", " "):
            with self.subTest(auto_j_cut_sec=value):
                self.assertEqual(
                    validate_package_inputs(
                        "drama_studio", fields, {"auto_j_cut_sec": value}, policy=_policy_for("drama_studio")
                    ),
                    {"auto_j_cut_sec": value},
                )
        for value in (None, "", "ffmpeg", "concat"):
            with self.subTest(export_backend=value):
                self.assertEqual(
                    validate_package_inputs(
                        "drama_studio", fields, {"export_backend": value}, policy=_policy_for("drama_studio")
                    ),
                    {"export_backend": value},
                )
        for key, values in (("auto_j_cut_sec", (True, [], {})),
                            ("export_backend", (" ", "CONCAT", " bogus ", True, 1, [], {}))):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ApiError) as caught:
                    validate_package_inputs(
                        "drama_studio", fields, {key: value}, policy=_policy_for("drama_studio")
                    )
                self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        with self.assertRaises(ApiError):
            validate_package_inputs("test_pkg", fields, {"auto_j_cut_sec": "0.2"})
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", [{"key": "auto_j_cut_sec", "type": "number", "required": True}],
                                    {"auto_j_cut_sec": "0.2"}, policy=_policy_for("drama_studio"))
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", [{"key": "config", "type": "object", "properties": {
                "auto_j_cut_sec": {"type": "number"}}}], {"config": {"auto_j_cut_sec": "0.2"}})
        with self.assertRaises(ApiError):
            validate_package_result({"auto_j_cut_sec": "0.2"}, [{"key": "auto_j_cut_sec", "type": "number"}])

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
        drama_policy = _policy_for("drama_studio")
        self.assertEqual(validate_package_inputs("drama_studio", field, {"dialogue": "[]"}, policy=drama_policy),
                         {"dialogue": "[]"})
        for package, key in [("test_pkg", "dialogue"), ("drama_studio", "unverified")]:
            with self.subTest(package=package, key=key), self.assertRaises(ApiError):
                validate_package_inputs(package, [{"key": key, "type": "json"}], {key: "[]"},
                                        policy=_policy_for(package))
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", field, {"dialogue": "[1,2]"}, policy=drama_policy)
        with self.assertRaises(ApiError):
            validate_package_inputs("drama_studio", [{"key": "cfg", "type": "object", "properties": {
                "dialogue": {"type": "json"}}}], {"cfg": {"dialogue": "[]"}}, policy=drama_policy)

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
            policy = _policy_for(package)
            with self.subTest(package=package, key=key):
                self.assertEqual(validate_package_inputs(package, fields, {key: "16:9"}, policy=policy),
                                 {key: "16:9 (Widescreen)"})
                for value in ["16", "16:", "16:90", " 16:9", "unknown"]:
                    with self.subTest(value=value), self.assertRaises(ApiError):
                        validate_package_inputs(package, fields, {key: value}, policy=policy)
        for package, key in [("test_pkg", "ratio"), ("drama_studio", "cover_ratio")]:
            with self.subTest(package=package, key=key), self.assertRaises(ApiError):
                validate_package_inputs(package, [{"key": key, "type": "select", "options": ["16:9 (Wide)"]}],
                                        {key: "16:9"}, policy=_policy_for(package))
        with self.assertRaises(ApiError):
            validate_package_inputs("story_video", [{"key": "ratio", "type": "select", "options": [
                "16:9 (A)", "16:9 (B)"]}], {"ratio": "16:9"}, policy=_policy_for("story_video"))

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


class InputCompatibilityPolicyUnitTests(unittest.TestCase):
    """The platform validator only interprets the policy it is given."""

    def test_empty_policy_has_no_conversions(self) -> None:
        from backend.domains.packages.extensions.contract import InputCompatibilityPolicy

        empty = InputCompatibilityPolicy()
        for key, field, value in [
            ("target_seconds", {"key": "target_seconds", "type": "number"}, "4"),
            ("dialogue", {"key": "dialogue", "type": "json"}, "[]"),
            ("ratio", {"key": "ratio", "type": "select", "options": ["16:9 (Widescreen)"]}, "16:9"),
        ]:
            with self.subTest(key=key), self.assertRaises(ApiError) as caught:
                validate_package_inputs("plain_pkg", [field], {key: value}, policy=empty)
            self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")

    def test_custom_policy_drives_only_declared_field_conversions(self) -> None:
        from backend.domains.packages.extensions.contract import InputCompatibilityPolicy

        policy = InputCompatibilityPolicy(
            numeric_text_fields=frozenset({"n"}),
            json_text_fields=frozenset({"j"}),
            ratio_fields=frozenset({"r"}),
        )
        self.assertEqual(
            validate_package_inputs("custom", [{"key": "n", "type": "number"}], {"n": "4"}, policy=policy),
            {"n": 4},
        )
        self.assertEqual(
            validate_package_inputs("custom", [{"key": "j", "type": "json", "maxItems": 1}], {"j": "[]"}, policy=policy),
            {"j": "[]"},
        )
        with self.assertRaises(ApiError) as caught:
            validate_package_inputs("custom", [{"key": "j", "type": "json", "maxItems": 1}], {"j": "[1,2]"}, policy=policy)
        self.assertEqual(caught.exception.details["fieldPath"], "inputs.j")
        self.assertEqual(
            validate_package_inputs(
                "custom", [{"key": "r", "type": "select", "options": ["16:9 (Wide)"]}], {"r": "16:9"}, policy=policy
            ),
            {"r": "16:9 (Wide)"},
        )
        for key, field, value in [
            ("amount", {"key": "amount", "type": "number"}, "4"),
            ("n", {"key": "n", "type": "number"}, " 4 "),
        ]:
            with self.subTest(key=key, value=value), self.assertRaises(ApiError):
                validate_package_inputs("custom", [field], {key: value}, policy=policy)
        with self.assertRaises(ApiError):
            validate_package_inputs(
                "custom",
                [{"key": "cfg", "type": "object", "properties": {"n": {"type": "number"}}}],
                {"cfg": {"n": "4"}},
                policy=policy,
            )

    def test_policy_drives_default_action_and_aliases_while_unknown_still_fails(self) -> None:
        from types import SimpleNamespace

        from backend.domains.packages.extensions.contract import InputCompatibilityPolicy

        package = SimpleNamespace(
            packageId="custom_pkg",
            inputs=[{"key": "x", "required": True}],
            mcp={"actions": [{"action": "go", "inputFields": ["x"], "requiredFields": ["x"]}]},
            presentation={},
        )
        policy = InputCompatibilityPolicy(default_action="go", action_aliases={"legacy": "go"})
        self.assertEqual(resolve_action_required_keys(package, None, policy=policy), ("x",))
        self.assertEqual(resolve_action_required_keys(package, "go", policy=policy), ("x",))
        self.assertEqual(resolve_action_required_keys(package, "legacy", policy=policy), ("x",))
        empty = InputCompatibilityPolicy()
        self.assertEqual(resolve_action_required_keys(package, "go", policy=empty), ("x",))
        for action in (None, "legacy"):
            with self.subTest(action=action), self.assertRaises(ApiError) as caught:
                resolve_action_required_keys(package, action, policy=empty)
            self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        with self.assertRaises(ApiError) as caught:
            resolve_action_required_keys(package, "not_declared", policy=policy)
        self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")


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
        policy = _policy_for("drama_studio")
        self.assertEqual(resolve_action_required_keys(summ, "assemble_episode", policy=policy), ("series", "episode_no"))
        self.assertNotIn("ratio", resolve_action_required_keys(summ, "assemble_episode", policy=policy))
        self.assertEqual(resolve_action_required_keys(summ, "delete_series", policy=policy), ("series",))
        self.assertEqual(resolve_action_required_keys(summ, "manage_assets", policy=policy), ("series",))
        # Unknown catalog actions must not bypass pre-admission required validation.
        with self.assertRaises(ApiError) as caught:
            resolve_action_required_keys(summ, "not_a_declared_action", policy=policy)
        self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        self.assertEqual(resolve_action_required_keys(summ, None, policy=policy), ("series", "episode_no", "segment"))
        self.assertEqual(resolve_action_required_keys(summ, "rebuild_episode", policy=policy), ("series", "episode_no"))
        for action in [[], {"action": "x"}, 3]:
            with self.subTest(action=action):
                with self.assertRaises(ApiError) as caught:
                    resolve_action_required_keys(summ, action, policy=policy)  # type: ignore[arg-type]
                self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")

    def test_native_aliases_keep_manifest_scope_and_story_default(self) -> None:
        summ = self.packages["drama_studio"]
        policy = _policy_for("drama_studio")
        for alias, required in [("audit_story", ("series", "episode_no")),
                                ("design_visual_assets", ("series", "ratio")),
                                ("produce_segment", ("series", "episode_no", "segment"))]:
            with self.subTest(alias=alias):
                self.assertEqual(resolve_action_required_keys(summ, alias, policy=policy), required)
        for retired in ("ideate_topics", "create_story", "adapt_long_text", "adapt_source",
                        "design_short_video", "design_plan"):
            with self.subTest(retired=retired):
                with self.assertRaises(ApiError) as caught:
                    resolve_action_required_keys(summ, retired, policy=policy)
                self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        self.assertEqual(
            resolve_action_required_keys(self.packages["story_video"], None, policy=_policy_for("story_video")), ()
        )

    def test_single_action_package_keeps_manifest_required(self) -> None:
        self.assertEqual(
            resolve_action_required_keys(self.packages["ai_image"], None, policy=_policy_for("ai_image")), ("prompt",)
        )

    def test_resolver_matches_the_mcp_action_projection_for_every_real_action(self) -> None:
        from backend.contracts.package_mcp_projection import _project_package_actions

        checked = 0
        for package_id, summ in self.packages.items():
            policy = _policy_for(package_id)
            for act in _project_package_actions(summ):
                with self.subTest(package=package_id, action=act.action, tool=act.tool_name):
                    self.assertEqual(
                        tuple(resolve_action_required_keys(summ, act.action, policy=policy)),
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
        policy = _policy_for("drama_studio")
        payload = {"series": "S", "episode_no": "1", "segment": "1",
                   "brief": {"summary": "雨夜"}, "_operator_retake_refs": {}}
        with self.assertRaises(ApiError) as caught:
            validate_package_inputs("drama_studio", summ.inputs, payload,
                                    required_keys=resolve_action_required_keys(summ, "run_segment", policy=policy),
                                    policy=policy)
        self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        self.assertEqual(caught.exception.details["fieldPath"], "inputs.brief")
        self.assertEqual(caught.exception.details["actualType"], "object")

    def test_action_scoped_validation_accepts_and_rejects_the_same_payloads_as_mcp(self) -> None:
        summ = self.packages["drama_studio"]
        policy = _policy_for("drama_studio")
        required = resolve_action_required_keys(summ, "assemble_episode", policy=policy)
        self.assertEqual(
            validate_package_inputs("drama_studio", summ.inputs, {"series": "S", "episode_no": "1",
                                                                 "auto_subtitles": False}, required_keys=required,
                                    policy=policy),
            {"series": "S", "episode_no": "1", "auto_subtitles": False},
        )
        with self.assertRaises(ApiError) as caught:
            validate_package_inputs("drama_studio", summ.inputs, {"series": "S"}, required_keys=required,
                                    policy=policy)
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


class InputCompatibilityPolicyServiceTests(unittest.IsolatedAsyncioTestCase):
    """Policy lookup is per package from the service's injected extension registry."""

    async def asyncSetUp(self) -> None:
        import tempfile

        from backend.domains.packages.extensions.contract import (
            ExtensionContract,
            ExtensionRegistry,
            InputCompatibilityPolicy,
        )

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="zane_policy_pkg_")))
        for package_id in ("custom_pkg", "plain_pkg"):
            package = self.root / package_id
            package.mkdir()
            (package / "index.mjs").write_text("export default () => ({run: () => ({})});", encoding="utf-8")
            (package / "package.json").write_text(json.dumps({"zaneScenePackage": {
                "entry": "index.mjs",
                "inputs": [
                    {"key": "amount", "type": "number"},
                    {"key": "payload", "type": "json", "maxItems": 1},
                    {"key": "shape", "type": "select", "options": ["16:9 (Wide)", "9:16 (Tall)"]},
                ],
                "mcp": {"enabled": True, "toolName": f"{package_id}_tool", "actions": [
                    {"action": "go", "toolName": f"{package_id}_go",
                     "inputFields": ["amount", "payload", "shape"], "requiredFields": ["payload"]},
                ]},
            }}), encoding="utf-8")
        contract = ExtensionContract(
            package_ids=("custom_pkg",),
            input_compatibility=InputCompatibilityPolicy(
                default_action="go",
                action_aliases={"legacy": "go"},
                numeric_text_fields=frozenset({"amount"}),
                json_text_fields=frozenset({"payload"}),
                ratio_fields=frozenset({"shape"}),
            ),
        )
        self.repo = MemoryPackageRepo()
        self.worker = _RecordingWorker()
        self.service = CodePackageService(
            self.repo, packages_root=self.root, js_worker=self.worker,  # type: ignore[arg-type]
            extensions=ExtensionRegistry((contract,)),
        )
        self.principal = Principal("u-1", "Test", "admin", True)

    async def _start(self, package_id: str, package_run_id: str, *, action: str | None = None,
                     inputs: dict | None = None):
        return await self.service.start_run(
            package_id,
            StartPackageRunRequest(packageRunId=package_run_id, action=action, inputs=inputs or {}),
            principal=self.principal,
            enforce_package_acl=False,
            enforce_input_contract=True,
        )

    async def test_custom_third_package_policy_applies_default_alias_and_conversions(self) -> None:
        result = await self._start("custom_pkg", "custom-default", inputs={
            "amount": "4", "payload": "[]", "shape": "16:9"})
        self.assertEqual(result.status, "completed")
        sent = self.worker.calls[-1]["params"]["inputs"]
        self.assertEqual(sent["amount"], 4)
        self.assertEqual(sent["payload"], "[]")
        self.assertEqual(sent["shape"], "16:9 (Wide)")

        with self.assertRaises(ApiError) as caught:
            await self._start("custom_pkg", "custom-alias-bad", action="legacy", inputs={"amount": "4"})
        self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        self.assertEqual(caught.exception.details["fieldPath"], "inputs.payload")
        alias_ok = await self._start("custom_pkg", "custom-alias-ok", action="legacy", inputs={
            "amount": "4", "payload": "[]"})
        self.assertEqual(alias_ok.status, "completed")
        self.assertEqual(self.worker.calls[-1]["params"]["inputs"]["amount"], 4)

        with self.assertRaises(ApiError) as caught:
            await self._start("custom_pkg", "custom-json-bad", inputs={"payload": "[1,2]"})
        self.assertEqual(caught.exception.details["fieldPath"], "inputs.payload")
        with self.assertRaises(ApiError) as caught:
            await self._start("custom_pkg", "custom-unknown", action="not_declared", inputs={"payload": "[]"})
        self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")

    async def test_plain_package_keeps_empty_policy_without_side_effects(self) -> None:
        runs_before = set(self.repo._runs)
        calls_before = len(self.worker.calls)
        cases = [
            (None, {"payload": []}),
            ("legacy", {"payload": []}),
            ("go", {"payload": "[]"}),
            ("go", {"payload": [], "amount": "4"}),
            ("go", {"payload": [], "shape": "16:9"}),
        ]
        for index, (action, inputs) in enumerate(cases):
            with self.subTest(index=index, action=action, inputs=inputs), self.assertRaises(ApiError) as caught:
                await self._start("plain_pkg", f"plain-bad-{index}", action=action, inputs=inputs)
            self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
        self.assertEqual(set(self.repo._runs), runs_before)
        self.assertEqual(len(self.worker.calls), calls_before)
        legal = await self._start("plain_pkg", "plain-ok", action="go", inputs={
            "payload": [], "amount": 4, "shape": "16:9 (Wide)"})
        self.assertEqual(legal.status, "completed")


class EmptyRegistryInputPolicyTests(unittest.IsolatedAsyncioTestCase):
    """Removing business contracts removes their input compatibility rules."""

    async def asyncSetUp(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionRegistry

        self.repo = MemoryPackageRepo()
        self.worker = _RecordingWorker()
        self.service = CodePackageService(
            self.repo, packages_root=PACKAGES_ROOT, js_worker=self.worker,  # type: ignore[arg-type]
            extensions=ExtensionRegistry(()),
        )
        self.principal = Principal("u-1", "Test", "admin", True)

    async def test_empty_registry_disables_legacy_defaults_aliases_and_conversions(self) -> None:
        cases = [
            ("drama-default", "drama_studio", None,
             {"series": "S", "episode_no": "1", "segment": "1",
              "target_seconds": "4", "dialogue": "[]", "ratio": "16:9"}, "inputs.action"),
            ("drama-alias", "drama_studio", "rebuild_episode",
             {"series": "S", "episode_no": "1"}, "inputs.action"),
            ("drama-number", "drama_studio", "assemble_episode",
             {"series": "S", "episode_no": "1", "target_seconds": "4"}, "inputs.target_seconds"),
            ("story-default", "story_video", None, {"ratio": "16:9"}, "inputs.action"),
            ("story-ratio", "story_video", "create_story_video", {"ratio": "16:9"}, "inputs.ratio"),
        ]
        for rid, package_id, action, inputs, path in cases:
            with self.subTest(rid=rid), self.assertRaises(ApiError) as caught:
                await self.service.start_run(
                    package_id,
                    StartPackageRunRequest(packageRunId=rid, action=action, inputs=inputs),
                    principal=self.principal,
                    enforce_package_acl=False,
                    enforce_input_contract=True,
                )
            self.assertEqual(caught.exception.code, "PACKAGE_INPUT_INVALID")
            self.assertEqual(caught.exception.details["fieldPath"], path)
        self.assertEqual(self.repo._runs, {})
        self.assertEqual(self.worker.calls, [])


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

    async def test_self_package_detail_exposes_concat_and_zero_defaults(self) -> None:
        response = await self.client.get("/api/v1/self/packages/drama_studio")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["inputDefaults"]["export_backend"], "concat")
        self.assertEqual(payload["inputDefaults"]["auto_j_cut_sec"], 0)
        self.assertIs(payload["inputDefaults"]["export_backend_fallback"], True)
        fields = {field["key"]: field for field in payload["fields"]}
        self.assertEqual(fields["export_backend"]["defaultValue"], "concat")
        self.assertEqual(fields["auto_j_cut_sec"]["defaultValue"], 0)
        self.assertIs(fields["export_backend_fallback"]["defaultValue"], True)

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

    async def test_http_package_and_root_mcp_share_policy_conversions(self) -> None:
        self.principal = Principal("u-1", "Test", "user", True, package_ids=("drama_studio",))
        inputs = {"series": "S", "episode_no": "1", "segment": "1",
                  "target_seconds": "4", "dialogue": "[]", "ratio": "16:9"}
        http_response = await self._start(
            "drama_studio", {"packageRunId": "policy-http-1", "action": "run_segment", "inputs": inputs})
        self.assertEqual(http_response.status_code, 200, http_response.text)
        self.assertEqual(http_response.json()["status"], "completed", http_response.text)
        http_sent = self.worker.calls[-1]["params"]["inputs"]
        self.assertEqual(http_sent["target_seconds"], 4)
        self.assertEqual(http_sent["dialogue"], "[]")
        self.assertEqual(http_sent["ratio"], "16:9 (Widescreen)")

        rpc = await self.client.post("/mcp/packages/drama_studio", json={
            "jsonrpc": "2.0", "id": 21, "method": "tools/call",
            "params": {"name": "produce_segment", "arguments": {**inputs, "clientRequestId": "policy-mcp-1"}}})
        self.assertEqual(rpc.status_code, 200, rpc.text)
        self.assertFalse(rpc.json()["result"]["isError"], rpc.text)
        mcp_sent = self.worker.calls[-1]["params"]["inputs"]
        self.assertEqual(mcp_sent, http_sent)

        root_rpc = await self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 22, "method": "tools/call",
            "params": {"name": "produce_segment", "arguments": {**inputs, "clientRequestId": "policy-root-1"}}})
        self.assertEqual(root_rpc.status_code, 200, root_rpc.text)
        self.assertFalse(root_rpc.json()["result"]["isError"], root_rpc.text)
        self.assertEqual(self.worker.calls[-1]["params"]["inputs"], http_sent)

    async def test_story_video_http_and_mcp_use_declared_default_and_ratio_policy(self) -> None:
        for role in ("user", "admin"):
            self.principal = Principal("u-1", "Test", role, True, package_ids=("story_video",))
            url = ("/api/v1/code-packages/story_video/runs" if role == "admin"
                   else "/api/v1/self/packages/story_video/runs")
            response = await self.client.post(url, json={
                "packageRunId": f"story-http-{role}",
                "inputs": {"ratio": "16:9", "cover_ratio": "9:16"}})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "completed", response.text)
            sent = self.worker.calls[-1]["params"]["inputs"]
            self.assertEqual(sent["ratio"], "16:9 (Widescreen)")
            self.assertEqual(sent["cover_ratio"], "9:16 (Portrait Widescreen)")

            rpc = await self.client.post("/mcp/packages/story_video", json={
                "jsonrpc": "2.0", "id": 31, "method": "tools/call",
                "params": {"name": "create_story_video", "arguments": {
                    "ratio": "16:9", "cover_ratio": "9:16", "clientRequestId": f"story-mcp-{role}"}}})
            self.assertEqual(rpc.status_code, 200, rpc.text)
            self.assertFalse(rpc.json()["result"]["isError"], rpc.text)
            mcp_sent = self.worker.calls[-1]["params"]["inputs"]
            self.assertEqual(mcp_sent["ratio"], "16:9 (Widescreen)")
            self.assertEqual(mcp_sent["cover_ratio"], "9:16 (Portrait Widescreen)")

        self.principal = Principal("u-1", "Test", "user", True, package_ids=("story_video",))
        root_rpc = await self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 32, "method": "tools/call",
            "params": {"name": "create_story_video", "arguments": {
                "ratio": "16:9", "cover_ratio": "9:16", "clientRequestId": "story-root-1"}}})
        self.assertEqual(root_rpc.status_code, 200, root_rpc.text)
        self.assertFalse(root_rpc.json()["result"]["isError"], root_rpc.text)
        root_sent = self.worker.calls[-1]["params"]["inputs"]
        self.assertEqual(root_sent["ratio"], "16:9 (Widescreen)")
        self.assertEqual(root_sent["cover_ratio"], "9:16 (Portrait Widescreen)")

    async def test_retired_story_actions_reach_real_package_handler_without_child_runs_or_charges(self) -> None:
        from backend.js_worker.client import BunJsWorkerClient

        self.principal = Principal("u-1", "Test", "user", True, package_ids=("story_video",))
        self.service._worker = BunJsWorkerClient()
        scene_calls: list[dict] = []

        async def record_scene(entry: dict, payload: dict, execution: object) -> dict:
            scene_calls.append({"entry": entry, "payload": payload})
            return {"status": "completed", "runId": "unexpected-child"}

        self.service._scene_runner = record_scene
        balance_before = await self.credit_service.balance("u-1")
        cases = (
            ("ideate_topics", {"idea": "一个误会引发的故事"}),
            ("write_story", {"series": "入口回归"}),
            ("adapt_source", {"series": "入口回归"}),
        )
        for index, (action, inputs) in enumerate(cases):
            with self.subTest(action=action):
                response = await self._start("story_video", {
                    "packageRunId": f"story-retired-{index}",
                    "action": action,
                    "inputs": inputs,
                })
                self.assertEqual(response.status_code, 200, response.text)
                payload = response.json()
                self.assertEqual(payload["status"], "failed", payload)
                self.assertEqual(payload["snapshot"]["error"]["code"], "STORY_CREATION_RETIRED")
                self.assertEqual(payload["settledCreditsUnits"], 0)
                stored = await self.pkg_repo.get_package_run(f"story-retired-{index}")
                self.assertIsNotNone(stored)
                self.assertEqual(stored.settled_credits, 0)
                ledger = await self.credit_repo.list_ledger(
                    "u-1", limit=100, after_created_at=None, after_entry_id=None
                )
                run_entries = {entry.kind: entry for entry in ledger if entry.ref_id == f"story-retired-{index}"}
                self.assertEqual(run_entries["reserve"].delta_units, -20)
                self.assertEqual(run_entries["settle"].delta_units, 20)

        self.assertEqual(scene_calls, [])
        self.assertEqual(set(self.pkg_repo._runs), {f"story-retired-{index}" for index in range(3)})
        balance_after = await self.credit_service.balance("u-1")
        self.assertEqual(balance_after.balance, balance_before.balance)
        self.assertEqual(balance_after.reserved or 0, 0)

    async def test_retired_story_actions_reach_mcp_handler_without_child_runs_or_charges(self) -> None:
        from backend.js_worker.client import BunJsWorkerClient

        self.principal = Principal("u-1", "Test", "user", True, package_ids=("story_video",))
        self.service._worker = BunJsWorkerClient()
        scene_calls: list[dict] = []

        async def record_scene(entry: dict, payload: dict, execution: object) -> dict:
            scene_calls.append({"entry": entry, "payload": payload})
            return {"status": "completed", "runId": "unexpected-child"}

        self.service._scene_runner = record_scene

        tools_payload = await self.client.post(
            "/mcp/packages/story_video",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        self.assertEqual(tools_payload.status_code, 200, tools_payload.text)
        tools = {tool["name"] for tool in tools_payload.json()["result"]["tools"]}
        for action in ("ideate_topics", "write_story", "adapt_source"):
            self.assertNotIn(action, tools)
        for action in ("create_story", "review_story", "generate_assets"):
            self.assertIn(action, tools)

        balance_before = await self.credit_service.balance("u-1")
        cases = (
            ("ideate_topics", {"idea": "一个误会引发的故事"}),
            ("write_story", {"series": "入口回归"}),
            ("adapt_source", {"series": "入口回归"}),
        )
        for index, (action, inputs) in enumerate(cases):
            with self.subTest(action=action):
                run_id = f"story-retired-mcp-{index}"
                response = await self.client.post(
                    "/mcp/packages/story_video",
                    json={
                        "jsonrpc": "2.0",
                        "id": 100 + index,
                        "method": "tools/call",
                        "params": {
                            "name": action,
                            "arguments": {**inputs, "clientRequestId": run_id},
                        },
                    },
                )
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()["result"]
                self.assertTrue(result["isError"], result)
                payload = result["structuredContent"]
                self.assertEqual(payload["error"]["code"], "STORY_CREATION_RETIRED")
                self.assertEqual(payload["data"]["status"], "failed")
                self.assertEqual(payload["data"]["settledCreditsUnits"], 0)
                stored = await self.pkg_repo.get_package_run(run_id)
                self.assertIsNotNone(stored)
                self.assertEqual(stored.settled_credits, 0)
                ledger = await self.credit_repo.list_ledger(
                    "u-1", limit=100, after_created_at=None, after_entry_id=None
                )
                run_entries = {entry.kind: entry for entry in ledger if entry.ref_id == run_id}
                self.assertEqual(run_entries["reserve"].delta_units, -20)
                self.assertEqual(run_entries["settle"].delta_units, 20)

        self.assertEqual(scene_calls, [])
        self.assertEqual(set(self.pkg_repo._runs), {f"story-retired-mcp-{index}" for index in range(3)})
        balance_after = await self.credit_service.balance("u-1")
        self.assertEqual(balance_after.balance, balance_before.balance)
        self.assertEqual(balance_after.reserved or 0, 0)

    async def test_http_and_mcp_reject_bad_policy_input_with_same_verdict_and_no_side_effects(self) -> None:
        self.principal = Principal("u-1", "Test", "user", True, package_ids=("drama_studio",))
        bad_inputs = {"series": "S", "episode_no": "1", "segment": "1", "target_seconds": " 4 "}
        http_response = await self._start(
            "drama_studio", {"packageRunId": "policy-bad-http", "action": "run_segment", "inputs": bad_inputs})
        self.assertEqual(http_response.status_code, 400, http_response.text)
        http_payload = http_response.json()
        self.assertEqual(http_payload["code"], "PACKAGE_INPUT_INVALID")
        self.assertEqual(http_payload["details"]["fieldPath"], "inputs.target_seconds")
        self.assertEqual(http_payload["details"]["actualType"], "string")
        self.assertEqual(self.pkg_repo._runs, {})
        self.assertEqual(self.worker.calls, [])
        balance = await self.credit_service.balance("u-1")
        self.assertEqual(balance.reserved or 0, 0)

        rpc = await self.client.post("/mcp/packages/drama_studio", json={
            "jsonrpc": "2.0", "id": 33, "method": "tools/call",
            "params": {"name": "produce_segment", "arguments": {**bad_inputs, "clientRequestId": "policy-bad-mcp"}}})
        self.assertEqual(rpc.status_code, 200, rpc.text)
        result = rpc.json()["result"]
        self.assertTrue(result["isError"], rpc.text)
        error = result["structuredContent"]["error"]
        self.assertEqual(error["code"], http_payload["code"])
        self.assertEqual(error["details"], http_payload["details"])
        self.assertEqual(self.pkg_repo._runs, {})
        self.assertEqual(self.worker.calls, [])
        balance = await self.credit_service.balance("u-1")
        self.assertEqual(balance.reserved or 0, 0)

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

    async def test_r3_legacy_optional_forms_reach_worker_unchanged_on_user_admin_and_mcp(self) -> None:
        cases = [
            ({"auto_j_cut_sec": "0.2", "export_backend": None}, "0.2", None),
            ({"auto_j_cut_sec": "", "export_backend": ""}, "", ""),
            ({"auto_j_cut_sec": None, "export_backend": "concat", "export_backend_fallback": False,
              "audio_limiter": False}, None, "concat"),
        ]
        for role in ("user", "admin"):
            url = "/api/v1/code-packages/drama_studio/runs" if role == "admin" else "/api/v1/self/packages/drama_studio/runs"
            self.principal = Principal("u-1", "Test", role, True, package_ids=("drama_studio",))
            for index, (legacy, expected_auto, expected_backend) in enumerate(cases):
                with self.subTest(entry="http", role=role, index=index):
                    response = await self.client.post(url, json={
                        "packageRunId": f"r3-{role}-{index}", "action": "assemble_episode",
                        "inputs": {"series": "S", "episode_no": "1", **legacy},
                    })
                    self.assertEqual(response.status_code, 200, response.text)
                    sent = self.worker.calls[-1]["params"]["inputs"]
                    self.assertEqual(sent["auto_j_cut_sec"], expected_auto)
                    self.assertEqual(sent["export_backend"], expected_backend)
        self.principal = Principal("u-1", "Test", "user", True, package_ids=("drama_studio",))
        for entry, url in (("package", "/mcp/packages/drama_studio"), ("root", "/mcp")):
            for index, (legacy, expected_auto, expected_backend) in enumerate(cases):
                with self.subTest(entry=f"mcp-{entry}", index=index):
                    before = len(self.worker.calls)
                    rpc = await self.client.post(url, json={
                        "jsonrpc": "2.0", "id": f"r3-mcp-{entry}-{index}", "method": "tools/call",
                        "params": {"name": "assemble_episode", "arguments": {
                            "series": "S", "episode_no": "1", **legacy, "clientRequestId": f"r3-mcp-{entry}-{index}",
                        }},
                    })
                    self.assertFalse(rpc.json()["result"]["isError"], rpc.text)
                    self.assertEqual(len(self.worker.calls), before + 1)
                    sent = self.worker.calls[-1]["params"]["inputs"]
                    self.assertEqual(sent["auto_j_cut_sec"], expected_auto)
                    self.assertEqual(sent["export_backend"], expected_backend)
        before_runs = len(self.pkg_repo._runs)
        before_calls = len(self.worker.calls)
        for role in ("user", "admin"):
            with self.subTest(entry="invalid-http", role=role):
                self.principal = Principal("u-1", "Test", role, True, package_ids=("drama_studio",))
                url = "/api/v1/code-packages/drama_studio/runs" if role == "admin" else "/api/v1/self/packages/drama_studio/runs"
                rejected = await self.client.post(url, json={
                    "packageRunId": f"r3-invalid-space-{role}", "action": "assemble_episode",
                    "inputs": {"series": "S", "episode_no": "1", "export_backend": " "},
                })
                self.assertEqual(rejected.status_code, 400)
                self.assertEqual(rejected.json()["code"], "PACKAGE_INPUT_INVALID")
                self.assertEqual(len(self.pkg_repo._runs), before_runs)
                self.assertEqual(len(self.worker.calls), before_calls)
        self.principal = Principal("u-1", "Test", "user", True, package_ids=("drama_studio",))
        for entry, url in (("package", "/mcp/packages/drama_studio"), ("root", "/mcp")):
            rpc = await self.client.post(url, json={
                "jsonrpc": "2.0", "id": f"r3-invalid-mcp-{entry}", "method": "tools/call",
                "params": {"name": "assemble_episode", "arguments": {
                    "series": "S", "episode_no": "1", "export_backend": " ", "clientRequestId": f"r3-invalid-mcp-{entry}",
                }},
            })
            self.assertTrue(rpc.json()["result"]["isError"], rpc.text)
            self.assertEqual(rpc.json()["result"]["structuredContent"]["error"]["code"], "PACKAGE_INPUT_INVALID")
            self.assertEqual(len(self.pkg_repo._runs), before_runs)
            self.assertEqual(len(self.worker.calls), before_calls)


if __name__ == "__main__":
    unittest.main()
