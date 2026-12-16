"""Publish a neutral PoE2 facts archive as the GitHub Release ``facts/<patch>-<n>``.

Stages ``repoe-facts-<patch>.zip`` and ``SHA256SUMS``, verifies the staged archive
completely through ``RePoE.release.facts_archive.validate_facts`` (root manifest
pins, member identities, candidate receipts), and prints the exact tag/push/release
plan. Without ``--yes``, nothing is tagged, pushed or released.

Formal publication requires a trusted capture, acquired in the same invocation:
the official CDN (default), a local client install (``--client-ggpk``), or the
byte-pinned reassembly of a published ``inputs/<patch>-<n>`` Release tag.
Pre-existing local artifacts (``--from-extract``, ``--from-stage``) and local
``--from-inputs`` directories are previews: they stage and print the full plan,
but ``--yes`` is refused for them. Rerun without those options to republish
through a trusted capture; the receipts prove the archive's content either way.

Single-step usage (zero PRs for routine patches on ``master``)::

    mise run facts:publish -- --patch latest --yes

Preview an already-extracted directory (never publishable)::

    mise run facts:publish -- --from-extract .cache/release/facts-0.5.5.8
"""

import argparse
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from RePoE.client import export_receipt
from RePoE.client.source_io import read_file
from RePoE.release import facts_archive, facts_extract, inputs, publish
from RePoE.release.pins import (
    ROOT,
    decode,
    file_pin,
    pin,
    regular,
    require,
    runtime_encoded,
    safe_path,
    valid_patch,
    write_new,
)

TAG_PREFIX = "facts/"
PUBLISH_RESULT_SCHEMA = "repoe-facts-publish-result/v1"
# A published inputs/<patch>-<n> Release tag: pinned upstream bytes, a trusted capture.
INPUTS_TAG = re.compile(r"inputs/[0-9]+\.[0-9]+(?:\.[0-9]+(?:\.[0-9]+)*[a-z]?)?-[1-9][0-9]*")

UNTRUSTED_SOURCE = (
    "formal publication requires a trusted capture (CDN, --client-ggpk or --from-inputs <tag>); "
    "rerun without --from-extract/--from-stage or a local --from-inputs directory"
)


def verify_facts_directory(directory):
    """Verify a facts archive directory and return ``(patch, zip_path, spec, receipts, summary)``.

    Accepts either a ``facts:extract`` output directory (zip, ``SHA256SUMS`` and
    ``facts-summary.json`` at its root) or a staged publish directory (zip and
    ``SHA256SUMS`` under ``assets/``, ``facts-summary.json`` at its root). The
    outer summary, asset identity and SHA256SUMS are checked here; everything
    inside the archive is checked by ``facts_archive.validate_facts``.
    """
    directory = safe_path(directory)
    summary_path = regular(directory / "facts-summary.json")
    summary = decode(read_file(summary_path, facts_archive.MAX_METADATA_BYTES))
    require(summary.get("schema") == facts_extract.SUMMARY_SCHEMA, f"{summary_path}: unexpected summary schema")
    target = summary["target"]
    patch = valid_patch(target["game_patch"])
    spec = summary["package"]
    expected_name = facts_extract.asset_name(patch)
    require(spec.get("asset") == expected_name, f"Unexpected asset name in summary: {spec.get('asset')!r}")
    assets_dir = directory / "assets" if (directory / "assets" / expected_name).is_file() else directory
    zip_path = regular(assets_dir / expected_name)
    require(zip_path.stat().st_size <= facts_archive.MAX_ARCHIVE_BYTES, "Facts ZIP exceeds size bound")
    actual_pin = file_pin(zip_path)
    require(
        actual_pin == {"bytes": spec["bytes"], "sha256": spec["sha256"]},
        f"{zip_path} differs from facts-summary.json",
    )
    sums_text = read_file(assets_dir / "SHA256SUMS", 4096).decode("ascii")
    require(sums_text == publish.sha256sums({expected_name: spec["sha256"]}), "SHA256SUMS differs from zip pin")
    with zipfile.ZipFile(zip_path) as archive:
        receipts = facts_archive.validate_facts(archive, target)
        require(
            spec.get("expanded_bytes") == sum(i.file_size for i in archive.infolist()), "Summary expanded size mismatch"
        )
        expected_sub = {
            g: receipts[export_receipt.receipt_name(g)]["manifest"]
            for g in facts_archive.GROUPS
            if export_receipt.receipt_name(g) in receipts
        }
        require(summary.get("sub_manifests") == expected_sub, "Summary sub-manifest pins differ from archive")
        require(
            spec.get("manifest") == pin(archive.read("manifest.json")),
            "facts-summary.json manifest pin differs from archive",
        )
    return patch, zip_path, spec, receipts, summary


