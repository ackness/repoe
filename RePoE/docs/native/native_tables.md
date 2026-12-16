# Selected native tables

`tables:candidate` adds explicit physical DAT tables to an existing fact workflow
without changing or regenerating an earlier profile. It uses the same pinned
schema, PyPoE source verification, DAT framing checks and `_decode_dat` as native
facts. No client discovery, downloader, gameplay projection or translation engine
is added.

The schema-1 source entry must contain the exact selected `Data/Balance/*.datc64`
resources, their observed bytes/SHA256, explicit game/patch/realm, decoder/schema
pins and acquisition status/evidence. Supply the complete source-lock fingerprint
externally. At most 128 tables, 64 MiB each and 128 MiB raw total are accepted.
Raw hashes are integrity pins; a proposed lock remains a draft until separately
reviewed. The command does not promote status or update active data.

```sh
mise run tables:candidate -- --source-lock /absolute/proposed-lock.json \
  --expected-source-lock-sha256 "$LOCK_SHA" --source explicit-source \
  --raw /absolute/raw-root --out .cache/selected-tables/first
```

The new output must be inside this checkout's `.cache`, outside raw inputs and
absent. `tables.json` contains the existing full physical table documents, keyed
by exact table name; `source-lock.json` retains original bytes. The completion-last
`manifest.json` (`repoe-native-tables/v1`) records producer/schema/decoder identities,
raw and output hashes, row counts and all external reference dependencies. Available
internal numeric references are checked; absent target tables are explicitly
unresolved. They are not inferred or fetched. Every row, unknown field, source
order, signed value, null and repeated reference remains available.

Consumers verify the manifest externally, require matching game/patch/realm and
pin any additional fact package used to resolve foreign rows. A source row number
has meaning only inside the exact referenced raw resource; joining a different
patch or rebased table by ordinal is invalid. Display names are not stable IDs.
No released membership, unit, quality multiplier or application policy follows
from successful decoding alone.

