"""Offline validation and deterministic candidate export for PoE2 trade2 API snapshots.

Consumes a fixed ``repoe-trade-catalog-snapshot/v1`` directory verified by
``RePoE.client.trade_catalog``, strictly validates the JSON structures of
``items.json`` and ``stats.json`` without any network access, and writes a
deterministic candidate directory beneath ``.cache/`` with a sibling export
receipt:

- ``unique_base_types.json``: lossless ``Unique -> BaseType`` catalog from
  ``items.json`` (preserving multi-base uniques, ``Runemastered``/``Runeforged``
  variants, ``disc: "legacy"`` entries and ``INCOMPLETE`` placeholders verbatim).
- ``stats_catalog.json``: deterministically sorted validated trade stat entries.
- ``stats_summary.json``: scale statistics of the ``stats.json`` catalog.
- ``receipt.json``: byte-exact copy of the verified client snapshot receipt.
- ``manifest.json``: candidate manifest (``repoe-trade-catalog/v1``).
"""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
import re
import sys

from RePoE.client import export_receipt, trade_catalog as client_trade
from RePoE.native import envelope

ROOT = envelope.ROOT
FORMAT = "repoe-trade-catalog/v1"
UNIQUES_FORMAT = "repoe-trade-unique-base-types/v1"
STATS_CATALOG_FORMAT = "repoe-trade-stats-catalog/v1"
STATS_SUMMARY_FORMAT = "repoe-trade-stats-summary/v1"

GROUP_ID = re.compile(r"[a-z][a-z0-9_]*")
ITEM_ENTRY_KEYS = frozenset({"type", "text", "name", "disc", "flags"})
ITEM_FLAG_KEYS = frozenset({"unique"})
STAT_ENTRY_KEYS = frozenset({"id", "text", "type", "option"})

PRODUCER_FILES = (
    "RePoE/native/trade_catalog.py",
    "RePoE/native/envelope.py",
    "RePoE/client/trade_catalog.py",
    "RePoE/client/source_io.py",
    "RePoE/client/limits.py",
)

LIMITS = [
    "Observed official PoE2 international trade API catalog only; HTTP Last-Modified is not a game patch.",
    "Unique-to-base mappings preserve every observed trade entry verbatim, including multi-base uniques, "
    "Runemastered/Runeforged variants, legacy discriminators and INCOMPLETE placeholders; no selection policy is applied.",
    "Trade stat IDs and text branches are trade-catalog identifiers, not game client Stat IDs or calculation semantics.",
]


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _nonempty_str(value, label):
    _require(isinstance(value, str) and bool(value.strip()), f"Expected non-empty string for {label}")
    return value


