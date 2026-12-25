"""Verify neutral facts archives and replay the allowlisted historical inputs."""

from contextlib import ExitStack
import hashlib
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import zipfile

from RePoE.client import export_receipt, source_io
from RePoE.client.limits import (
    MAX_FACTS_ZIP_BYTES as MAX_ARCHIVE_BYTES,
    MAX_FACTS_MEMBER_BYTES as MAX_MEMBER_BYTES,
    MAX_FACTS_EXPANDED_BYTES as MAX_EXPANDED_BYTES,
    MAX_FACTS_METADATA_BYTES as MAX_METADATA_BYTES,
    MAX_FACTS_TABLES_BYTES as MAX_TABLES_BYTES,
)
from RePoE.native import crafting_facts, envelope, facts, item_inheritance, metadata, tables
from RePoE.release import inputs, publish
from RePoE.release.pins import (
    ROOT,
    byte_pin,
    decode,
    encoded,
    pin,
    regular,
    relative,
    require,
    safe_path,
    sha256,
    valid_patch,
)

MAX_MEMBERS = 256
CHUNK_BYTES = source_io.MIB

PROFILE = facts.ITEMS_ACTORS_PROFILE
FACT_TABLES = facts.profile_tables(PROFILE)
FACT_PAYLOADS = {
    "actors.json",
    "constraints.json",
    "diagnostics.json",
    "gems.json",
    "graph.json",
    "items.json",
    "passives.json",
    "skill_core.json",
    "skills.json",
    *(f"tables/{name}.json" for name in FACT_TABLES),
}
CRAFT_PAYLOADS = {"crafting.json", "input-manifest.json", *(f"{name}.json" for name in crafting_facts.TABLES)}
LEGACY_DISPLAY_TABLES = ("ActiveSkills", "GemEffects", "ItemClasses", "MonsterVarieties")
DISPLAY_TABLES = (*LEGACY_DISPLAY_TABLES, "Ascendancy", "BaseItemTypes", "Characters", "PassiveSkills")
TRADITIONAL = "display-tables/traditional-chinese"
LEGACY_TABLE_GROUPS = {
    "display-tables/default": LEGACY_DISPLAY_TABLES,
    TRADITIONAL: LEGACY_DISPLAY_TABLES,
    "passive-tree/supplement": (
        "Ascendancy",
        "AscendancyPassiveSkillOverrides",
        "BaseItemTypes",
        "BuffDefinitions",
        "BuffTemplates",
        "ClientStrings",
        "ClientStrings2",
        "SkillGems",
    ),
    "stat-descriptions/supplement": (
        "BaseItemTypes",
        "ItemClasses",
        "PassiveKeystoneList",
        "PassiveSkills",
        "PassiveTreeExpansionJewelSizes",
        "SkillGems",
        "SkillGemsForUniqueStat",
        "UltimatumWagerTypes",
        "UniqueMagesLegacy",
    ),
}
JEWEL_TABLE_GROUPS = {
    "passive-tree/supplement": (
        *LEGACY_TABLE_GROUPS["passive-tree/supplement"],
        "AlternateTreeVersions",
        "AlternatePassiveSkills",
        "AlternatePassiveAdditions",
        "AlternateTreeExtraAdditionsFromJewelStats",
        "AlternateTreeExtraPassiveOverridesFromJewelStats",
        "PassiveJewelRadii",
        "PassiveJewelSlots",
    ),
    "stat-descriptions/supplement": (*LEGACY_TABLE_GROUPS["stat-descriptions/supplement"], *tables.AFFINITY_TABLES),
}
GRANT_KILLSTREAK_TABLE_GROUPS = {
    "passive-tree/supplement": (*JEWEL_TABLE_GROUPS["passive-tree/supplement"], "KillstreakThresholds"),
    "stat-descriptions/supplement": (*JEWEL_TABLE_GROUPS["stat-descriptions/supplement"], "ModGrantedSkills"),
}
TABLE_GROUPS = {
    "minions/supplement": ("MonsterCategories",),
    "spectres/supplement": ("MonsterCategories",),
    "passive-tree/supplement": (*GRANT_KILLSTREAK_TABLE_GROUPS["passive-tree/supplement"], "CurseTypes"),
    "stat-descriptions/supplement": (
        *GRANT_KILLSTREAK_TABLE_GROUPS["stat-descriptions/supplement"],
        *tables.EXTRA_STAT_SUPPLEMENT_TABLES,
    ),
    "display-tables/default": DISPLAY_TABLES,
    TRADITIONAL: DISPLAY_TABLES,
}
CHARACTER_METADATA_GROUP = "characters/metadata"
CHARACTER_METADATA_ROOTS = ("Metadata/Characters/Character.ot",)
SUPPLEMENT_GENERATIONS = (
    (LEGACY_TABLE_GROUPS, False),
    (JEWEL_TABLE_GROUPS, False),
    (GRANT_KILLSTREAK_TABLE_GROUPS, False),
    (TABLE_GROUPS, True),
)
DESCRIPTION_ROOTS = {
    "passive-tree/tree-descriptions": (
        *(f"Data/StatDescriptions/{name}_stat_descriptions.csd" for name in ("gem", "passive_skill", "skill")),
        "Data/StatDescriptions/stat_descriptions.csd",
        *(f"Data/StatDescriptions/specific_skill_stat_descriptions/snipe/statset_{index}.csd" for index in range(4)),
    ),
    "stat-descriptions/item-descriptions": ("Data/StatDescriptions/passive_skill_aura_stat_descriptions.csd",),
}
BASE_GROUPS = {
    "facts": ("repoe-native-facts/v4", "facts", FACT_PAYLOADS),
    "crafting": (crafting_facts.FORMAT, "crafting_facts", CRAFT_PAYLOADS),
    "base-items/supplement": (item_inheritance.FORMAT, "item_inheritance", {"inheritance.json"}),
    **{
        name: ("repoe-native-descriptions/v1", "descriptions", {"descriptions.json", "diagnostics.json"})
        for name in DESCRIPTION_ROOTS
    },
    **{
        name: (tables.LOCALIZED_FORMAT if name == TRADITIONAL else tables.FORMAT, "tables", {"tables.json"})
        for name in TABLE_GROUPS
    },
}
GROUPS = {
    **BASE_GROUPS,
    CHARACTER_METADATA_GROUP: (metadata.FORMAT, "metadata", {"metadata.json"}),
}
DISPLAY_GROUPS = frozenset({"display-tables/default", TRADITIONAL})
LEGACY_MEMBERS = frozenset(
    {
        "base-items/codec-source/base_item_overrides.json",
        "minions/codec-source/minions.json",
        "passive-tree/codec-source/passive_tree.json",
        "publication-provenance/game-manifest.json",
        "publication-provenance/ordinary-handoff-manifest.json",
        "publication-provenance/ordinary-source-handoff.json",
        "publication-provenance/previous-manifest.json",
        "retained-policy-bindings/passive-tree-v4.json",
        "skill-overrides/branch-codec/stat_set_labels.json",
        "skill-overrides/codec-source/skill_overrides.json",
        "spectres/codec-source/spectres.json",
        "stat-descriptions/codec-source/stat_descriptions.json",
        "uniques/codec-source/uniques.json",
    }
)


