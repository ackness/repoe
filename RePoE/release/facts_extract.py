"""Extract and package a PoE2 patch's neutral facts into one deterministic archive.

Produces ``repoe-facts-<patch>.zip``, ``SHA256SUMS`` and ``facts-summary.json``
from one of three acquisition backends:
- ``--cdn`` (default): live official CDN via ``RePoE.client.version`` (for
  ``--patch latest``) and bounded HTTP 206 Range fetches against
  ``patch-poe2.poecdn.com/<patch>/Bundles2/``, parsing ``_.index.bin`` once and
  expanding item ``.it`` inheritance and CSD ``include`` closures dynamically.
- ``--client-ggpk PATH``: local PoE2 install directory or ``Content.ggpk`` via
  ``PyPoE.poe.file.file_system.FileSystem`` (requires explicit ``--patch``).
- ``--from-inputs DIR_OR_TAG``: reassemble a historical ``inputs/<patch>-<n>``
  directory or GitHub Release tag into the unified neutral ``repoe-facts``
  archive, stripping legacy PoBR codec/provenance directories and verifying
  crafting facts byte for byte.

The resulting archive has root ``manifest.json`` (``repoe-release-input/v1``)
and is directly consumable by both PoBR (``pobr-pack``) and
``poe2-zh-cn-stats`` (``display-tables/default`` + ``display-tables/traditional-chinese``
sharing one ``source-lock.json``).
"""

import argparse
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import zipfile

from RePoE.client import export_receipt, version as client_version
from RePoE.client.facts_source import DEFAULT_NETWORK_BUDGET_MIB, CdnFetcher, GgpkFetcher
from RePoE.client.limits import MAX_TREE_REFERENCE_BYTES
from RePoE.client.source_io import read_file
from RePoE.native import (
    crafting_facts,
    csd as native_csd,
    descriptions,
    facts,
    item_inheritance,
    metadata,
    schema_candidate,
    tables,
    validate,
)
from RePoE.native.tools import pinned_pypoe
from RePoE.release import facts_archive, inputs, publish
from RePoE.release.pins import (
    CACHE,
    ROOT,
    decode,
    display,
    encoded,
    file_pin,
    pin,
    regular,
    relative,
    require,
    runtime_encoded,
    safe_path,
    sha256,
    valid_patch,
    write_new,
)

SUMMARY_SCHEMA = "repoe-facts-summary/v1"
FACTS_PROFILE = facts.ITEMS_ACTORS_PROFILE
OFFICIAL_TREE_LOCK_KEY = "official-passive-tree"

DISPLAY_TABLES = facts_archive.DISPLAY_TABLES
SUPPLEMENTS = tuple(
    (directory, directory.replace("/", "-"), table_names)
    for directory, table_names in facts_archive.TABLE_GROUPS.items()
    if directory not in facts_archive.DISPLAY_GROUPS
)
TREE_CSD_ROOTS = facts_archive.DESCRIPTION_ROOTS["passive-tree/tree-descriptions"]
ITEM_CSD_ROOTS = facts_archive.DESCRIPTION_ROOTS["stat-descriptions/item-descriptions"]
CHARACTER_METADATA_GROUP = facts_archive.CHARACTER_METADATA_GROUP
CHARACTER_METADATA_ROOTS = facts_archive.CHARACTER_METADATA_ROOTS

DECODER_PINS = {
    "repository": "https://github.com/repoe-fork/pypoe",
    "revision": facts.PYPOE,
    "dat_schema_repository": "https://github.com/poe-tool-dev/dat-schema",
    "dat_schema_revision": facts.SCHEMA,
    "schema_sha256": facts.SCHEMA_SHA,
}


def log(message):
    print(f"facts:extract: {message}", file=sys.stderr, flush=True)


def asset_name(patch):
    return f"repoe-facts-{patch}.zip"


def static_resource_paths():
    """All client resource paths known before decoding BaseItemTypes or parsing CSD includes."""
    english_tables = set(facts.profile_tables(FACTS_PROFILE))
    for _, _, table_names in SUPPLEMENTS:
        english_tables.update(table_names)
    english_tables.update(DISPLAY_TABLES)
    paths = [f"Data/Balance/{name}.datc64" for name in sorted(english_tables)]
    paths.append(facts.PSG)
    paths.extend(f"Data/Balance/Traditional Chinese/{name}.datc64" for name in sorted(DISPLAY_TABLES))
    paths.extend(sorted(set(TREE_CSD_ROOTS) | set(ITEM_CSD_ROOTS)))
    paths.extend(sorted(CHARACTER_METADATA_ROOTS))
    return paths


