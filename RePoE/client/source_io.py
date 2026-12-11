"""Small standard-library file, JSON and fixed-source primitives.

Shared by acquisition and portable envelope verification; no HTTP client, decoder
or acquisition module is imported here. Public APIs are re-exported by RePoE.client.sources.
One-time source: ackness/pobr@0d6fe696d21fcc8ed60b42ad93e7cb5aaa40f819,
pipeline/client_sources.py. Historical wire names remain compatible.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

MIB = 1024 * 1024
OFFICIAL_HOST = "patch-poe2.poecdn.com"


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()


def decode(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f"Non-JSON number: {value}")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)


def digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("Invalid SHA-256")
    return value


def numeric_patch(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+(?:\.[0-9]+)*[a-z]?)?", value):
        raise ValueError("Source needs an explicit numeric patch")
    return value


def relative(name):
    if (
        not isinstance(name, str)
        or not name
        or "\\" in name
        or ":" in name
        or any(part in {"", ".", ".."} for part in name.split("/"))
    ):
        raise ValueError(f"Unsafe relative path: {name!r}")
    return Path(name)


def safe_path(path):
    path = Path(os.path.abspath(path))
    # Do not resolve away symlinks (including a dangling destination).
    for part in [*reversed(path.parents), path]:
        if part.is_symlink():
            raise ValueError(f"Symlinks are not allowed: {part}")
        if os.name == "nt":
            # Windows bind-mount junctions and other reparse points are not
            # symlinks, so the non-following guarantee has to reject them too.
            try:
                attributes = os.lstat(part).st_file_attributes
            except FileNotFoundError:
                continue
            if attributes & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
                raise ValueError(f"Reparse points are not allowed: {part}")
    return path


def _windows_open(path, *, write):
    """``CreateFileW`` that never follows a reparse point, as a binary CRT fd.

    ``FILE_FLAG_OPEN_REPARSE_POINT`` opens the reparse point itself instead of
    its target; the post-open attribute tag check then refuses it, the same
    boundary POSIX gets from ``O_NOFOLLOW`` plus the regular-file ``fstat``.
    """
    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL

    class AttributeTag(ctypes.Structure):
        _fields_ = [("attributes", wintypes.DWORD), ("tag", wintypes.DWORD)]

    GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
    FILE_SHARE_READ, FILE_SHARE_WRITE = 0x1, 0x2
    CREATE_NEW, OPEN_EXISTING = 1, 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    FILE_ATTRIBUTE_DIRECTORY = 0x10
    FileAttributeTagInfo = 9
    handle = kernel.CreateFileW(
        str(path),
        GENERIC_WRITE if write else GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        None,
        CREATE_NEW if write else OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        # CREATE_NEW reports ERROR_FILE_EXISTS/ERROR_ALREADY_EXISTS for any existing
        # name; normalize to FileExistsError, the same refusal POSIX O_EXCL gives.
        if write and error in (80, 183):
            raise FileExistsError(error, "File exists", str(path))
        raise ctypes.WinError(error)
    try:
        info = AttributeTag()
        if not kernel.GetFileInformationByHandleEx(
            handle, FileAttributeTagInfo, ctypes.byref(info), ctypes.sizeof(info)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.attributes & FILE_ATTRIBUTE_REPARSE_POINT or (not write and info.attributes & FILE_ATTRIBUTE_DIRECTORY):
            raise ValueError(f"Input is not a bounded regular file: {path}")
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    try:
        # open_osfhandle transfers ownership to the CRT fd exactly once.
        return msvcrt.open_osfhandle(handle, (os.O_WRONLY if write else os.O_RDONLY) | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise


def _open_read(path):
    if os.name == "nt":
        return _windows_open(path, write=False)
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)


def _open_write_new(path):
    if os.name == "nt":
        # CREATE_NEW refuses anything already at the path (including a
        # symlink's reparse point), matching O_CREAT|O_EXCL|O_NOFOLLOW.
        return _windows_open(path, write=True)
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)


def read_file(path, cap):
    path = safe_path(path)
    with os.fdopen(_open_read(path), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > cap:
            raise ValueError(f"Input is not a bounded regular file: {path}")
        raw = stream.read(cap + 1)
    if len(raw) > cap:
        raise ValueError(f"Input exceeds cap: {path}")
    return raw


def write_new(path, raw):
    path = safe_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_path(path)
    fd = _open_write_new(path)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
    except BaseException:
        # Only unlink after our exclusive create succeeded. A failed receipt
        # write must not leave a completion marker; never unlink a prior file.
        path.unlink()
        raise


def official_url(url, base):
    if not isinstance(url, str):
        raise ValueError("Missing official source URL")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != OFFICIAL_HOST
        or parsed.query
        or parsed.fragment
        or not url.startswith(base)
        or not re.fullmatch(r"[A-Za-z0-9_./-]+", parsed.path)
        or any(p in {".", "..", ""} for p in parsed.path[1:].split("/"))
    ):
        raise ValueError(f"URL is outside the fixed official source: {url}")
    return url
