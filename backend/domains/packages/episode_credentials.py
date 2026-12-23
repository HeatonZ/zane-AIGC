"""Private credential source for the existing local episode tools. No generic file/config API."""
from __future__ import annotations

from contextlib import ExitStack
import ctypes as ct
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import stat

from backend.core.windows_files import open_pinned_windows_file

READ = "ZANE_DRAMA_ADMIN_READ_KEY"
OPS = "ZANE_DRAMA_ADMIN_OPS_KEY"
MODE = "ZANE_DRAMA_ADMIN_KEY_SOURCE"
_FILENAME = "keys.json"
_MAX_BYTES = 2048
_SYSTEM = "S-1-5-18"
_ADMINS = "S-1-5-32-544"
_TRUSTED_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"


def _parse(blob: bytes) -> tuple[str, str]:
    def unique(items):
        obj = dict(items)
        if len(items) != len(obj):
            raise ValueError
        return obj

    if not 0 < len(blob) <= _MAX_BYTES:
        raise ValueError
    obj = json.loads(blob.decode("ascii"), object_pairs_hook=unique)
    if not isinstance(obj, dict) or not obj or not set(obj) <= {"read", "ops"}:
        raise ValueError
    if any(not isinstance(s, str) or not 32 <= len(s) <= 512 or
           not all(0x21 <= ord(c) <= 0x7e for c in s) for s in obj.values()):
        raise ValueError
    if obj.get("read") == obj.get("ops"):
        raise ValueError
    return obj.get("read", ""), obj.get("ops", "")


def _allowed_acl(owner: str, aces, account: str, *, private: bool) -> bool:
    trusted = {account, _SYSTEM, _ADMINS}
    if not private:
        trusted.add(_TRUSTED_INSTALLER)  # OS-owned drive/profile ancestors only
    if owner not in trusted:
        return False
    # Ancestors may be listable (e.g. C:\Users). With pinned existing children,
    # CreateFile/CreateDirectory by itself cannot replace them. DELETE_CHILD,
    # DELETE, DACL/owner or attribute/EA writes, however, are disqualifying.
    unsafe_ancestor = 0x40000000 | 0x10000000 | 0x80000 | 0x40000 | 0x10000 | 0x100 | 0x40 | 0x10
    for sid, mask in aces:
        if sid not in trusted and (mask & (~0x120000 if private else unsafe_ancestor)):
            return False
    return True


