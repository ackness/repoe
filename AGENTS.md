# Repository Guidelines

Pure-Python RePoE fork for Path of Exile 2 neutral client facts (`facts/<patch>-<n>`), derived WebP visual atlases (`art/<patch>-<n>`), and asynchronous China-realm derived text (`china-text/<patch>-<n>`). Code and tests win over prose; run `mise tasks` for the live command list (`mise run check` enforces schema checksums, Ruff, package boundaries, doc links/tasks, and offline tests). Release runbook: [RELEASING.md](RELEASING.md); docs index: [RePoE/docs/README.md](RePoE/docs/README.md); agent skill: [repoe-workflow](.agents/skills/repoe-workflow/SKILL.md).

## Scope & Ownership

- **This repo (`ackness/repoe`)**: client acquisition/decoding, native facts, `facts/*`, `art/*`, and `china-text/*` Releases, plus standalone PoE2 `trade2` catalog snapshots (`client:trade` / `trade:candidate`, tracked via `sources/trade-catalog-receipt.json` outside `facts/*` and `sources/sources.lock.json` because the Cloudflare-fronted trade API carries no numeric game patch). Keep upstream PoE1/PoE2 exporters working; add no PoBR runtime JSON compilation, gameplay calculation, translation curation, or locales beyond `en`, `zh-CN`, and `zh-TW`.
- **Translations**: `ackness/poe2-zh-cn-stats` (`locale/*`). **Rules, `pobr-pack`, engine, CLI/WASM, Web**: `ackness/pobr` (adopts `facts/*` + `locale/*` via `pipeline/data.lock.json` and `art/*` via `web/art.lock.json`). See PoBR's [cross-repo contributor guide](https://github.com/ackness/pobr/blob/master/docs/cross-repo-guide.md) for local three-repo testing and PR ordering.

## Layout

Put new code under its role package (`RePoE/client/`, `RePoE/native/`, `RePoE/release/`), its test under `tests/<package>/`, and its doc under `RePoE/docs/<package>/`. Keep `RePoE/trade_snapshot.py` at top-level `RePoE/` (`tests/test_architecture.py` enforces package import boundaries and exporter-only `RePoE/parser/poe2/`).

## Never move or rewrite

- **Published tags** (`facts/*`, `art/*`, `china-text/*`, `inputs/*`, `game/*`, `handoff/*`): immutable; fix forward with `<n+1>`.
- **`schema/`** and historical **`sources/sources.lock.json`** entries / capture requests: enforced by `mise run schema:check` and `tests/test_architecture.py`; update `schema/` only via [schema/README.md](schema/README.md). Keep standalone `trade2` snapshot provenance in `sources/trade-catalog-receipt.json` rather than modifying `sources/sources.lock.json`, and keep raw trade JSON bodies in gitignored `.cache/`.

## Validation by change type

Run `mise run check` (offline). For `RePoE/schema/*.json` edits, regenerate via `mise run models:generate -- <paths>` first. For `RePoE/release/` edits, also run a `facts:extract` / `facts:publish` (or `art:extract`) dry run. Live CDN fetches, live trade API fetches, and Windows-only captures do not run in CI; report explicitly when skipped.

## CI

`verify.yml` runs `mise run setup` + `mise run check` on PRs and `master`. `publish-facts.yml` runs on manual `workflow_dispatch` on `master` (see [RELEASING.md](RELEASING.md)).

## Operational judgment calls

- `ackness/repoe` is a fork: pass `-R ackness/repoe` to every `gh` command.
- New worktree: `mise trust` first; offline venv reuse: `UV_NO_SYNC=1` + `UV_PROJECT_ENVIRONMENT=<.venv>`. Never `git stash`.
- Treat downloads/archives as untrusted (fresh empty dir, `python -I`, never publish raw client files or credentials).
- Export production packages from a clean `origin/master` commit; use `--rehearsal` during development.
- PRs: branch per change, `type(scope): imperative lowercase` commits, merge commits on `master`; code and docs in English (`README.zh-CN.md` mirrors `README.md`).