def _object(raw, name):
    value = decode(raw)
    require(isinstance(value, dict), f"{name}: expected a JSON object")
    return value


def _target(target):
    require(
        isinstance(target, dict)
        and set(target) == set(export_receipt.TARGET)
        and target["game"] == "poe2"
        and target["realm"] == "international",
        "Expected an international PoE2 facts target",
    )
    return valid_patch(target["game_patch"])


def _patch_prefix(patch):
    return tuple(int(re.match(r"[0-9]+", part).group(0)) for part in valid_patch(patch).split("."))


def official_tree_lock_key(patch=None):
    if patch is not None:
        version = _patch_prefix(patch)
        if version >= (1, 0, 1):
            return "official-passive-tree-1.0.1"
        if version >= (1, 0):
            return "official-passive-tree-1.0.0"
    return "official-passive-tree"


def _tree_reference(patch=None):
    lock = _object(regular(ROOT / "sources/sources.lock.json").read_bytes(), "sources.lock.json")
    entry = lock["sources"][official_tree_lock_key(patch)]
    require(re.fullmatch(r"[0-9a-f]{40}", entry["revision"]), "Invalid official tree revision")
    require(re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]), "Invalid official tree SHA-256")
    return f"passive-tree/tree-reference/official-tree-{entry['revision'][:8]}.json", entry["sha256"]