# --- official passive tree reference -------------------------------------------------------------


def official_tree_spec(sources_lock=ROOT / "sources" / "sources.lock.json", *, patch=None):
    """Load the pinned GGG skill-tree export entry from ``sources/sources.lock.json``."""
    lock = decode(regular(sources_lock).read_bytes())
    entry = lock["sources"][facts_archive.official_tree_lock_key(patch)]
    revision = entry["revision"]
    expected_sha = entry["sha256"]
    rel_path = entry["path"]
    repository = entry["repository"].rstrip("/")
    require(isinstance(revision, str) and len(revision) == 40, "Invalid official-passive-tree revision")
    require(isinstance(expected_sha, str) and len(expected_sha) == 64, "Invalid official-passive-tree sha256")
    require(isinstance(rel_path, str) and rel_path, "Invalid official-passive-tree path")
    require(repository.startswith("https://github.com/"), "Expected GitHub official-passive-tree repository")
    owner_repo = repository.removeprefix("https://github.com/")
    raw_url = f"https://raw.githubusercontent.com/{owner_repo}/{revision}/{rel_path}"
    return {
        "filename": f"official-tree-{revision[:8]}.json",
        "member": f"passive-tree/tree-reference/official-tree-{revision[:8]}.json",
        "sha256": expected_sha,
        "revision": revision,
        "url": raw_url,
    }


def _fetch_https_bounded(url, max_bytes):
    import requests

    require(url.startswith("https://"), f"Expected HTTPS URL: {url}")
    with requests.get(
        url,
        headers={"User-Agent": "RePoE-facts-extract/1", "Accept-Encoding": "identity"},
        timeout=30,
        stream=True,
        allow_redirects=False,
    ) as response:
        require(response.status_code == 200, f"HTTP {response.status_code} fetching {url}")
        data = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            data.extend(chunk)
            require(len(data) <= max_bytes, f"Downloaded file exceeds {max_bytes} bytes: {url}")
    return bytes(data)


def resolve_tree_reference(
    explicit_path=None,
    *,
    cache_dir=CACHE / "downloads",
    sources_lock=ROOT / "sources" / "sources.lock.json",
    patch=None,
):
    """Return ``(member_path, raw_bytes)`` for the pinned official passive tree JSON."""
    spec = official_tree_spec(sources_lock, patch=patch)
    expected = spec["sha256"]
    if explicit_path is not None:
        raw = read_file(explicit_path, MAX_TREE_REFERENCE_BYTES)
        require(sha256(raw) == expected, f"Tree reference {explicit_path} SHA-256 differs from pinned {expected}")
        return spec["member"], raw
    cached = Path(cache_dir) / expected
    if cached.is_file() and not cached.is_symlink():
        raw = read_file(cached, MAX_TREE_REFERENCE_BYTES)
        if sha256(raw) == expected:
            return spec["member"], raw
    log(f"fetching pinned official passive tree from {spec['url']}")
    raw = _fetch_https_bounded(spec["url"], MAX_TREE_REFERENCE_BYTES)
    require(sha256(raw) == expected, f"Downloaded tree reference SHA-256 differs from pinned {expected}")
    if not cached.exists():
        write_new(cached, raw)
    return spec["member"], raw


# --- dynamic closure helpers ---------------------------------------------------------------------


def _discover_csd_closures(fetch_fn, raw_store):
    """Expand CSD literal include closures for both tree and item description roots."""
    parsed = {}
    pending = sorted(set(TREE_CSD_ROOTS) | set(ITEM_CSD_ROOTS))
    while pending:
        require(len(parsed.keys() | set(pending)) <= descriptions.MAX_FILES, "CSD closure exceeded maximum file count")
        missing = [p for p in pending if p not in raw_store]
        if missing:
            for path, (raw, meta) in fetch_fn(missing).items():
                raw_store[path] = (raw, meta)
        next_wave = set()
        for path in pending:
            if path in parsed:
                continue
            raw, _ = raw_store[path]
            doc = native_csd.parse_csd(path, raw)
            parsed[path] = doc
            for record in doc["records"]:
                if record["kind"] == "include":
                    target = record["target"]
                    if target not in parsed:
                        next_wave.add(target)
        pending = sorted(next_wave)
    tree_paths = sorted(native_csd.validate_closure(parsed, TREE_CSD_ROOTS))
    item_paths = sorted(native_csd.validate_closure(parsed, ITEM_CSD_ROOTS))
    return tree_paths, item_paths


