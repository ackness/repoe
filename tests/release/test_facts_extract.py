"""Regression tests for dynamic resource selection and extraction output replacement."""

from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from RePoE.release import facts_extract as extract
from RePoE.release.pins import decode, sha256
from tests.release.test_facts_archive import PATCH, TARGET, TREE, TREE_BYTES, neutral_members


class ExtractionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(extract, "CACHE", self.root))
        self.stage = self.root / "stage"
        self.stage.mkdir()
        tree = neutral_members()
        for member, raw in tree.items():
            path = self.stage / member
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        self.enterContext(
            mock.patch.object(extract.facts_archive, "_tree_reference", return_value=(TREE, sha256(TREE_BYTES)))
        )
        self.out = self.root / "out"

    def finalize(self):
        return extract._finalize_output(
            self.stage, TARGET, self.out, backend={"kind": "from-inputs"}, details={"rehearsal": True}
        )

    def output_bytes(self):
        return {member.name: member.read_bytes() for member in self.out.iterdir()}

    def test_rehearsal_preserves_the_original_subreceipt(self):
        receipt = (self.stage / "facts.export-receipt.json").read_bytes()
        summary = self.finalize()
        self.assertTrue(summary["rehearsal"])
        self.assertFalse(summary["export_receipts_rehearsed"])
        with zipfile.ZipFile(self.out / summary["package"]["asset"]) as package:
            self.assertEqual(package.read("facts.export-receipt.json"), receipt)
        self.assertTrue(decode((self.out / "facts-summary.json").read_bytes())["rehearsal"])

    def test_failed_package_or_replacement_preserves_every_previous_output(self):
        self.finalize()
        before = self.output_bytes()
        self.assertEqual(len(before), 4)
        with mock.patch.object(extract.inputs, "package", side_effect=ValueError("incomplete")):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                self.finalize()
        self.assertEqual(self.output_bytes(), before)
        rename = Path.rename

        def fail_pending(path, target):
            if path.name == "pending":
                raise OSError("replacement failed")
            return rename(path, target)

        with mock.patch.object(Path, "rename", fail_pending), self.assertRaisesRegex(OSError, "replacement failed"):
            self.finalize()
        self.assertEqual(self.output_bytes(), before)
        self.finalize()
        self.assertEqual(self.output_bytes(), before)

    def test_invalid_destination_fails_before_client_reads(self):
        self.out.mkdir()
        with mock.patch.object(extract, "CdnFetcher") as fetch, self.assertRaisesRegex(ValueError, "non-extract"):
            extract.extract(patch=PATCH, out=self.out)
        fetch.assert_not_called()

    def test_skip_replay_requires_rehearsal_before_acquisition(self):
        with mock.patch.object(extract, "CdnFetcher") as fetch, self.assertRaisesRegex(ValueError, "rehearsal"):
            extract.extract(patch=PATCH, skip_validate=True, out=self.out)
        fetch.assert_not_called()

    def test_dynamic_includes_fetch_shared_children_once(self):
        tree, item, shared = (f"Data/StatDescriptions/{name}.csd" for name in ("tree", "item", "shared"))
        raw = {key: (f'include "{shared}"\n'.encode("utf-16"), {}) for key in (tree, item)}
        fetch = mock.Mock(return_value={shared: ('"leaf"\n'.encode("utf-16"), {})})
        with (
            mock.patch.object(extract, "TREE_CSD_ROOTS", (tree,)),
            mock.patch.object(extract, "ITEM_CSD_ROOTS", (item,)),
        ):
            self.assertEqual(
                extract._discover_csd_closures(fetch, raw), (sorted([tree, shared]), sorted([item, shared]))
            )
        fetch.assert_called_once_with([shared])

    def test_jewel_grant_killstreak_extra_tables_and_character_ot_are_pinned(self):
        paths = extract.static_resource_paths()
        lock = extract._build_unified_source_lock(
            PATCH,
            "international",
            {path: (b"", {}) for path in paths},
            evidence=[],
            base_url=None,
            it_roots=[],
            it_paths=[],
            tree_csd_paths=[],
            item_csd_paths=[],
            character_metadata_paths=list(extract.CHARACTER_METADATA_ROOTS),
        )
        for source, names in (
            (
                "stat-descriptions-supplement",
                (
                    "AffinityStats",
                    "AffinityTiers",
                    "AffinityTypes",
                    "Affinities",
                    "ModGrantedSkills",
                    "AlternateQualityTypes",
                    "ModEffectStats",
                    "UniqueStashLayout",
                    "UniqueStashTypes",
                    "Words",
                    "UniqueJewelLimits",
                ),
            ),
            (
                "passive-tree-supplement",
                (
                    "AlternateTreeVersions",
                    "AlternatePassiveSkills",
                    "AlternatePassiveAdditions",
                    "AlternateTreeExtraAdditionsFromJewelStats",
                    "AlternateTreeExtraPassiveOverridesFromJewelStats",
                    "PassiveJewelRadii",
                    "PassiveJewelSlots",
                    "KillstreakThresholds",
                    "CurseTypes",
                ),
            ),
        ):
            for name in names:
                path = f"Data/Balance/{name}.datc64"
                self.assertEqual(paths.count(path), 1)
                self.assertIn(path, lock["sources"][source]["resources"])
                self.assertNotIn(path, lock["sources"]["facts"]["resources"])
        self.assertNotIn("Data/Balance/AlternateTreeVersionKeystones.datc64", paths)
        ot_path = "Metadata/Characters/Character.ot"
        self.assertEqual(paths.count(ot_path), 1)
        self.assertEqual(lock["sources"]["characters-metadata"]["roots"], [ot_path])
        self.assertIn(ot_path, lock["sources"]["characters-metadata"]["resources"])

    def test_character_metadata_closure_follows_extends_until_nothing(self):
        child, parent = "Metadata/Characters/Character.ot", "Metadata/Characters/Base.ot"
        files = {
            child: 'version 3\nextends "Metadata/Characters/Base"\nStats\n{\n\tunarmed_base_critical_strike_chance = 500\n}\n',
            parent: 'version 3\nextends "nothing"\n',
        }
        raw = {child: (files[child].encode("utf-16"), {})}
        fetch = mock.Mock(side_effect=lambda req: {p: (files[p].encode("utf-16"), {}) for p in req})
        self.assertEqual(extract._discover_metadata_closure(fetch, raw, (child,)), ([child], sorted(files)))
        fetch.assert_called_once_with([parent])

    def test_item_roots_follow_extends_until_nothing(self):
        child, parent = (f"Metadata/Items/{name}.it" for name in ("Ring", "Item"))
        files = {child: 'extends "Metadata/Items/Item"\n', parent: 'extends "nothing"\n'}
        raw = {"Data/Balance/BaseItemTypes.datc64": (b"table", {})}
        fetch = mock.Mock(side_effect=lambda paths: {p: (files[p].encode("utf-16"), {}) for p in paths})
        with mock.patch.object(extract, "_decode_base_item_inherits", return_value=[child]):
            self.assertEqual(extract._discover_item_inheritance_closure(fetch, raw), ([child], sorted(files)))
        self.assertEqual(fetch.call_args_list, [mock.call([child]), mock.call([parent])])

    def test_official_tree_spec_selects_1_0_tree_for_1_0_patches(self):
        self.assertEqual(
            extract.official_tree_spec(patch="0.5.5.10")["filename"],
            "official-tree-bd87e651.json",
        )
        self.assertEqual(
            extract.official_tree_spec(patch="1.0.0.1")["filename"],
            "official-tree-73854d1d.json",
        )
        self.assertEqual(
            extract.official_tree_spec(patch="1.0.0.5.3")["filename"],
            "official-tree-73854d1d.json",
        )
        self.assertEqual(
            extract.official_tree_spec(patch="1.0.1.2.2")["filename"],
            "official-tree-1a72b08b.json",
        )
