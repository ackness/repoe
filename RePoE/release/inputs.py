"""Deterministic ZIP packaging and validation for native facts and China-text inputs.

This module only packages: the historical ``inputs/<patch>-<n>`` publish entry
point is retired. ``facts:publish`` and ``china-text:publish`` are the release
channels; capture tooling uses ``package()``/``stage()`` to assemble archives.

Each directory becomes one deterministic zip with a root ``manifest.json``
(``repoe-release-input/v1``) pinning every member file by byte size and SHA-256.
Bytes depend only on the files, never on timestamps, the checkout or the commit.

A candidate written by a native exporter must carry ``producer_receipt`` and
have its export receipt beside its directory (``RePoE.client.export_receipt``).
A receipt that says rehearsal or dirty, or names a commit that is not on
origin/master, is a listed problem and is never published.
"""

from contextlib import contextmanager
import io
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile

from RePoE.client import export_receipt
from RePoE.native import crafting_facts
from RePoE.release import publish
from RePoE.release.pins import (
    archive_manifest,
    decode,
    encoded,
    file_pin,
    pin,
    regular,
    relative,
    require,
    runtime_encoded,
    write_zip,
)

SCHEMA = "repoe-release-input/v1"
# The retired channel namespace: facts_archive still replays published inputs/<patch>-<n> tags.
TAG_PREFIX = "inputs/"
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Exact output layout from the China capture procedure. Raw client resources have no place here.
CHINA_CANDIDATES = {
    "stat-descriptions/china": ("repoe-native-descriptions/v1", ("descriptions.json", "diagnostics.json")),
    "display-tables/default": ("repoe-native-tables/v1", ("tables.json",)),
    "display-tables/simplified-chinese": ("repoe-localized-tables/v1", ("tables.json",)),
}
CHINA_CAPTURE = {"capture/capture-receipt.json", "capture/request.json", "capture/SHA256SUMS"}
CHINA_MEMBERS = CHINA_CAPTURE | {
    f"{directory}/{member}"
    for directory, (_, payloads) in CHINA_CANDIDATES.items()
    for member in (*payloads, "source-lock.json", "manifest.json")
}
CANDIDATE_FORMATS = export_receipt.FORMATS | {crafting_facts.FORMAT}


def asset_name(name, patch):
    return f"repoe-input-{name}-{patch}.zip"


def raise_error(error):
    raise error


def validate_china_text(files):
    """Allow only the complete derived layout, with candidates pinned by their own manifests."""
    # Each candidate's export receipt sits beside its directory; package() checks what it says.
    members = CHINA_MEMBERS | {export_receipt.receipt_name(directory) for directory in CHINA_CANDIDATES}
    for member in sorted(set(files) - members):
        raise ValueError(
            f"china_text: unexpected file {member}; only allowlisted derived text and receipts may be published"
        )
    for member in sorted(members - set(files)):
        raise ValueError(f"china_text: missing derived file {member}")

    def document(member):
        try:
            result = decode(files[member].read_bytes())
            require(isinstance(result, dict), "Expected a JSON object")
            return result
        except (ValueError, UnicodeError) as error:
            raise ValueError(f"china_text: invalid derived file {member}: {error}") from error

    for directory, (format_, payloads) in CHINA_CANDIDATES.items():
        member = f"{directory}/manifest.json"
        manifest = document(member)
        require(manifest.get("format") == format_, f"china_text: invalid candidate format in {member}")
        expected = {name: file_pin(files[f"{directory}/{name}"]) for name in (*payloads, "source-lock.json")}
        require(manifest.get("files") == expected, f"china_text: derived file pins differ in {member}")
    for member, schema in (
        ("capture/capture-receipt.json", "repoe-client-capture-receipt/v1"),
        ("capture/request.json", "repoe-client-capture-request/v1"),
    ):
        require(document(member).get("schema") == schema, f"china_text: invalid schema in {member}")


def collect(directory, package_name=None):
    """``{relative path: Path}`` of every regular file under ``directory``.

    Symlinks, special files, dot files and directories (e.g. a cache's
    ``.complete`` marker) and an unreadable directory refuse rather than
    silently changing the package.
    """
    root = Path(directory).absolute()
    require(root.is_dir() and not root.is_symlink(), f"{directory}: not a directory")
    files = {}
    for current, folders, names in os.walk(root, onerror=raise_error, followlinks=False):
        base = Path(current)
        for folder in folders:
            require(not (base / folder).is_symlink(), f"Symlinked directory in an input: {base / folder}")
            require(not folder.startswith("."), f"Dot directory in an input: {base / folder}")
        for item in names:
            path = base / item
            require(not item.startswith("."), f"Dot file in an input: {path}")
            require(stat.S_ISREG(path.lstat().st_mode), f"Not a regular file: {path}")
            name = path.relative_to(root).as_posix()
            relative(name)
            files[name] = path
    require(files, f"{directory}: no files")
    if package_name == "china_text":
        validate_china_text(files)
    require(
        package_name == "crafting" or "manifest.json" not in files,
        f"{directory}: manifest.json is reserved for the package manifest",
    )
    return dict(sorted(files.items()))


