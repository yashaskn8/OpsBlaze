"""Read bounded local evidence through Windows handles without following reparse points."""

import ctypes
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import wintypes as w
from pathlib import Path


def _api(name, result, *args):
    function = getattr(_kernel, name)
    function.restype = result
    function.argtypes = args
    return function


if os.name == "nt":
    import msvcrt

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _open = _api("CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID,
                 w.DWORD, w.DWORD, w.HANDLE)
    _close = _api("CloseHandle", w.BOOL, w.HANDLE)
    _info = _api("GetFileInformationByHandleEx", w.BOOL, w.HANDLE, ctypes.c_int,
                 w.LPVOID, w.DWORD)
    _path = _api("GetFinalPathNameByHandleW", w.DWORD, w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD)
    _drive = _api("GetDriveTypeW", w.UINT, w.LPCWSTR)


@contextmanager
def _pinned(path: Path, *, directory: bool) -> Iterator[int]:
    # Share read only. Deny deletion/renaming and write handles for this lifetime.
    # Attribute-only opens are exempt from normal share checks on Windows.
    access = 0x81 if directory else 0x80000000  # LIST_DIRECTORY | READ_ATTRIBUTES, GENERIC_READ
    flags = 0x00200000 | (0x02000000 if directory else 0)  # OPEN_REPARSE_POINT, BACKUP_SEMANTICS
    handle = _open(str(path), access, 1, None, 3, flags, None)  # OPEN_EXISTING
    if handle == w.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        tag = (w.DWORD * 2)()
        if not _info(handle, 9, tag, ctypes.sizeof(tag)):  # FileAttributeTagInfo
            raise ctypes.WinError(ctypes.get_last_error())
        if tag[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT or bool(tag[0] & stat.FILE_ATTRIBUTE_DIRECTORY) != directory:
            raise ValueError("unexpected trace object or reparse point")
        # Check the final path on the same handle before consuming bytes. This
        # also rejects intermediate aliases, short names and redirected roots.
        buf = ctypes.create_unicode_buffer(32768)
        size = _path(handle, buf, len(buf), 0)
        if not 0 < size < len(buf) or buf.value != "\\\\?\\" + str(path):
            raise ValueError("unexpected trace path")
        if directory:
            yield handle
        else:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            handle = None  # CRT owns the handle after successful conversion.
            try:
                yield fd
            finally:
                os.close(fd)
    finally:
        if handle is not None:
            _close(handle)


@contextmanager
def trace_reader(directory: Path) -> Iterator[Callable[[str, int], bytes]]:
    """Accept only ordinary files on a local fixed drive and a single path component."""
    root = Path(os.path.abspath(directory))
    if not re.fullmatch("[A-Za-z]:", root.drive) or _drive(root.anchor) != 3:
        raise ValueError("expected local trace directory")

    def read(name: str, limit: int) -> bytes:
        if not re.fullmatch(r"[a-z0-9-]+\.jsonl", name) or limit < 1:
            raise ValueError("invalid trace name or size")
        with _pinned(root / name, directory=False) as fd:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("trace must be an unshared regular file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                return stream.read(limit)

    with _pinned(root, directory=True):
        yield read
