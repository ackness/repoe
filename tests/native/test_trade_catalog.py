"""Offline tests for RePoE.native.trade_catalog validation, lossless unique projection, stats scale and receipts."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from RePoE.client import export_receipt, source_io, trade_catalog as client_trade
from RePoE.native import envelope, trade_catalog as native_trade
from RePoE.release import inputs as release_inputs
from tests.client import test_export_receipt
from tests.client.test_trade_catalog import _write_raw_capture


SAMPLE_ITEMS_DOC = {
    "result": [
        {
            "id": "armour",
            "label": "Armour",
            "entries": [
                {"type": "Deified Crest Shield"},
                {
                    "type": "Deified Crest Shield",
                    "text": "Aegis Aurora Deified Crest Shield",
                    "name": "Aegis Aurora",
                    "flags": {"unique": True},
                },
                {
                    "type": "Threaded Shoes",
                    "text": "Beetlebite Threaded Shoes",
                    "name": "Beetlebite",
                    "flags": {"unique": True},
                },
                {
                    "type": "Runemastered Threaded Shoes",
                    "text": "Beetlebite Runemastered Threaded Shoes",
                    "name": "Beetlebite",
                    "flags": {"unique": True},
                },
                {
                    "type": "Velour Shoes",
                    "text": "Beetlebite Velour Shoes (Legacy)",
                    "name": "Beetlebite",
                    "disc": "legacy",
                    "flags": {"unique": True},
                },
            ],
        },
        {
            "id": "jewel",
            "label": "Jewels",
            "entries": [
                {
                    "type": "Ruby",
                    "text": "Grand Spectrum Ruby",
                    "name": "Grand Spectrum",
                    "flags": {"unique": True},
                },
                {
                    "type": "Sapphire",
                    "text": "Grand Spectrum Sapphire",
                    "name": "Grand Spectrum",
                    "flags": {"unique": True},
                },
            ],
        },
        {
            "id": "weapon",
            "label": "Weapons",
            "entries": [
                {
                    "type": "Charred Shortsword",
                    "text": "INCOMPLETE Charred Shortsword",
                    "name": "INCOMPLETE",
                    "flags": {"unique": True},
                },
                {
                    "type": "Runeforged Crude Bow",
                    "text": "Widowhail Runeforged Crude Bow",
                    "name": "Widowhail",
                    "flags": {"unique": True},
                },
            ],
        },
    ]
}

SAMPLE_STATS_DOC = {
    "result": [
        {
            "id": "pseudo",
            "label": "Pseudo",
            "entries": [
                {"id": "pseudo.pseudo_total_life", "text": "+# total maximum Life", "type": "pseudo"},
            ],
        },
        {
            "id": "explicit",
            "label": "Explicit",
            "entries": [
                {"id": "explicit.stat_1", "text": "+# to maximum Life", "type": "explicit"},
                {"id": "explicit.stat_2", "text": "#% increased Damage", "type": "explicit"},
                {"id": "explicit.stat_2", "text": "#% reduced Damage", "type": "explicit"},
                {
                    "id": "explicit.stat_opt",
                    "text": "Allocates #",
                    "type": "explicit",
                    "option": {"options": [{"id": 1, "text": "Beef"}, {"id": 2, "text": "Precision"}]},
                },
            ],
        },
        {
            "id": "rune",
            "label": "Augment",
            "entries": [
                {"id": "rune.stat_9", "text": "+#% to Fire Resistance", "type": "augment"},
            ],
        },
    ]
}


class NativeTradeCatalogTests(unittest.TestCase):
    def setUp(self):
        cache_root = native_trade.ROOT / ".cache"
        cache_root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="test-trade-catalog-", dir=cache_root)
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        raw_dir = _write_raw_capture(
            self.work / "raw-in",
            items_bytes=json.dumps(SAMPLE_ITEMS_DOC).encode("utf-8"),
            stats_bytes=json.dumps(SAMPLE_STATS_DOC).encode("utf-8"),
        )
        self.snapshot = client_trade.import_raw_snapshot(raw_dir, self.work / "snapshot")
        self.receipt_sha = source_io.sha256(self.snapshot.receipt_raw)

    def test_parse_items_preserves_multibase_variants_legacy_and_incomplete(self):
        parsed = native_trade.parse_items(json.dumps(SAMPLE_ITEMS_DOC).encode("utf-8"))
        summary = parsed["summary"]
        self.assertEqual(summary["group_count"], 3)
        self.assertEqual(summary["total_item_entries"], 9)
        self.assertEqual(summary["unique_entries"], 8)
        self.assertEqual(summary["distinct_unique_names"], 5)
        self.assertEqual(summary["single_entry_unique_names"], 3)
        self.assertEqual(summary["multi_entry_unique_names"], 2)
        self.assertEqual(summary["legacy_entries"], 1)
        self.assertEqual(summary["runemastered_entries"], 1)
        self.assertEqual(summary["runeforged_entries"], 1)
        self.assertEqual(summary["incomplete_placeholder_entries"], 1)

        self.assertEqual([r["type"] for r in parsed["by_name"]["Grand Spectrum"]], ["Ruby", "Sapphire"])
        self.assertEqual(
            [(r["type"], r["disc"]) for r in parsed["by_name"]["Beetlebite"]],
            [("Runemastered Threaded Shoes", None), ("Threaded Shoes", None), ("Velour Shoes", "legacy")],
        )

    def test_parse_stats_computes_exact_scale_and_validates_options(self):
        parsed = native_trade.parse_stats(json.dumps(SAMPLE_STATS_DOC).encode("utf-8"))
        summary = parsed["summary"]
        self.assertEqual(summary["group_count"], 3)
        self.assertEqual(summary["total_entries"], 6)
        self.assertEqual(summary["distinct_ids"], 5)
        self.assertEqual(summary["multi_branch_ids"], 1)
        self.assertEqual(summary["non_pseudo_entries"], 5)
        self.assertEqual(summary["non_pseudo_distinct_ids"], 4)
        self.assertEqual(summary["entries_with_options"], 1)
        self.assertEqual(summary["total_option_items"], 2)
        self.assertEqual(summary["by_type"], {"augment": 1, "explicit": 4, "pseudo": 1})
        self.assertEqual(summary["by_group"]["rune"]["label"], "Augment")

    def test_strict_json_and_schema_rejections(self):
        bad_items = (
            b'{"result": [], "extra": 1}',
            b'{"result": []}',
            b'{"result": [{"id": "a", "label": "A", "entries": [{"type": "X", "unknown": 1}]}]}',
            b'{"result": [{"id": "a", "label": "A", "entries": [{"type": "X", "flags": {"foil": true}}]}]}',
            b'{"result": [{"id": "a", "label": "A", "entries": [{"type": "X", "flags": {"unique": 1}}]}]}',
            b'{"result": [{"id": "a", "label": "A", "entries": [{"type": "X", "flags": {"unique": true}}]}]}',
            b'{"result": [{"id": "a", "id": "a", "label": "A", "entries": []}]}',
        )
        for raw in bad_items:
            with self.subTest(bad_items=raw):
                with self.assertRaises(ValueError):
                    native_trade.parse_items(raw)

        bad_stats = (
            b'{"result": [{"id": "pseudo", "label": "Pseudo", "entries": [{"id": "pseudo.a", "text": "x", "type": "pseudo"}]}]}',
            b'{"result": [{"id": "explicit", "label": "Explicit", "entries": [{"id": "implicit.a", "text": "x", "type": "explicit"}]}]}',
            b'{"result": [{"id": "explicit", "label": "Explicit", "entries": [{"id": "explicit.a", "text": "x", "type": "explicit", "extra": 1}]}]}',
            b'{"result": [{"id": "explicit", "label": "Explicit", "entries": [{"id": "explicit.a", "text": "x", "type": "explicit"}, {"id": "explicit.a", "text": "x", "type": "explicit"}]}]}',
            b'{"result": [{"id": "explicit", "label": "Explicit", "entries": [{"id": "explicit.a", "text": "x", "type": "explicit", "option": {"options": []}}]}]}',
            b'{"result": [{"id": "explicit", "label": "Explicit", "entries": [{"id": "explicit.a", "text": "x", "type": "explicit", "option": {"options": [{"id": true, "text": "A"}]}}]}]}',
            b'{"result": [{"id": "explicit", "label": "Explicit", "entries": [{"id": "explicit.a", "text": "x", "type": "explicit", "option": {"options": [{"id": 1, "text": "A"}, {"id": 1, "text": "B"}]}}]}]}',
        )
        for raw in bad_stats:
            with self.subTest(bad_stats=raw):
                with self.assertRaises(ValueError):
                    native_trade.parse_stats(raw)

    def test_create_candidate_is_deterministic_and_honors_export_receipts(self):
        test_export_receipt.checkout(self)

        def run_export(name, **options):
            out = self.work / name
            native_trade.create_candidate(
                snapshot=self.snapshot.directory,
                expected_receipt_sha256=self.receipt_sha,
                out=out,
                **options,
            )
            return out

        test_export_receipt.check_exporter(self, run_export, "RePoE.native.trade_catalog")

        first = run_export("det-1")
        second = run_export("det-2")
        for filename in (
            "manifest.json",
            "unique_base_types.json",
            "stats_catalog.json",
            "stats_summary.json",
            "receipt.json",
        ):
            self.assertEqual((first / filename).read_bytes(), (second / filename).read_bytes())

        manifest = envelope.decode_json((first / "manifest.json").read_bytes())
        self.assertEqual(manifest["format"], native_trade.FORMAT)
        self.assertIsNone(manifest["source_identity"]["game_patch"])
        self.assertFalse(manifest["production_ready"])
        self.assertEqual(manifest["source_identity"]["receipt_sha256"], self.receipt_sha)

        # Packaging a null-patch trade candidate into a numeric-patch facts package must fail closed.
        staging_dir = self.work / "facts-pkg-attempt"
        staging_dir.mkdir()
        shutil.copytree(first, staging_dir / "trade")
        shutil.copyfile(
            first.with_name(export_receipt.receipt_name(first.name)),
            staging_dir / export_receipt.receipt_name("trade"),
        )
        with self.assertRaisesRegex(ValueError, "source_identity.game_patch"):
            release_inputs.package(
                "facts",
                staging_dir,
                {"game": "poe2", "game_patch": "1.0.0.4.3", "realm": "international"},
                self.work / "zip-out",
            )

    def test_create_candidate_refuses_outside_cache_or_bad_pin(self):
        test_export_receipt.checkout(self)
        with tempfile.TemporaryDirectory(prefix="repoe-outside-cache-") as outside:
            with self.assertRaisesRegex(ValueError, r"\.cache"):
                native_trade.create_candidate(
                    snapshot=self.snapshot.directory,
                    expected_receipt_sha256=self.receipt_sha,
                    out=Path(outside) / "candidate",
                )
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            native_trade.create_candidate(
                snapshot=self.snapshot.directory,
                expected_receipt_sha256="0" * 64,
                out=self.work / "bad-pin",
            )


if __name__ == "__main__":
    unittest.main()
