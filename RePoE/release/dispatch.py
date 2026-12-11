"""Verify a published ``facts/<patch>-<n>`` Release and dispatch to ``ackness/poe2-zh-cn-stats``.

Never assumes publication from a prior step's exit code or a local candidate.
Always queries GitHub for the exact Release state and ``SHA256SUMS``, verifies
that no newer published sequence exists for the same patch, and sends
``repository_dispatch`` (``repoe-facts-published``) only when not in
``--dry-run`` mode and ``LOCALE_DISPATCH_TOKEN`` is configured.
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

from RePoE.release import facts_extract, facts_publish, publish
from RePoE.release.pins import (
    HEX,
    ROOT,
    decode,
    regular,
    require,
    safe_path,
    valid_patch,
)

SOURCE_REPOSITORY = publish.REPOSITORY
TARGET_REPOSITORY = "ackness/poe2-zh-cn-stats"
EVENT_TYPE = "repoe-facts-published"
DEFAULT_TOKEN_ENV = "LOCALE_DISPATCH_TOKEN"
MAX_METADATA_BYTES = 2 * 1024 * 1024

FACTS_TAG_RE = re.compile(r"facts/([0-9]+\.[0-9]+(?:\.[0-9]+(?:\.[0-9]+)*[a-z]?)?)-([1-9][0-9]*)")
SUMS_LINE_RE = re.compile(r"^([0-9a-f]{64}) [ *]([A-Za-z0-9._-]+)$")


def parse_facts_tag(tag):
    """Return ``(patch, sequence)`` for a strict ``facts/<patch>-<n>`` tag."""
    require(isinstance(tag, str), f"Invalid facts tag: {tag!r}")
    match = FACTS_TAG_RE.fullmatch(tag)
    require(match is not None, f"Expected a facts/<patch>-<n> tag, got {tag!r}")
    patch = valid_patch(match.group(1))
    return patch, int(match.group(2))


def parse_sha256sums(raw):
    """Parse ``SHA256SUMS`` strictly without duplicate asset names."""
    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
    require(len(text.encode("utf-8")) <= 64 * 1024, "SHA256SUMS exceeds size bound")
    digests = {}
    for line in text.rstrip("\r\n").splitlines():
        if not line:
            continue
        match = SUMS_LINE_RE.fullmatch(line)
        require(match is not None, f"Malformed SHA256SUMS line: {line!r}")
        digest, name = match.groups()
        require(name not in digests, f"SHA256SUMS repeats asset {name}")
        digests[name] = digest
    return digests


def read_publish_result(path):
    """Read and validate a ``repoe-facts-publish-result/v1`` file."""
    resolved = safe_path(path)
    raw = regular(resolved).read_bytes()
    require(len(raw) <= MAX_METADATA_BYTES, f"Publish result exceeds size limit: {resolved}")
    doc = decode(raw)
    require(isinstance(doc, dict), "Publish result must be a JSON object")
    require(
        doc.get("schema") == facts_publish.PUBLISH_RESULT_SCHEMA,
        f"Unexpected publish result schema: {doc.get('schema')!r}",
    )
    require(doc.get("published") is True, "Publish result is not marked published=true")
    require(
        doc.get("repository") == SOURCE_REPOSITORY,
        f"Unexpected publish result repository: {doc.get('repository')!r}",
    )
    tag = doc.get("tag")
    patch, sequence = parse_facts_tag(tag)
    require(doc.get("patch") == patch, f"Publish result patch {doc.get('patch')!r} disagrees with tag {tag!r}")
    expected_asset = facts_extract.asset_name(patch)
    require(doc.get("asset") == expected_asset, f"Unexpected publish result asset: {doc.get('asset')!r}")
    pkg = doc.get("package")
    require(
        isinstance(pkg, dict)
        and type(pkg.get("bytes")) is int
        and pkg["bytes"] > 0
        and isinstance(pkg.get("sha256"), str)
        and HEX.fullmatch(pkg["sha256"]) is not None,
        "Invalid package pin in publish result",
    )
    return {
        "tag": tag,
        "patch": patch,
        "sequence": sequence,
        "asset": expected_asset,
        "bytes": pkg["bytes"],
        "sha256": pkg["sha256"],
    }


def default_runner(repo=ROOT):
    """Run an external command without printing secrets."""

    def run(command, *, input_bytes=None, env=None):
        return subprocess.run(
            command,
            cwd=repo,
            input=input_bytes,
            env=env,
            capture_output=True,
            check=False,
        )

    return run


def verify_published_facts(run, tag, *, repository=SOURCE_REPOSITORY, expected_package=None):
    """Independently verify that ``tag`` is a published non-draft/non-prerelease Release with valid SHA256SUMS."""
    patch, sequence = parse_facts_tag(tag)
    expected_asset = facts_extract.asset_name(patch)

    view = run(
        [
            "gh",
            "release",
            "view",
            tag,
            "--repo",
            repository,
            "--json",
            "tagName,isDraft,isPrerelease,publishedAt,assets",
        ]
    )
    require(
        view.returncode == 0,
        f"Cannot verify published Release {repository}@{tag}: {view.stderr.decode(errors='replace').strip()}",
    )
    meta = decode(view.stdout)
    require(isinstance(meta, dict) and meta.get("tagName") == tag, f"Invalid Release metadata for {repository}@{tag}")
    require(
        meta.get("isDraft") is False
        and meta.get("isPrerelease") is False
        and isinstance(meta.get("publishedAt"), str)
        and bool(meta["publishedAt"]),
        f"{repository}@{tag} is not a published non-draft, non-prerelease Release",
    )
    assets = meta.get("assets")
    require(isinstance(assets, list), f"Invalid assets list for {repository}@{tag}")
    by_name = {item["name"]: item for item in assets if isinstance(item, dict) and isinstance(item.get("name"), str)}
    asset_meta = by_name.get(expected_asset)
    sums_meta = by_name.get("SHA256SUMS")
    require(
        asset_meta is not None
        and asset_meta.get("state") == "uploaded"
        and type(asset_meta.get("size")) is int
        and asset_meta["size"] > 0,
        f"{repository}@{tag} is missing uploaded asset {expected_asset}",
    )
    require(
        sums_meta is not None
        and sums_meta.get("state") == "uploaded"
        and type(sums_meta.get("size")) is int
        and sums_meta["size"] > 0,
        f"{repository}@{tag} is missing uploaded SHA256SUMS",
    )

    sums_res = run(
        [
            "gh",
            "release",
            "download",
            tag,
            "--repo",
            repository,
            "--pattern",
            "SHA256SUMS",
            "--output",
            "-",
        ]
    )
    require(
        sums_res.returncode == 0,
        f"Cannot read {repository}@{tag} SHA256SUMS: {sums_res.stderr.decode(errors='replace').strip()}",
    )
    sums = parse_sha256sums(sums_res.stdout)
    asset_sha = sums.get(expected_asset)
    require(
        isinstance(asset_sha, str) and HEX.fullmatch(asset_sha) is not None,
        f"{repository}@{tag} SHA256SUMS does not list {expected_asset}",
    )
    digest = asset_meta.get("digest")
    require(
        not digest or digest == f"sha256:{asset_sha}",
        f"{repository}@{tag} {expected_asset} digest {digest!r} differs from SHA256SUMS {asset_sha}",
    )
    if expected_package is not None:
        require(
            asset_sha == expected_package["sha256"] and asset_meta["size"] == expected_package["bytes"],
            f"{repository}@{tag} published {expected_asset} differs from local publish result",
        )
    return {
        "repository": repository,
        "tag": tag,
        "patch": patch,
        "sequence": sequence,
        "asset": expected_asset,
        "bytes": asset_meta["size"],
        "sha256": asset_sha,
    }


def latest_published_sequence(run, patch, *, repository=SOURCE_REPOSITORY):
    """Return the highest published sequence number for ``facts/<patch>-<n>`` (or None)."""
    valid_patch(patch)
    listed = run(
        [
            "gh",
            "api",
            "--paginate",
            f"repos/{repository}/releases",
            "--jq",
            ".[] | {tag_name,draft,prerelease,published_at}",
        ]
    )
    require(
        listed.returncode == 0,
        f"Cannot list published Releases on {repository}: {listed.stderr.decode(errors='replace').strip()}",
    )
    text = listed.stdout.decode("utf-8").strip()
    highest = None
    if not text:
        return None
    for line in text.splitlines():
        row = decode(line.encode("utf-8"))
        if (
            not isinstance(row, dict)
            or row.get("draft") is not False
            or row.get("prerelease") is not False
            or not isinstance(row.get("published_at"), str)
            or not row["published_at"]
        ):
            continue
        tag = row.get("tag_name")
        match = FACTS_TAG_RE.fullmatch(tag) if isinstance(tag, str) else None
        if not match or match.group(1) != patch:
            continue
        seq = int(match.group(2))
        if highest is None or seq > highest:
            highest = seq
    return highest


def dispatch_facts(
    *,
    tag=None,
    result_file=None,
    source_repository=SOURCE_REPOSITORY,
    target_repository=TARGET_REPOSITORY,
    event_type=EVENT_TYPE,
    token_env=DEFAULT_TOKEN_ENV,
    dry_run=False,
    require_token=False,
    runner=None,
    environ=None,
):
    """Verify a published facts Release and dispatch ``repoe-facts-published`` to the locale repository."""
    run = runner or default_runner()
    env_map = dict(os.environ if environ is None else environ)
    require(tag is not None or result_file is not None, "Provide --result FILE or --tag facts/<patch>-<n>")

    expected_package = None
    if result_file is not None:
        recorded = read_publish_result(result_file)
        if tag is not None:
            require(tag == recorded["tag"], f"--tag {tag} disagrees with publish result {recorded['tag']}")
        tag = recorded["tag"]
        expected_package = {"bytes": recorded["bytes"], "sha256": recorded["sha256"]}

    verified = verify_published_facts(run, tag, repository=source_repository, expected_package=expected_package)
    latest_seq = latest_published_sequence(run, verified["patch"], repository=source_repository)
    if latest_seq is not None and latest_seq > verified["sequence"]:
        newer_tag = publish.tag_name(verified["patch"], latest_seq, facts_publish.TAG_PREFIX)
        return {
            "status": "skipped-superseded",
            "dispatched": False,
            "tag": verified["tag"],
            "patch": verified["patch"],
            "latest_tag": newer_tag,
            "target_repository": target_repository,
            "event_type": event_type,
            "note": f"skipping stale {verified['tag']}: newer published Release {newer_tag} already exists",
        }

    payload = {
        "event_type": event_type,
        "client_payload": {
            "facts": verified["tag"],
            "patch": verified["patch"],
            "asset": verified["asset"],
            "sha256": verified["sha256"],
        },
    }

    if dry_run:
        return {
            "status": "dry-run",
            "dispatched": False,
            "tag": verified["tag"],
            "patch": verified["patch"],
            "target_repository": target_repository,
            "event_type": event_type,
            "payload": payload,
            "note": "dry run: verified Release; no repository_dispatch was sent",
        }

    token = env_map.get(token_env, "").strip()
    if not token:
        note = (
            f"{token_env} is not configured; skipped repository_dispatch to {target_repository} "
            f"(configure a fine-grained PAT or GitHub App token with {target_repository} contents:write "
            "to enable automatic locale publishing)"
        )
        require(not require_token, note)
        return {
            "status": "skipped-no-token",
            "dispatched": False,
            "tag": verified["tag"],
            "patch": verified["patch"],
            "target_repository": target_repository,
            "event_type": event_type,
            "note": note,
        }

    dispatch_env = dict(env_map)
    dispatch_env["GH_TOKEN"] = token
    body = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    sent = run(
        [
            "gh",
            "api",
            "--method",
            "POST",
            f"repos/{target_repository}/dispatches",
            "--input",
            "-",
        ],
        input_bytes=body,
        env=dispatch_env,
    )
    require(
        sent.returncode == 0,
        f"Failed to dispatch {event_type} to {target_repository}: {sent.stderr.decode(errors='replace').strip()}",
    )
    return {
        "status": "dispatched",
        "dispatched": True,
        "tag": verified["tag"],
        "patch": verified["patch"],
        "target_repository": target_repository,
        "event_type": event_type,
        "payload": payload,
    }


def main(argv=None, *, runner=None, environ=None):
    parser = argparse.ArgumentParser(prog="facts:dispatch", description=__doc__)
    parser.add_argument("--result", type=Path, help="repoe-facts-publish-result/v1 JSON written by facts:publish --yes")
    parser.add_argument("--tag", help="explicit published facts/<patch>-<n> Release tag")
    parser.add_argument("--target-repo", default=TARGET_REPOSITORY, help=argparse.SUPPRESS)
    parser.add_argument("--token-env", default=DEFAULT_TOKEN_ENV, help=f"token env var (default: {DEFAULT_TOKEN_ENV})")
    parser.add_argument(
        "--dry-run", action="store_true", help="verify Release and print planned payload without writing"
    )
    parser.add_argument("--require-token", action="store_true", help="exit non-zero when the dispatch token is unset")
    parser.add_argument("--json", action="store_true", help="print structured JSON result")
    args = parser.parse_args(argv)
    try:
        outcome = dispatch_facts(
            tag=args.tag,
            result_file=args.result,
            target_repository=args.target_repo,
            token_env=args.token_env,
            dry_run=args.dry_run,
            require_token=args.require_token,
            runner=runner,
            environ=environ,
        )
    except (ValueError, KeyError, TypeError, OSError) as error:
        parser.exit(1, f"facts:dispatch: {error}\n")
    if args.json:
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
    else:
        print(
            f"facts:dispatch: {outcome['status']} ({outcome['tag']} -> "
            f"{outcome['target_repository']} [{outcome['event_type']}])"
        )
        if outcome.get("note"):
            print(f"  note: {outcome['note']}")


if __name__ == "__main__":
    main()
