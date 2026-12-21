# RePoE

**English** | [简体中文](README.zh-CN.md)

RePoE provides game data for Path of Exile tool developers. This pure-Python fork maintains the PoE2 client acquisition, decoding and neutral facts pipeline consumed by [PoBR](https://github.com/ackness/pobr) and [poe2-zh-cn-stats](https://github.com/ackness/poe2-zh-cn-stats), while retaining the upstream PoE1 and PoE2 parsers.

RePoE reads client resources, preserves their physical identities and relationships, and packages them into deterministic versioned archives (`facts/<patch>-<n>`, `art/<patch>-<n>`, and `china-text/<patch>-<n>`). Each archive records its source pins, export receipts and validation scope.

## Start here

| You want to… | Read |
| --- | --- |
| Consume a published facts archive | [GitHub Releases](https://github.com/ackness/repoe/releases) tagged `facts/<patch>-<n>` ([what a Release contains](RELEASING.md#publish)) |
| Set up the exporters or run a local extraction | [Development](#development) and [exporting data](#exporting-data) below |
| Extract and publish a new PoE2 patch (0 PRs) | [RELEASING.md](RELEASING.md) (`facts:extract` → `facts:publish` or `publish-facts.yml`) |
| Inspect client resources and their provenance | [Client acquisition](RePoE/docs/client/client-sources.md) and [resource lookup](RePoE/docs/client/client-index.md) |
| Find a native contract or archive layout | [Data contracts](#data-contracts) below and the [documentation index](RePoE/docs/README.md) |
| Change code or schema here | [AGENTS.md](AGENTS.md) (rules, layout, validation) and [CONTRIBUTING.md](CONTRIBUTING.md) |

## Role in the PoBR ecosystem

RePoE owns client acquisition, decoding, neutral facts (`facts/<patch>-<n>`, derived WebP visual atlases `art/<patch>-<n>`, plus asynchronous `china-text/<patch>-<n>`) and standalone `trade2` catalog snapshots; [poe2-zh-cn-stats](https://github.com/ackness/poe2-zh-cn-stats) owns translations and `locale/<patch>-<n>`; [PoBR](https://github.com/ackness/pobr) owns evergreen domain rules, `pobr-pack` compilation, the calculation engine and the Web app. See PoBR's [cross-repo contributor guide](https://github.com/ackness/pobr/blob/master/docs/cross-repo-guide.md) for local three-repo development.

## What is available

| Layer | Contents | Consumer |
| --- | --- | --- |
| Client inputs | Explicit client resources, schema pins, acquisition receipts and resource digests | Exporters and source verification |
| Neutral facts (`facts/<patch>-<n>`) | Single deterministic `repoe-facts-<patch>.zip` holding F77 DAT/PSG facts, crafting facts, dynamic `.it` inheritance, character metadata (`.ot` closure), supplemental DAT tables, CSD branch closures, pinned official passive tree reference and English + Traditional Chinese display tables | PoBR (`pobr-pack`) and `poe2-zh-cn-stats` |
| Visual art atlases (`art/<patch>-<n>`) | Derived WebP sprite sheets (`repoe-art-<patch>.zip`, `repoe-art-manifest/v1`) for items, uniques, jewels, passive tree, skill/gem icons and PoE2 UI frames | PoBR Web (`web/art.lock.json`) |
| China text (`china-text/<patch>-<n>`) | Asynchronous derived Simplified Chinese CSD and display tables (no raw client files) | `poe2-zh-cn-stats` |
| Trade catalog snapshots (standalone) | Fixed read-only PoE2 `trade2` items/stats snapshots (`client:trade`) and offline deterministic unique/stats candidates (`trade:candidate`), tracked via `sources/trade-catalog-receipt.json` outside `facts/<patch>-<n>` and `sources/sources.lock.json` | PoBR and offline catalog checks |
| Legacy exports | Stats, mods, base items, gems, classes, crafting and other upstream JSON formats | Existing PoE tooling |

Packages have different scopes. A successful facts export does not establish complete gameplay semantics. Localized text does not establish numerical equivalence between international and China realms.

## Consume a published package

Each facts release is a GitHub Release `facts/<patch>-<n>` with two assets: `repoe-facts-<patch>.zip` (root `manifest.json` using `repoe-release-input/v1`) and `SHA256SUMS`. Asynchronous China-realm text is published under `china-text/<patch>-<n>` as `repoe-china-text-<patch>.zip` + `SHA256SUMS`. Consumers need no Python, client installation or checkout of this repository.

Historical `game/*`, `inputs/*` and `handoff/*` tags remain immutable ([why](AGENTS.md#never-move-or-rewrite)) for older consumers and provenance checks.

## Development

Install [mise](https://mise.jdx.dev/) and run these commands from the repository root:

```sh
mise trust
mise install --locked
mise bootstrap --only packages
mise run setup
mise run check
```

`mise.lock` pins Python and uv; `uv.lock` pins Python dependencies, including PyPoE's full Git revision. `setup` creates `.venv` with `uv sync --locked`. First-time setup needs network access; on Linux the declared package is a C compiler for dependencies published only as source.

`check` validates the dependency lock and schema checksum, runs Ruff and the offline regression suite (including Markdown link verification), and checks the CLI. It does not download a client or publish data. Use `mise run test` or `mise run lint` for a narrower check.

CI runs `verify.yml` on every pull request and push to `master`; routine patch releases run via `publish-facts.yml` on `master` ([AGENTS.md](AGENTS.md#ci)).

## Exporting data

Single-command PoE2 facts extraction and publication:

```sh
mise run facts:extract -- --patch latest                    # fetch live CDN patch into .cache/release/facts-<patch>/
mise run facts:extract -- --patch 1.0.0.4.3 --client-ggpk /path/to/PoE2
mise run facts:publish -- --patch latest                    # dry run: extract, validate, stage, print plan
mise run facts:publish -- --patch latest --yes              # publish facts/<patch>-<n> on clean master
```

Upstream legacy exporters run through the `repoe` CLI:

```sh
mise exec -- repoe --help
mise exec -- repoe --version poe2 -o RePoE/data/poe2
```

Individual native exporters (`facts:candidate`, `facts:validate`, `tables:candidate`, `descriptions:candidate`, `facts:player`), standalone `trade2` catalog snapshot tasks (`client:trade`, `trade:candidate`, kept outside `facts/*` and `sources/sources.lock.json` with provenance in `sources/trade-catalog-receipt.json`) and schema checks (`schema:check`, `schema:candidate`) remain available in `mise.toml`. [`schema/`](schema/README.md) documents the fixed dat-schema update workflow.

## Repository layout

```text
RePoE/parser/                 Upstream PoE1 and PoE2 exporters (the repoe CLI is RePoE/run_parser.py)
RePoE/poe/                    Upstream PyPoE file-format extensions
RePoE/schema/, RePoE/model/   Upstream legacy JSON schemas and their generated models
RePoE/client/                 Patch observation, acquisition, drafts, resource lookup, capture, trade catalog, export receipts
RePoE/native/                 Native facts, tables, descriptions, inheritance, metadata, crafting, player and trade catalog exporters
RePoE/release/                Single-archive facts extraction, publication and China-text packaging
RePoE/trade_snapshot.py       Offline trade-text snapshot reader for stat_translations
RePoE/docs/                   Formats and contracts, grouped like the code (index: RePoE/docs/README.md)
schema/                       Pinned dat-schema and provenance
sources/                      Raw-material source ledger (sources.lock.json), trade-catalog-receipt.json and retained metadata
tests/                        Offline Python regressions: client/, native/, release/, parser/, test_docs.py
scripts/                      Maintenance scripts (PyPoE pin reproduction)
.github/workflows/            verify.yml and publish-facts.yml
.cache/                       Local candidates, CDN range cache and staged releases; ignored by Git
RePoE/data/                   Default legacy export directory; ignored by Git
```

Which paths are upstream, where new code goes and which files must keep their bytes: [AGENTS.md](AGENTS.md#layout).

## Data contracts

| Topic | Documentation |
| --- | --- |
| Facts & art release pipelines | [Facts extraction and publication](RePoE/docs/release/facts-pipeline.md), [visual art atlases](RePoE/docs/release/art-pipeline.md) and [RELEASING.md](RELEASING.md) |
| Client acquisition and patch observation | [Sources](RePoE/docs/client/client-sources.md), [version](RePoE/docs/client/client-version.md), [drafts](RePoE/docs/client/client-source-draft.md), [lookup](RePoE/docs/client/client-index.md), [verification](RePoE/docs/client/source-rebinding.md), [capture](RePoE/docs/client/client-capture.md), [trade catalog](RePoE/docs/client/client-trade-catalog.md) |
| Native skills and gems | [Base facts](RePoE/docs/native/native_facts.md), [core skills](RePoE/docs/native/native_core_skills.md), [gem constraints](RePoE/docs/native/native_gems.md) |
| Items, actors and crafting | [Item/actor facts](RePoE/docs/native/native_items_actors.md), [item inheritance](RePoE/docs/native/native_item_inheritance.md), [player context](RePoE/docs/native/native_player_context.md), [crafting facts](RePoE/docs/native/native_crafting_facts.md), [trade catalog export](RePoE/docs/native/native_trade_catalog.md) |
| Descriptions and languages | [CSD branches](RePoE/docs/native/native_descriptions.md), [supplemental/localized tables](RePoE/docs/native/native_tables.md), [description relationships](RePoE/docs/native/description_relations.md) |
| Legacy JSON formats | [Stats](RePoE/docs/stats.md), [mods](RePoE/docs/mods.md), [items](RePoE/docs/base_items.md), [gems](RePoE/docs/gems.md), [augments](RePoE/docs/augments.md), and [other domain files](RePoE/docs/README.md#legacy-json-formats-repoeparser) |

Apart from [README.zh-CN.md](README.zh-CN.md), the documentation is in English.

## Upstream and credits

The repository starts at the retained upstream fork snapshot. See [history and clone size](RePoE/docs/history.md) for the one-time history cut, commit mapping and existing-checkout migration.

This fork derives from [repoe-fork/RePoE](https://github.com/repoe-fork/RePoE) and [brather1ng/RePoE](https://github.com/brather1ng/RePoE), originally developed for PoESkillTree. Client parsing uses [PyPoE](https://github.com/Project-Path-of-Exile-Wiki/PyPoE) and the [poe-tool-dev DAT schema](https://github.com/poe-tool-dev/dat-schema).

Code licensing is recorded in [LICENSE.md](LICENSE.md); schema attribution is in [schema/](schema/README.md). Path of Exile game data belongs to Grinding Gear Games. Published source and generated data retain their respective upstream rights.