def release_body(staged, tag, summary):
    target = summary["target"]
    spec = summary["package"]
    sub = summary.get("sub_manifests", {})
    lines = [
        f"RePoE neutral facts for {target['game']} {target['game_patch']} ({target['realm']}).",
        "",
        f"- `{spec['asset']}`: {spec['bytes']} bytes, SHA-256 `{spec['sha256']}`",
        f"- Root manifest (`repoe-release-input/v1`): {spec['manifest']['bytes']} bytes, SHA-256 `{spec['manifest']['sha256']}`",
    ]
    if "facts" in sub:
        lines.append(f"- `facts/manifest.json`: SHA-256 `{sub['facts']['sha256']}`")
    if "crafting" in sub:
        lines.append(f"- `crafting/manifest.json`: SHA-256 `{sub['crafting']['sha256']}`")
    if "display-tables/default" in sub and "display-tables/traditional-chinese" in sub:
        lines.append(
            f"- `display-tables/default`: `{sub['display-tables/default']['sha256']}`; "
            f"`display-tables/traditional-chinese`: `{sub['display-tables/traditional-chinese']['sha256']}`"
        )
    lock_entry = {
        "repository": publish.REPOSITORY,
        "tag": tag,
        "asset": spec["asset"],
        "bytes": spec["bytes"],
        "sha256": spec["sha256"],
        "manifest": spec["manifest"],
    }
    lines += [
        "",
        "```json",
        runtime_encoded(lock_entry).decode().rstrip(),
        "```",
        "",
        "Generated by `mise run facts:publish`.",
        "",
    ]
    return "\n".join(lines)


def tag_message(staged, tag, summary):
    patch = summary["target"]["game_patch"]
    sums = publish.sha256sums({n: v["sha256"] for n, v in staged["assets"].items() if n != "SHA256SUMS"})
    return f"RePoE neutral facts {patch} ({tag})\n\n{sums}"


@contextmanager
def stage_facts(directory, out, tag):
    """Stage ``repoe-facts-<patch>.zip`` + ``SHA256SUMS`` from a verified facts directory."""
    patch, zip_path, spec, receipts, summary = verify_facts_directory(directory)
    out = safe_path(out)
    if out.exists():
        require((out / publish.MARKER).is_file(), f"Refusing to replace a non-publish directory: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{out.name}-", dir=out.parent) as temporary:
        pending, previous = Path(temporary) / "pending", Path(temporary) / "previous"
        assets = pending / "assets"
        assets.mkdir(parents=True)
        (pending / publish.MARKER).write_text("generated by RePoE.release.facts_publish\n")
        zip_name = spec["asset"]
        shutil.copyfile(zip_path, assets / zip_name)
        copied_pin = file_pin(assets / zip_name)
        require(
            copied_pin == {"bytes": spec["bytes"], "sha256": spec["sha256"]},
            f"Staged {zip_name} changed while copying",
        )
        # Byte-written: verification compares raw bytes, so newline translation must never apply.
        (assets / "SHA256SUMS").write_bytes(publish.sha256sums({zip_name: spec["sha256"]}).encode("ascii"))
        pins = {
            zip_name: copied_pin,
            "SHA256SUMS": file_pin(assets / "SHA256SUMS"),
        }
        staged = {
            "directory": out,
            "assets": dict(sorted(pins.items())),
            "packages": {"facts": spec},
            "target": summary["target"],
            "receipts": {f"facts:{member}": receipt for member, receipt in receipts.items()},
            "summary": summary,
        }
        (pending / "facts-summary.json").write_bytes(runtime_encoded(summary))
        (pending / "release-notes.md").write_text(release_body(staged, tag, summary))
        (pending / "tag-message.txt").write_text(tag_message(staged, tag, summary))
        with publish.replace_stage(out, pending, previous):
            yield staged


