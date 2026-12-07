"""Owner-only Windows cache I/O, adapted from the merged MET runtime helper.

No ACL repair or ownership takeover. Handles pin every ancestor against rename
while I/O is in progress; reparse points, alternate streams and hard-linked
files fail closed. Cache directories and files require our protected owner DACL.
Only imported on Windows.
"""

from __future__ import annotations

import ctypes as c
import msvcrt
import os
import uuid
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as w
from pathlib import Path

kernel = c.WinDLL("kernel32", use_last_error=True)
advapi = c.WinDLL("advapi32", use_last_error=True)


def _bind(dll, name, args, result=w.BOOL):
    function = getattr(dll, name)
    function.argtypes = args
    function.restype = result
    return function


P = c.c_void_p
_close = _bind(kernel, "CloseHandle", [w.HANDLE])
_free = _bind(kernel, "LocalFree", [P], P)
_process = _bind(kernel, "GetCurrentProcess", [], w.HANDLE)
_token = _bind(advapi, "OpenProcessToken", [w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)])
_token_info = _bind(
    advapi, "GetTokenInformation", [w.HANDLE, c.c_int, P, w.DWORD, c.POINTER(w.DWORD)]
)
_sid_text = _bind(advapi, "ConvertSidToStringSidW", [P, c.POINTER(w.LPWSTR)])
_descriptor = _bind(
    advapi,
    "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    [w.LPCWSTR, w.DWORD, c.POINTER(P), P],
)
_descriptor_text = _bind(
    advapi,
    "ConvertSecurityDescriptorToStringSecurityDescriptorW",
    [P, w.DWORD, w.DWORD, c.POINTER(w.LPWSTR), P],
)
_security = _bind(
    advapi,
    "GetSecurityInfo",
    [w.HANDLE, c.c_int, w.DWORD, c.POINTER(P), P, P, P, c.POINTER(P)],
    w.DWORD,
)
_same_sid = _bind(advapi, "EqualSid", [P, P])
_mkdir = _bind(kernel, "CreateDirectoryW", [w.LPCWSTR, P])
_open = _bind(
    kernel,
    "CreateFileW",
    [w.LPCWSTR, w.DWORD, w.DWORD, P, w.DWORD, w.DWORD, w.HANDLE],
    w.HANDLE,
)
_duplicate = _bind(
    kernel,
    "DuplicateHandle",
    [w.HANDLE, w.HANDLE, w.HANDLE, c.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD],
)


class _Attributes(c.Structure):
    _fields_ = [("length", w.DWORD), ("descriptor", P), ("inherit", w.BOOL)]


class _Info(c.Structure):
    _fields_ = [
        ("attributes", w.DWORD),
        ("created", w.FILETIME),
        ("accessed", w.FILETIME),
        ("written", w.FILETIME),
        ("volume", w.DWORD),
        ("size_high", w.DWORD),
        ("size_low", w.DWORD),
        ("links", w.DWORD),
        ("index_high", w.DWORD),
        ("index_low", w.DWORD),
    ]


_info = _bind(kernel, "GetFileInformationByHandle", [w.HANDLE, c.POINTER(_Info)])


def _check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


@contextmanager
def _identity():
    token = w.HANDLE()
    _check(_token(_process(), 0x0008, c.byref(token)))  # TOKEN_QUERY
    try:
        size = w.DWORD()
        _token_info(token, 1, None, 0, c.byref(size))  # TokenUser
        buffer = c.create_string_buffer(size.value)
        _check(_token_info(token, 1, buffer, size, c.byref(size)))
        sid = c.cast(buffer, c.POINTER(P))[0]
        text = w.LPWSTR()
        _check(_sid_text(sid, c.byref(text)))
        try:
            yield sid, text.value
        finally:
            _free(text)
    finally:
        _close(token)


def _dacl(sid: str, directory: bool) -> str:
    return f"D:P(A;{'OICI' if directory else ''};FA;;;{sid})"


@contextmanager
def _attributes(sid: str, directory: bool):
    descriptor = P()
    _check(
        _descriptor(f"O:{sid}" + _dacl(sid, directory), 1, c.byref(descriptor), None)
    )
    try:
        yield _Attributes(c.sizeof(_Attributes), descriptor, False)
    finally:
        _free(descriptor)