def parse_items(raw):
    """Validate untrusted ``items.json`` bytes and project all unique item base-type mappings."""
    document = envelope.decode_json(raw)
    _require(
        isinstance(document, dict) and set(document) == {"result"} and isinstance(document["result"], list),
        "items.json must be a JSON object with a 'result' list",
    )
    _require(bool(document["result"]), "items.json result list is empty")

    seen_groups = set()
    seen_unique_keys = set()
    by_group = {}
    unique_entries = []
    by_name = defaultdict(list)
    total_entries = 0
    legacy_entries = 0
    runemastered_entries = 0
    runeforged_entries = 0
    incomplete_entries = 0

    for group_index, group in enumerate(document["result"]):
        _require(
            isinstance(group, dict) and set(group) == {"id", "label", "entries"},
            f"items.json result[{group_index}]: expected exact keys id, label, entries",
        )
        group_id = _nonempty_str(group["id"], f"items.json result[{group_index}].id")
        _require(GROUP_ID.fullmatch(group_id) is not None, f"items.json invalid group id: {group_id!r}")
        _require(group_id not in seen_groups, f"items.json duplicate group id: {group_id!r}")
        seen_groups.add(group_id)
        group_label = _nonempty_str(group["label"], f"items.json group {group_id}.label")
        entries = group["entries"]
        _require(isinstance(entries, list), f"items.json group {group_id}.entries must be a list")

        group_uniques = 0
        total_entries += len(entries)
        for entry_index, entry in enumerate(entries):
            loc = f"items.json {group_id}.entries[{entry_index}]"
            _require(isinstance(entry, dict), f"{loc}: expected object")
            unknown = set(entry) - ITEM_ENTRY_KEYS
            _require(not unknown, f"{loc}: unsupported fields {sorted(unknown)}")
            item_type = _nonempty_str(entry.get("type"), f"{loc}.type")
            if "text" in entry:
                _nonempty_str(entry["text"], f"{loc}.text")
            if "name" in entry:
                _nonempty_str(entry["name"], f"{loc}.name")
            disc = None
            if "disc" in entry:
                disc = _nonempty_str(entry["disc"], f"{loc}.disc")
            is_unique = False
            if "flags" in entry:
                flags = entry["flags"]
                _require(isinstance(flags, dict), f"{loc}.flags must be an object")
                unknown_flags = set(flags) - ITEM_FLAG_KEYS
                _require(not unknown_flags, f"{loc}.flags: unsupported keys {sorted(unknown_flags)}")
                for flag_key, flag_value in flags.items():
                    _require(type(flag_value) is bool, f"{loc}.flags.{flag_key}: expected boolean")
                is_unique = flags.get("unique") is True

            if is_unique:
                group_uniques += 1
                name = _nonempty_str(entry.get("name"), f"{loc}.name (required for unique)")
                text = _nonempty_str(entry.get("text"), f"{loc}.text (required for unique)")
                dedup_key = (group_id, name, item_type, disc)
                _require(dedup_key not in seen_unique_keys, f"{loc}: duplicate unique entry {dedup_key!r}")
                seen_unique_keys.add(dedup_key)

                if disc == "legacy":
                    legacy_entries += 1
                if item_type.startswith("Runemastered "):
                    runemastered_entries += 1
                if item_type.startswith("Runeforged "):
                    runeforged_entries += 1
                if name == "INCOMPLETE":
                    incomplete_entries += 1

                record = {
                    "disc": disc,
                    "group": group_id,
                    "group_label": group_label,
                    "name": name,
                    "text": text,
                    "type": item_type,
                }
                unique_entries.append(record)
                by_name[name].append(
                    {
                        "disc": disc,
                        "group": group_id,
                        "group_label": group_label,
                        "text": text,
                        "type": item_type,
                    }
                )

        by_group[group_id] = {
            "label": group_label,
            "total_entries": len(entries),
            "unique_entries": group_uniques,
        }

    _require(bool(unique_entries), "items.json contains no unique entries")
    unique_entries.sort(key=lambda item: (item["name"], item["group"], item["type"], item["disc"] or ""))
    grouped_by_name = {
        name: sorted(records, key=lambda item: (item["group"], item["type"], item["disc"] or ""))
        for name, records in sorted(by_name.items())
    }
    single_entry_names = sum(1 for records in grouped_by_name.values() if len(records) == 1)
    multi_entry_names = len(grouped_by_name) - single_entry_names

    summary = {
        "group_count": len(by_group),
        "total_item_entries": total_entries,
        "unique_entries": len(unique_entries),
        "distinct_unique_names": len(grouped_by_name),
        "single_entry_unique_names": single_entry_names,
        "multi_entry_unique_names": multi_entry_names,
        "legacy_entries": legacy_entries,
        "runemastered_entries": runemastered_entries,
        "runeforged_entries": runeforged_entries,
        "incomplete_placeholder_entries": incomplete_entries,
        "by_group": by_group,
    }
    return {
        "summary": summary,
        "entries": unique_entries,
        "by_name": grouped_by_name,
    }


def _validate_stat_option(option, loc):
    _require(
        isinstance(option, dict) and set(option) == {"options"} and isinstance(option["options"], list),
        f"{loc}.option: expected object with non-empty 'options' list",
    )
    items = option["options"]
    _require(bool(items), f"{loc}.option.options must not be empty")
    seen_ids = set()
    normalized = []
    for opt_index, item in enumerate(items):
        opt_loc = f"{loc}.option.options[{opt_index}]"
        _require(isinstance(item, dict) and set(item) == {"id", "text"}, f"{opt_loc}: expected exact keys id, text")
        opt_id = item["id"]
        _require(
            (type(opt_id) is int) or (isinstance(opt_id, str) and bool(opt_id.strip())),
            f"{opt_loc}.id: expected integer or non-empty string",
        )
        _require(opt_id not in seen_ids, f"{opt_loc}.id: duplicate option id {opt_id!r}")
        seen_ids.add(opt_id)
        opt_text = _nonempty_str(item["text"], f"{opt_loc}.text")
        normalized.append({"id": opt_id, "text": opt_text})
    return {"options": normalized}, len(normalized)


