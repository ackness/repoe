# Offline trade catalog candidate export

Implementation: `RePoE/native/trade_catalog.py` (`mise run trade:candidate`).

`trade:candidate` reads a verified
[`repoe-trade-catalog-snapshot/v1`](../client/client-trade-catalog.md) directory
completely offline (no HTTP imports), strictly validates both `items.json` and
`stats.json`, and writes a deterministic candidate under `.cache/` paired with
a sibling [export receipt](native_facts.md#export-receipt).

```sh
mise run trade:candidate -- \
  --snapshot .cache/trade-snapshots/<id> \
  --expected-receipt-sha256 <receipt-sha256> \
  --out .cache/trade-catalog/<id>
```

Pass `--rehearsal` when running from a dirty checkout during development; the
export receipt records `rehearsal: true` and cannot be formally published.

## Strict JSON validation

Before any output is written, both raw files are decoded with duplicate-key and
nonfinite-number (`NaN`/`Infinity`) rejection:

- **`items.json`**: requires top-level `{"result": [...]}` with unique valid
  group IDs (`id`, `label`, `entries`), allowlisted entry keys (`type`, `text`,
  `name`, `disc`, `flags`) and boolean `flags.unique`. Unique entries require
  non-empty `name` and `text`, and `(group, name, type, disc)` tuples must be
  unique. Unknown keys or flag names fail closed rather than being dropped.
- **`stats.json`**: requires top-level `{"result": [...]}` with unique valid
  group IDs, at least one non-`pseudo` entry, allowlisted entry keys (`id`,
  `text`, `type`, optional `option`), `id` prefixed by `<group.id>.`, unique
  `(id, text)` branches, and validated non-empty unique option lists when
  `option` is present.

## Candidate layout

Outputs must be absent and beneath this checkout's `.cache/`, separate from the
input snapshot:

| Path | Format / contents |
| --- | --- |
| `unique_base_types.json` | `repoe-trade-unique-base-types/v1`: lossless `Unique -> BaseType` projection (`entries` list and `by_name` lookup plus summary counts) |
| `stats_catalog.json` | `repoe-trade-stats-catalog/v1`: deterministically sorted stat entries and group metadata |
| `stats_summary.json` | `repoe-trade-stats-summary/v1`: standalone `stats.json` scale metrics (groups, entries, distinct IDs, multi-branch IDs, non-pseudo totals, option counts and type breakdown) |
| `receipt.json` | Byte-exact copy of the verified client snapshot receipt |
| `manifest.json` | `repoe-trade-catalog/v1` candidate manifest pinning all payload files and producer code hashes |
| `<out>.export-receipt.json` | Sibling `repoe-export-receipt/v1` export receipt |

## Lossless unique mapping rules

`unique_base_types.json` preserves **every** trade entry with
`flags.unique == true` verbatim in both `entries` and `by_name[name]`, including:

- Multi-base uniques (for example `Grand Spectrum` across `Emerald`, `Ruby` and
  `Sapphire`).
- `Runemastered <Base>` and `Runeforged <Base>` base-type entries alongside the
  unmodified base type.
- Legacy entries carrying `disc: "legacy"`.
- Placeholder entries named `INCOMPLETE`.

RePoE does not collapse multi-entry uniques to a single base type or apply
downstream selection policy; PoBR consumes the complete list and applies its
own domain rules. Because `source_identity.game_patch` is `null`, packaging
this candidate into a numeric-patch `facts/<patch>-<n>` archive fails target
validation by design.

## Focused offline validation

```sh
mise exec -- uv run --locked --offline python -B -m unittest tests.native.test_trade_catalog -v
```