def _verify(handle, sid, sid_text: str, directory: bool) -> None:
    descriptor, owner = P(), P()
    error = _security(
        handle, 1, 0x00000005, c.byref(owner), None, None, None, c.byref(descriptor)
    )
    if error:
        raise c.WinError(error)
    try:
        # Canonicalize both descriptors: Windows abbreviates well-known SIDs.
        with _attributes(sid_text, directory) as expected:
            if not _same_sid(owner, sid) or _sddl(descriptor) != _sddl(
                expected.descriptor
            ):
                raise PermissionError(
                    "runtime cache must have a protected owner-private ACL"
                )
    finally:
        _free(descriptor)


def _sddl(descriptor) -> str:
    text = w.LPWSTR()
    _check(_descriptor_text(descriptor, 1, 4, c.byref(text), None))
    try:
        return text.value
    finally:
        _free(text)


@contextmanager
def _handle(path: Path, *, directory=False, attributes=None, create=False):
    # READ_CONTROL + FILE_READ_ATTRIBUTES; newly-created files also need write.
    access = 0x00020080 if directory else 0x80020000 | (0x40000000 if create else 0)
    handle = _open(
        str(path),
        access,
        3 if directory else 1,
        c.byref(attributes) if attributes else None,
        1 if create else 3,
        0x02200000,
        None,
    )
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        info = _Info()
        _check(_info(handle, c.byref(info)))
        if info.attributes & 0x400:
            raise PermissionError("runtime cache reparse points are not allowed")
        if bool(info.attributes & 0x10) != directory or (
            not directory and info.links != 1
        ):
            raise PermissionError("runtime cache must not be an aliased file")
        yield handle
    finally:
        _close(handle)


@contextmanager
def _parent(path: Path, sid, sid_text: str, create: bool):
    with ExitStack() as stack:
        for directory in reversed(path.parent.parents):
            stack.enter_context(_handle(directory, directory=True))
        # Core/operator must supply an existing base, or one new cache directory.
        # Unknown existing directories are never implicitly adopted.
        if create:
            with _attributes(sid_text, True) as attributes:
                if not _mkdir(str(path.parent), c.byref(attributes)):
                    error = c.get_last_error()
                    if error != 183:  # ERROR_ALREADY_EXISTS
                        raise c.WinError(error)
        handle = stack.enter_context(_handle(path.parent, directory=True))
        _verify(handle, sid, sid_text, True)
        yield


def _path(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    if path.drive.startswith("\\") or any(":" in part for part in path.parts[1:]):
        raise PermissionError(
            "runtime cache requires a local path without alternate streams"
        )
    return path


def _stream(handle, *, write=False):
    # The CRT owns only a duplicate; the checked original stays pinned.
    duplicate = w.HANDLE()
    _check(_duplicate(_process(), handle, _process(), c.byref(duplicate), 0, False, 2))
    try:
        fd = msvcrt.open_osfhandle(
            duplicate.value, os.O_WRONLY if write else os.O_RDONLY
        )
    except BaseException:
        _close(duplicate)
        raise
    try:
        return os.fdopen(fd, "w" if write else "r", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise


def read_private(path: Path) -> str | None:
    path = _path(path)
    with _identity() as (sid, sid_text):
        try:
            with _parent(path, sid, sid_text, False), _handle(path) as handle:
                _verify(handle, sid, sid_text, False)
                with _stream(handle) as stream:
                    return stream.read()
        except FileNotFoundError:
            return None


def write_private(path: Path, text: str) -> None:
    path = _path(path)
    with _identity() as (sid, sid_text), _parent(path, sid, sid_text, True):
        try:
            with _handle(path) as handle:
                _verify(handle, sid, sid_text, False)
        except FileNotFoundError:
            pass
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        created = False
        try:
            with (
                _attributes(sid_text, False) as attributes,
                _handle(temporary, attributes=attributes, create=True) as handle,
            ):
                created = True
                _verify(handle, sid, sid_text, False)
                with _stream(handle, write=True) as stream:
                    stream.write(text)
                    stream.flush()
                    os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if created:
                temporary.unlink(missing_ok=True)
