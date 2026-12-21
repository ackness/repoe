# Releasing PoE2 facts

Routine PoE2 patch releases require **zero pull requests** in `ackness/repoe`.
One command (or one click on the `Publish PoE2 facts` GitHub Actions workflow)
fetches the live patch from GGG's CDN, decodes and validates all neutral facts,
packages them deterministically and publishes `facts/<patch>-<n>`.

Details of the archive layout and dynamic resource closures live in
[RePoE/docs/release/facts-pipeline.md](RePoE/docs/release/facts-pipeline.md).

## A new game patch

### Option A: GitHub Actions (recommended, 0 PRs)

Trigger `.github/workflows/publish-facts.yml` (`Publish PoE2 facts`) on `master`:

- `patch`: leave as `latest` (queries `patch.pathofexile2.com:13060`) or enter
  an explicit numeric patch such as `1.0.0.4.3`.
- `dry_run`: set `true` to extract, validate and inspect the release summary
  without tagging or publishing.
- `new_sequence`: leave `false` normally; set `true` only if GGG silently
  changed CDN bytes under the same patch number on the same `master` commit.
- Downstream dispatch: after a formal (non-`dry_run`) publish succeeds, the
  workflow runs `mise run facts:dispatch` to re-verify the published Release
  and `SHA256SUMS` on GitHub, ensure no newer `facts/<patch>-<k>` exists, and
  send `repository_dispatch` (`repoe-facts-published`) to
  `ackness/poe2-zh-cn-stats` using the optional repository secret
  `LOCALE_DISPATCH_TOKEN` (minimum scope: `ackness/poe2-zh-cn-stats`
  `contents: write`). When the secret is unset, dispatch is skipped cleanly
  without failing the published Release.

### Option B: Local CLI on a clean `master` checkout

```sh
# 1. Dry run (extracts, validates, stages and prints commands without tagging)
mise run facts:publish -- --patch latest

# 2. Publish (creates annotated tag facts/<patch>-<n>, pushes it, creates Release)
mise run facts:publish -- --patch latest --yes
```

Other extraction backends supported by both `facts:extract` and `facts:publish`:

- `--client-ggpk /path/to/PoE2 --patch 1.0.0.4.3` — read from a local game
  install directory or `Content.ggpk` instead of the CDN.
- `--from-inputs inputs/0.5.5.8-1 --patch 0.5.5.8` — reassemble a historical
  `inputs/<patch>-<n>` GitHub Release (or local directory) into the unified
  neutral `repoe-facts-<patch>.zip` archive.

For local inspection, `facts:publish -- --from-extract DIR --dry-run` reads a
completed extraction. Use `--from-stage DIR` to check a prior publish stage.
Both previews verify the ZIP and its receipts and print the release plan. A
local `--from-inputs` directory also supports preview. For publication, supply
the CDN, local client, or exact historical Release tag so the command can
repeat acquisition and validation. A valid rehearsal prints any publication
blockers and exits successfully. Invalid packages fail the preview.

When a major game update changes DAT table layouts (so `facts:extract` fails
schema/row-width validation), update `schema/poe2.json` via
[schema/README.md](schema/README.md) in a normal PR first, merge to `master`,
and then run `facts:publish`.

## Publish

Each `facts/<patch>-<n>` GitHub Release contains two assets:

- `repoe-facts-<patch>.zip` — deterministic archive with a root `manifest.json`
  (`repoe-release-input/v1`) pinning `facts/`, `crafting/`, `base-items/supplement/`,
  `characters/metadata/`, `minions/supplement/`, `spectres/supplement/`,
  `passive-tree/{supplement,tree-descriptions,tree-reference}/`,
  `stat-descriptions/{supplement,item-descriptions}/`, `display-tables/{default,traditional-chinese}/`
  and each exporter's sibling `.export-receipt.json`.
- `SHA256SUMS` — GNU `sha256sum` pin of `repoe-facts-<patch>.zip`.

Safety invariants enforced by `facts:publish`:

