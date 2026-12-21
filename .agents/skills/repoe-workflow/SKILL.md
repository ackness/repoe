---
name: repoe-workflow
description: Develop, validate, extract, or cross-repo test Path of Exile 2 client facts (`facts/*`), visual WebP atlases (`art/*`), and China-realm text (`china-text/*`) in `ackness/repoe`. Use when modifying RePoE exporters/schemas/release pipelines, running local extractions for downstream PoBR/locale testing, or preparing a RePoE PR or release.
---

# RePoE Workflow

Authoritative rules live in [AGENTS.md](../../../AGENTS.md), release steps in
[RELEASING.md](../../../RELEASING.md), and format contracts in
[RePoE/docs/README.md](../../../RePoE/docs/README.md). Do not duplicate schema
definitions or command implementations here; run `mise tasks` for the live list.

## 1. Confirm ownership before editing

- **Keep in `ackness/repoe`**: client acquisition (`RePoE/client/`), DAT/PSG/CSD/`.it`
  decoding & native facts (`RePoE/native/`), `facts/*` / `art/*` / `china-text/*`
  packaging (`RePoE/release/`), `schema/` updates, and standalone `trade2`
  catalog snapshots (`RePoE/trade_snapshot.py`).
- **Route elsewhere**: translations and `locale/*` -> `ackness/poe2-zh-cn-stats`;
  evergreen domain rules, `pobr-pack` runtime projection, calculation engine,
  CLI/WASM, and Web -> `ackness/pobr`.

## 2. Environment & offline verification

Run all commands from the repository root via `mise`:

```sh
mise trust && mise install --locked && mise run setup
mise run check          # schema:check, Ruff lint/format, architecture & doc tests, offline unittest, CLI check
mise run test           # offline unit tests only
mise run lint           # Ruff check + format check only
```

Done condition before committing:
- `mise run check` exits 0 with zero modified frozen entries (`schema/SHA256SUMS`,
  historical `sources/sources.lock.json` acceptances, frozen capture requests).
- If `RePoE/schema/*.json` changed, run `mise run models:generate -- <paths>` first.
- If `RePoE/release/` changed, run an offline or rehearsal extraction dry run
  (`facts:extract`, `facts:publish -- --dry-run`, or `art:extract`) and state any
  unrun live CDN / Windows capture steps explicitly.

## 3. Local cross-repo integration (no publish permissions needed)

External contributors verify downstream consumers using local `.cache/` archives:

1. Extract a rehearsal archive under `.cache/` (gitignored):
   ```sh
   mise run facts:extract -- --patch latest --rehearsal
   # Optional visual atlases from that facts archive:
   mise run art:extract -- --patch <patch> --facts .cache/release/facts-<patch>/repoe-facts-<patch>.zip
   ```
2. Pass the local ZIP to sibling checkouts:
   - In `poe2-zh-cn-stats`: `mise run locale:publish -- --facts /path/to/repoe-facts.zip --pobr-repo /path/to/pobr` (dry run under `.cache/`).
   - In `pobr`: verify `pobr-pack` / `patch:sync` against local archives (see PoBR's [cross-repo guide](https://github.com/ackness/pobr/blob/master/docs/cross-repo-guide.md)).
3. Open separate, cross-linked PRs: land `ackness/repoe` first -> maintainer
   publishes `facts/<patch>-<n>` (or `art/<patch>-<n>`) -> land `poe2-zh-cn-stats`
   and `pobr` follow-ups.

## 4. Fork & release hygiene

- Always pass `-R ackness/repoe` to `gh` commands (this repo is a GitHub fork).
- Treat external downloads/archives as untrusted: use a fresh empty temp dir and
  `python -I`, and never commit or publish raw client files or credentials.
- Never move or delete `facts/*`, `art/*`, `china-text/*`, `inputs/*`, `game/*`,
  or `handoff/*` tags; fix forward with `<n+1>`.
- Merge PRs into `master` with merge commits (`type(scope): imperative lowercase`).