def validate_targets(archive, target, directory):
    """Check candidate identities, including nested zips."""

    def check(raw, member):
        try:
            document = decode(raw)
        except (ValueError, UnicodeError) as error:
            raise ValueError(f"{member}: invalid JSON: {error}") from error
        if not isinstance(document, dict):
            return
        if document.get("format") not in CANDIDATE_FORMATS and "source_identity" not in document:
            return
        identity = document.get("source_identity")
        if not isinstance(identity, dict):
            identity = {}
        for key, expected in target.items():
            actual = identity.get(key)
            require(actual == expected, f"{member}: source_identity.{key}: expected {expected!r}, actual {actual!r}")

    def walk(archive, prefix):
        for member in archive.namelist():
            path = f"{prefix}{member}"
            if member.endswith("manifest.json"):
                check(archive.read(member), path)
            elif member.lower().endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(archive.read(member))) as nested:
                    walk(nested, f"{path}!")

    walk(archive, f"{Path(directory).absolute()}/")


def _validate_crafting_archive(archive, spec, target):
    """Verify a standalone crafting archive's manifest and member pins."""
    manifest_raw, manifest = archive_manifest(archive, spec)
    require(manifest.get("format") == crafting_facts.FORMAT, "Unexpected crafting manifest format")
    identity = manifest.get("source_identity")
    require(isinstance(identity, dict), "Crafting manifest missing source_identity")
    for key, expected in target.items():
        require(identity.get(key) == expected, f"crafting: source_identity.{key} mismatch")
    for member, expected in manifest["files"].items():
        require(pin(archive.read(member)) == expected, f"crafting: {member} changed while packaging")
    if "export_receipt" in spec:
        export_receipt.verify(encoded(spec["export_receipt"]), manifest_raw)


def package(name, directory, target, out, *, filename=None):
    """Write ``out/<asset>``; return its spec (asset, pins, manifest pin, expanded bytes) and export receipts."""
    require(NAME.fullmatch(name), f"Invalid input package name: {name!r}")
    files = collect(directory, name)
    pins = {member: file_pin(path) for member, path in files.items()}
    extra = {}
    if name == "crafting":
        require("manifest.json" in files, f"{directory}: crafting requires its exported manifest.json")
        manifest_raw = files["manifest.json"].read_bytes()
        manifest = decode(manifest_raw)
        extra = {
            "publication": "published",
            "producer": manifest["producer"],
            "input_manifest": manifest["input_package"]["manifest"],
        }
        source = Path(directory).absolute()
        sibling = source.with_name(export_receipt.receipt_name(source.name))
        if export_receipt.FIELD in manifest or sibling.exists() or sibling.is_symlink():
            extra["export_receipt"] = decode(regular(sibling).read_bytes())
    else:
        manifest_raw = encoded({"schema": SCHEMA, "name": name, "target": target, "files": pins})
    path = Path(out) / (filename or asset_name(name, target["game_patch"]))
    write_zip(path, {**files, "manifest.json": manifest_raw})
    spec = {
        "asset": path.name,
        **file_pin(path),
        "manifest": pin(manifest_raw),
        "expanded_bytes": len(manifest_raw) + sum(p["bytes"] for n, p in pins.items() if n != "manifest.json"),
        **extra,
    }
    with zipfile.ZipFile(path) as archive:
        validate_targets(archive, target, directory)
        try:
            receipts = export_receipt.package_receipts(archive.namelist(), archive.read, export_receipt.FORMATS)
        except ValueError as error:
            raise ValueError(f"{name}: {error}") from error
        # The files must not have changed while they were read.
        if name == "crafting":
            _validate_crafting_archive(archive, spec, target)
            if "export_receipt" in spec:
                receipts["export_receipt"] = spec["export_receipt"]
        else:
            _, manifest = archive_manifest(archive, spec)
            for member, expected in manifest["files"].items():
                require(pin(archive.read(member)) == expected, f"{name}: {member} changed while packaging")
    return spec, receipts


