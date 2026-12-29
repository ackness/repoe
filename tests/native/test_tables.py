"""Selected-table input identity, strict decoding and fresh publication."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from RePoE.native import facts
from RePoE.native import tables as producer
from RePoE.native import schema_candidate
from RePoE.native.tools import pinned_pypoe
from tests.native.test_facts import dat_bytes
from RePoE.client import limits
from tests.client.test_export_receipt import check_exporter, checkout


# Each batch can build its own read-only schema fixture.
PARALLEL_BATCH_SIZE = 5


class SelectedTablesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with pinned_pypoe():
            _, schema = schema_candidate._inputs(schema_candidate.ROOT)
            _, cls.spec = schema_candidate._native_specification(schema)

    def setUp(self):
        cache = producer.ROOT / ".cache"
        cache.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="selected-tables-test-", dir=cache)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        checkout(self)
        self.raw = self.root / "raw"
        (self.raw / "Data/Balance").mkdir(parents=True)
        self.lock = self.root / "lock.json"
        self.source = {
            "kind": "official-client-resource-candidate",
            "game": "poe2",
            "game_patch": "0.5.5.5",
            "realm": "international",
            "acquisition": {
                "status": "unreviewed-acquisition-draft",
                "evidence": [{"kind": "synthetic", "sha256": "a" * 64}],
            },
            "decoder": {
                "repository": "https://github.com/repoe-fork/pypoe",
                "revision": facts.PYPOE,
                "dat_schema_repository": "https://github.com/poe-tool-dev/dat-schema",
                "dat_schema_revision": facts.SCHEMA,
                "schema_sha256": facts.SCHEMA_SHA,
            },
            "resources": {},
        }
        self.set_table(
            "ModEffectStats",
            [
                {
                    "Stat": 41,
                    "Tags": [9, 9],
                    "ApplyToExplicit": True,
                    "ApplyToImplicit": False,
                    "Unknown0": -17,
                    "Multiplier": -3,
                }
            ],
        )

    def set_table(self, name, rows, language="English"):
        raw = dat_bytes(self.spec, name, rows)
        prefix = "" if language == "English" else language + "/"
        resource = f"Data/Balance/{prefix}{name}.datc64"
        (self.raw / resource).parent.mkdir(parents=True, exist_ok=True)
        (self.raw / resource).write_bytes(raw)
        self.source["resources"][resource] = {"bytes": len(raw), "sha256": producer.envelope._sha(raw)}
        self.pin()

    def pin(self):
        self.lock.write_bytes(facts._json({"schema_version": 1, "sources": {"selected": self.source}}))
        self.expected = producer.envelope._sha(self.lock.read_bytes())

    def create(self, out="candidate", language="English", **options):
        return producer.create_candidate(
            source_lock=self.lock,
            source="selected",
            raw=self.raw,
            expected_source_lock_sha256=self.expected,
            out=self.root / out,
            language=language,
            **options,
        )

    def test_export_writes_a_receipt_refuses_a_dirty_checkout_and_rehearses_the_same_bytes(self):
        def export(name, **options):
            self.create(name, **options)
            return self.root / name

        check_exporter(self, export, "RePoE.native.tables")

    def test_localized_source_preserves_exact_resource_identity_and_text(self):
        self.source["resources"] = {}
        self.source["language"] = "Traditional Chinese"
        self.set_table("Ascendancy", [{"Id": "Witch1", "Name": "血法師"}], "Traditional Chinese")
        manifest = self.create(language="Traditional Chinese")
        self.assertEqual(manifest["format"], producer.LOCALIZED_FORMAT)
        self.assertEqual(manifest["source_identity"]["language"], "Traditional Chinese")
        table = json.loads((self.root / "candidate/tables.json").read_bytes())["Ascendancy"]
        self.assertEqual(table["raw_resource"], "Data/Balance/Traditional Chinese/Ascendancy.datc64")
        self.assertEqual(table["rows"][0]["values"]["Name"], "血法師")
        self.assertEqual(self.create("replay", language="Traditional Chinese"), manifest)
        self.set_table("Ascendancy", [{"Id": "Witch1", "Name": "新名"}], "Traditional Chinese")
        self.create("changed", language="Traditional Chinese")
        changed = json.loads((self.root / "changed/tables.json").read_bytes())["Ascendancy"]
        self.assertEqual(changed["rows"][0]["values"]["Name"], "新名")

    def test_locale_declaration_mismatch_and_english_fallback_reject(self):
        with self.assertRaisesRegex(ValueError, "source language"):
            self.create(language="Traditional Chinese")
        self.source["language"] = "Traditional Chinese"
        self.pin()
        with self.assertRaisesRegex(ValueError, "source language"):
            self.create()
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.create(language="Traditional Chinese")
        self.assertFalse((self.root / "candidate").exists())

    def test_mixed_locale_collision_and_unsupported_locale_reject(self):
        self.source["language"] = "Traditional Chinese"
        self.set_table("ModEffectStats", [{"Stat": 1}], "Traditional Chinese")
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.create(language="Traditional Chinese")
        self.source["language"] = "../escape"
        self.pin()
        with self.assertRaisesRegex(ValueError, "source language"):
            self.create(language="../escape")
        self.assertFalse((self.root / "candidate").exists())

    def test_preserves_unknown_negative_duplicate_null_and_external_references(self):
        manifest = self.create()
        table = json.loads((self.root / "candidate/tables.json").read_bytes())["ModEffectStats"]
        self.assertEqual(
            table["rows"][0]["values"],
            {
                "Stat": 41,
                "Tags": [9, 9],
                "ApplyToExplicit": True,
                "ApplyToImplicit": False,
                "Unknown0": -17,
                "Multiplier": -3,
            },
        )
        self.assertEqual(manifest["summary"]["tables"], {"ModEffectStats": 1})
        self.assertEqual(manifest["summary"]["checked_internal_references"], 0)
        self.assertEqual(len(manifest["summary"]["external_references"]), 2)
        self.assertFalse(manifest["production_ready"])
        self.assertEqual((self.root / "candidate/source-lock.json").read_bytes(), self.lock.read_bytes())

    def test_raw_value_and_membership_changes_propagate(self):
        self.create()
        self.set_table("ModEffectStats", [{"Stat": None, "Tags": [], "Multiplier": 35}, {"Stat": 1, "Multiplier": 7}])
        m = self.create("changed")
        rows = json.loads((self.root / "changed/tables.json").read_bytes())["ModEffectStats"]["rows"]
        self.assertEqual([r["values"]["Multiplier"] for r in rows], [35, 7])
        self.assertIsNone(rows[0]["values"]["Stat"])
        self.assertEqual(m["summary"]["tables"]["ModEffectStats"], 2)

    def test_available_foreign_target_is_checked_without_truncation(self):
        self.set_table("AlternateQualityTypes", [{"Id": "quality", "ModEffectStat": 1}])
        with self.assertRaisesRegex(ValueError, "Unresolved selected reference"):
            self.create()
        self.assertFalse((self.root / "candidate").exists())
        self.set_table("AlternateQualityTypes", [{"Id": "quality", "ModEffectStat": 0}])
        self.assertEqual(self.create()["summary"]["checked_internal_references"], 1)

    def set_affinities(self):
        self.source["resources"] = {}
        self.set_table("AffinityStats", [{"Stat": 0, "AffinityTier": 0}, {"Stat": 1, "AffinityTier": 1}])
        self.set_table(
            "AffinityTiers",
            [
                {"Id": "Lesser", "BonusCount": 3, "AffinityCount": 1},
                {"Id": "Medium", "BonusCount": 5, "AffinityCount": 1},
            ],
        )
        self.set_table("AffinityTypes", [{"Tag": 0, "ItemCountStat": 2, "TrackingStat": 3}])
        option = {
            "AffinityTier": 0,
            "Key": 1,
            "Id": "First",
            "AffinityType": 0,
            "Stat1": 4,
            "Value1": -10,
            "Stat2": 5,
            "Value2": 1,
            "Stat3": 5,
            "Value3": 2,
        }
        options = [option, dict(option, AffinityTier=1, Id="Second", Stat4=6, Value4=3, Stat5=7, Value5=4)]
        self.set_table("Affinities", options)
        return options

    def test_affinity_keys_are_tier_local_and_reward_slots_remain_ordered(self):
        self.set_affinities()
        self.create(external_rows={"Tags": 1, "Stats": 8})
        tables = json.loads((self.root / "candidate/tables.json").read_bytes())
        first, second = [row["values"] for row in tables["Affinities"]["rows"]]
        self.assertEqual((first["Key"], second["Key"]), (1, 1))
        self.assertEqual(
            [(first[f"Stat{i}"], first[f"Value{i}"]) for i in range(1, 8)],
            [(4, -10), (5, 1), (5, 2), (None, 0), (None, 0), (None, 0), (None, 0)],
        )

    def test_invalid_affinity_joins_and_incomplete_tiers_fail_before_export(self):
        options = self.set_affinities()
        for field, value, message in (
            ("AffinityType", 1, "Unresolved selected reference"),
            ("Stat3", None, "reward slot"),
            ("Value7", 1, "reward slot"),
            ("Key", 2, "tier key"),
            ("AffinityTier", 0, "tier key"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                self.set_table("Affinities", [options[0], dict(options[1], **{field: value})])
                self.create()
        self.set_table("Affinities", options[:1])
        with self.assertRaisesRegex(ValueError, "incomplete key range"):
            self.create()
        self.set_table("AffinityStats", [{"Stat": 0, "AffinityTier": 0}, {"Stat": 0, "AffinityTier": 1}])
        with self.assertRaisesRegex(ValueError, "unique selector"):
            self.create()
        self.assertFalse((self.root / "candidate").exists())

    def test_jewel_references_use_core_row_bounds_and_keep_zero_weights(self):
        self.source["resources"] = {}
        self.set_table("AlternateTreeVersions", [{"ConquerorType": "Abyss"}])
        self.set_table(
            "AlternatePassiveSkills",
            [
                {
                    "Id": "candidate",
                    "AlternateTreeVersion": 0,
                    "PassiveType": [3],
                    "SpawnWeight": 0,
                    "Stats": [1],
                    "Stat1Min": -2,
                    "Stat1Max": -1,
                }
            ],
        )
        self.set_table("PassiveJewelSlots", [{"Slot": 2}])
        for core in ({"Stats": 1}, {"PassiveSkills": 2}):
            with self.subTest(core=core), self.assertRaisesRegex(ValueError, "Unresolved core reference"):
                self.create(external_rows=core)
        self.create(external_rows={"Stats": 2, "PassiveSkills": 3})
        tables = json.loads((self.root / "candidate/tables.json").read_bytes())
        skill = tables["AlternatePassiveSkills"]["rows"][0]["values"]
        self.assertEqual((skill["SpawnWeight"], skill["Stat1Min"], skill["Stat1Max"]), (0, -2, -1))

    def test_mod_grants_require_both_endpoints_and_resolve_local_and_core_rows(self):
        self.source["resources"] = {}
        self.set_table("SkillGems", [{}])
        for grant, error in (
            ({"Mod": None, "Skill": 0}, "missing mod or skill"),
            ({"Mod": 0, "Skill": None}, "missing mod or skill"),
            ({"Mod": 1, "Skill": 0}, "Unresolved core reference"),
            ({"Mod": 0, "Skill": 1}, "Unresolved selected reference"),
        ):
            self.set_table("ModGrantedSkills", [grant])
            with self.subTest(grant=grant), self.assertRaisesRegex(ValueError, error):
                self.create(external_rows={"Mods": 1})
        self.set_table("ModGrantedSkills", [{"Mod": 0, "Skill": 0}])
        self.create(external_rows={"Mods": 1})
        tables = json.loads((self.root / "candidate/tables.json").read_bytes())
        self.assertEqual(tables["ModGrantedSkills"]["rows"][0]["values"], {"Mod": 0, "Skill": 0})

    def test_killstreak_preserves_buff_only_and_ordered_stat_rewards(self):
        self.source["resources"] = {}
        self.set_table("BuffTemplates", [{"Id": "ReapersTouchKillstreak", "Unknown1": 20}])
        self.set_table(
            "KillstreakThresholds",
            [
                {"Kills": 60, "Keys0": [0]},
                {"Kills": 100, "Stats": [1], "StatValues": [10]},
                {"Kills": 600, "Stats": [2, 0, 3], "StatValues": [1, 5, 40]},
            ],
        )
        self.create(external_rows={"Stats": 4})
        tables = json.loads((self.root / "candidate/tables.json").read_bytes())
        rewards = [row["values"] for row in tables["KillstreakThresholds"]["rows"]]
        self.assertEqual([r["Kills"] for r in rewards], [60, 100, 600])
        self.assertEqual([r["Keys0"] for r in rewards], [[0], [], []])
        self.assertEqual([r["Stats"] for r in rewards], [[], [1], [2, 0, 3]])
        self.assertEqual([r["StatValues"] for r in rewards], [[], [10], [1, 5, 40]])
        self.assertEqual(tables["BuffTemplates"]["rows"][0]["values"]["Unknown1"], 20)

    def test_killstreak_rejects_bad_thresholds_pairs_and_references(self):
        self.source["resources"] = {}
        self.set_table("BuffTemplates", [{"Id": "reward"}])
        for reward, error in (
            ({"Kills": 25}, "increasing positive thresholds"),
            ({"Kills": 20}, "increasing positive thresholds"),
            ({"Kills": 60, "Stats": [0]}, "unequal stat/value arrays"),
            ({"Kills": 60, "Keys0": [1]}, "Unresolved selected reference"),
            ({"Kills": 60, "MonsterVarietiesKey": 1}, "Unresolved core reference"),
        ):
            self.set_table("KillstreakThresholds", [{"Kills": 25, "StatValues": [15], "Stats": [0]}, reward])
            with self.subTest(reward=reward), self.assertRaisesRegex(ValueError, error):
                self.create(external_rows={"Stats": 1, "MonsterVarieties": 1})

    def test_catalyst_tables_validate_internal_and_core_references(self):
        self.source["resources"] = {}
        self.set_table("BaseItemTypes", [{"Id": "FleshCatalyst", "Name": "Flesh Catalyst"}])
        self.set_table("ItemClasses", [{"Id": "Ring"}, {"Id": "Amulet"}])
        self.set_table(
            "ModEffectStats",
            [{"Stat": 1, "Tags": [2], "ApplyToExplicit": True, "ApplyToImplicit": True, "Multiplier": 35}],
        )
        self.set_table(
            "AlternateQualityTypes",
            [
                {
                    "Id": "JewelleryQualityLife",
                    "Description": "Quality (Life Modifiers)",
                    "Item": 0,
                    "ModEffectStat": 0,
                    "HASH16": 15508,
                    "ItemClass": [0, 1],
                }
            ],
        )
        for core in ({"Stats": 1, "Tags": 3}, {"Stats": 2, "Tags": 2}):
            with self.subTest(core=core), self.assertRaisesRegex(ValueError, "Unresolved core reference"):
                self.create(external_rows=core)
        manifest = self.create(external_rows={"Stats": 2, "Tags": 3})
        self.assertEqual(manifest["summary"]["checked_internal_references"], 4)

    def set_uniques(self):
        self.source["resources"] = {}
        self.set_table(
            "Words",
            [
                {
                    "Wordlist": 6,
                    "Text": "Grand Spectrum",
                    "Text2": "Grand Spectrum",
                    "SpawnWeight_Tags": [0],
                    "SpawnWeight_Values": [100],
                },
                {"Wordlist": 6, "Text": "Aegis Aurora", "Text2": "Aegis Aurora"},
            ],
        )
        self.set_table("UniqueStashTypes", [{"Id": "Jewel", "Order": 20, "Name": "Jewel"}])
        self.set_table(
            "UniqueStashLayout",
            [
                {"WordsKey": 0, "UniqueStashTypesKey": 0, "ItemVisualIdentityKey": 99},
                {"WordsKey": 1, "UniqueStashTypesKey": 0, "RenamedVersion": 0, "BaseVersion": 0},
            ],
        )
        self.set_table("UniqueJewelLimits", [{"JewelName": 0, "Limit": 3}])

    def test_unique_stash_words_and_jewel_limits_validate_references_and_invariants(self):
        self.set_uniques()
        manifest = self.create(external_rows={"Tags": 1})
        self.assertEqual(manifest["summary"]["checked_internal_references"], 7)

        for table, rows, error in (
            (
                "Words",
                [
                    {"Text": "Good", "SpawnWeight_Tags": [0], "SpawnWeight_Values": [100]},
                    {"Text": "Bad", "SpawnWeight_Tags": [0], "SpawnWeight_Values": []},
                ],
                "unequal spawn weight",
            ),
            ("UniqueStashTypes", [{"Id": ""}], "missing or duplicate stable ID"),
            ("UniqueStashTypes", [{"Id": "Jewel"}, {"Id": "Jewel"}], "missing or duplicate stable ID"),
            ("UniqueStashLayout", [{"WordsKey": None, "UniqueStashTypesKey": 0}], "missing word or stash type"),
            ("UniqueStashLayout", [{"WordsKey": 0, "UniqueStashTypesKey": None}], "missing word or stash type"),
            ("UniqueStashLayout", [{"WordsKey": 0, "UniqueStashTypesKey": 0, "BaseVersion": 1}], "Unresolved selected"),
            ("UniqueJewelLimits", [{"JewelName": None, "Limit": 1}], "missing jewel name or non-positive limit"),
            ("UniqueJewelLimits", [{"JewelName": 0, "Limit": 0}], "missing jewel name or non-positive limit"),
            ("UniqueJewelLimits", [{"JewelName": 5, "Limit": 1}], "Unresolved selected"),
        ):
            with self.subTest(table=table, error=error):
                self.set_uniques()
                self.set_table(table, rows)
                with self.assertRaisesRegex(ValueError, error):
                    self.create(out=f"bad-{table}", external_rows={"Tags": 1})

    def test_curse_types_validate_ids_buff_and_core_references(self):
        self.source["resources"] = {}
        self.set_table("BuffDefinitions", [{"Id": "curse_enfeeble"}])
        self.set_table(
            "CurseTypes",
            [{"Id": "Enfeeble", "BuffDefinition": 0, "HexproofStat": 1, "ActionType": 2}],
        )
        for core in ({"Stats": 1, "ActionTypes": 3}, {"Stats": 2, "ActionTypes": 2}):
            with self.subTest(core=core), self.assertRaisesRegex(ValueError, "Unresolved core reference"):
                self.create(external_rows=core)
        manifest = self.create(external_rows={"Stats": 2, "ActionTypes": 3})
        self.assertEqual(manifest["summary"]["checked_internal_references"], 1)
        for rows, error in (
            ([{"Id": "", "BuffDefinition": 0}], "missing or duplicate stable ID"),
            ([{"Id": "Enfeeble", "BuffDefinition": 0}, {"Id": "Enfeeble", "BuffDefinition": 0}], "duplicate stable ID"),
            ([{"Id": "Enfeeble", "BuffDefinition": None}], "missing buff definition"),
            ([{"Id": "Enfeeble", "BuffDefinition": 1}], "Unresolved selected reference"),
        ):
            self.set_table("CurseTypes", rows)
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, error):
                self.create(out="bad-curse", external_rows={"Stats": 2, "ActionTypes": 3})

    def test_raw_tamper_pin_or_schema_failure_writes_nothing(self):
        resource = self.raw / "Data/Balance/ModEffectStats.datc64"
        raw = resource.read_bytes()
        resource.write_bytes(raw + b"x")
        with self.assertRaisesRegex(ValueError, "(byte limit|fingerprint)"):
            self.create()
        resource.write_bytes(raw)
        self.expected = "b" * 64
        with self.assertRaisesRegex(ValueError, "external expected byte pin"):
            self.create()
        self.pin()
        self.source["decoder"]["schema_sha256"] = "b" * 64
        self.pin()
        with self.assertRaisesRegex(ValueError, "decoder pin mismatch"):
            self.create()
        self.assertFalse((self.root / "candidate").exists())

    def test_shared_raw_resource_and_selection_caps(self):
        self.set_table("Ascendancy", [{"Id": "Witch1"}])
        data = b"x" * limits.MAX_RESOURCE
        pin = {"bytes": len(data), "sha256": producer.envelope._sha(data)}
        self.source["resources"] = {name: dict(pin) for name in self.source["resources"]}
        read = producer.envelope._read
        with patch.object(
            producer.envelope, "_read", side_effect=lambda path, cap: read(path, cap) if path == self.lock else data
        ):
            self.pin()
            _, _, verified, _ = producer._inputs(self.lock, "selected", self.raw, self.expected)
            self.assertEqual(sum(map(len, verified.values())), limits.MAX_SELECTED_RAW)
            first = next(iter(self.source["resources"]))
            self.source["resources"][first]["bytes"] = limits.MAX_RESOURCE + 1
            self.pin()
            with self.assertRaisesRegex(ValueError, "Invalid raw fingerprint"):
                self.create()
            self.source["resources"][first] = dict(pin)
            self.source["resources"]["Data/Balance/Zzz.datc64"] = {"bytes": 1, "sha256": "a" * 64}
            self.pin()
            with self.assertRaisesRegex(ValueError, "inventory exceeds byte bound"):
                self.create()
        self.assertFalse((self.root / "candidate").exists())

    def test_duplicate_keys_path_escape_and_symlinks_reject(self):
        original = self.lock.read_bytes()
        self.lock.write_bytes(original.replace(b'"schema_version":1', b'"schema_version":1,"schema_version":1'))
        self.expected = producer.envelope._sha(self.lock.read_bytes())
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            self.create()
        self.source["resources"]["Data/Balance/../bad.datc64"] = next(iter(self.source["resources"].values()))
        self.pin()
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.create()
        del self.source["resources"]["Data/Balance/../bad.datc64"]
        self.pin()
        path = self.raw / "Data/Balance/ModEffectStats.datc64"
        backup = self.root / "backup"
        path.rename(backup)
        path.symlink_to(backup)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.create()

    def test_replay_is_identical_existing_output_and_input_placement_reject(self):
        a = self.create()
        b = self.create("replay")
        self.assertEqual(a, b)
        for name in [*a["files"], "manifest.json"]:
            self.assertEqual((self.root / "candidate" / name).read_bytes(), (self.root / "replay" / name).read_bytes())
        with self.assertRaises(FileExistsError):
            self.create()
        with self.assertRaisesRegex(ValueError, "inside raw input"):
            self.create("raw/inside")


class SelectedTablesPatchValidationTests(unittest.TestCase):
    def test_two_segment_numeric_game_patch_is_accepted_and_single_segment_rejected(self):
        with tempfile.TemporaryDirectory(prefix="selected-tables-patch-test-") as temporary:
            root = Path(temporary)
            raw = root / "raw"
            dat = raw / "Data/Balance/Ascendancy.datc64"
            dat.parent.mkdir(parents=True)
            data = b"\x00" * 16
            dat.write_bytes(data)
            source = {
                "kind": "official-client-resource-candidate",
                "game": "poe2",
                "game_patch": "1.0",
                "realm": "international",
                "acquisition": {
                    "status": "unreviewed-acquisition-draft",
                    "evidence": [{"kind": "synthetic", "sha256": "a" * 64}],
                },
                "decoder": {
                    "repository": "https://github.com/repoe-fork/pypoe",
                    "revision": facts.PYPOE,
                    "dat_schema_repository": "https://github.com/poe-tool-dev/dat-schema",
                    "dat_schema_revision": facts.SCHEMA,
                    "schema_sha256": facts.SCHEMA_SHA,
                },
                "resources": {
                    "Data/Balance/Ascendancy.datc64": {"bytes": len(data), "sha256": producer.envelope._sha(data)}
                },
            }
            lock = root / "lock.json"

            def load(game_patch):
                source["game_patch"] = game_patch
                raw_lock = facts._json({"schema_version": 1, "sources": {"selected": source}})
                lock.write_bytes(raw_lock)
                return producer._inputs(lock, "selected", raw, producer.envelope._sha(raw_lock))

            _, selected, _, _ = load("1.0")
            self.assertEqual(selected["game_patch"], "1.0")
            for invalid in ("1", "1.0a", "unknown", 1):
                with self.subTest(game_patch=invalid), self.assertRaisesRegex(ValueError, "Explicit patch"):
                    load(invalid)


if __name__ == "__main__":
    unittest.main()