class _WindowsACL:
    """Small read-only Win32 adapter. Security descriptors come from pinned handles, not names."""
    def __init__(self):
        self.ad = ct.WinDLL("advapi32", use_last_error=True)
        self.k = ct.WinDLL("kernel32", use_last_error=True)
        ptr, pp = w.LPVOID, ct.POINTER(w.LPVOID)
        self.ad.GetSecurityInfo.argtypes = (w.HANDLE, w.DWORD, w.DWORD, pp, pp, pp, pp, pp)
        self.ad.GetSecurityInfo.restype = w.DWORD
        self.ad.GetAce.argtypes = (ptr, w.DWORD, pp)
        self.ad.GetAclInformation.argtypes = (ptr, ptr, w.DWORD, w.DWORD)
        self.ad.ConvertSidToStringSidW.argtypes = (ptr, ct.POINTER(w.LPWSTR))
        self.ad.GetTokenInformation.argtypes = (w.HANDLE, w.DWORD, ptr, w.DWORD, ct.POINTER(w.DWORD))
        self.ad.OpenProcessToken.argtypes = (w.HANDLE, w.DWORD, ct.POINTER(w.HANDLE))
        self.k.GetCurrentProcess.restype = w.HANDLE
        self.k.CloseHandle.argtypes = (w.HANDLE,)
        self.k.LocalFree.argtypes = (ptr,)
        self.k.LocalFree.restype = ptr
        self.account = self._account()

    def _sid(self, ptr):
        s = w.LPWSTR()
        if not ptr or not self.ad.ConvertSidToStringSidW(ptr, ct.byref(s)):
            raise PermissionError
        try:
            return s.value
        finally:
            self.k.LocalFree(ct.cast(s, w.LPVOID))

    def _account(self):
        token = w.HANDLE()
        if not self.ad.OpenProcessToken(self.k.GetCurrentProcess(), 8, ct.byref(token)):  # TOKEN_QUERY
            raise PermissionError
        try:
            size = w.DWORD()
            self.ad.GetTokenInformation(token, 1, None, 0, ct.byref(size))
            if not 0 < size.value <= 65536:
                raise PermissionError
            buf = ct.create_string_buffer(size.value)
            if not self.ad.GetTokenInformation(token, 1, buf, len(buf), ct.byref(size)):
                raise PermissionError
            return self._sid(w.LPVOID.from_buffer(buf).value)
        finally:
            self.k.CloseHandle(token)

    def check(self, handle, *, private):
        owner, acl, sd = w.LPVOID(), w.LPVOID(), w.LPVOID()
        if self.ad.GetSecurityInfo(handle, 1, 5, ct.byref(owner), None, ct.byref(acl), None, ct.byref(sd)):
            raise PermissionError
        try:
            # NULL DACL grants everyone access. Unknown/object/callback grants fail closed.
            size = (w.DWORD * 3)()
            if not acl or not self.ad.GetAclInformation(acl, size, ct.sizeof(size), 2):
                raise PermissionError
            aces = []
            for n in range(size[0]):
                p = w.LPVOID()
                if not self.ad.GetAce(acl, n, ct.byref(p)) or not p.value:
                    raise PermissionError
                kind, flags = (ct.c_ubyte * 2).from_address(p.value)
                if flags & 0x08 or kind == 1:  # INHERIT_ONLY or deny; don't rely on deny overriding an allow
                    continue
                if kind != 0:
                    raise PermissionError
                mask = w.DWORD.from_address(p.value + 4).value
                aces.append((self._sid(p.value + 8), mask))
            if not _allowed_acl(self._sid(owner), aces, self.account, private=private):
                raise PermissionError
        finally:
            self.k.LocalFree(sd)


def _system_volume() -> Path:
    # Use the OS, not LOCALAPPDATA, SYSTEMDRIVE, a profile junction or a URL/CLI path.
    api = ct.WinDLL("kernel32", use_last_error=True).GetSystemWindowsDirectoryW
    api.argtypes = (w.LPWSTR, w.UINT)
    api.restype = w.UINT
    buf = ct.create_unicode_buffer(32768)
    if not 0 < api(buf, len(buf)) < len(buf):
        raise PermissionError
    root = Path(buf.value)
    if (not root.is_absolute() or len(root.drive) != 2 or not root.drive[0].isascii()
            or not root.drive[0].isalpha() or root.drive[1] != ":"):
        raise PermissionError
    return Path(root.anchor)


def _directory_for_account(account: str) -> str:
    # 'account' comes exclusively from the current process token (ConvertSidToStringSidW).
    return "ZaneWorkbench-EpisodeOperator-" + account


def _read_private() -> tuple[str, str]:
    if os.name != "nt":
        raise PermissionError
    acl = _WindowsACL()
    root = _system_volume()
    components = (_directory_for_account(acl.account), _FILENAME)
    protected = root / components[0]
    with ExitStack() as stack:
        def check(handle, path, leaf):
            acl.check(handle, private=leaf or path == protected)

        source = stack.enter_context(open_pinned_windows_file(root, components, stack, inspect_handle=check))
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_BYTES:
            raise PermissionError
        return _parse(source.read(_MAX_BYTES + 1))


def _private_claimed() -> bool:
    if os.name != "nt":
        return False
    root = _system_volume()
    target = root / _directory_for_account(_WindowsACL().account)
    try:
        target.lstat()  # presence only, not approval; pinned verification follows
    except FileNotFoundError:
        return False
    return True


def configured_keys() -> tuple[str, str]:
    mode = os.environ.get(MODE, "env")
    try:
        if mode not in {"env", "windows-private"}:
            return "", ""
        if mode == "windows-private" or _private_claimed():
            # A present reserved directory is an operator's opt-in. Even if the legacy
            # environment says "env", an invalid/dangling/unreadable private store cannot downgrade.
            return _read_private()
        return os.environ.get(READ, ""), os.environ.get(OPS, "")
    except (OSError, ValueError, RuntimeError, OverflowError):
        return "", ""  # ordinary generic 403; never log file errors, paths or key contents