def stage(packages, target, out, tag=None, *, filenames=None, notes_fn=None, tag_message_fn=None):
    """Package every ``{name: directory}`` into ``out/assets`` with ``SHA256SUMS``; no network or Git."""
    with staging(
        packages,
        target,
        out,
        tag,
        filenames=filenames,
        notes_fn=notes_fn,
        tag_message_fn=tag_message_fn,
    ) as staged:
        return staged


@contextmanager
def staging(packages, target, out, tag=None, *, filenames=None, notes_fn=None, tag_message_fn=None):
    """Keep the previous stage until the caller finishes validating its replacement."""
    out = Path(out)
    filenames = filenames or {}
    for directory in packages.values():
        source, target_dir = Path(directory).resolve(), out.resolve()
        require(not target_dir.is_relative_to(source), f"The stage {out} is inside the input {directory}")
        require(not source.is_relative_to(target_dir), f"The input {directory} is inside the stage {out}")
    if out.exists():
        require((out / publish.MARKER).is_file(), f"Refusing to replace a non-publish directory: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{out.name}-", dir=out.parent) as temporary:
        pending, previous = Path(temporary) / "pending", Path(temporary) / "previous"
        assets = pending / "assets"
        assets.mkdir(parents=True)
        (pending / publish.MARKER).write_text("generated by RePoE.release.inputs\n")
        specs, receipts = {}, {}
        for name, directory in sorted(packages.items()):
            specs[name], found = package(name, directory, target, assets, filename=filenames.get(name))
            receipts.update({f"{name}:{member}": receipt for member, receipt in found.items()})
        pins = {spec["asset"]: {k: spec[k] for k in ("bytes", "sha256")} for spec in specs.values()}
        (assets / "SHA256SUMS").write_text(publish.sha256sums({name: value["sha256"] for name, value in pins.items()}))
        pins["SHA256SUMS"] = file_pin(assets / "SHA256SUMS")
        staged = {
            "directory": out,
            "assets": dict(sorted(pins.items())),
            "packages": specs,
            "target": target,
            "receipts": receipts,
        }
        if tag is not None:
            body_builder = notes_fn or release_body
            msg_builder = tag_message_fn or tag_message
            (pending / "release-notes.md").write_text(body_builder(staged, tag))
            (pending / "tag-message.txt").write_text(msg_builder(staged, tag))
            (pending / "lock.json").write_bytes(runtime_encoded(lock_entries(staged, tag)))
        with publish.replace_stage(out, pending, previous):
            yield staged


def receipt_problems(repo, receipts, *, rehearsal_warnings=None):
    """Why the staged export receipts cannot be published: a rehearsal, a dirty checkout or unreviewed code."""
    problems = publish.unpublishable(receipts)
    if rehearsal_warnings is not None:
        rehearsal_warnings.extend(f"formal publication blocked: {problem}" for problem in problems)
        problems = []
    commits = {}
    for name, receipt in receipts.items():
        commits.setdefault(receipt["producer"]["commit"], []).append(name)
    for commit, names in sorted(commits.items()):
        # Reviewed code is a commit of the published branch, which preflight has fetched.
        if status := publish.off_branch(repo, commit):
            reason = "is not on" if status == 1 else "cannot be checked against"
            problems.append(
                f"export commit {commit} {reason} {publish.REMOTE}/{publish.BRANCH} "
                f"({len(names)} receipts, e.g. {names[0]})"
            )
    return problems


def lock_entries(staged, tag, repository=publish.REPOSITORY):
    """Release asset pin entries for the staged zips."""
    return {name: {"repository": repository, "tag": tag, **spec} for name, spec in staged["packages"].items()}


def release_body(staged, tag):
    target = staged["target"]
    lines = [
        f"RePoE release inputs for {target['game']} {target['game_patch']} ({target['realm']}).",
        "",
        "Each zip holds one input package and a root `manifest.json` pinning its files "
        "(`repoe-release-input/v1`, or the crafting export's own manifest):",
        "",
    ]
    for name, spec in staged["packages"].items():
        lines.append(f"- `{spec['asset']}` ({name}): {spec['bytes']} bytes, SHA-256 `{spec['sha256']}`")
    lines += [
        "",
        "```json",
        runtime_encoded(lock_entries(staged, tag)).decode().rstrip(),
        "```",
        "",
        "Generated by `RePoE.release.inputs`.",
        "",
    ]
    return "\n".join(lines)


def tag_message(staged, tag):
    target = staged["target"]
    sums = publish.sha256sums({n: v["sha256"] for n, v in staged["assets"].items() if n != "SHA256SUMS"})
    return f"RePoE release inputs {target['game_patch']} ({tag})\n\n{sums}"