def _read(archive, name, limit=MAX_METADATA_BYTES):
    info = archive.getinfo(name)
    require(info.file_size <= limit, f"{name}: exceeds {limit} bytes")
    return archive.read(info)


def _manifest(archive):
    entries = archive.infolist()
    require(0 < len(entries) <= MAX_MEMBERS, "Archive member count outside bounds")
    require(sum(entry.file_size for entry in entries) <= MAX_EXPANDED_BYTES, "Archive expanded size exceeds bound")
    for entry in entries:
        name = entry.filename
        relative(name)
        require(
            name == entry.orig_filename
            and not entry.is_dir()
            and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG),
            f"{name}: non-regular or unsafe archive member",
        )
        require(
            not entry.flag_bits & 1 and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
            f"{name}: unsupported archive encoding",
        )
        require(0 < entry.file_size <= MAX_MEMBER_BYTES, f"{name}: member size outside bounds")
    names = {entry.filename for entry in entries}
    require(len(names) == len(entries) and "manifest.json" in names, "Duplicate or missing archive member")
    raw = _read(archive, "manifest.json")
    manifest = _object(raw, "manifest.json")
    members = manifest.get("files")
    require(
        isinstance(members, dict) and members and set(members) == names - {"manifest.json"},
        "Root manifest member inventory mismatch",
    )
    for name, expected in members.items():
        byte_pin(expected)
        require(archive.getinfo(name).file_size == expected["bytes"], f"{name}: member size mismatch")
    return raw, manifest


def _release_manifest(manifest, name, target):
    require(
        set(manifest) == {"schema", "name", "target", "files"}
        and manifest["schema"] == inputs.SCHEMA
        and manifest["name"] == name
        and manifest["target"] == target,
        f"{name}: unexpected root manifest schema, name or target",
    )


def _inventory(actual, expected, label, *, optional=()):
    missing = expected - actual
    extra = actual - expected - set(optional)
    require(not missing and not extra, f"{label}: missing {sorted(missing)}, unexpected {sorted(extra)}")


def _group_payloads(directory):
    payloads = GROUPS[directory][2]
    return payloads if directory == "crafting" else payloads | {"source-lock.json"}


def _members(groups):
    return {
        member
        for directory in groups
        for member in (
            *(f"{directory}/{name}" for name in _group_payloads(directory) | {"manifest.json"}),
            export_receipt.receipt_name(directory),
        )
    }


def _stream_pin(source, limit, destination=None):
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(CHUNK_BYTES):
        size += len(chunk)
        require(size <= limit, f"Stream exceeds {limit} bytes")
        digest.update(chunk)
        if destination is not None:
            destination.write(chunk)
    return {"bytes": size, "sha256": digest.hexdigest()}


def _verify_members(archive, pins, *, output=None, retained=()):
    for name, expected in pins.items():
        with archive.open(name) as stream:
            if output is not None and name in retained:
                path = output / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as target:
                    actual = _stream_pin(stream, expected["bytes"], target)
            else:
                actual = _stream_pin(stream, expected["bytes"])
        require(actual == expected, f"{name}: member pin mismatch")


def _candidate(manifest, directory, target, payload_pins):
    format_ = GROUPS[directory][0]
    identity = manifest.get("source_identity")
    require(
        manifest.get("format") == format_
        and manifest.get("status") == "partial-candidate"
        and manifest.get("production_ready") is False
        and manifest.get(export_receipt.FIELD) == export_receipt.SCHEMA,
        f"{directory}: unexpected native manifest format or status",
    )
    require(
        isinstance(identity, dict) and all(identity.get(key) == value for key, value in target.items()),
        f"{directory}: source identity differs from target",
    )
    files = manifest.get("files")
    require(files == payload_pins, f"{directory}: native manifest payload pins differ")
    for expected in files.values():
        byte_pin(expected)
    return identity