def parse_stats(raw):
    """Validate untrusted ``stats.json`` bytes and compute catalog entries and scale statistics."""
    document = envelope.decode_json(raw)
    _require(
        isinstance(document, dict) and set(document) == {"result"} and isinstance(document["result"], list),
        "stats.json must be a JSON object with a 'result' list",
    )
    _require(bool(document["result"]), "stats.json result list is empty")

    seen_groups = set()
    seen_branches = set()
    groups = []
    by_group = {}
    by_type = Counter()
    all_entries = []
    id_counts = Counter()
    entries_with_options = 0
    total_option_items = 0
    non_pseudo_entries = 0
    non_pseudo_ids = set()

    for group_index, group in enumerate(document["result"]):
        _require(
            isinstance(group, dict) and set(group) == {"id", "label", "entries"},
            f"stats.json result[{group_index}]: expected exact keys id, label, entries",
        )
        group_id = _nonempty_str(group["id"], f"stats.json result[{group_index}].id")
        _require(GROUP_ID.fullmatch(group_id) is not None, f"stats.json invalid group id: {group_id!r}")
        _require(group_id not in seen_groups, f"stats.json duplicate group id: {group_id!r}")
        seen_groups.add(group_id)
        group_label = _nonempty_str(group["label"], f"stats.json group {group_id}.label")
        entries = group["entries"]
        _require(isinstance(entries, list), f"stats.json group {group_id}.entries must be a list")

        group_id_counts = Counter()
        group_option_entries = 0
        for entry_index, entry in enumerate(entries):
            loc = f"stats.json {group_id}.entries[{entry_index}]"
            _require(isinstance(entry, dict), f"{loc}: expected object")
            unknown = set(entry) - STAT_ENTRY_KEYS
            _require(not unknown, f"{loc}: unsupported fields {sorted(unknown)}")
            stat_id = _nonempty_str(entry.get("id"), f"{loc}.id")
            _require(stat_id.startswith(f"{group_id}."), f"{loc}.id {stat_id!r} must start with {group_id + '.'!r}")
            stat_text = _nonempty_str(entry.get("text"), f"{loc}.text")
            stat_type = _nonempty_str(entry.get("type"), f"{loc}.type")
            branch = (stat_id, stat_text)
            _require(branch not in seen_branches, f"{loc}: duplicate (id, text) branch {branch!r}")
            seen_branches.add(branch)

            record = {
                "group": group_id,
                "id": stat_id,
                "text": stat_text,
                "type": stat_type,
            }
            if "option" in entry:
                normalized_opt, opt_count = _validate_stat_option(entry["option"], loc)
                record["option"] = normalized_opt
                entries_with_options += 1
                group_option_entries += 1
                total_option_items += opt_count

            all_entries.append(record)
            id_counts[stat_id] += 1
            group_id_counts[stat_id] += 1
            by_type[stat_type] += 1
            if group_id != "pseudo":
                non_pseudo_entries += 1
                non_pseudo_ids.add(stat_id)

        group_multi = sum(1 for count in group_id_counts.values() if count > 1)
        group_summary = {
            "entries": len(entries),
            "distinct_ids": len(group_id_counts),
            "multi_branch_ids": group_multi,
            "entries_with_options": group_option_entries,
            "label": group_label,
        }
        by_group[group_id] = group_summary
        groups.append({"id": group_id, **group_summary})

    _require(non_pseudo_entries > 0, "stats.json contains no non-pseudo entries")
    all_entries.sort(key=lambda item: (item["id"], item["text"]))
    multi_branch_ids = sum(1 for count in id_counts.values() if count > 1)
    summary = {
        "raw_bytes": len(raw),
        "raw_sha256": envelope.sha256(raw),
        "group_count": len(groups),
        "total_entries": len(all_entries),
        "distinct_ids": len(id_counts),
        "multi_branch_ids": multi_branch_ids,
        "non_pseudo_entries": non_pseudo_entries,
        "non_pseudo_distinct_ids": len(non_pseudo_ids),
        "entries_with_options": entries_with_options,
        "total_option_items": total_option_items,
        "by_group": by_group,
        "by_type": dict(sorted(by_type.items())),
    }
    return {
        "groups": groups,
        "entries": all_entries,
        "summary": summary,
    }


def _endpoint_source(receipt, key):
    entry = receipt["endpoints"][key]
    return {
        "url": entry["url"],
        "fetched_at_utc": entry["fetched_at_utc"],
        "bytes": entry["bytes"],
        "sha256": entry["sha256"],
        "last_modified": entry["headers"].get("last-modified"),
    }


def _producer_pins():
    return {rel: envelope.sha256((ROOT / rel).read_bytes()) for rel in PRODUCER_FILES}