def write_publish_result(path, *, tag, patch, commit, staged, outcome):
    """Write a machine-readable handoff result after a verified formal publication."""
    result_path = safe_path(path)
    require(not result_path.exists(), f"--result-out already exists: {result_path}")
    asset = staged["packages"]["facts"]["asset"]
    payload = {
        "schema": PUBLISH_RESULT_SCHEMA,
        "published": True,
        "repository": publish.REPOSITORY,
        "tag": tag,
        "patch": patch,
        "commit": commit,
        "outcome": outcome,
        "asset": asset,
        "package": dict(staged["assets"][asset]),
        "sums_sha256": staged["assets"]["SHA256SUMS"]["sha256"],
    }
    write_new(result_path, runtime_encoded(payload))
    return payload


def untrusted_source(from_extract, from_stage, from_inputs):
    """Why this capture source can only preview, or None for a trusted capture."""
    if from_extract is not None:
        return "--from-extract"
    if from_stage is not None:
        return "--from-stage"
    if from_inputs is not None and (Path(from_inputs).is_dir() or INPUTS_TAG.fullmatch(str(from_inputs)) is None):
        return "a local --from-inputs directory"
    return None


def main(argv=None, runner=None):
    parser = argparse.ArgumentParser(
        prog="facts:publish",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--patch", help="game patch or 'latest' (CDN only; default)")
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument(
        "--from-extract",
        type=Path,
        help="preview an existing facts:extract output directory (dry-run only, never published)",
    )
    source_group.add_argument(
        "--from-stage",
        type=Path,
        help="preview an existing staged publish directory (dry-run only, never published)",
    )
    source_group.add_argument("--client-ggpk", type=Path, help="extract from local PoE2 install dir or Content.ggpk")
    source_group.add_argument(
        "--from-inputs",
        metavar="TAG_OR_DIR",
        help="reassemble a published inputs/<patch>-<n> Release tag; "
        "a local directory is a preview (dry-run only, never published)",
    )
    parser.add_argument("--cdn-cache", type=Path, help="override CDN range cache directory")
    parser.add_argument(
        "--network-budget-mib",
        type=int,
        default=facts_extract.DEFAULT_NETWORK_BUDGET_MIB,
        help=f"maximum CDN download budget in MiB (default: {facts_extract.DEFAULT_NETWORK_BUDGET_MIB})",
    )
    parser.add_argument("--tree-reference", type=Path, help="explicit path to pinned official-tree JSON")
    parser.add_argument(
        "--new-sequence",
        action="store_true",
        help="allocate the next sequence number on HEAD even if HEAD already has a tag for this patch",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="stage and print the plan only (the default)")
    mode.add_argument("--yes", action="store_true", help="tag, push and create the GitHub Release")
    parser.add_argument("--result-out", type=Path, help="write a fresh handoff result after a successful --yes")
    parser.add_argument("--repo", type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--stage", type=Path, default=publish.STAGE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    run = runner or publish.default_runner(args.repo)
    try:
        result_out = None
        if args.result_out is not None:
            result_out = safe_path(args.result_out)
            require(not result_out.exists(), f"--result-out already exists: {result_out}")
        preview_dir = args.from_extract or args.from_stage
        untrusted = untrusted_source(args.from_extract, args.from_stage, args.from_inputs)
        if args.yes and untrusted is not None:
            parser.exit(1, f"facts:publish: {untrusted} is a preview source: {UNTRUSTED_SOURCE}\n")
        commit, problems, warnings = publish.preflight(args.repo, preview=not args.yes)
        if args.yes and (problem := publish.gh_problem(run)):
            problems.append(problem)
        if untrusted is not None:
            warnings.append(f"{untrusted} can only preview: {UNTRUSTED_SOURCE}")

        if preview_dir is not None:
            summary_raw = read_file(preview_dir / "facts-summary.json", facts_archive.MAX_METADATA_BYTES)
            patch = valid_patch(decode(summary_raw)["target"]["game_patch"])
            require(
                args.patch is None or args.patch == patch,
                f"--patch {args.patch} differs from summary target {patch}",
            )
        else:
            patch_arg = args.patch or "latest"
            if patch_arg == "latest":
                require(
                    args.client_ggpk is None and args.from_inputs is None,
                    "--patch latest requires CDN; pass --patch for --client-ggpk or --from-inputs",
                )
                patch = valid_patch(facts_extract.client_version.query()["version"])
            else:
                patch = valid_patch(patch_arg)

        tags = publish.list_remote_tags(args.repo, prefix=TAG_PREFIX)
        decision = publish.plan(args.repo, patch, commit, tags, prefix=TAG_PREFIX, allow_new_sequence=args.new_sequence)
        problems += decision["problems"]
        if args.yes and (problems or warnings):
            parser.exit(1, "facts:publish: refusing to publish:\n" + publish.bullets(problems + warnings))

        if preview_dir is None:
            # In dry-run on a dirty tree, extract as rehearsal so staging still previews the assets;
            # the rehearsal export receipts below will list the refusal either way.
            rehearsal = (not args.yes) and bool(export_receipt.checkout_identity(args.repo)["dirty"])
            patch, extract_dir, _ = facts_extract.extract(
                patch=patch,
                client_ggpk=args.client_ggpk,
                from_inputs=args.from_inputs,
                cdn_cache=args.cdn_cache,
                network_budget_mib=args.network_budget_mib,
                tree_reference=args.tree_reference,
                rehearsal=rehearsal,
                skip_validate=False,
                repo=args.repo,
            )
        else:
            extract_dir = preview_dir

        sequence = decision["sequence"]
        tag = publish.tag_name(patch, sequence if sequence is not None else "<n>", TAG_PREFIX)
        with stage_facts(extract_dir, args.stage / f"facts-poe2-international-{patch}", tag) as staged:
            steps, action = publish.release_steps(run, staged, tag, commit, decision["action"])
        problems += inputs.receipt_problems(
            args.repo, staged["receipts"], rehearsal_warnings=None if args.yes else warnings
        )
        if staged["summary"].get("rehearsal"):
            if args.yes:
                problems.append("facts-summary.json is marked as a rehearsal")
            else:
                warnings.append("formal publication blocked: facts-summary.json is marked as a rehearsal")
    except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile) as error:
        parser.exit(1, f"facts:publish: {error}\n")
    if steps is None and problems:
        parser.exit(1, "facts:publish: refusing to publish:\n" + publish.bullets(problems))
    if steps is None:
        if args.yes and (refused := publish.unpublishable(staged["receipts"])):
            parser.exit(1, "facts:publish: refusing to publish:\n" + publish.bullets(refused))
        for warning in warnings:
            print(f"warning: {warning}")
        print(f"already published: {tag} names HEAD and its Release assets equal the staged ones")
        if args.yes and result_out is not None:
            write_publish_result(
                result_out, tag=tag, patch=patch, commit=commit, staged=staged, outcome="already-published"
            )
        return
    publish.carry_out(parser, run, staged, tag, commit, steps, action, problems, warnings, args.yes)
    if args.yes and result_out is not None:
        write_publish_result(result_out, tag=tag, patch=patch, commit=commit, staged=staged, outcome="published")


if __name__ == "__main__":
    main()