def _sources(archive, directory, identity):
    raw = _read(archive, f"{directory}/source-lock.json")
    lock = _object(raw, f"{directory}/source-lock.json")
    sources = lock.get("sources")
    source_name = identity.get("source")
    require(
        type(lock.get("schema_version")) is int
        and lock["schema_version"] == 1
        and isinstance(sources, dict)
        and isinstance(source_name, str)
        and source_name in sources
        and identity.get("source_lock_sha256") == sha256(raw),
        f"{directory}: source lock identity mismatch",
    )
    selected = sources[source_name]
    require(
        isinstance(selected, dict)
        and identity.get("selected_source_sha256") == sha256(encoded(selected))
        and selected.get("kind") == "official-client-resource-candidate"
        and all(identity.get(key) == selected.get(key) for key in ("game", "game_patch", "realm", "acquisition"))
        and ("kind" not in identity or identity["kind"] == selected["kind"]),
        f"{directory}: selected source identity mismatch",
    )
    envelope.validate_acquisition(selected.get("acquisition"), identity_error=f"{directory}: invalid acquisition")
    resources = selected.get("resources")
    pins = identity.get("raw_resources")
    require(
        isinstance(resources, dict) and isinstance(pins, dict) and pins and set(resources) == set(pins),
        f"{directory}: source resource inventory differs",
    )
    for name, expected in pins.items():
        relative(name)
        byte_pin(expected)
        entry = resources[name]
        require(
            isinstance(entry, dict)
            and type(entry.get("bytes")) is int
            and expected["bytes"] > 0
            and all(entry.get(key) == value for key, value in expected.items()),
            f"{directory}: resource pin differs for {name}",
        )
    return selected


def _verify_tables(archive, directory, manifest, selected):
    chinese = directory == TRADITIONAL
    language = "Traditional Chinese" if chinese else "English"
    prefix = "Data/Balance/Traditional Chinese/" if chinese else "Data/Balance/"
    names = TABLE_GROUPS[directory]
    # Historical inputs and published packages have exact, smaller inventories.
    for generation in (LEGACY_TABLE_GROUPS, JEWEL_TABLE_GROUPS, GRANT_KILLSTREAK_TABLE_GROUPS):
        legacy = generation.get(directory)
        if legacy and set(selected["resources"]) == {f"{prefix}{name}.datc64" for name in legacy}:
            names = legacy
            break
    paths = {name: f"{prefix}{name}.datc64" for name in names}
    require(
        set(selected["resources"]) == set(paths.values())
        and selected.get("language", "English") == language
        and manifest["source_identity"].get("language", "English") == language,
        f"{directory}: table resource or language mismatch",
    )
    document = _object(_read(archive, f"{directory}/tables.json", MAX_TABLES_BYTES), f"{directory}/tables.json")
    summary = manifest.get("summary")
    counts = summary.get("tables") if isinstance(summary, dict) else None
    require(
        isinstance(counts, dict) and set(document) == set(counts) == set(paths),
        f"{directory}: table inventory mismatch",
    )
    for name, path in paths.items():
        table = document[name]
        require(
            isinstance(table, dict)
            and table.get("table") == name
            and table.get("raw_resource") == path
            and isinstance(table.get("rows"), list)
            and type(counts[name]) is int
            and counts[name] == len(table["rows"]),
            f"{directory}: table payload identity or row count differs for {name}",
        )