def _decode_base_item_inherits(raw_base_item_types):
    """Decode ``BaseItemTypes.datc64`` to discover all root ``.it`` inheritance paths."""
    with pinned_pypoe(), redirect_stdout(sys.stderr):
        _, schema_bytes = schema_candidate._inputs(ROOT)
        _, specification = schema_candidate._native_specification(schema_bytes)
        schema_tables = {t["name"]: t for t in decode(schema_bytes)["tables"]}
        table = facts._decode_dat("BaseItemTypes", raw_base_item_types, specification, schema_tables["BaseItemTypes"])
    roots = set()
    for row in table["rows"]:
        value = row["values"].get("InheritsFrom")
        if not value or value == "nothing":
            continue
        normalized = value.replace("\\", "/")
        if not normalized.endswith(".it"):
            normalized += ".it"
        roots.add(item_inheritance.resource_path(normalized))
    require(roots, "BaseItemTypes.datc64 yielded no InheritsFrom .it roots")
    return sorted(roots)


def _discover_item_inheritance_closure(fetch_fn, raw_store):
    """Discover all ``.it`` files reachable from ``BaseItemTypes.InheritsFrom``."""
    it_roots = _decode_base_item_inherits(raw_store["Data/Balance/BaseItemTypes.datc64"][0])
    parsed = {}
    pending = list(it_roots)
    while pending:
        require(
            len(parsed.keys() | set(pending)) <= item_inheritance.MAX_FILES,
            "Item .it closure exceeded maximum file count",
        )
        missing = [p for p in pending if p not in raw_store]
        if missing:
            for path, (raw, meta) in fetch_fn(missing).items():
                raw_store[path] = (raw, meta)
        next_wave = set()
        for path in pending:
            if path in parsed:
                continue
            raw, _ = raw_store[path]
            doc = item_inheritance.parse_item(path, raw)
            parsed[path] = doc
            parent = doc["extends"]["target"]
            if parent is not None and parent not in parsed:
                next_wave.add(parent)
        pending = sorted(next_wave)
    return it_roots, sorted(parsed)


def _discover_metadata_closure(fetch_fn, raw_store, roots=CHARACTER_METADATA_ROOTS):
    """Discover all ``.ot`` files reachable from ``roots`` via literal ``extends``."""
    parsed = {}
    pending = list(roots)
    while pending:
        require(len(parsed.keys() | set(pending)) <= metadata.MAX_FILES, "Metadata closure exceeded maximum file count")
        missing = [p for p in pending if p not in raw_store]
        if missing:
            for path, (raw, meta) in fetch_fn(missing).items():
                raw_store[path] = (raw, meta)
        next_wave = set()
        for path in pending:
            if path in parsed:
                continue
            raw, _ = raw_store[path]
            doc = metadata.parse_metadata(path, raw)
            parsed[path] = doc
            parent = doc["extends"][0]["target"]
            if parent is not None and parent not in parsed:
                next_wave.add(parent)
        pending = sorted(next_wave)
    metadata.validate_closure(parsed, roots)
    return list(roots), sorted(parsed)


def _write_raw_tree(raw_root, raw_store):
    for rel_path, (raw, _) in sorted(raw_store.items()):
        relative(rel_path)
        dest = raw_root / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)


