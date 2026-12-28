"""Offline coverage. No real secrets, user profiles, generated tasks or workbench services."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from backend.domains.packages import episode_credentials as ec
from backend.domains.packages.operator_episode import resolve_scope

# Public test strings, deliberately unusable in production. All files are temporary.
R = "unit-test-value-read-" * 3
W = "unit-test-value-oper-" * 3


class CredentialPolicyTests(unittest.TestCase):
    def test_schema_rejects_unknown_duplicate_and_malformed_fields(self):
        for blob in (b"", b"\xff", b"[]", b"{}", b'{"ops":null}', b'{"ops":"short"}',
                     json.dumps({"extra": R}).encode(), json.dumps({"read": R, "ops": R}).encode(),
                     ('{"ops":"%s","ops":"%s"}' % (R, W)).encode(),
                     json.dumps({"ops": "x\n" * 22}).encode(), json.dumps({"ops": "A" * 513}).encode(),
                     b" " * 2050):
            with self.subTest(size=len(blob)), self.assertRaises(ValueError):
                ec._parse(blob)
        self.assertEqual(ec._parse(json.dumps({"ops": W}).encode()), ("", W))
        self.assertEqual(ec._parse(json.dumps({"read": R}).encode()), (R, ""))

    def test_acl_owner_replacement_and_contents(self):
        u = "synthetic-user"
        self.assertTrue(ec._allowed_acl(u, [(u, 0x1f01ff), ("other", 0x120089)], u, private=False))
        self.assertFalse(ec._allowed_acl("other", [], u, private=False))
        self.assertFalse(ec._allowed_acl(u, [("other", 1)], u, private=True))
        for mask in (0x40, 0x10000, 0x100, 0x10, 0x40000, 0x80000, 0x40000000, 0x10000000):
            self.assertFalse(ec._allowed_acl(u, [("other", mask)], u, private=False))

    def test_no_fallback_and_legacy_mode(self):
        with (patch.dict(os.environ, {ec.READ: R, ec.OPS: W, ec.MODE:"env"}),
              patch.object(ec, "_private_claimed", return_value=False), patch.object(ec, "_read_private") as read):
            self.assertEqual(resolve_scope(R), "admin_safe")
            self.assertEqual(resolve_scope(W), "admin_ops")
            read.assert_not_called()
            os.environ[ec.MODE] = "windows-private"
            read.side_effect = PermissionError("fixture - never echoed")
            self.assertIsNone(resolve_scope(R))
            self.assertIsNone(resolve_scope(W))
            read.reset_mock()
            self.assertIsNone(resolve_scope(None))
            read.assert_not_called()
            os.environ[ec.MODE] = "bogus"
            self.assertIsNone(resolve_scope(W))
            read.assert_not_called()


def _icacls(path, *args):
    cmd = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
    subprocess.run([str(cmd), str(path), *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@contextmanager
def private_fixture():
    # Exclusive, random fixture under the OS system volume, never the deployment directory.
    # Tests keep the *real* ancestor ACL and native open-handle checks intact.
    with tempfile.TemporaryDirectory(dir=ec._system_volume(), prefix="zane-fixture-episode-") as tmp:
        root = Path(tmp)
        account = ec._WindowsACL().account
        # CPython can add explicit logon-session ACEs to a new temp directory. Remove them
        # while the empty test fixture holds no data, then apply the exact intended DACL.
        _icacls(root, "/reset")
        _icacls(root, "/inheritance:r", "/grant:r", f"*{account}:(OI)(CI)F",
                "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F")
        with patch.object(ec, "_directory_for_account", return_value=root.name):
            yield root / ec._FILENAME


@unittest.skipUnless(os.name == "nt", "native Windows handle/DACL checks")
class WindowsPrivateCredentialTests(unittest.TestCase):
    def test_missing_then_rotation_no_credential_cache(self):
        with private_fixture() as path, patch.dict(os.environ, {ec.MODE:"windows-private", ec.OPS:R}):
            self.assertIsNone(resolve_scope(R))
            path.write_text(json.dumps({"ops": W}), encoding="ascii")
            self.assertEqual(ec._read_private(), ("", W))
            self.assertEqual(resolve_scope(W), "admin_ops")
            path.write_text(json.dumps({"read": R}), encoding="ascii")
            self.assertEqual(resolve_scope(R), "admin_safe")
            self.assertIsNone(resolve_scope(W))
            path.unlink()
            self.assertIsNone(resolve_scope(R))

    def test_existing_reserved_directory_cannot_downgrade_to_shared_env(self):
        with private_fixture() as path, patch.dict(os.environ, {ec.MODE:"env", ec.OPS:R}):
            self.assertIsNone(resolve_scope(R))
            path.write_text(json.dumps({"ops": W}), encoding="ascii")
            self.assertEqual(resolve_scope(W), "admin_ops")
            self.assertIsNone(resolve_scope(R))
            path.unlink()
            self.assertIsNone(resolve_scope(R))
            path.write_text("{broken", encoding="ascii")
            self.assertIsNone(resolve_scope(R))

    def test_explicit_private_mode_does_not_downgrade_if_directory_is_removed(self):
        with private_fixture() as path, patch.dict(os.environ, {ec.MODE:"windows-private", ec.OPS:R}):
            path.write_text(json.dumps({"ops": W}), encoding="ascii")
            self.assertEqual(resolve_scope(W), "admin_ops")
            path.unlink()
            path.parent.rmdir()  # empty temporary test folder only
            self.assertIsNone(resolve_scope(R))
            self.assertIsNone(resolve_scope(W))

    def test_public_read_or_replace_denied(self):
        with private_fixture() as key, patch.dict(os.environ, {ec.MODE:"windows-private", ec.OPS:W}):
            key.write_text(json.dumps({"ops": W}), encoding="ascii")
            _icacls(key, "/grant", "*S-1-5-32-545:R")
            self.assertIsNone(resolve_scope(W))
            _icacls(key, "/remove:g", "*S-1-5-32-545")
            self.assertEqual(resolve_scope(W), "admin_ops")
            # The intermediate folder would allow replacing its child even if the file itself stays private.
            _icacls(key.parent, "/grant", "*S-1-5-32-545:(DC)")
            self.assertIsNone(resolve_scope(W))

    def test_hardlinked_file_and_reparse_directory_denied(self):
        with private_fixture() as key, patch.dict(os.environ, {ec.MODE:"windows-private", ec.OPS:W}):
            key.write_text(json.dumps({"ops": W}), encoding="ascii")
            other = key.with_suffix(".other")
            os.link(key, other)
            self.assertIsNone(resolve_scope(W))
            other.unlink()
            self.assertEqual(resolve_scope(W), "admin_ops")
            original = key.parent
            real = original.with_name(original.name + "-real")
            original.rename(real)
            subprocess.run([os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), "/d", "/c",
                            "mklink", "/j", str(original), str(real)], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                self.assertIsNone(resolve_scope(W))
            finally:
                original.rmdir()  # remove only the temporary junction
                real.rename(original)  # let TemporaryDirectory clean its own original path