def _verify_group(archive, pins, directory, target):
    raw = _read(archive, f"{directory}/manifest.json")
    manifest = _object(raw, directory)
    payloads = {name: pins[f"{directory}/{name}"] for name in _group_payloads(directory)}
    identity = _candidate(manifest, directory, target, payloads)
    receipt_name = export_receipt.receipt_name(directory)
    receipt = export_receipt.verify(_read(archive, receipt_name), raw)
    require(receipt["exporter"] == f"RePoE.native.{GROUPS[directory][1]}", f"{receipt_name}: exporter mismatch")
    if directory != "crafting":
        selected = _sources(archive, directory, identity)
        resources = set(selected["resources"])
        roots = selected.get("roots")
        if directory in TABLE_GROUPS:
            _verify_tables(archive, directory, manifest, selected)
        elif directory == "facts":
            require(
                selected.get("profile") == manifest.get("profile") == PROFILE
                and resources == {facts.PSG, *(f"Data/Balance/{name}.datc64" for name in FACT_TABLES)},
                f"{directory}: facts profile or resource inventory mismatch",
            )
        elif directory in DESCRIPTION_ROOTS:
            require(
                isinstance(roots, list)
                and all(isinstance(root, str) for root in roots)
                and set(roots) == set(DESCRIPTION_ROOTS[directory])
                and set(roots) <= resources
                and all(name.startswith("Data/StatDescriptions/") and name.endswith(".csd") for name in resources),
                f"{directory}: description roots or resource inventory mismatch",
            )
        elif directory == CHARACTER_METADATA_GROUP:
            require(
                roots == list(CHARACTER_METADATA_ROOTS)
                and set(roots) <= resources
                and all(name.startswith("Metadata/") and name.endswith(".ot") for name in resources),
                f"{directory}: character metadata roots or resource inventory mismatch",
            )
            document = _object(
                _read(archive, f"{directory}/metadata.json", MAX_METADATA_BYTES), f"{directory}/metadata.json"
            )
            files = document.get("files")
            summary = manifest.get("summary")
            require(
                document.get("format") == metadata.ARCHIVE_FORMAT
                and document.get("roots") == list(CHARACTER_METADATA_ROOTS)
                and isinstance(files, dict)
                and set(files) == resources
                and isinstance(summary, dict)
                and summary.get("files") == len(files)
                and all(isinstance(files[path], dict) and files[path].get("path") == path for path in resources),
                f"{directory}: metadata payload identity mismatch",
            )
        else:
            require(
                isinstance(roots, list)
                and roots
                and all(isinstance(root, str) for root in roots)
                and set(roots) <= resources
                and all(name.startswith("Metadata/Items/") and name.endswith(".it") for name in resources),
                f"{directory}: inheritance roots or resource inventory mismatch",
            )
    return raw, manifest, receipt


def _verify_tree(pins, tree):
    name, expected = tree
    require(pins[name]["sha256"] == expected, f"{name}: official tree SHA-256 mismatch")


def _verify_display(default, traditional):
    english, chinese = (manifest["source_identity"] for manifest in (default, traditional))
    require(
        english["source_lock_sha256"] == chinese["source_lock_sha256"],
        "Display tables must share one source lock",
    )
    require(
        default["summary"]["tables"].keys() == traditional["summary"]["tables"].keys(),
        "English and Traditional Chinese display table inventories differ",
    )


def _verify_crafting(crafting, fact_raw, fact_manifest):
    expected_package = {
        "manifest": pin(fact_raw),
        **{key: fact_manifest[key] for key in ("format", "profile", "schema", "decoder", "producer")},
    }
    expected_tables = {
        f"tables/{name}.json": fact_manifest["files"][f"tables/{name}.json"] for name in crafting_facts.TABLES
    }
    expected_source = fact_manifest["source_identity"]
    crafting_source = {
        **expected_source,
        "raw_resources": {
            path: expected_source["raw_resources"][path]
            for path in (f"Data/Balance/{name}.datc64" for name in crafting_facts.TABLES)
        },
    }
    require(
        crafting.get("input_package") == expected_package
        and crafting.get("input_files") == expected_tables
        and crafting["files"]["input-manifest.json"] == expected_package["manifest"]
        and all(crafting["files"][name.removeprefix("tables/")] == value for name, value in expected_tables.items())
        and crafting["source_identity"] == crafting_source,
        "Crafting input binding differs from the native facts manifest or tables",
    )