def _build_unified_source_lock(
    patch,
    realm,
    raw_store,
    *,
    evidence,
    base_url,
    it_roots,
    it_paths,
    tree_csd_paths,
    item_csd_paths,
    character_metadata_paths=CHARACTER_METADATA_ROOTS,
):
    """Construct one schema_version=1 source lock shared across all exports of a patch."""
    acquisition = {"status": "unreviewed-acquisition-draft", "evidence": evidence}

    def entry(paths, *, include_decoder=False, profile=None, language=None, roots=None):
        source = {
            "kind": "official-client-resource-candidate",
            "game": "poe2",
            "game_patch": patch,
            "realm": realm,
            "acquisition": acquisition,
            "resources": {p: raw_store[p][1] for p in sorted(paths)},
        }
        if base_url is not None:
            source["base_url"] = base_url
        if include_decoder:
            source["decoder"] = dict(DECODER_PINS)
        if profile is not None:
            source["profile"] = profile
        if language is not None:
            source["language"] = language
        if roots is not None:
            source["roots"] = list(roots)
        return source

    facts_paths = [f"Data/Balance/{name}.datc64" for name in facts.profile_tables(FACTS_PROFILE)] + [facts.PSG]
    sources_map = {
        "facts": entry(facts_paths, include_decoder=True, profile=FACTS_PROFILE),
        "item-inheritance": entry(it_paths, roots=it_roots),
        "characters-metadata": entry(character_metadata_paths, roots=list(CHARACTER_METADATA_ROOTS)),
        "tree-descriptions": entry(tree_csd_paths, roots=list(TREE_CSD_ROOTS)),
        "item-descriptions": entry(item_csd_paths, roots=list(ITEM_CSD_ROOTS)),
        "display-tables-default": entry(
            [f"Data/Balance/{name}.datc64" for name in DISPLAY_TABLES],
            include_decoder=True,
            language="English",
        ),
        "display-tables-traditional-chinese": entry(
            [f"Data/Balance/Traditional Chinese/{name}.datc64" for name in DISPLAY_TABLES],
            include_decoder=True,
            language="Traditional Chinese",
        ),
    }
    for _, source_key, table_names in SUPPLEMENTS:
        sources_map[source_key] = entry(
            [f"Data/Balance/{name}.datc64" for name in table_names],
            include_decoder=True,
            language="English",
        )
    return {"schema_version": 1, "sources": sources_map}


# --- packaging & summary -------------------------------------------------------------------------


def _summarize_stage(stage_tree, spec, receipts, *, target, backend, details):
    """Build ``facts-summary.json`` recording key sub-manifest digests and archive pins."""
    sub_manifests = {
        group: file_pin(stage_tree / group / "manifest.json")
        for group in facts_archive.GROUPS
        if (stage_tree / group / "manifest.json").is_file()
    }
    return {
        "schema": SUMMARY_SCHEMA,
        "target": target,
        "backend": backend,
        "package": spec,
        "sub_manifests": sub_manifests,
        "receipt_count": len(receipts),
        "export_receipts_rehearsed": any(r.get("rehearsal", False) for r in receipts.values()),
        **details,
    }


EXTRACT_MARKER = "generated by RePoE.release.facts_extract\n"


def _output_directory(out_dir, patch):
    out_dir = safe_path(out_dir)
    zip_filename = asset_name(patch)
    if out_dir.exists():
        expected = {zip_filename, "SHA256SUMS", "facts-summary.json", ".facts-extract"}
        require(
            out_dir.is_relative_to(CACHE)
            and out_dir != CACHE
            and out_dir.is_dir()
            and {entry.name for entry in out_dir.iterdir()} == expected
            and all(regular(out_dir / name) for name in expected)
            and (out_dir / ".facts-extract").read_text() == EXTRACT_MARKER,
            f"Refusing to replace non-extract directory: {out_dir}",
        )
    return out_dir


def _finalize_output(stage_tree, target, out_dir, *, backend, details):
    """Keep the old output in place until the replacement package is complete."""
    patch = target["game_patch"]
    out_dir = _output_directory(out_dir, patch)
    zip_filename = asset_name(patch)
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_dir.parent, prefix=".extract-") as temp:
        pending, previous = Path(temp) / "pending", Path(temp) / "previous"
        pending.mkdir()
        spec, _ = inputs.package("facts", stage_tree, target, pending, filename=zip_filename)
        with zipfile.ZipFile(pending / zip_filename) as archive:
            receipts = facts_archive.validate_facts(archive, target)
        # Byte-written: verification compares raw bytes, so newline translation must never apply.
        (pending / "SHA256SUMS").write_bytes(publish.sha256sums({spec["asset"]: spec["sha256"]}).encode("ascii"))
        summary = _summarize_stage(stage_tree, spec, receipts, target=target, backend=backend, details=details)
        (pending / "facts-summary.json").write_bytes(runtime_encoded(summary))
        (pending / ".facts-extract").write_text(EXTRACT_MARKER)
        if _output_directory(out_dir, patch).exists():
            out_dir.rename(previous)
        try:
            pending.rename(out_dir)
        except OSError:
            if previous.exists():
                previous.rename(out_dir)
            raise
    return summary