def _payloads(verified):
    items_data = parse_items(verified.raw["items"])
    stats_data = parse_stats(verified.raw["stats"])
    receipt = verified.receipt

    uniques_doc = {
        "format": UNIQUES_FORMAT,
        "source": _endpoint_source(receipt, "items"),
        "summary": items_data["summary"],
        "entries": items_data["entries"],
        "by_name": items_data["by_name"],
    }
    stats_catalog_doc = {
        "format": STATS_CATALOG_FORMAT,
        "source": _endpoint_source(receipt, "stats"),
        "summary": stats_data["summary"],
        "groups": stats_data["groups"],
        "entries": stats_data["entries"],
    }
    stats_summary_doc = {
        "format": STATS_SUMMARY_FORMAT,
        "source": _endpoint_source(receipt, "stats"),
        **stats_data["summary"],
    }

    payloads = {
        "unique_base_types.json": envelope.canonical_json(uniques_doc),
        "stats_catalog.json": envelope.canonical_json(stats_catalog_doc),
        "stats_summary.json": envelope.canonical_json(stats_summary_doc),
        "receipt.json": verified.receipt_raw,
    }
    producer = _producer_pins()
    manifest = {
        "format": FORMAT,
        "status": "partial-candidate",
        "production_ready": False,
        "source_identity": {
            "kind": "official-trade-catalog-snapshot",
            "game": receipt["game"],
            "game_patch": receipt["game_patch"],
            "realm": receipt["realm"],
            "language": receipt["language"],
            "snapshot_schema": receipt["schema"],
            "snapshot_status": receipt["status"],
            "captured_at_utc": receipt["captured_at_utc"],
            "receipt_sha256": envelope.sha256(verified.receipt_raw),
            "endpoints": {key: _endpoint_source(receipt, key) for key in ("items", "stats")},
        },
        "producer": producer,
        export_receipt.FIELD: export_receipt.SCHEMA,
        "summary": {
            "items": items_data["summary"],
            "stats": stats_data["summary"],
        },
        "limits": list(LIMITS),
        "files": {name: envelope.pin(raw) for name, raw in payloads.items()},
    }
    payloads["manifest.json"] = envelope.canonical_json(manifest)
    return manifest, payloads


def create_candidate(*, snapshot, expected_receipt_sha256, out, rehearsal=False, allow_loopback=False):
    """Validate a pinned trade-catalog snapshot offline and emit a deterministic candidate under ``.cache/``."""
    sys.dont_write_bytecode = True
    output = Path(out).absolute()
    cache = ROOT.resolve(strict=True) / ".cache"
    if output.exists() or output.is_symlink():
        raise FileExistsError("Refusing to replace trade-catalog candidate")
    if output.resolve() == cache or not output.resolve().is_relative_to(cache):
        raise ValueError("Trade-catalog candidate output must be beneath this checkout's .cache/")
    _require(
        envelope.is_digest(expected_receipt_sha256),
        "Expected receipt SHA-256 must be 64 lowercase hexadecimal characters",
    )
    seal = export_receipt.begin(output, "RePoE.native.trade_catalog", rehearsal=rehearsal)
    verified = client_trade.verify_snapshot(
        snapshot,
        expected_receipt_sha256=expected_receipt_sha256,
        allow_loopback=allow_loopback,
    )
    if output.resolve().is_relative_to(verified.directory) or verified.directory.is_relative_to(output.resolve()):
        raise ValueError("Trade-catalog output must be separate from the snapshot directory")

    manifest, payloads = _payloads(verified)

    rechecked = client_trade.verify_snapshot(
        snapshot,
        expected_receipt_sha256=expected_receipt_sha256,
        allow_loopback=allow_loopback,
    )
    _require(
        rechecked.receipt_raw == verified.receipt_raw and rechecked.raw == verified.raw,
        "Trade-catalog snapshot inputs changed during export",
    )
    _require(_producer_pins() == manifest["producer"], "Trade-catalog producer changed during export")

    envelope.publish(output, verified.directory, payloads, root=ROOT)
    seal(payloads["manifest.json"])
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="trade:candidate",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--snapshot", type=Path, required=True, help="Verified trade-catalog snapshot directory")
    parser.add_argument(
        "--expected-receipt-sha256",
        required=True,
        help="Trusted 64-hex SHA-256 of the snapshot's receipt.json bytes",
    )
    parser.add_argument("--out", type=Path, required=True, help="Fresh candidate output directory inside .cache/")
    export_receipt.add_rehearsal_option(parser)
    args = parser.parse_args(argv)
    try:
        manifest = create_candidate(
            snapshot=args.snapshot,
            expected_receipt_sha256=args.expected_receipt_sha256,
            out=args.out,
            rehearsal=args.rehearsal,
        )
    except (ValueError, KeyError, OSError, TypeError, UnicodeError) as error:
        parser.exit(1, f"trade_catalog: {error}\n")
    print(envelope.canonical_json(manifest["summary"]).decode(), end="")


if __name__ == "__main__":
    main()