def validate_facts(archive, target):
    """Validate an open facts ZipFile and return its verified sibling receipts."""
    patch = _target(target)
    _, manifest = _manifest(archive)
    _release_manifest(manifest, "facts", target)
    tree = _tree_reference(patch)
    pins = manifest["files"]
    meta_prefix = f"{CHARACTER_METADATA_GROUP}/"
    meta_receipt = export_receipt.receipt_name(CHARACTER_METADATA_GROUP)
    has_char_meta = any(name.startswith(meta_prefix) or name == meta_receipt for name in pins)
    expected_groups = GROUPS if has_char_meta else BASE_GROUPS
    _inventory(set(pins), _members(expected_groups) | {tree[0]}, "facts package")
    _verify_tree(pins, tree)
    _verify_members(archive, pins)
    groups = {name: _verify_group(archive, pins, name, target) for name in expected_groups}
    require(
        any(
            has_char_meta == expects_char_meta
            and all(set(groups[name][1]["summary"]["tables"]) == set(generation[name]) for name in JEWEL_TABLE_GROUPS)
            for generation, expects_char_meta in SUPPLEMENT_GENERATIONS
        ),
        "Tree, stat supplement and character metadata inventories differ in generation",
    )
    _verify_display(groups["display-tables/default"][1], groups[TRADITIONAL][1])
    _verify_crafting(groups["crafting"][1], *groups["facts"][:2])
    return {export_receipt.receipt_name(name): group[2] for name, group in groups.items()}


def _download(tag, directory, names):
    repository = publish.REPOSITORY
    result = subprocess.run(
        ["gh", "release", "view", tag, "-R", repository, "--json", "tagName,isDraft"],
        capture_output=True,
        check=False,
        timeout=60,
    )
    require(result.returncode == 0, f"gh release view {tag} failed: {result.stderr.decode(errors='replace').strip()}")
    release = _object(result.stdout, tag)
    require(release.get("tagName") == tag and release.get("isDraft") is False, f"{tag}: expected a published Release")
    patterns = [argument for name in sorted(names | {"SHA256SUMS"}) for argument in ("--pattern", name)]
    result = subprocess.run(
        ["gh", "release", "download", tag, "-R", repository, "--dir", str(directory), *patterns],
        capture_output=True,
        check=False,
        timeout=300,
    )
    require(
        result.returncode == 0, f"gh release download {tag} failed: {result.stderr.decode(errors='replace').strip()}"
    )


def _checksums(directory, assets):
    with regular(directory / "SHA256SUMS").open("rb") as stream:
        raw = stream.read(4097)
    require(len(raw) <= 4096, "SHA256SUMS exceeds byte bound")
    digests = {}
    for line in raw.removesuffix(b"\n").split(b"\n"):
        match = re.fullmatch(rb"([0-9a-f]{64})  ([A-Za-z0-9._-]+)", line)
        require(match, "Malformed SHA256SUMS line")
        digest, name = (part.decode("ascii") for part in match.groups())
        require(name in assets and name not in digests, f"SHA256SUMS: unexpected or duplicate asset {name}")
        digests[name] = digest
    require(set(digests) == assets, "SHA256SUMS does not pin all three inputs ZIPs")
    return digests


def _historical_inputs(repo, target, observed, requested_tag):
    """Find a frozen declaration matching all three original Release assets."""
    patch = valid_patch(target["game_patch"])
    for path in sorted((repo / "release").glob(f"{patch}*/inputs.lock.json")):
        lock = decode(regular(path).read_bytes())
        packages = lock["packages"]
        tag = packages.get("crafting", {}).get("tag", "")
        if (
            lock["target"] == target
            and re.fullmatch(rf"inputs/{re.escape(patch)}-[1-9][0-9]*", tag)
            and (requested_tag is None or requested_tag == tag)
            and all(
                name in packages
                and packages[name].get("repository") == publish.REPOSITORY
                and packages[name].get("tag") == tag
                and packages[name].get("asset") == f"repoe-input-{name}-{patch}.zip"
                and all(packages[name].get(k) == v for k, v in expected.items())
                for name, expected in observed.items()
            )
        ):
            return packages
    raise ValueError(f"No retained declaration pins these three historical inputs for {patch}")