# --- extraction pipelines ------------------------------------------------------------------------


def extract_with_fetcher(
    patch,
    fetcher,
    out_dir,
    *,
    backend,
    realm="international",
    rehearsal=False,
    skip_validate=False,
    tree_reference_path=None,
    sources_lock=ROOT / "sources" / "sources.lock.json",
    repo=ROOT,
):
    """Run full extraction from any fetcher implementing ``fetch(paths)`` and ``evidence()``."""
    valid_patch(patch)
    target = {"game": "poe2", "game_patch": patch, "realm": realm}
    work_parent = CACHE / "work"
    work_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"facts-{patch}-", dir=work_parent) as temporary:
        work = Path(temporary)
        raw_root = work / "raw"
        stage_tree = work / "package"
        raw_root.mkdir()
        stage_tree.mkdir()

        raw_store = {}
        static_paths = static_resource_paths()
        log(f"fetching {len(static_paths)} base DAT/PSG/CSD resources")
        raw_store.update(fetcher.fetch(static_paths))

        log("discovering CSD include closures")
        tree_csd_paths, item_csd_paths = _discover_csd_closures(fetcher.fetch, raw_store)
        log(f"CSD closures: tree={len(tree_csd_paths)} files, item={len(item_csd_paths)} files")

        log("discovering item .it inheritance closure from BaseItemTypes")
        it_roots, it_paths = _discover_item_inheritance_closure(fetcher.fetch, raw_store)
        log(f"item inheritance closure: {len(it_roots)} roots -> {len(it_paths)} .it files")

        log("discovering character metadata .ot closure")
        char_ot_roots, char_ot_paths = _discover_metadata_closure(fetcher.fetch, raw_store)
        log(f"character metadata closure: {len(char_ot_roots)} roots -> {len(char_ot_paths)} .ot files")

        _write_raw_tree(raw_root, raw_store)
        lock_doc = _build_unified_source_lock(
            patch,
            realm,
            raw_store,
            evidence=fetcher.evidence(),
            base_url=getattr(fetcher, "base_url", None),
            it_roots=it_roots,
            it_paths=it_paths,
            tree_csd_paths=tree_csd_paths,
            item_csd_paths=item_csd_paths,
            character_metadata_paths=char_ot_paths,
        )
        lock_bytes = encoded(lock_doc)
        lock_path = work / "source-lock.json"
        lock_path.write_bytes(lock_bytes)
        lock_sha = sha256(lock_bytes)

        with redirect_stdout(sys.stderr):
            log("exporting core facts (items-actors-bc)")
            facts.create_candidate(
                source_lock=lock_path,
                source="facts",
                raw=raw_root,
                out=stage_tree / "facts",
                profile=FACTS_PROFILE,
                rehearsal=rehearsal,
            )
            facts_manifest_sha = file_pin(stage_tree / "facts/manifest.json")["sha256"]

            validated = None
            if not skip_validate:
                log("validating core facts against raw DAT/PSG replay")
                validation = validate.validate_candidate(
                    source_lock=lock_path,
                    source="facts",
                    raw=raw_root,
                    candidate=stage_tree / "facts",
                    manifest_sha256=facts_manifest_sha,
                    profile=FACTS_PROFILE,
                )
                validated = {
                    "result": validation["result"],
                    "complete_graph_instances_checked": validation["complete_graph_instances_checked"],
                }

            log("exporting crafting facts")
            crafting_facts.create_candidate(
                facts=stage_tree / "facts",
                expected_manifest_sha256=facts_manifest_sha,
                out=stage_tree / "crafting",
                rehearsal=rehearsal,
            )

            log("exporting item inheritance")
            item_inheritance.create_candidate(
                source_lock=lock_path,
                source="item-inheritance",
                raw=raw_root,
                out=stage_tree / "base-items/supplement",
                expected_source_lock_sha256=lock_sha,
                rehearsal=rehearsal,
            )

            log("exporting character metadata")
            metadata.create_candidate(
                source_lock=lock_path,
                source="characters-metadata",
                raw=raw_root,
                out=stage_tree / CHARACTER_METADATA_GROUP,
                expected_source_lock_sha256=lock_sha,
                rehearsal=rehearsal,
            )

            # The core decoder has already verified these DAT row counts against the framing.
            core_rows = {
                name: int.from_bytes(raw_store[f"Data/Balance/{name}.datc64"][0][:4], "little")
                for name in ("ActionTypes", "Stats", "Tags", "PassiveSkills", "Mods", "MonsterVarieties")
            }
            for dest, source_key, _ in SUPPLEMENTS:
                log(f"exporting {dest}")
                tables.create_candidate(
                    source_lock=lock_path,
                    expected_source_lock_sha256=lock_sha,
                    source=source_key,
                    raw=raw_root,
                    out=stage_tree / dest,
                    language="English",
                    rehearsal=rehearsal,
                    external_rows=core_rows,
                )

            log("exporting passive-tree/tree-descriptions")
            descriptions.create_candidate(
                source_lock=lock_path,
                source="tree-descriptions",
                raw=raw_root,
                out=stage_tree / "passive-tree/tree-descriptions",
                expected_source_lock_sha256=lock_sha,
                rehearsal=rehearsal,
            )

            log("exporting stat-descriptions/item-descriptions")
            descriptions.create_candidate(
                source_lock=lock_path,
                source="item-descriptions",
                raw=raw_root,
                out=stage_tree / "stat-descriptions/item-descriptions",
                expected_source_lock_sha256=lock_sha,
                rehearsal=rehearsal,
            )

            log("exporting display-tables (default + traditional-chinese)")
            tables.create_candidate(
                source_lock=lock_path,
                expected_source_lock_sha256=lock_sha,
                source="display-tables-default",
                raw=raw_root,
                out=stage_tree / "display-tables/default",
                language="English",
                rehearsal=rehearsal,
            )
            tables.create_candidate(
                source_lock=lock_path,
                expected_source_lock_sha256=lock_sha,
                source="display-tables-traditional-chinese",
                raw=raw_root,
                out=stage_tree / "display-tables/traditional-chinese",
                language="Traditional Chinese",
                rehearsal=rehearsal,
            )

        tree_member, tree_bytes = resolve_tree_reference(
            tree_reference_path,
            sources_lock=sources_lock,
            patch=patch,
        )
        tree_dest = stage_tree / tree_member
        tree_dest.parent.mkdir(parents=True, exist_ok=True)
        tree_dest.write_bytes(tree_bytes)

        if backend["kind"] == "cdn":
            backend.update(http_requests=fetcher.ranges.requests, downloaded_bytes=fetcher.ranges.downloaded)
        details = {
            "rehearsal": rehearsal,
            "source_lock_sha256": lock_sha,
            "raw_resource_count": len(raw_store),
            "closures": {
                "item_inheritance_roots": len(it_roots),
                "item_inheritance_files": len(it_paths),
                "character_metadata_roots": len(char_ot_roots),
                "character_metadata_files": len(char_ot_paths),
                "tree_csd_files": len(tree_csd_paths),
                "item_csd_files": len(item_csd_paths),
            },
            "tree_reference": {"member": tree_member, **pin(tree_bytes)},
            "validation": validated,
        }
        log(f"packaging deterministic archive {asset_name(patch)}")
        return _finalize_output(stage_tree, target, out_dir, backend=backend, details=details)


