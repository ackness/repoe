"""Byte pins, deterministic ZIP archives, strict JSON and safe-path helpers for releases."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / ".cache" / "release"
HEX = re.compile(r"[0-9a-f]{64}")
PATCH = re.compile(r"[0-9]+\.[0-9]+(?:\.[0-9]+(?:\.[0-9]+)*[a-z]?)?")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def valid_patch(value):
    require(isinstance(value, str) and PATCH.fullmatch(value) is not None, f"Invalid patch {value!r}")
    return value


def display(path):
    path = Path(path)
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def runtime_encoded(value):
    """Indented UTF-8 JSON layout: insertion order, two-space indent, final newline."""
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def decode(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def pin(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def file_pin(path):
    with open(path, "rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        size = os.fstat(stream.fileno()).st_size
    return {"bytes": size, "sha256": digest}


def write_new(path, raw):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)


def write_zip(path, members):
    """Deterministic ZIP convention: fixed timestamp, permissions, sorted member order.

    Each member value is raw ``bytes`` or a ``Path`` read one file at a time.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for member in sorted(members):
            relative(member)
            info = zipfile.ZipInfo(member, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            raw = members[member].read_bytes() if isinstance(members[member], Path) else members[member]
            archive.writestr(info, raw, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def validate_pin(expected):
    require(
        isinstance(expected, dict)
        and type(expected.get("bytes")) is int
        and expected["bytes"] >= 0
        and isinstance(expected.get("sha256"), str)
        and HEX.fullmatch(expected["sha256"]),
        "Invalid byte pin",
    )


def byte_pin(value):
    """Validate an exact ``{bytes, sha256}`` pin with no other fields."""
    require(isinstance(value, dict) and set(value) == {"bytes", "sha256"}, "Invalid byte pin fields")
    require(type(value["bytes"]) is int and value["bytes"] >= 0, "Invalid bytes")
    require(isinstance(value["sha256"], str) and HEX.fullmatch(value["sha256"]), "Invalid sha256")


def pinned(raw, expected):
    validate_pin(expected)
    require(pin(raw) == {key: expected[key] for key in ("bytes", "sha256")}, "Byte pin mismatch")
    return raw


def relative(name):
    require(
        isinstance(name, str)
        and name
        and "\\" not in name
        and ":" not in name
        and all(ord(c) >= 32 and ord(c) != 127 for c in name),
        "Unsafe member path",
    )
    path = PurePosixPath(name)
    require(
        bool(path.parts)
        and not path.is_absolute()
        and path.as_posix() == name
        and ".." not in path.parts
        and "." not in path.parts,
        "Unsafe member path",
    )
    return path


def safe_path(path):
    path = Path(path).absolute()
    require(".." not in path.parts and all(not p.is_symlink() for p in (path, *path.parents)), "Symlink/unsafe path")
    if os.name == "nt":
        # Windows bind-mount junctions and other reparse points are not
        # symlinks; reject them here or the non-following boundary is void.
        for part in (path, *path.parents):
            try:
                attributes = os.lstat(part).st_file_attributes
            except FileNotFoundError:
                continue
            require(not attributes & 0x400, f"Reparse point in path: {part}")  # FILE_ATTRIBUTE_REPARSE_POINT
    return path


def regular(path):
    path = safe_path(path)
    require(stat.S_ISREG(path.stat().st_mode), "Regular file required")
    return path


def archive_manifest(archive, spec):
    entries = archive.infolist()
    names = [entry.filename for entry in entries]
    require(len(names) == len(set(names)) and "manifest.json" in names, "Duplicate/missing archive member")
    for entry in entries:
        relative(entry.filename)
        require(
            not entry.is_dir() and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG),
            "Non-regular archive member",
        )
    require(
        type(spec.get("expanded_bytes")) is int and sum(e.file_size for e in entries) == spec["expanded_bytes"],
        "Expanded size mismatch",
    )
    raw = pinned(archive.read("manifest.json"), spec["manifest"])
    manifest = decode(raw)
    require(set(names) == {"manifest.json", *manifest["files"]}, "Archive inventory mismatch")
    for name, expected in manifest["files"].items():
        relative(name)
        validate_pin(expected)
        require(archive.getinfo(name).file_size == expected["bytes"], "Member size mismatch")
    return raw, manifest