Repeat the same invocation with a fresh output for deterministic offline replay.
The [export receipt](native_facts.md#export-receipt) is written beside the
output directory; a dirty checkout is refused without `--rehearsal`.
Existing candidates and all original native fact profiles remain unchanged.

## Jewel tables

The facts archive includes four tables in `stat-descriptions/supplement`.
`AffinityStats.Stat` identifies a selection stat and `AffinityTier` points
to `AffinityTiers`. The selection value is the one-based `Affinities.Key`
within that tier. A complete selection checks one selector per tier,
`AffinityCount` consecutive keys and `BonusCount` filled slots per option.
Read `Stat1` through `Stat7` with the corresponding signed `Value1` through
`Value7`. Keep duplicate stats in their original positions and preserve
unused slots. `Affinities.AffinityType` points to `AffinityTypes`, whose
`ItemCountStat` and `TrackingStat` reference Stats. Its `Tag` references the
same Tags rows as `Mods.ImplicitTags`. The separate `Mods.Tags` list retains
its original meaning. Equipment counting belongs to the consumer.

The `passive-tree/supplement` tables `AlternateTreeVersions`,
`AlternatePassiveSkills` and `AlternatePassiveAdditions` preserve candidate
passives, weights (including zero), stat ranges and conqueror fields.
`AlternateTreeExtraAdditionsFromJewelStats` and
`AlternateTreeExtraPassiveOverridesFromJewelStats` carry the extra stat
and passive references. `PassiveJewelRadii` retains client units and
`PassiveJewelSlots.Slot` references a PassiveSkills row. Resolve its
`PassiveSkillGraphId` to locate the socket on the graph. The client tables
do not provide a seed-to-node lookup. Consumers should keep
`seed_tables=unavailable`. No seed outcomes are generated.

## Mod grants and Killstreak thresholds

`stat-descriptions/supplement` includes `ModGrantedSkills`. Each row links
`Mod` to a core Mods row and `Skill` to a SkillGems row in the same supplement.
Follow `SkillGems.GemEffects` and `GemEffects.GrantedEffect` in the matching
facts package. For example, on 1.0.0.4.3, `UniqueWerewolfPackSkill1` grants
the skill leading to `WerewolfPackPlayer` even though the mod's
`GrantedEffectsPerLevel` list is empty. The grant establishes no link to a
specific monster variety.

`passive-tree/supplement` includes `KillstreakThresholds`. The exporter
checks that `Kills` increases from a positive value and that each row has
equal-length `Stats` and `StatValues` arrays. Keep those arrays in source
order. The unnamed BuffTemplates array is exposed as `Keys0`. At 60 in
1.0.0.4.3, both stat arrays are empty and the template reference leads to
`ReapersTouchKillstreak`, then to the `reapers_touch` buff definition.

Two 1.0.0.4.3 client descriptions disagree with numeric data. The package
preserves the DAT values verbatim. Consumers should document any assumptions
they use to interpret these differences.

| Subject | Exported numeric fact | Client description observed in KeywordPopups |
| --- | --- | --- |
| Killstreak at 100 | `KillstreakThresholds.StatValues` contains 10 for opening-hit life recovery | `Killstreak` describes 5 life |
| Reaper's Touch expiry | `GameConstants.ReapersTouchDuration` has Value 6 and Divisor 1 | `ReapersTouch` describes 10 seconds without a gain |

The exact runtime use of the duration constant is unverified. KeywordPopups
was inspected separately and is outside the facts archive.

## Catalyst, unique catalogue and curse tables

`stat-descriptions/supplement` includes six additional English tables:

- `AlternateQualityTypes` and `ModEffectStats` provide quality-type definitions,
  catalyst item links (`BaseItemTypes`), target `ItemClasses` and stat/tag
  effect multipliers (`Stats` and `Tags` in core facts).
- `UniqueStashLayout`, `UniqueStashTypes`, `Words` and `UniqueJewelLimits`
  provide the client unique stash index, stash categories, word table and
  unique jewel limits. Fresh exports verify `Words` parallel
  `SpawnWeight_Tags`/`SpawnWeight_Values` arrays, unique non-empty
  `UniqueStashTypes.Id`, required `UniqueStashLayout` word/type links (and
  optional self-references), and positive `UniqueJewelLimits.Limit` entries.
  `UniqueStashLayout.ItemVisualIdentityKey` remains an explicit external
  reference. Client DAT tables do not contain server-side unique item affix
  assembly (`Unique -> Base/Mods/Rolls/Variants`).

`passive-tree/supplement` includes `CurseTypes`. Fresh exports check unique
non-empty `Id` values, non-null `BuffDefinition` references into the same
supplement's `BuffDefinitions`, and core `Stats` (`HexproofStat`) and
`ActionTypes` (`ActionType`) bounds.

## Localized physical tables

Use `--language "Traditional Chinese"` (or `"Simplified Chinese"`) with an entry
whose explicit `language` is identical and whose resources are exclusively
`Data/Balance/<language>/*.datc64`. Missing resources fail; the reader never falls
back to English. Mixing locale directories is rejected before decoding.

Localized output uses **`repoe-localized-tables/v1`**, retaining the same physical
documents with their actual locale-specific `raw_resource`, and an explicit
`source_identity.language`. This distinct format prevents an English fact
consumer from accidentally accepting a localized table bundle. The default
English invocation continues to produce `repoe-native-tables/v1` with no new
required source fields. Internal FKs refer only to this locale's selected tables;
matching another locale by row number needs separate evidence, not an assumption.

This export does not select translations or claim that every localized string
differs from English. The translation repository owns stable-ID pairing, missing
text and ambiguity policy. In particular, Traditional Chinese is not Simplified
Chinese or evidence of a China-realm numeric version.

Focused regression: `mise exec -- uv run --locked --offline python -B -m unittest
tests.native.test_tables -v`.