- Without `--yes`, nothing is tagged, pushed or released.
- `--yes` requires a clean tree on `origin/master`, authenticated `gh`, and
  clean non-rehearsal export receipts whose commits are on `origin/master`.
- Sequence numbers `<n>` are per-patch (`facts/<patch>-1`, `facts/<patch>-2`,
  ...), so one `master` commit can publish multiple game patches without new PRs.
- Existing tags are never moved or deleted. If a publish is interrupted after
  tagging or pushing, rerunning `facts:publish --yes` on the same commit resumes
  at the next unfinished step. If the Release is already published with
  identical assets, the command exits 0 cleanly.

Standalone PoE2 `trade2` catalog snapshots (`mise run client:trade` /
`mise run trade:candidate`, tracked in `sources/trade-catalog-receipt.json`)
are **not** included in `facts/<patch>-<n>` Releases or
`sources/sources.lock.json`, because the official Cloudflare-fronted trade API
carries no numeric `game_patch`
([client-trade-catalog.md](RePoE/docs/client/client-trade-catalog.md),
[native_trade_catalog.md](RePoE/docs/native/native_trade_catalog.md)).

## Visual art atlases (`art/<patch>-<n>`)

Frontend-ready WebP sprite atlases for equipment, uniques, jewels, passive tree,
active skills, gems, and PoE2 UI frames are built separately from
`repoe-facts-<patch>.zip` so fact packages stay compact and contain no binary
artwork ([art-pipeline.md](RePoE/docs/release/art-pipeline.md)).

1. Extract the derived WebP archive from a matching `repoe-facts-<patch>.zip`
   and CDN (or `--client-ggpk`):

   ```sh
   mise run art:extract -- --patch 1.0.0.5.3 --facts .cache/release/facts-1.0.0.5.3/repoe-facts-1.0.0.5.3.zip
   ```

   This writes `repoe-art-<patch>.zip` (`repoe-art-manifest/v1`), `SHA256SUMS`,
   and `art-summary.json` under `.cache/` with no raw client files.
2. On a clean `origin/master` commit, maintainers tag `art/<patch>-<n>`
   (immutable; increment `<n>` on rebuilds) and publish `repoe-art-<patch>.zip`
   plus `SHA256SUMS` as a GitHub Release (`gh -R ackness/repoe release create`).
3. PoBR pins the archive tag, byte length, and SHA-256 in `web/art.lock.json`
   and fetches/verifies it with `mise run art:prepare` (in `ackness/pobr`).

## China client capture input

Simplified Chinese (`zh-CN`) official display text comes from an owner-run
local China client capture and is published **asynchronously** under
`china-text/<patch>-<n>`. Publishing international facts can proceed before
a China capture is available. The translation repository owns selection of
an earlier compatible China text release.

1. Run `capture-sc.ps1` locally on the Windows machine with the China client and
   verify/extract the capture with `mise run client:capture`
   ([client-capture.md](RePoE/docs/client/client-capture.md)).
2. Export only the three allowlisted derived candidates (`stat-descriptions/china`,
   `display-tables/default`, `display-tables/simplified-chinese`) plus
   `capture/{capture-receipt.json,request.json,SHA256SUMS}` into a clean
   directory containing **no raw client files**.
3. Dry-run and publish on a clean `master` checkout:

```sh
mise run china-text:publish -- --patch 1.0.0.4.3 --dir .cache/china-text-1.0.0.4.3
mise run china-text:publish -- --patch 1.0.0.4.3 --dir .cache/china-text-1.0.0.4.3 --yes
```

`china-text:publish` runs `RePoE.release.inputs.validate_china_text` and refuses
any unexpected, missing or raw file before packaging
`repoe-china-text-<patch>.zip` + `SHA256SUMS`.

## Historical tags

Previously published `game/*`, `inputs/*` and `handoff/*` tags and Releases
remain immutable in `ackness/repoe` for historical reproducibility; never move
or delete them ([AGENTS.md](AGENTS.md#never-move-or-rewrite)).
