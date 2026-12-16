"""Offline tests for the neutral facts layout and historical inputs replay."""

import io
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

from RePoE.client import export_receipt
from RePoE.release import facts_archive, inputs, publish
from RePoE.release.pins import decode, encoded, file_pin, pin, sha256, write_zip

PATCH = "0.5.5.8"
TARGET = {"game": "poe2", "game_patch": PATCH, "realm": "international"}
TREE = "passive-tree/tree-reference/official-tree-bd87e651.json"
TREE_BYTES = b'{"tree":true}\n'
PRODUCER = {"repository": "ackness/repoe", "commit": "e" * 40, "dirty": False, "dirty_paths": []}


def release_members(name, files):
    root = {"schema": inputs.SCHEMA, "name": name, "target": TARGET, "files": pins(files)}
    return {**files, "manifest.json": encoded(root)}


def pins(files):
    return {name: pin(raw) for name, raw in files.items()}


def candidate(files, directory, source, payloads, *, summary=None, **metadata):
    format_, exporter, _ = facts_archive.GROUPS[directory]
    manifest = {
        "format": format_,
        "status": "partial-candidate",
        "production_ready": False,
        export_receipt.FIELD: export_receipt.SCHEMA,
        "source_identity": source,
        "files": pins(payloads),
        "summary": summary or {},
        **metadata,
    }
    raw = encoded(manifest)
    files.update({f"{directory}/{name}": member for name, member in payloads.items()})
    files[f"{directory}/manifest.json"] = raw
    files[export_receipt.receipt_name(directory)] = export_receipt.receipt_bytes(
        raw, f"RePoE.native.{exporter}", PRODUCER
    )
    return manifest


def selected_source(paths, **metadata):
    return {
        **TARGET,
        "kind": "official-client-resource-candidate",
        "acquisition": {
            "status": "unreviewed-acquisition-draft",
            "evidence": [{"kind": "source-evidence", "sha256": sha256(encoded(paths))}],
        },
        "resources": {name: pin(name.encode()) for name in paths},
        **metadata,
    }


def selected_sources(*, include_character_metadata=True):
    cases = {}
    for directory, table_names in facts_archive.TABLE_GROUPS.items():
        language = "Traditional Chinese" if directory == facts_archive.TRADITIONAL else "English"
        prefix = "Data/Balance/" if language == "English" else f"Data/Balance/{language}/"
        cases[directory] = selected_source([f"{prefix}{name}.datc64" for name in table_names], language=language)
    cases["facts"] = selected_source(
        [facts_archive.facts.PSG, *(f"Data/Balance/{name}.datc64" for name in facts_archive.FACT_TABLES)],
        profile=facts_archive.PROFILE,
    )
    for directory, roots in facts_archive.DESCRIPTION_ROOTS.items():
        cases[directory] = selected_source(sorted(roots), roots=sorted(roots))
    roots = ["Metadata/Items/Weapons/AbstractWeapon.it"]
    cases["base-items/supplement"] = selected_source(roots, roots=roots)
    if include_character_metadata:
        meta_roots = list(facts_archive.CHARACTER_METADATA_ROOTS)
        cases[facts_archive.CHARACTER_METADATA_GROUP] = selected_source(meta_roots, roots=meta_roots)
    return cases