def extract_from_inputs(patch, source_spec, out_dir, *, rehearsal=False, repo=ROOT):
    target = {"game": "poe2", "game_patch": valid_patch(patch), "realm": "international"}
    work_parent = CACHE / "work"
    work_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"facts-from-inputs-{patch}-", dir=work_parent) as temporary:
        work = Path(temporary)
        stage_tree = work / "package"
        backend = facts_archive.extract_inputs(source_spec, patch, work, stage_tree, target, repo=repo)
        tree = official_tree_spec(patch=patch)["member"]
        details = {
            "rehearsal": rehearsal,
            "historical_replay": True,
            "crafting_verified_against_archive": True,
            "tree_reference": {"member": tree, **file_pin(stage_tree / tree)},
            "validation": None,
        }
        return _finalize_output(stage_tree, target, out_dir, backend=backend, details=details)


def extract(
    *,
    patch="latest",
    out=None,
    client_ggpk=None,
    from_inputs=None,
    cdn_cache=None,
    network_budget_mib=DEFAULT_NETWORK_BUDGET_MIB,
    tree_reference=None,
    rehearsal=False,
    skip_validate=False,
    repo=ROOT,
):
    """High-level extraction entrypoint returning ``(resolved_patch, out_dir, summary)``."""
    modes = sum(bool(x) for x in (client_ggpk is not None, from_inputs is not None))
    require(modes <= 1, "Choose at most one of --client-ggpk or --from-inputs (default is --cdn)")
    observation = None
    if patch == "latest":
        require(
            client_ggpk is None and from_inputs is None,
            "--patch latest requires the CDN backend; pass an explicit --patch for --client-ggpk or --from-inputs",
        )
        log("querying official PoE2 patch endpoint")
        observation = client_version.query()
        patch = valid_patch(observation["version"])
        log(f"observed latest patch: {patch} ({observation['cdn']})")
    else:
        patch = valid_patch(patch)

    out_dir = _output_directory(out if out is not None else CACHE / f"facts-{patch}", patch)
    require(not skip_validate or rehearsal, "--skip-validate requires --rehearsal")
    if from_inputs is not None:
        require(tree_reference is None, "--from-inputs uses the archived official tree")
        summary = extract_from_inputs(
            patch,
            from_inputs,
            out_dir,
            rehearsal=rehearsal,
            repo=repo,
        )
        return patch, out_dir, summary

    if client_ggpk is not None:
        with GgpkFetcher(client_ggpk) as fetcher:
            summary = extract_with_fetcher(
                patch,
                fetcher,
                out_dir,
                backend={"kind": "client-ggpk"},
                rehearsal=rehearsal,
                skip_validate=skip_validate,
                tree_reference_path=tree_reference,
                repo=repo,
            )
        return patch, out_dir, summary

    with CdnFetcher(
        patch,
        cache_root=cdn_cache,
        budget_mib=network_budget_mib,
        observation=observation,
        decoder_pin=DECODER_PINS,
        log=log,
    ) as fetcher:
        summary = extract_with_fetcher(
            patch,
            fetcher,
            out_dir,
            backend={"kind": "cdn", "base_url": fetcher.base_url},
            rehearsal=rehearsal,
            skip_validate=skip_validate,
            tree_reference_path=tree_reference,
            repo=repo,
        )
    return patch, out_dir, summary


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="facts:extract",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--patch", default="latest", help="game patch (e.g. 0.5.5.10) or 'latest' (CDN default)")
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument("--cdn", action="store_true", help="fetch directly from official PoE2 CDN (default)")
    source_group.add_argument("--client-ggpk", type=Path, help="local PoE2 install directory or Content.ggpk")
    source_group.add_argument(
        "--from-inputs",
        metavar="DIR_OR_TAG",
        help="reassemble a historical inputs/<patch>-<n> directory or GitHub Release tag",
    )
    parser.add_argument("--out", type=Path, help="output directory (default: .cache/release/facts-<patch>)")
    parser.add_argument("--cdn-cache", type=Path, help="override CDN range cache directory")
    parser.add_argument(
        "--network-budget-mib",
        type=int,
        default=DEFAULT_NETWORK_BUDGET_MIB,
        help=f"maximum CDN download budget in MiB (default: {DEFAULT_NETWORK_BUDGET_MIB})",
    )
    parser.add_argument("--tree-reference", type=Path, help="explicit path to pinned official-tree JSON")
    parser.add_argument(
        "--skip-validate",
        action="store_true",
        help="skip independent raw DAT/PSG replay validation (not allowed during facts:publish)",
    )
    export_receipt.add_rehearsal_option(parser)
    args = parser.parse_args(argv)
    try:
        patch, out_dir, summary = extract(
            patch=args.patch,
            out=args.out,
            client_ggpk=args.client_ggpk,
            from_inputs=args.from_inputs,
            cdn_cache=args.cdn_cache,
            network_budget_mib=args.network_budget_mib,
            tree_reference=args.tree_reference,
            rehearsal=args.rehearsal,
            skip_validate=args.skip_validate,
        )
    except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile) as error:
        parser.exit(1, f"facts:extract: {error}\n")
    pkg = summary["package"]
    print(f"extracted: {display(out_dir)}")
    print(f"  patch: {patch}")
    print(f"  {pkg['asset']}  {pkg['bytes']} bytes  sha256 {pkg['sha256']}")
    print(f"  manifest  {pkg['manifest']['bytes']} bytes  sha256 {pkg['manifest']['sha256']}")
    print(f"  summary: {display(out_dir / 'facts-summary.json')}")


if __name__ == "__main__":
    main()
