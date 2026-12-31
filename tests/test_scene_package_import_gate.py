"""Behavioral controls for the AST-only scene-package gate (never run fixtures)."""

from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "scene-package-import-gate.mjs"
FIXTURES = ROOT / "tests" / "fixtures"
# Independent walker contract, not imported from the checker.
EXTENSIONS = {".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx"}
UI_FILES = (
    "drama_studio/admin-ui/app.mjs",
    "drama_studio/admin-ui/owner-episodes.mjs",
    "story_video/admin-ui/app.mjs",
    "ugc_commerce/admin-ui/app.mjs",
)
LEGACY = "legacy/story_video/index-v2.mjs"


def source_inventory(root):
    """Walk independently; only an ancestor named test or *.test.mjs is excluded."""
    scanned, skipped = [], []
    for directory, _, files in os.walk(root):
        for name in files:
            file = Path(directory) / name
            if file.suffix.lower() not in EXTENSIONS:
                continue
            relative = file.relative_to(root)
            excluded = "test" in relative.parts[:-1] or name.lower().endswith(".test.mjs")
            (skipped if excluded else scanned).append(relative.as_posix())
    return sorted(scanned), sorted(skipped)


class ScenePackageImportGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bun = shutil.which("bun")
        if cls.bun is None:
            raise AssertionError("Bun is required for the scene-package gate; missing Bun must fail, not skip")

    def setUp(self):
        temporary = TemporaryDirectory(prefix="scene-import-gate-", dir=FIXTURES)
        self.addCleanup(temporary.cleanup)
        self.probe = Path(temporary.name)

    def write(self, relative, text):
        file = self.probe / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        return file

    def admin_manifest(self, package="drama_studio", *, enabled=True, entry="admin-ui/index.html"):
        self.write(f"{package}/package.json", json.dumps({
            "zaneScenePackage": {"adminRuns": {"enabled": enabled, "uiEntry": entry}},
        }))

    def check(self, root=None, expected_code=0):
        result = subprocess.run(
            [self.bun, str(CHECKER), "--root", str(root if root is not None else self.probe)],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, expected_code, result.stdout + result.stderr)
        try:
            report = json.loads(result.stdout)
        except json.JSONDecodeError:
            self.fail("checker must emit a JSON report even on scan errors: " + result.stdout + result.stderr)
        for field in ("scannedFiles", "skippedFiles", "rawFindings", "exemptions", "violations", "diagnostics"):
            self.assertIsInstance(report[field], list, field)
        def finding_key(finding):
            return tuple(finding[field] for field in ("file", "line", "column", "rule", "specifier", "kind"))
        self.assertEqual(Counter(map(finding_key, report["rawFindings"])),
                         Counter(map(finding_key, report["exemptions"])) +
                         Counter(map(finding_key, report["violations"])))
        return report

    def forbidden(self, source, specifier, *, file="new_package/index.mjs", line=1, column=None):
        self.write(file, source)
        report = self.check(expected_code=1)
        self.assertEqual(report["scannedFiles"], [file])
        self.assertEqual(report["diagnostics"], [])
        self.assertEqual(report["exemptions"], [])
        self.assertEqual(len(report["violations"]), 1, report)
        finding = report["violations"][0]
        self.assertEqual((finding["file"], finding["line"], finding["rule"], finding["specifier"]),
                         (file, line, "forbidden-module", specifier))
        self.assertGreater(finding["column"], 0)
        if column is not None:
            self.assertEqual(finding["column"], column)
        return report

    def test_real_baseline_matches_independent_walker_and_accounts_for_exceptions(self):
        scene_root = ROOT / "scene-packages"
        scanned, skipped = source_inventory(scene_root)
        self.assertTrue(scanned, "a zero-source baseline is not evidence")
        report = self.check(scene_root)
        self.assertEqual(report["scannedFiles"], scanned)
        self.assertEqual(report["skippedFiles"], skipped)
        self.assertEqual(report["skippedTestFiles"], len(skipped))
        if (scene_root / LEGACY).is_file():
            self.assertIn(LEGACY, scanned, "archived source must remain in scan scope")
        self.assertEqual(report["violations"], [])
        self.assertEqual(report["diagnostics"], [])
        # Counts are observed, not frozen: removing a legitimate UI fetch must
        # not fail the gate. The fixture tests pin the exact exemption policy.
        for finding in report["exemptions"]:
            if finding["file"] == LEGACY:
                self.assertEqual((finding["rule"], finding["kind"], finding["specifier"], finding["line"]),
                                 ("forbidden-module", "static-import", "node:fs/promises", 1))
                self.assertFalse((scene_root / "legacy/package.json").exists())
                self.assertFalse((scene_root / "legacy/story_video/package.json").exists())
            else:
                self.assertIn(finding["file"], UI_FILES)
                self.assertEqual((finding["rule"], finding["kind"], finding["specifier"]),
                                 ("bare-fetch", "fetch-call", "fetch"))

    def test_dynamic_node_fs_without_manifest_has_exact_location(self):
        self.forbidden('// inert text\n  import("node:fs");\n', "node:fs", line=2, column=10)

    def test_static_default_import(self):
        self.forbidden('import fs from "node:fs";', "node:fs", column=16)

    def test_static_side_effect_import(self):
        self.forbidden('import "node:child_process";', "node:child_process")

    def test_reexport_named_and_star(self):
        for source, specifier in (( 'export { readFile } from "fs";', "fs"),
                                  ('export * from "node:https";', "node:https")):
            with self.subTest(specifier=specifier):
                self.forbidden(source, specifier)

    def test_native_aliases_and_arbitrary_subpaths(self):
        # Literal negative controls: never enumerate the checker's forbidden table.
        modules = ("fs/x", "node:fs/x", "fs/promises", "child_process/x", "node:child_process/x",
                   "http/x", "node:http/x", "https", "node:https", "http2", "node:http2/x",
                   "net", "node:net/x", "tls", "node:tls/x", "dgram", "node:dgram/x",
                   "dns/promises", "node:worker_threads", "cluster", "vm", "module",
                   "inspector", "v8", "process", "os", "tty", "readline/promises", "sqlite", "bun")
        for specifier in modules:
            with self.subTest(specifier=specifier):
                self.forbidden(f'import "{specifier}";', specifier)

    def test_http_client_packages_and_subpaths(self):
        for specifier in ("axios", "axios/lib/x", "node-fetch", "got/x", "undici", "ky",
                          "superagent", "request", "ws", "socket.io-client", "cross-fetch", "isomorphic-fetch"):
            with self.subTest(specifier=specifier):
                self.forbidden(f'import "{specifier}";', specifier)

    def test_dynamic_template_and_literal_require(self):
        for source, specifier in (('import(`node:fs`);', "node:fs"),
                                  ('require("child_process");', "child_process"),
                                  ('require(`http`);', "http")):
            with self.subTest(source=source):
                self.forbidden(source, specifier)

    def test_typescript_import_equals_and_type_reexport(self):
        self.forbidden('import fs = require("fs");', "fs", file="new_package/index.ts")
        self.forbidden('export type { X } from "node:fs";', "node:fs", file="new_package/index.ts")

    def test_parser_decodes_escaped_module_literal(self):
        self.forbidden(r'import("node:\x66s");', "node:fs")

    def test_typescript_and_jsx_use_their_source_grammar(self):
        self.write("new_package/index.ts", 'const value: number = 1; import type { X } from "fs";')
        self.write("new_package/view.jsx", 'const view = <div>{fetch("/inert")}</div>;')
        report = self.check(expected_code=1)
        self.assertEqual(report["diagnostics"], [])
        self.assertEqual({f["rule"] for f in report["violations"]}, {"forbidden-module", "bare-fetch"})

    def test_nonliteral_dynamic_specifiers_are_unverifiable_not_classified_modules(self):
        for source in ('import(name);', 'require(name);', 'import(`node:${name}`);',
                       'import("node:" + "fs");', 'require();'):
            with self.subTest(source=source):
                self.write("new_package/index.mjs", source)
                report = self.check(expected_code=1)
                self.assertEqual(report["exemptions"], [])
                self.assertEqual(report["diagnostics"], [])
                self.assertEqual(len(report["violations"]), 1)
                finding = report["violations"][0]
                self.assertEqual(finding["rule"], "unverifiable-dynamic-specifier")
                self.assertIsNone(finding["specifier"])

    def test_bare_fetch_has_exact_location(self):
        self.write("new_package/index.mjs", '// comment\n  fetch("/not-executed");')
        report = self.check(expected_code=1)
        self.assertEqual(len(report["violations"]), 1)
        finding = report["violations"][0]
        self.assertEqual((finding["file"], finding["line"], finding["column"], finding["rule"]),
                         ("new_package/index.mjs", 2, 3, "bare-fetch"))

    def test_global_fetch_members_are_detected(self):
        calls = ('globalThis.fetch("/inert");', 'window.fetch("/inert");', 'self.fetch("/inert");',
                 'globalThis["fetch"]("/inert");', 'self[`fetch`]("/inert");')
        self.write("new_package/index.mjs", '\n'.join(calls))
        report = self.check(expected_code=1)
        self.assertEqual([f["rule"] for f in report["violations"]], ["bare-fetch"] * 5)

    def test_sdk_fetch_platform_methods_and_similar_package_names_are_safe(self):
        self.write("new_package/index.mjs", '''
import path from "node:path";
import x from "axios-extra";
import y from "@example/axios";
import z from "./fs/x";
sdk.fetch("inert"); platform.api.fetch("inert"); obj.fetch();
''')
        report = self.check()
        self.assertEqual(report["rawFindings"], [])
        self.assertEqual(report["diagnostics"], [])

    def test_comments_strings_and_regex_are_not_nodes(self):
        self.write("new_package/index.mjs", '''
// import("node:fs"); fetch("inert");
/* require("child_process"); export * from "http"; */
const a = 'import("node:fs"); fetch("inert");';
const b = `require("fs") fetch("inert")`;
const c = /import\\("node:fs"\\)|fetch\\(/;
''')
        report = self.check()
        self.assertEqual(report["rawFindings"], [])
        self.assertEqual(report["diagnostics"], [])

    def test_unreachable_real_nodes_are_still_findings(self):
        self.write("new_package/index.mjs", 'if (false) { import("node:fs"); fetch("/inert"); }')
        report = self.check(expected_code=1)
        self.assertEqual({f["rule"] for f in report["violations"]}, {"forbidden-module", "bare-fetch"})

    def test_test_ancestors_and_test_mjs_are_excluded_but_safe_source_is_scanned(self):
        safe = "new_package/index.mjs"
        excluded = ("test/top.mjs", "new_package/lib/test/deep/danger.ts", "new_package/lib/helper.test.mjs")
        self.write(safe, 'export const value = 1;')
        for file in excluded:
            self.write(file, 'import("node:fs"); fetch("/inert");')
        report = self.check()
        self.assertEqual(report["scannedFiles"], [safe])
        self.assertEqual(report["skippedFiles"], sorted(excluded))
        self.assertEqual(report["skippedTestFiles"], 3)
        self.assertEqual(report["rawFindings"], [])
        self.assertEqual(source_inventory(self.probe), ([safe], sorted(excluded)))

    def test_other_test_like_names_and_all_source_extensions_remain_in_scope(self):
        for index, extension in enumerate(sorted(EXTENSIONS)):
            self.write(f"new_package/tests/source{index}{extension}", 'export const value = 1;')
        self.write("new_package/helper.test.ts", 'export const value = 1;')
        report = self.check()
        self.assertEqual(report["scannedFiles"], source_inventory(self.probe)[0])
        self.assertEqual(len(report["scannedFiles"]), 9)
        self.assertEqual(report["skippedTestFiles"], 0)

    def test_missing_root_fails_with_json_diagnostic(self):
        report = self.check(self.probe / "missing", expected_code=2)
        self.assertTrue(report["diagnostics"])
        self.assertEqual(report["scannedFiles"], [])

    def test_empty_or_only_test_source_scan_fails_closed(self):
        for only_tests in (False, True):
            with self.subTest(only_tests=only_tests):
                if only_tests:
                    self.write("test/inert.mjs", 'export const value = 1;')
                report = self.check(expected_code=2)
                self.assertEqual(report["scannedFiles"], [])
                self.assertIn("empty-scan", {d["rule"] for d in report["diagnostics"]})

    def test_parse_diagnostics_fail_closed_with_location_even_in_allowlisted_file(self):
        self.admin_manifest()
        self.write(UI_FILES[0], 'const broken = ;\nfetch("/inert");')
        report = self.check(expected_code=2)
        diagnostic = report["diagnostics"][0]
        self.assertEqual((diagnostic["file"], diagnostic["rule"], diagnostic["line"]),
                         (UI_FILES[0], "parse-error", 1))
        self.assertGreater(diagnostic["column"], 0)
        self.assertIsInstance(diagnostic["code"], int)

    def test_only_three_explicit_ui_files_allow_bare_fetch_in_manifest_context(self):
        self.admin_manifest("drama_studio")
        self.admin_manifest("story_video")
        self.admin_manifest("ugc_commerce")
        for file in UI_FILES:
            self.write(file, 'fetch("/inert");')
        report = self.check()
        self.assertEqual(len(report["rawFindings"]), len(UI_FILES))
        self.assertEqual({f["file"] for f in report["exemptions"]}, set(UI_FILES))

    def test_ui_allowlist_does_not_allow_other_files_or_other_packages(self):
        self.admin_manifest("drama_studio")
        self.admin_manifest("new_package")
        self.write("drama_studio/admin-ui/extra.mjs", 'fetch("/inert");')
        self.write("new_package/admin-ui/app.mjs", 'fetch("/inert");')
        report = self.check(expected_code=1)
        self.assertEqual(len(report["violations"]), 2)
        self.assertEqual(report["exemptions"], [])

    def test_ui_allowlist_does_not_allow_modules_dynamic_specifiers_or_global_fetch(self):
        self.admin_manifest()
        self.write(UI_FILES[0], 'import "node:fs"; import("http"); import(name); globalThis.fetch("/inert");')
        report = self.check(expected_code=1)
        self.assertEqual(len(report["violations"]), 4)
        self.assertEqual(report["exemptions"], [])

    def test_websocket_constructor_is_not_exempted_by_ui_or_legacy_context(self):
        self.admin_manifest()
        self.write(UI_FILES[0], 'new WebSocket("inert");')
        self.write(LEGACY, 'new globalThis.WebSocket("inert");')
        report = self.check(expected_code=1)
        self.assertEqual([f["rule"] for f in report["violations"]], ["forbidden-global"] * 2)
        self.assertEqual(report["exemptions"], [])

    def test_legacy_static_exception_does_not_cover_fetch_or_dynamic_import(self):
        self.write(LEGACY, 'import fs from "node:fs/promises";\nfetch("/inert"); import("node:fs/promises");')
        report = self.check(expected_code=1)
        self.assertEqual(len(report["rawFindings"]), 3)
        self.assertEqual(len(report["exemptions"]), 1)
        self.assertEqual({f["rule"] for f in report["violations"]}, {"bare-fetch", "forbidden-module"})

    def test_ui_context_missing_disabled_wrong_entry_or_invalid_manifest_does_not_exempt(self):
        for context in ("missing", "disabled", "wrong-entry", "invalid"):
            with self.subTest(context=context), TemporaryDirectory(prefix="scene-import-gate-", dir=FIXTURES) as tmp:
                root = Path(tmp)
                file = root / UI_FILES[0]
                file.parent.mkdir(parents=True)
                file.write_text('fetch("/inert");', encoding="utf-8")
                manifest = root / "drama_studio/package.json"
                if context == "invalid":
                    manifest.write_text('{ invalid', encoding="utf-8")
                elif context != "missing":
                    manifest.write_text(json.dumps({"zaneScenePackage": {"adminRuns": {
                        "enabled": context != "disabled",
                        "uiEntry": "other/index.html" if context == "wrong-entry" else "admin-ui/index.html",
                    }}}), encoding="utf-8")
                report = self.check(root, expected_code=1)
                self.assertEqual(len(report["violations"]), 1)
                self.assertEqual(report["exemptions"], [])

    def test_archived_v2_first_line_static_import_is_one_narrow_exception(self):
        self.write(LEGACY, 'import fs from "node:fs/promises";\nexport const value = 1;')
        report = self.check()
        self.assertEqual(report["scannedFiles"], [LEGACY])
        self.assertEqual(len(report["rawFindings"]), 1)
        self.assertEqual(len(report["exemptions"]), 1)
        self.assertEqual(report["exemptions"][0]["specifier"], "node:fs/promises")

    def test_legacy_top_level_or_nested_manifest_presence_revokes_exception(self):
        for manifest in ("legacy/package.json", "legacy/story_video/package.json"):
            with self.subTest(manifest=manifest):
                file = self.write(manifest, '{}')  # Presence alone matters, not zaneScenePackage.
                try:
                    self.forbidden('import fs from "node:fs/promises";', "node:fs/promises", file=LEGACY)
                finally:
                    file.unlink()

    def test_legacy_dynamic_reexport_require_other_file_or_other_module_never_exempt(self):
        for source, specifier, file in (
            ('import("node:fs/promises");', "node:fs/promises", LEGACY),
            ('require("node:fs/promises");', "node:fs/promises", LEGACY),
            ('export * from "node:fs/promises";', "node:fs/promises", LEGACY),
            ('import fs from "node:fs";', "node:fs", LEGACY),
        ):
            with self.subTest(source=source):
                self.forbidden(source, specifier, file=file)
        self.write(LEGACY, 'export const value = 1;')
        self.write("legacy/story_video/other.mjs", 'import fs from "node:fs/promises";')
        report = self.check(expected_code=1)
        self.assertEqual(report["violations"][0]["file"], "legacy/story_video/other.mjs")
        self.assertEqual(report["exemptions"], [])

    def test_legacy_exception_cannot_cover_second_import_or_moved_line(self):
        self.write(LEGACY, 'import fs from "node:fs/promises"; import other from "node:fs/promises";')
        report = self.check(expected_code=1)
        self.assertEqual(len(report["rawFindings"]), 2)
        self.assertEqual(len(report["exemptions"]), 1)
        self.assertEqual(len(report["violations"]), 1)
        self.forbidden('// moved\nimport fs from "node:fs/promises";', "node:fs/promises", file=LEGACY, line=2)


if __name__ == "__main__":
    unittest.main()
