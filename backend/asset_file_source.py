"""Read one media file under an operator-selected drop directory, never a URL."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import re
import stat

# The drop directory is for finished media only. Do not turn the tool into a
# general file reader, even if the operator placed unrelated files beside it.
_MEDIA = {
    "image": {"png", "jpg", "jpeg", "webp", "gif", "bmp", "avif"},
    "video": {"mp4", "mov", "webm", "mkv", "m4v"},
    "audio": {"mp3", "wav", "flac", "m4a", "ogg", "opus", "aac"},
}
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³]", re.I)


def _check_parts(parts, *, supplied):
    if not parts or len(parts) > 64:
        raise ValueError
    for p in parts:
        if (not p or p != p.strip() or p.endswith(".") or (supplied and p.startswith("."))
                or any(ord(c) < 32 or c in '\\/:*?"<>|' for c in p)
                or _DEVICE.fullmatch(p.split(".")[0].strip())):
            raise ValueError


def drop_root(value: str) -> Path:
    root = Path(value)
    if (not root.is_absolute() or value.startswith(("//", "\\\\")) or root == root.parent
            or (os.name == "nt" and not re.fullmatch(r"[a-zA-Z]:", root.drive))):
        raise ValueError
    _check_parts(root.parts[1:], supplied=False)
    return root


def _relative(root: Path, value: str) -> tuple[str, ...]:
    if (value.startswith(("//", "\\\\")) or "%" in value or value.endswith(("/", "\\"))
            or any(p in (".", "..") for p in re.split(r"[/\\]", value))):
        raise ValueError
    path = Path(value)
    if path.is_absolute():
        path = path.relative_to(root)
    elif path.anchor:
        raise ValueError
    _check_parts(path.parts, supplied=True)
    if len(path.name) > 120 or "~" in value:
        raise ValueError
    return path.parts


def _posix_file(root, parts, stack):
    # Traverse from the volume root; never resolve and then reopen by pathname.
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(root.anchor, directory)
    stack.callback(os.close, parent)
    for component in (*root.parts[1:], *parts[:-1]):
        parent = os.open(component, directory, dir_fd=parent)
        stack.callback(os.close, parent)
    fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    return os.fdopen(fd, "rb", buffering=0)


def _windows_file(root, parts, stack):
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
    for i, name in enumerate(components):
        path /= name
        leaf = i == len(components) - 1
        # OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT and BACKUP_SEMANTICS.
        handle = create(str(path), 0x80000000 if leaf else 0x80, 1,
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
            if not leaf:
                stack.enter_context(cleanup.pop_all())
                continue
            if info.links != 1:
                raise ValueError
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            cleanup.pop_all()  # fd owns the handle now
            return os.fdopen(fd, "rb", buffering=0)
    raise ValueError


def _media_header(ext, head):
    # A coarse type check, not a decoder. A renamed credential file is not media.
    if ext in ("mp4", "mov", "m4a", "m4v", "avif"):
        return head[4:8] == b"ftyp"
    if ext in ("webp", "wav"):
        return head.startswith(b"RIFF") and head[8:12] == (b"WAVE" if ext == "wav" else b"WEBP")
    if ext in ("mp3", "aac"):
        return head.startswith(b"ID3") or (len(head) > 1 and head[0] == 255 and head[1] & 224 == 224)
    headers = {"png": b"\x89PNG\r\n\x1a\n", "gif": (b"GIF87a", b"GIF89a"), "bmp": b"BM",
               "jpg": b"\xff\xd8\xff", "jpeg": b"\xff\xd8\xff", "ogg": b"OggS", "opus": b"OggS",
               "flac": b"fLaC", "mkv": b"\x1aE\xdf\xa3", "webm": b"\x1aE\xdf\xa3"}
    return head.startswith(headers[ext])


def check_unchanged(file, original, *, recheck_header=None):
    now = os.fstat(file.fileno())
    if (now.st_size != original.st_size or now.st_mtime_ns != original.st_mtime_ns
            or now.st_ctime_ns != original.st_ctime_ns or now.st_nlink != 1):
        raise ValueError
    if recheck_header:
        if not _media_header(Path(recheck_header).suffix[1:].lower(), file.read(16)):
            raise ValueError
        file.seek(0)


@contextmanager
def open_media(root: Path, file_path: str, max_bytes: int):
    parts = _relative(root, file_path)
    ext = Path(parts[-1]).suffix[1:].lower()
    kind = next((key for key, values in _MEDIA.items() if ext in values), None)
    if not kind:
        raise ValueError
    with ExitStack() as stack:
        opener = _windows_file if os.name == "nt" else _posix_file
        file = stack.enter_context(opener(root, parts, stack))
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
            raise ValueError
        if info.st_size > max_bytes:
            raise OverflowError
        check_unchanged(file, info, recheck_header=parts[-1])
        yield file, info, parts[-1], kind
