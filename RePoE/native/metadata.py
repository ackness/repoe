"""Lossless metadata lines and bounded literal inheritance, without stat merging.

AO and OT are distinct file formats. Sharing a stem never creates an inheritance
edge. Only the literal extends declaration selects a parent of the same format
(or an explicitly supplied extension). Assignment values remain raw tokens.
"""

import argparse
from pathlib import Path, PurePosixPath
import re
import sys

from RePoE.client import export_receipt
from RePoE.native import envelope


ROOT = envelope.ROOT
FORMAT = "repoe-native-metadata/v1"
ARCHIVE_FORMAT = "repoe-native-metadata-archive/v1"
MAX_FILES = 32
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|//.*|[{}]|[^\s{}"]+')
NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
ASSIGNMENT = re.compile(r"\s*([A-Za-z_][A-Za-z_0-9.%+\-]*)\s*=\s*(.*?)\s*\Z")


def resource_path(value):
    if (
        not isinstance(value, str)
        or len(value) > 512
        or not value.startswith("Metadata/")
        or PurePosixPath(value).suffix not in {".ao", ".ot"}
        or any(char in value for char in "\\:\x00")
        or any(ord(char) < 32 for char in value)
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ValueError(f"Unsafe native metadata resource: {value!r}")


def _tokens(line):
    tokens = []
    end = 0
    code_end = len(line)
    for match in TOKEN.finditer(line):
        if line[end : match.start()].strip():
            raise ValueError("Unterminated or unsupported metadata string")
        token = match.group()
        if token.startswith("//"):
            code_end = match.start()
            break
        if token.startswith("/*") or token.endswith("*/"):
            raise ValueError("Block comments require a separate lexical profile")
        tokens.append((token, match.start(), match.end()))
        end = match.end()
    else:
        if line[end:].strip():
            raise ValueError("Unterminated metadata string")
    return tokens, line[:code_end].rstrip()


def parse_metadata(path, raw):
    """Preserve every source line, scope and standalone assignment in order.

    This is lexical extraction only. Repeated blocks/keys and conditional scopes
    remain separate. Inline statements stay in their original line rather than
    being interpreted as effective Stats. Numeric tokens are never normalized.
    """
    resource_path(path)
    if not isinstance(raw, bytes) or not raw.startswith(b"\xff\xfe"):
        raise ValueError("Native metadata requires BOM UTF-16LE bytes")
    text = raw[2:].decode("utf-16-le", errors="strict")
    lines = text.splitlines(keepends=True)
    if len(lines) > 100000:
        raise ValueError("Metadata line limit exceeded")
    records, assignments, extends, diagnostics = [], [], [], []
    stack = []
    pending = None
    next_block = 0
    byte_start = 2
    for line_number, full_line in enumerate(lines, 1):
        literal = full_line.rstrip("\r\n")
        tokens, code = _tokens(literal)
        byte_end = byte_start + len(full_line.encode("utf-16-le"))
        record = {
            "line": line_number,
            "byte_start": byte_start,
            "byte_end": byte_end,
            "literal": literal,
            "scope": [dict(block) for block in stack],
        }
        if tokens and tokens[0][0] == "extends":
            if stack or len(tokens) != 2 or not tokens[1][0].startswith('"'):
                raise ValueError("Metadata extends must be an unambiguous top-level literal")
            parent = tokens[1][0][1:-1]
            target = None
            if parent != "nothing":
                target = parent if PurePosixPath(parent).suffix else parent + PurePosixPath(path).suffix
                resource_path(target)
            extends.append({"line": line_number, "literal": parent, "target": target})
        match = ASSIGNMENT.fullmatch(code) if not any(token[0] in {"{", "}"} for token in tokens) else None
        if match:
            value_start, value_end = match.span(2)
            assignments.append(
                {
                    "line": line_number,
                    "key_raw": match[1],
                    "value_raw": match[2],
                    "value_byte_start": byte_start + len(literal[:value_start].encode("utf-16-le")),
                    "value_byte_end": byte_start + len(literal[:value_end].encode("utf-16-le")),
                    "scope": [dict(block) for block in stack],
                    "plain_stats_scope": len(stack) == 1 and stack[0]["name_raw"] == "Stats",
                }
            )
        prefix = []
        for token, start, _ in tokens:
            if token == "{":
                name = prefix[0] if len(prefix) == 1 and NAME.fullmatch(prefix[0]) else pending
                if name is None:
                    name = f"opaque@{line_number}:{start}"
                    diagnostics.append({"code": "opaque_block_name", "line": line_number, "column": start})
                next_block += 1
                stack.append({"id": next_block, "name_raw": name, "open_line": line_number})
                if len(stack) > 32:
                    raise ValueError("Metadata block depth exceeded")
                pending, prefix = None, []
            elif token == "}":
                if not stack:
                    raise ValueError("Unmatched metadata closing brace")
                stack.pop()
                pending, prefix = None, []
            else:
                prefix.append(token)
        if tokens:
            pending = tokens[0][0] if len(tokens) == 1 and NAME.fullmatch(tokens[0][0]) else None
        records.append(record)
        byte_start = byte_end
    if stack:
        raise ValueError("Unclosed metadata block")
    if len(extends) != 1:
        raise ValueError("Exactly one literal metadata parent declaration is required")
    return {
        "format": "repoe-native-metadata-lines/v1",
        "path": path,
        "bytes": len(raw),
        "encoding": "BOM UTF-16LE",
        "records": records,
        "assignments": assignments,
        "extends": extends,
        "diagnostics": diagnostics,
        "merge_policy": "none; ordered lexical records only",
    }


def validate_closure(files, roots):
    """Validate exact literal closure in linear time, without actor binding."""
    reached, active, heights = set(), set(), {}

    def visit(path):
        if path in active:
            raise ValueError("Cyclic metadata inheritance")
        if path in heights:
            return heights[path]
        if path not in files:
            raise ValueError(f"Missing literal metadata parent: {path}")
        active.add(path)
        reached.add(path)
        target = files[path]["extends"][0]["target"]
        height = 0 if target is None else 1 + visit(target)
        if height > 16:
            raise ValueError("Metadata inheritance depth exceeded")
        active.remove(path)
        heights[path] = height
        return height

    for root in roots:
        visit(root)
    if reached != files.keys():
        raise ValueError("Metadata inventory has files outside the selected literal closure")
    return {root: heights[root] for root in roots}


def _inputs(source_lock, source, raw, expected_source_lock_sha256):
    lock_bytes, selected = envelope.load_source_lock(source_lock, source, expected_source_lock_sha256)
    envelope.validate_source_identity(
        selected,
        numeric_patch=True,
        identity_error="Explicit game/patch/realm/acquisition identity required",
    )
    resources = selected.get("resources")
    envelope.validate_roots(
        resources,
        selected.get("roots"),
        max_files=MAX_FILES,
        error="Explicit bounded metadata resource inventory and roots required",
    )
    verified, raw_root = envelope.verify_raw_resources(
        raw,
        resources,
        max_files=MAX_FILES,
        max_resource_bytes=MAX_FILE_BYTES,
        max_total_bytes=MAX_TOTAL_BYTES,
        validate_name=resource_path,
        check_case_collision=True,
        check_raw_dir=False,
        sort_items=True,
        case_collision_error="Case-colliding metadata resources",
        fingerprint_error="Invalid metadata raw pin",
        total_error="Metadata inventory exceeds byte bound",
        path_error="Raw metadata path escapes root or contains symlink",
        mismatch_error="Raw metadata fingerprint mismatch",
    )
    return lock_bytes, selected, verified, raw_root


def _payloads(lock_bytes, selected, verified, source):
    files = {name: parse_metadata(name, raw) for name, raw in sorted(verified.items())}
    roots = list(selected["roots"])
    heights = validate_closure(files, roots)
    document = {
        "format": ARCHIVE_FORMAT,
        "roots": roots,
        "literal_closure_heights": heights,
        "files": files,
        "merge_policy": "none; ordered lexical records only",
    }
    payloads = {"metadata.json": envelope._json(document), "source-lock.json": lock_bytes}
    manifest = {
        "format": FORMAT,
        "status": "partial-candidate",
        "production_ready": False,
        "source_identity": {
            "source": source,
            "source_lock_sha256": envelope._sha(lock_bytes),
            "selected_source_sha256": envelope._sha(envelope._json(selected)),
            **{key: selected[key] for key in ["kind", "game", "game_patch", "realm", "acquisition"]},
            "raw_resources": {
                name: {"bytes": len(raw), "sha256": envelope._sha(raw)} for name, raw in sorted(verified.items())
            },
        },
        "representation": {"payload": "metadata.json", "format": ARCHIVE_FORMAT},
        "producer": {
            name: envelope._sha((ROOT / name).read_bytes())
            for name in ["RePoE/native/metadata.py", "RePoE/native/envelope.py"]
        },
        export_receipt.FIELD: export_receipt.SCHEMA,
        "summary": {
            "files": len(files),
            "roots": len(roots),
            "raw_bytes": sum(map(len, verified.values())),
            "records": sum(len(doc["records"]) for doc in files.values()),
            "assignments": sum(len(doc["assignments"]) for doc in files.values()),
            "plain_stats_assignments": sum(
                item["plain_stats_scope"] for doc in files.values() for item in doc["assignments"]
            ),
            "diagnostics": sum(len(doc["diagnostics"]) for doc in files.values()),
        },
        "limits": [
            "Ordered lexical metadata records only; no actor binding, AO/OT merging, unit scaling or gameplay semantics."
        ],
        "files": {name: {"bytes": len(raw), "sha256": envelope._sha(raw)} for name, raw in payloads.items()},
    }
    payloads["manifest.json"] = envelope._json(manifest)
    return manifest, payloads


def create_candidate(*, source_lock, source, raw, out, expected_source_lock_sha256, rehearsal=False):
    sys.dont_write_bytecode = True
    output = Path(out).absolute()
    cache = ROOT.resolve(strict=True) / ".cache"
    if output.exists() or output.is_symlink():
        raise FileExistsError("Refusing to replace metadata candidate")
    if output.resolve() == cache or not output.resolve().is_relative_to(cache):
        raise ValueError("Metadata output must be beneath this checkout's .cache/")
    seal = export_receipt.begin(output, "RePoE.native.metadata", rehearsal=rehearsal)
    args = (source_lock, source, raw, expected_source_lock_sha256)
    lock_bytes, selected, verified, raw_root = _inputs(*args)
    if output.resolve().is_relative_to(raw_root):
        raise ValueError("Output cannot enter raw input")
    manifest, payloads = _payloads(lock_bytes, selected, verified, source)
    if _inputs(*args)[:3] != (lock_bytes, selected, verified):
        raise ValueError("Metadata raw inputs changed during parsing")
    for name, digest in manifest["producer"].items():
        if envelope._sha((ROOT / name).read_bytes()) != digest:
            raise ValueError("Metadata producer changed during parsing")
    envelope._publish(output, raw_root, payloads, root=ROOT)
    seal(payloads["manifest.json"])
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["source-lock", "raw", "out"]:
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--expected-source-lock-sha256", required=True)
    export_receipt.add_rehearsal_option(parser)
    args = parser.parse_args()
    try:
        manifest = create_candidate(**vars(args))
    except (ValueError, KeyError, OSError, TypeError, UnicodeError) as error:
        parser.exit(1, f"metadata: {error}\n")
    print(envelope._json(manifest["summary"]).decode(), end="")


if __name__ == "__main__":
    main()