def neutral_members(*, split_display_sources=False, include_character_metadata=True):
    files = {TREE: TREE_BYTES}
    sources = selected_sources(include_character_metadata=include_character_metadata)
    display_sources = {name: sources[name] for name in facts_archive.DISPLAY_GROUPS}
    for directory, selected in sources.items():
        cases = {directory: selected}
        if directory in display_sources and not split_display_sources:
            cases = display_sources
        lock = encoded({"schema_version": 1, "sources": cases})
        identity = {
            **TARGET,
            "source": directory,
            "kind": selected["kind"],
            "acquisition": selected["acquisition"],
            "source_lock_sha256": sha256(lock),
            "selected_source_sha256": sha256(encoded(selected)),
            "raw_resources": selected["resources"],
        }
        payloads = {name: b'{"value":1}\n' for name in facts_archive.GROUPS[directory][2]}
        payloads["source-lock.json"] = lock
        if directory in facts_archive.TABLE_GROUPS:
            if directory == facts_archive.TRADITIONAL:
                identity["language"] = "Traditional Chinese"
            tables = {
                Path(resource).stem: {"table": Path(resource).stem, "raw_resource": resource, "rows": [{}]}
                for resource in selected["resources"]
            }
            payloads["tables.json"] = encoded(tables)
            candidate(files, directory, identity, payloads, summary={"tables": dict.fromkeys(tables, 1)})
        elif directory == facts_archive.CHARACTER_METADATA_GROUP:
            meta_files = {
                resource: {"path": resource, "records": [], "assignments": [], "extends": [{"target": None}]}
                for resource in selected["resources"]
            }
            payloads["metadata.json"] = encoded(
                {
                    "format": facts_archive.metadata.ARCHIVE_FORMAT,
                    "roots": list(selected["roots"]),
                    "literal_closure_heights": dict.fromkeys(selected["roots"], 0),
                    "files": meta_files,
                    "merge_policy": "none; ordered lexical records only",
                }
            )
            candidate(
                files,
                directory,
                identity,
                payloads,
                summary={"files": len(meta_files), "roots": len(selected["roots"])},
            )
        elif directory == "facts":
            fact_manifest = candidate(
                files, directory, identity, payloads, profile=facts_archive.PROFILE, decoder={}, producer={}, schema={}
            )
        else:
            candidate(files, directory, identity, payloads)

    raw_facts = files["facts/manifest.json"]
    table_names = facts_archive.crafting_facts.TABLES
    input_files = {f"tables/{name}.json": fact_manifest["files"][f"tables/{name}.json"] for name in table_names}
    inputs_ = {
        "manifest": pin(raw_facts),
        **{key: fact_manifest[key] for key in ("format", "profile", "decoder", "producer", "schema")},
    }
    fact_source = fact_manifest["source_identity"]
    crafting_source = {
        **fact_source,
        "raw_resources": {
            path: fact_source["raw_resources"][path] for path in (f"Data/Balance/{name}.datc64" for name in table_names)
        },
    }
    payloads = {
        "input-manifest.json": raw_facts,
        "crafting.json": b'{"essences":[]}\n',
        **{name.removeprefix("tables/"): files[f"facts/{name}"] for name in input_files},
    }
    candidate(files, "crafting", crafting_source, payloads, input_package=inputs_, input_files=input_files)
    return files


def repin_group(files, directory, change, *, repin_payloads=False):
    path = f"{directory}/manifest.json"
    manifest = decode(files[path])
    change(manifest)
    if repin_payloads:
        manifest["files"] = {name: pin(files[f"{directory}/{name}"]) for name in manifest["files"]}
    files[path] = encoded(manifest)
    receipt = export_receipt.receipt_name(directory)
    files[receipt] = export_receipt.receipt_bytes(files[path], decode(files[receipt])["exporter"], PRODUCER)


def historical_neutral_members():
    legacy = {name: facts_archive.LEGACY_TABLE_GROUPS[name] for name in facts_archive.JEWEL_TABLE_GROUPS}
    with mock.patch.dict(facts_archive.TABLE_GROUPS, legacy):
        return neutral_members(include_character_metadata=False)


def historical_members(files):
    ordinary = {name: raw for name, raw in files.items() if not name.startswith(("crafting", "display-tables/"))}
    intl_text = {name: raw for name, raw in files.items() if name.startswith("display-tables/")}
    crafting = {name.removeprefix("crafting/"): raw for name, raw in files.items() if name.startswith("crafting/")}
    return {
        "ordinary": release_members(
            "ordinary", {**ordinary, "skill-overrides/branch-codec/stat_set_labels.json": b"{}\n"}
        ),
        "intl_text": release_members("intl_text", intl_text),
        "crafting": crafting,
    }


