# Facts extraction and publication pipeline

`RePoE/release/facts_extract.py`, `RePoE/release/facts_publish.py` and
`RePoE/release/china_text.py` produce and publish neutral PoE2 client fact
packages without PoBR runtime conversion or per-patch Git declarations.

## Single archive layout: `repoe-facts-<patch>.zip`

Each `facts/<patch>-<n>` GitHub Release contains two assets:

- `repoe-facts-<patch>.zip` — deterministic archive with a root `manifest.json`
  (`schema: "repoe-release-input/v1"`, `name: "facts"`,
  `target: {"game": "poe2", "game_patch": "<patch>", "realm": "international"}`)
  pinning every member by byte size and SHA-256.
- `SHA256SUMS` — GNU `sha256sum` line pinning `repoe-facts-<patch>.zip`.

Archive members (all pure client facts, no PoBR codec or policy files):

| Path | Producer | Consumer |
| --- | --- | --- |
| `facts/` + `facts.export-receipt.json` | `RePoE.native.facts` (`items-actors-bc`, 77 DAT tables + default PSG) | PoBR `pobr-pack` |
| `crafting/` + `crafting.export-receipt.json` | `RePoE.native.crafting_facts` (7-table crafting projection) | PoBR `pobr-pack` |
| `base-items/supplement/` + `.export-receipt.json` | `RePoE.native.item_inheritance` (dynamic `.it` closure from `BaseItemTypes.InheritsFrom`) | PoBR `pobr-pack` |
| `characters/metadata/` + `.export-receipt.json` | `RePoE.native.metadata` (dynamic `.ot` closure from `Metadata/Characters/Character.ot`) | PoBR `pobr-pack` |
| `minions/supplement/`, `spectres/supplement/` | `RePoE.native.tables` (`MonsterCategories`) | PoBR `pobr-pack` |
| `passive-tree/supplement/` | `RePoE.native.tables` (8 tree/buff/gem lookups, 7 jewel tables, `KillstreakThresholds` and `CurseTypes`) | PoBR `pobr-pack` |
| `passive-tree/tree-descriptions/` | `RePoE.native.descriptions` (dynamic CSD `include` closure from 8 tree roots) | PoBR `pobr-pack` |
| `passive-tree/tree-reference/official-tree-<rev>.json` | Pinned GGG `poe2-skilltree-export` entry from `sources/sources.lock.json` | PoBR `pobr-pack` |
| `stat-descriptions/supplement/` | `RePoE.native.tables` (9 stat-description lookups, 4 Affinity tables, `ModGrantedSkills`, 2 catalyst tables and 4 unique catalogue tables) | PoBR `pobr-pack` |
| `stat-descriptions/item-descriptions/` | `RePoE.native.descriptions` (dynamic CSD `include` closure from aura root) | PoBR `pobr-pack` |
| `display-tables/default/` | `RePoE.native.tables` (English `ActiveSkills`, `GemEffects`, `ItemClasses`, `MonsterVarieties`, plus `Ascendancy`, `BaseItemTypes`, `Characters` and `PassiveSkills` for current exports) | `poe2-zh-cn-stats` |
| `display-tables/traditional-chinese/` | `RePoE.native.tables` (Traditional Chinese, same inventory and shared `source-lock.json` as the English tables) | `poe2-zh-cn-stats` |

Fresh captures share one `source-lock.json`. Historical replay preserves each
export's original lock. In both paths the two display-table manifests must
carry the same `source_lock_sha256`.

The [jewel tables](../native/native_tables.md#jewel-tables),
[mod grants and Killstreak thresholds](../native/native_tables.md#mod-grants-and-killstreak-thresholds)
and [catalyst, unique catalogue and curse tables](../native/native_tables.md#catalyst-unique-catalogue-and-curse-tables)
are in the English `tables.json` files. Fresh exports check references to the
core ActionTypes, Stats, Tags, PassiveSkills, Mods and MonsterVarieties rows
from the same acquisition. [Character metadata](../native/native_player_context.md#standalone-metadata-candidate)
exports the literal `Metadata/Characters/Character.ot` closure without actor
binding or stat merging. The verifier accepts exact supplement generations of
8/9, 15/13 and 16/14 tables (11 groups without `characters/metadata`) and
17/20 tables paired with `characters/metadata` (12 groups). It rejects
incomplete additions and mixed generations.

## Acquisition backends (`mise run facts:extract`)

1. **Official CDN (default, `--cdn`)**: queries `patch.pathofexile2.com:13060`
   when `--patch latest`, parses `Bundles2/_.index.bin` once, fetches all needed
   DAT/PSG/CSD/`.it` files via bounded HTTP 206 Range requests with strict
   no-redirect and `ETag` verification. The existing isolated decoder checks the
   installed `ooz` extension against its distribution record and `uv.lock`.
   Ranges are cached under `.cache/release/cdn/<patch>/generations/`.
   The separately pinned official tree is cached in `.cache/release/downloads/`.
2. **Local client (`--client-ggpk PATH`)**: reads from a local PoE2 install
   directory or `Content.ggpk` via `PyPoE.poe.file.file_system.FileSystem`.
   Requires an explicit `--patch`.
3. **Historical inputs (`--from-inputs DIR_OR_TAG`)**: reassembles a historical
   `inputs/<patch>-<n>` directory or Release tag into the unified neutral
   `repoe-facts-<patch>.zip`, dropping retired PoBR `codec-source/`,
   `branch-codec/`, `retained-policy-bindings/` and `publication-provenance/`
   members. The frozen declaration pins all three input archives and supplies the
   original crafting export receipt. Replay preserves the crafting manifest and
   payloads and checks that its `input-manifest.json` matches `facts/manifest.json`
   byte for byte.

## Publication (`mise run facts:publish`) and zero-PR workflow

- Sequence numbers `<n>` in `facts/<patch>-<n>` are scoped per patch, so the
  same clean `master` commit can publish `facts/0.5.5.10-1`, `facts/0.5.5.11-1`,
  etc. without opening a PR in `ackness/repoe`.
- Rerunning on the same patch and commit is idempotent: if the existing Release
  assets match byte for byte, the command exits 0 without creating a new tag.
- If upstream CDN bytes change under the same patch number, pass
  `--new-sequence` to allocate `facts/<patch>-<n+1>` without touching existing
  tags.
- `.github/workflows/publish-facts.yml` exposes `facts:publish` as a one-click
  `workflow_dispatch` job on `master`.

## Asynchronous China-realm text (`mise run china-text:publish`)

`china-text:publish` packages an owner-captured, allowlisted China derived-text
directory (verified by `RePoE.release.inputs.validate_china_text` — raw client
files are refused) into `repoe-china-text-<patch>.zip` + `SHA256SUMS` and
publishes it under `china-text/<patch>-<n>`. This channel has its own sequence
and capture cadence. Selection of compatible China text for an international
patch belongs to `poe2-zh-cn-stats`.