def extract_inputs(source_spec, patch, work, stage_tree, target, *, repo=ROOT):
    """Restore only verified groups from the three archives pinned by a frozen declaration."""
    require(patch == _target(target), "Historical inputs patch differs from target")
    assets = {name: inputs.asset_name(name, patch) for name in ("ordinary", "intl_text", "crafting")}
    names = set(assets.values())
    work = safe_path(work)
    stage_tree = safe_path(stage_tree)
    require(not stage_tree.exists() or stage_tree.is_dir() and not any(stage_tree.iterdir()), "Stage must be empty")
    directory = Path(source_spec)
    if directory.is_dir():
        directory = safe_path(directory)
        tag = None
    else:
        tag = str(source_spec)
        require(publish.sequences([tag], patch, inputs.TAG_PREFIX), f"Expected inputs/{patch}-<n> tag or directory")
        directory = Path(tempfile.mkdtemp(prefix="downloaded-inputs-", dir=work))
        _download(tag, directory, names)

    digests = _checksums(directory, names)
    verified = Path(tempfile.mkdtemp(prefix="verified-inputs-", dir=work))
    observed = {}
    for kind, asset in assets.items():
        path = regular(directory / asset)
        require(0 < path.stat().st_size <= MAX_ARCHIVE_BYTES, f"{asset}: archive size outside bounds")
        with path.open("rb") as source, (verified / asset).open("xb") as destination:
            actual = _stream_pin(source, MAX_ARCHIVE_BYTES, destination)
        require(actual["sha256"] == digests[asset], f"SHA256SUMS mismatch for {asset}")
        observed[kind] = actual
    records = _historical_inputs(repo, target, observed, tag)
    backend = {"kind": "from-inputs", "repository": publish.REPOSITORY, "tag": records["crafting"]["tag"]}
    with ExitStack() as stack:
        archives, manifests = {}, {}
        for kind, asset in assets.items():
            archive = stack.enter_context(zipfile.ZipFile(verified / asset))
            archives[kind] = archive
            raw, manifests[kind] = _manifest(archive)
            require(records[kind]["manifest"] == pin(raw), f"{kind}: frozen manifest pin mismatch")
        for kind in ("ordinary", "intl_text"):
            _release_manifest(manifests[kind], kind, target)

        tree = _tree_reference(target["game_patch"])
        ordinary_groups = BASE_GROUPS.keys() - DISPLAY_GROUPS - {"crafting"}
        ordinary_members = _members(ordinary_groups) | {tree[0]}
        display_members = _members(DISPLAY_GROUPS)
        ordinary, intl_text, crafting = (manifests[name]["files"] for name in ("ordinary", "intl_text", "crafting"))
        _inventory(set(ordinary), ordinary_members, "ordinary inputs", optional=LEGACY_MEMBERS)
        _inventory(set(intl_text), display_members, "intl_text inputs")
        _inventory(set(crafting), CRAFT_PAYLOADS, "crafting inputs")
        _candidate(manifests["crafting"], "crafting", target, crafting)
        _verify_tree(ordinary, tree)

        with tempfile.TemporaryDirectory(prefix=".facts-stage-", dir=stage_tree.parent) as temp:
            pending = Path(temp) / "package"
            pending.mkdir()
            _verify_members(archives["ordinary"], ordinary, output=pending, retained=ordinary_members)
            _verify_members(archives["intl_text"], intl_text, output=pending, retained=display_members)
            groups = {
                name: _verify_group(archives["ordinary"], ordinary, name, target) for name in sorted(ordinary_groups)
            }
            display_groups = {
                name: _verify_group(archives["intl_text"], intl_text, name, target)[1]
                for name in sorted(DISPLAY_GROUPS)
            }
            _verify_display(display_groups["display-tables/default"], display_groups[TRADITIONAL])
            _verify_crafting(manifests["crafting"], *groups["facts"][:2])
            crafting_dir = pending / "crafting"
            crafting_dir.mkdir()
            _verify_members(archives["crafting"], crafting, output=crafting_dir, retained=CRAFT_PAYLOADS)
            manifest_raw = _read(archives["crafting"], "manifest.json")
            require(
                _read(archives["crafting"], "input-manifest.json") == groups["facts"][0],
                "Crafting uses another facts export",
            )
            receipt = source_io.encoded(records["crafting"]["export_receipt"])
            verified_receipt = export_receipt.verify(receipt, manifest_raw)
            require(
                verified_receipt["exporter"] == "RePoE.native.crafting_facts", "Invalid historical crafting exporter"
            )
            (crafting_dir / "manifest.json").write_bytes(manifest_raw)
            (pending / "crafting.export-receipt.json").write_bytes(receipt)
            pending.rename(stage_tree)
    return backend