def zip_buffer(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, raw in members.items():
            archive.writestr(name, raw)
    return zipfile.ZipFile(buffer)


class FactsArchiveTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.stage = self.root / "stage"
        self.stage.mkdir()
        patcher = mock.patch.object(facts_archive, "_tree_reference", return_value=(TREE, sha256(TREE_BYTES)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_inputs(self, members):
        for name, files in members.items():
            write_zip(self.inputs / inputs.asset_name(name, PATCH), files)
        self.write_sums()
        records = {}
        for name, files in members.items():
            asset = inputs.asset_name(name, PATCH)
            records[name] = {
                "asset": asset,
                "tag": f"inputs/{PATCH}-1",
                "repository": publish.REPOSITORY,
                **file_pin(self.inputs / asset),
                "manifest": pin(files["manifest.json"]),
            }
        records["crafting"]["export_receipt"] = decode(
            export_receipt.receipt_bytes(members["crafting"]["manifest.json"], "RePoE.native.crafting_facts", PRODUCER)
        )
        path = self.root / "release" / PATCH / "inputs.lock.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encoded({"packages": records, "target": TARGET}))

    def write_sums(self):
        digests = {path.name: file_pin(path)["sha256"] for path in self.inputs.glob("*.zip")}
        (self.inputs / "SHA256SUMS").write_text(publish.sha256sums(digests), encoding="ascii")

    def extract(self, source=None):
        return facts_archive.extract_inputs(source or self.inputs, PATCH, self.root, self.stage, TARGET, repo=self.root)

    def assert_invalid_facts(self, files, message):
        with zip_buffer(release_members("facts", files)) as archive, self.assertRaisesRegex(ValueError, message):
            facts_archive.validate_facts(archive, TARGET)

    def test_display_tables_accept_both_generations_but_require_matching_inventory(self):
        display = facts_archive.DISPLAY_GROUPS
        old = facts_archive.LEGACY_DISPLAY_TABLES
        self.assertEqual(
            set(facts_archive.DISPLAY_TABLES) - set(old), {"Ascendancy", "BaseItemTypes", "Characters", "PassiveSkills"}
        )
        with mock.patch.dict(facts_archive.TABLE_GROUPS, dict.fromkeys(display, old)):
            legacy = neutral_members()
        with zip_buffer(release_members("facts", legacy)) as archive:
            facts_archive.validate_facts(archive, TARGET)
        with mock.patch.dict(facts_archive.TABLE_GROUPS, {facts_archive.TRADITIONAL: old}):
            mixed = neutral_members()
        self.assert_invalid_facts(mixed, "inventories differ")
        with mock.patch.dict(facts_archive.TABLE_GROUPS, dict.fromkeys(display, (*old, "Characters"))):
            partial = neutral_members()
        self.assert_invalid_facts(partial, "table resource or language mismatch")

    def test_extract_replays_all_groups_and_retains_verified_crafting_zip(self):
        files = historical_neutral_members()
        self.write_inputs(historical_members(files))
        backend = self.extract()
        self.assertEqual(backend, {"kind": "from-inputs", "repository": publish.REPOSITORY, "tag": f"inputs/{PATCH}-1"})
        extracted = {path.relative_to(self.stage).as_posix(): path.read_bytes() for path in self.stage.rglob("*.json")}
        self.assertEqual(extracted, files)

    def test_tree_and_stat_supplements_require_matching_generations(self):
        tree, stats = "passive-tree/supplement", "stat-descriptions/supplement"
        legacy = {key: facts_archive.LEGACY_TABLE_GROUPS[key] for key in (tree, stats)}
        jewels = facts_archive.JEWEL_TABLE_GROUPS
        grants = facts_archive.GRANT_KILLSTREAK_TABLE_GROUPS
        current = facts_archive.TABLE_GROUPS
        self.assertEqual((len(legacy[tree]), len(legacy[stats])), (8, 9))
        self.assertEqual((len(jewels[tree]), len(jewels[stats])), (15, 13))
        self.assertEqual((len(grants[tree]), len(grants[stats])), (16, 14))
        self.assertEqual(set(grants[tree]) - set(jewels[tree]), {"KillstreakThresholds"})
        self.assertEqual(set(grants[stats]) - set(jewels[stats]), {"ModGrantedSkills"})
        self.assertEqual((len(current[tree]), len(current[stats])), (17, 20))
        self.assertEqual(set(current[tree]) - set(grants[tree]), {"CurseTypes"})
        self.assertEqual(
            set(current[stats]) - set(grants[stats]),
            {
                "AlternateQualityTypes",
                "ModEffectStats",
                "UniqueStashLayout",
                "UniqueStashTypes",
                "Words",
                "UniqueJewelLimits",
            },
        )
        generations = ((legacy, False), (jewels, False), (grants, False), (current, True))
        for tree_version, tree_has_meta in generations:
            for stat_version, _ in generations:
                pair = {tree: tree_version[tree], stats: stat_version[stats]}
                with self.subTest(tree=len(pair[tree]), stats=len(pair[stats]), meta=tree_has_meta):
                    with mock.patch.dict(facts_archive.TABLE_GROUPS, pair):
                        files = neutral_members(include_character_metadata=tree_has_meta)
                    if tree_version is stat_version:
                        with zip_buffer(release_members("facts", files)) as archive:
                            receipts = facts_archive.validate_facts(archive, TARGET)
                        self.assertEqual(len(receipts), 12 if tree_has_meta else 11)
                    else:
                        self.assert_invalid_facts(files, "inventories differ")
        # Character metadata must match the 17/20 generation exactly.
        for version, expected_meta in generations:
            pair = {tree: version[tree], stats: version[stats]}
            with self.subTest(wrong_meta_for=len(pair[tree])):
                with mock.patch.dict(facts_archive.TABLE_GROUPS, pair):
                    wrong_meta = neutral_members(include_character_metadata=not expected_meta)
                self.assert_invalid_facts(wrong_meta, "inventories differ")
        for directory in legacy:
            with self.subTest(directory=directory):
                partial = (*current[directory][:-2], current[directory][-1])
                with mock.patch.dict(facts_archive.TABLE_GROUPS, {directory: partial}):
                    incomplete = neutral_members()
                self.assert_invalid_facts(incomplete, "table resource or language mismatch")

    def test_historical_replay_accepts_original_supplements(self):
        files = historical_neutral_members()
        self.write_inputs(historical_members(files))
        self.extract()
        for directory in facts_archive.JEWEL_TABLE_GROUPS:
            self.assertEqual((self.stage / directory / "tables.json").read_bytes(), files[f"{directory}/tables.json"])

    def test_download_accepts_only_the_exact_inputs_tag(self):
        with mock.patch.object(facts_archive.subprocess, "run") as run:
            for tag in ("game/0.5.5.8-1", "inputs/0.5.5.9-1", "inputs/0.5.5.8-01", "inputs/0.5.5.8-1/extra"):
                with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, "tag or directory"):
                    self.extract(tag)
            run.assert_not_called()

        self.write_inputs(historical_members(historical_neutral_members()))

        def gh(command, **_):
            self.assertIn("ackness/repoe", command)
            self.assertIn("inputs/0.5.5.8-1", command)
            if command[:3] == ["gh", "release", "view"]:
                return subprocess.CompletedProcess(command, 0, b'{"tagName":"inputs/0.5.5.8-1","isDraft":false}', b"")
            directory = Path(command[command.index("--dir") + 1])
            self.assertFalse(any(directory.iterdir()))
            for path in self.inputs.iterdir():
                self.assertIn(path.name, command)
                shutil.copyfile(path, directory / path.name)
            return subprocess.CompletedProcess(command, 0, b"", b"")

        with mock.patch.object(facts_archive.subprocess, "run", side_effect=gh) as run:
            backend = self.extract("inputs/0.5.5.8-1")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(backend, {"kind": "from-inputs", "repository": "ackness/repoe", "tag": "inputs/0.5.5.8-1"})

    def test_inputs_require_checksum_file_and_all_three_archives(self):
        self.write_inputs(historical_members(historical_neutral_members()))
        sums = self.inputs / "SHA256SUMS"
        raw = sums.read_bytes()
        sums.unlink()
        with self.assertRaises(FileNotFoundError):
            self.extract()
        sums.write_bytes(raw + raw.splitlines(keepends=True)[0])
        with self.assertRaisesRegex(ValueError, "duplicate asset"):
            self.extract()
        sums.write_bytes(raw)
        crafting = self.inputs / inputs.asset_name("crafting", PATCH)
        crafting.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "SHA256SUMS mismatch"):
            self.extract()
        crafting.unlink()
        self.write_sums()
        with self.assertRaisesRegex(ValueError, "all three inputs ZIPs"):
            self.extract()
        self.assertFalse(any(self.stage.iterdir()))

    def test_locally_regenerated_checksums_cannot_replace_the_frozen_declaration(self):
        original = historical_members(historical_neutral_members())
        self.write_inputs(original)
        path = self.inputs / inputs.asset_name("crafting", PATCH)
        path.unlink()
        write_zip(path, {**original["crafting"], "crafting.json": b"{}"})
        self.write_sums()
        with (
            mock.patch.object(facts_archive.zipfile, "ZipFile") as open_zip,
            self.assertRaisesRegex(ValueError, "No retained declaration"),
        ):
            self.extract()
        open_zip.assert_not_called()
        self.assertFalse(any(self.stage.iterdir()))

    def test_every_zip_member_hash_is_checked_even_for_ignored_legacy(self):
        files = historical_members(historical_neutral_members())
        mutations = (
            ("ordinary", "skill-overrides/branch-codec/stat_set_labels.json", b"[]\n"),
            ("intl_text", "display-tables/default/tables.json", None),
            ("crafting", "crafting.json", None),
        )
        for package, member, replacement in mutations:
            with self.subTest(package=package):
                changed = {name: values.copy() for name, values in files.items()}
                previous = changed[package][member]
                changed[package][member] = replacement or b"x" + previous[1:]
                directory = self.root / package
                directory.mkdir()
                self.inputs = directory
                self.write_inputs(changed)
                with self.assertRaisesRegex(ValueError, "member pin mismatch"):
                    self.extract()
                self.assertFalse(any(self.stage.iterdir()))

    def test_ordinary_input_rejects_raw_and_nested_smuggling(self):
        for number, name in enumerate(
            ("raw/Data/Test.datc64", "facts/tables/other/Stats.json", "x/codec-source/raw.zip")
        ):
            with self.subTest(name=name):
                packages = historical_members(historical_neutral_members())
                ordinary = {key: value for key, value in packages["ordinary"].items() if key != "manifest.json"}
                packages["ordinary"] = release_members("ordinary", {**ordinary, name: b"bad"})
                self.inputs = self.root / f"case-{number}"
                self.inputs.mkdir()
                self.write_inputs(packages)
                with self.assertRaisesRegex(ValueError, r"ordinary inputs: .*unexpected"):
                    self.extract()
                self.assertFalse(any(self.stage.iterdir()))

    def test_validate_returns_twelve_receipts_and_streams_payload_hashes(self):
        files = neutral_members()
        with zip_buffer(release_members("facts", files)) as archive:
            original_read = archive.read

            def read(name, *args, **kwargs):
                member = name.filename if isinstance(name, zipfile.ZipInfo) else name
                self.assertNotIn(member, ("facts/items.json", "crafting/Mods.json", TREE))
                return original_read(name, *args, **kwargs)

            with mock.patch.object(archive, "read", side_effect=read):
                receipts = facts_archive.validate_facts(archive, TARGET)
        self.assertEqual(len(receipts), 12)
        self.assertEqual(
            receipts, {name: decode(raw) for name, raw in files.items() if name.endswith(export_receipt.SUFFIX)}
        )

    def test_validate_checks_character_metadata_payload_and_receipt(self):
        directory = facts_archive.CHARACTER_METADATA_GROUP
        files = neutral_members()
        files[f"{directory}/metadata.json"] = encoded({"format": "wrong", "roots": [], "files": {}})
        repin_group(files, directory, lambda _: None, repin_payloads=True)
        self.assert_invalid_facts(files, "metadata payload identity mismatch")
        files = neutral_members()
        del files[export_receipt.receipt_name(directory)]
        self.assert_invalid_facts(files, "facts package")

    def test_validate_refuses_missing_group_payload_or_sibling(self):
        files = neutral_members()
        for name in ("crafting/manifest.json", "facts/tables/Stats.json", "minions/supplement.export-receipt.json"):
            with self.subTest(name=name):
                self.assert_invalid_facts({key: value for key, value in files.items() if key != name}, "facts package")
        self.assert_invalid_facts({}, "Root manifest member inventory")
        self.assert_invalid_facts({**files, "facts/raw/unknown.json": b"{}\n"}, "facts package")

    def test_validate_checks_root_identity_and_safe_bounded_members(self):
        files = neutral_members()
        with (
            zip_buffer(release_members("ordinary", files)) as archive,
            self.assertRaisesRegex(ValueError, "root manifest"),
        ):
            facts_archive.validate_facts(archive, TARGET)
        with mock.patch.object(facts_archive, "MAX_EXPANDED_BYTES", 1):
            self.assert_invalid_facts(files, "expanded size")
        self.assert_invalid_facts({**files, "../escape": b"no"}, "Unsafe member")
        members = release_members("facts", files)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, raw in members.items():
                entry = zipfile.ZipInfo(name)
                if name == TREE:
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(entry, raw)
        with zipfile.ZipFile(buffer) as archive, self.assertRaisesRegex(ValueError, "non-regular"):
            facts_archive.validate_facts(archive, TARGET)

    def test_validate_checks_nested_pins_and_receipts(self):
        files = neutral_members()
        self.assert_invalid_facts({**files, "facts/items.json": b"replacement"}, "native manifest payload pins")
        self.assert_invalid_facts(
            {**files, "facts.export-receipt.json": files["crafting.export-receipt.json"]}, "another manifest"
        )
        repin_group(files, "facts", lambda manifest: manifest["files"].pop("items.json"))
        self.assert_invalid_facts(files, "native manifest payload pins")

    def test_validate_checks_source_and_table_payload_even_after_repins(self):
        directory = "minions/supplement"
        files = neutral_members()
        repin_group(files, directory, lambda manifest: manifest["source_identity"].update(source="missing"))
        self.assert_invalid_facts(files, "source lock identity mismatch")
        files = neutral_members()
        files[f"{directory}/tables.json"] = encoded({"Invented": {}})
        repin_group(files, directory, lambda _: None, repin_payloads=True)
        self.assert_invalid_facts(files, "table inventory mismatch")

    def test_validate_checks_shared_display_lock_tree_and_crafting_bindings(self):
        self.assert_invalid_facts(neutral_members(split_display_sources=True), "share one source lock")
        files = neutral_members()
        self.assert_invalid_facts({**files, TREE: b"{}"}, "official tree SHA-256 mismatch")
        files["crafting/Mods.json"] = b"{}"
        repin_group(files, "crafting", lambda _: None, repin_payloads=True)
        self.assert_invalid_facts(files, "Crafting input binding")


if __name__ == "__main__":
    unittest.main()
