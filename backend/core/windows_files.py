"""Internal Windows fixed-drive, no-reparse, pinned read handles."""
from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import stat


def open_pinned_windows_file(root, parts, stack, *, inspect_handle=None):
    # Python's Windows open() follows junctions. Pin every directory against
    # rename/delete, inspect the reparse point itself, then transfer ownership
    # of exactly the inspected final handle to the file object.
    import ctypes as ct
    from ctypes import wintypes as w
    import msvcrt

    class ByHandle(ct.Structure):
        _fields_ = [
            ("attributes", w.DWORD), ("created", w.FILETIME), ("accessed", w.FILETIME),
            ("written", w.FILETIME), ("volume", w.DWORD), ("size_hi", w.DWORD), ("size_lo", w.DWORD),
            ("links", w.DWORD), ("index_hi", w.DWORD), ("index_lo", w.DWORD),
        ]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    create.restype = w.HANDLE
    kernel.GetDriveTypeW.argtypes = (w.LPCWSTR,)
    kernel.GetFileType.argtypes = kernel.CloseHandle.argtypes = (w.HANDLE,)
    kernel.GetFileInformationByHandle.argtypes = (w.HANDLE, w.LPVOID)
    final_path = kernel.GetFinalPathNameByHandleW
    final_path.argtypes = (w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD)
    final_path.restype = w.DWORD

    if kernel.GetDriveTypeW(root.anchor) != 3:  # DRIVE_FIXED; no mapped network drives
        raise ValueError
    path = Path(root.anchor)
    components = (*root.parts[1:], *parts)
    # A verifier may also need to inspect the volume-root DACL (DELETE_CHILD).
    chain = (("",) + components) if inspect_handle is not None else components
    for i, name in enumerate(chain):
        if name:
            path /= name
        leaf = i == len(chain) - 1
        # OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT and BACKUP_SEMANTICS.
        access = 0x80000000 if leaf else 0x80
        if inspect_handle is not None:
            access |= 0x20000  # READ_CONTROL for owner and DACL on this handle
        share = 3 if inspect_handle is not None and not leaf else 1  # pin directories against deletion
        handle = create(str(path), access, share,
                        None, 3, 0x02200000, None)
        if handle == w.HANDLE(-1).value:
            raise OSError
        with ExitStack() as cleanup:
            cleanup.callback(kernel.CloseHandle, handle)
            info = ByHandle()
            actual = ct.create_unicode_buffer(32768)
            n = final_path(handle, actual, len(actual), 0)
            if (kernel.GetFileType(handle) != 1 or not kernel.GetFileInformationByHandle(handle, ct.byref(info))
                    or info.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or bool(info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY) == leaf
                    or not 0 < n < len(actual) or actual.value != "\\\\?\\" + str(path)):
                raise ValueError
            if inspect_handle is not None:
                inspect_handle(handle, path, leaf)
            if not leaf:
                stack.enter_context(cleanup.pop_all())
                continue
            if info.links != 1:
                raise ValueError
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            cleanup.pop_all()  # fd owns the handle now
            return os.fdopen(fd, "rb", buffering=0)
    raise ValueError
