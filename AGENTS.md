# Repository guidelines

Rules for people and agent tools changing this repository. Release procedure:
[RELEASING.md](RELEASING.md); documentation index:
[RePoE/docs/README.md](RePoE/docs/README.md). Where this page and the code or
its regression tests disagree, the code and tests win; fix this page.

## Scope

This fork of RePoE is pure Python. It acquires and decodes Path of Exile 2
client resources and publishes neutral fact packages (`facts/<patch>-<n>`) plus
asynchronous China-realm derived text (`china-text/<patch>-<n>`). It keeps the
upstream PoE1/PoE2 exporters working and adds nothing beyond raw client fact
extraction: no PoBR runtime JSON compilation, no gameplay calculation, no
translation curation. Of the client languages only English, Simplified Chinese
(`zh-CN`) and Traditional Chinese (`zh-TW`) matter; do not add work for other
locales.

## Which repository owns a change

RePoE is the neutral facts producer in a three-repository split:

| Repository | Owns |
| --- | --- |
| `ackness/repoe` (here) | Client acquisition and decoding, native facts, `facts/<patch>-<n>` and `china-text/<patch>-<n>` Releases |
| [`ackness/poe2-zh-cn-stats`](https://github.com/ackness/poe2-zh-cn-stats) | Term templates, translations and `locale/<patch>-<n>` Releases |
| [`ackness/pobr`](https://github.com/ackness/pobr) | Evergreen domain rules, `pobr-pack` compiler, calculation engine, CLI/WASM and Web app |

## Layout

The fork's code is grouped into three Python packages by role.

| Path | Origin | Contents |
| --- | --- | --- |
| `RePoE/parser/`, `RePoE/run_parser.py` | upstream | The `repoe` CLI and its PoE1/PoE2 exporters (`parser/poe2/` imports every module in it as an exporter) |
| `RePoE/poe/`, `RePoE/schema/`, `RePoE/model/` | upstream | PyPoE file extensions, the legacy JSON schemas and their generated models |
| `RePoE/docs/*.md` (top level) | upstream | Legacy JSON formats |
| `RePoE/client/` | fork | Patch observation, fixed-source acquisition, drafts, index lookup, capture and export receipts |
| `RePoE/native/` | fork | Exporters that decode pinned raw resources into neutral facts, tables, CSD branches, `.it` inheritance and crafting facts |
| `RePoE/release/` | fork | Single-archive `facts:extract`, `facts:publish`, `china-text:publish`, deterministic ZIP packaging and Git/GitHub publication |
| `RePoE/trade_snapshot.py` | fork | Offline trade-text snapshot reader for `stat_translations` |
| `schema/`, `sources/` | fork | The pinned dat-schema; the raw-material source ledger |
| `tests/` | both | `tests/<package>/test_<module>.py` for `client/`, `native/`, `release/`, `parser/` |

Put new code in the package of its role, its test under `tests/<package>/` and
its document under `RePoE/docs/<package>/`. The one exception is
`trade_snapshot.py`: upstream `parser/poe2/stat_translations.py` and
`run_parser.py` import it, and inside `parser/poe2/` it would be loaded as an
exporter (pulling in PyPoE), so it stays at the top of `RePoE/`.

## Never move or rewrite

These bytes or tags are pinned by published packages, receipts or consumers.
Changing or deleting them breaks historical reproducibility.

| What | Why |
| --- | --- |
| Published tags (`facts/*`, `china-text/*`, `inputs/*`, `game/*`, `handoff/*`) | Immutable Release and provenance anchors. Never move or delete a tag; fix mistakes with a new sequence `<n+1>` |
| `schema/` | `SHA256SUMS` and the native exporters pin `poe2.json`; update it only by the procedure in [schema/README.md](schema/README.md) |
| `sources/sources.lock.json` existing entries | Raw-material provenance ledger; append new entries rather than rewriting historical acceptances |

Native candidate manifests carry `"producer_receipt": "repoe-export-receipt/v1"`,
and each exporter writes `<out>.export-receipt.json` beside its output directory
with the producing commit, dirty state and rehearsal flag. `facts:publish` and
`china-text:publish` refuse rehearsal, dirty or off-`origin/master` receipts.

## Commands

Run everything through mise from the repository root (`mise run <task>`, or
`mise exec -- <command>`). See [RELEASING.md](RELEASING.md#a-new-game-patch)
for the patch release runbook.

```sh
mise run setup                                      # uv sync --locked into .venv (needs network once)
mise run check                                      # schema:check, lint, test, uv lock --check, repoe --help
mise run test                                       # offline Python regression tests (including docs link check)
mise run lint                                       # ruff check and ruff format --check
mise run schema:check                               # verify schema/SHA256SUMS
mise run client:version                             # observe the official PoE2 patch endpoint
mise run facts:extract -- --patch latest            # extract live CDN patch into .cache/release/facts-<patch>/
mise run facts:publish -- --patch latest            # dry run: extract, verify, stage and print publish plan
mise run facts:publish -- --patch latest --yes      # tag facts/<patch>-<n> on master and create GitHub Release
mise run china-text:publish -- --patch X --dir DIR  # dry run for china-text/<patch>-<n> (--yes publishes)
```

In a newly created worktree, run `mise trust` first. When reusing an existing
`.venv` offline, set `UV_NO_SYNC=1` and `UV_PROJECT_ENVIRONMENT=<path-to-.venv>`.

## Rules for changes

- `ackness/repoe` is a fork, so pass `-R ackness/repoe` to every `gh` command.
- Keep `client/` (acquisition), `native/` (decoding) and `release/` (packaging
  and publication) separated.
- Treat downloaded files and external archives as untrusted data: unpack into a
  fresh empty directory, never run interpreters from inside it, and run Python
  with `-I` when inspecting untrusted files.
- Never publish raw client files, private captures, local paths or credentials.
  `china-text:publish` strictly allowlists derived text and receipts only.
- Export from a clean checkout of a commit on `origin/master`. While developing,
  pass `--rehearsal` for an export that `facts:publish` refuses.
- Never move or delete a published tag; fix mistakes with a new sequence number.

## Validation by change type

| Change | Run |
| --- | --- |
| Documentation only | `mise run test` (runs `tests/test_docs.py` for relative links, anchors and indexes) |
| Python in `RePoE/client/`, `RePoE/native/`, `RePoE/parser/`, `RePoE/release/` | `mise run check`; for release changes also run a `facts:extract` + `facts:publish` dry run |
| `schema/` | `mise run schema:check`, then the procedure in [schema/README.md](schema/README.md) |
| `RePoE/schema/*.json` | `mise run models:generate -- <paths>`, then `mise run check` |
| `mise.toml`, `.github/workflows/` | `mise run check` |

Say what you ran and what you did not; never present a review as a passing
test. Live CDN or Windows-only capture steps are not run by CI; state when they
were skipped.

## CI

| Workflow | Trigger | Runs |
| --- | --- | --- |
| `verify.yml` | Every PR and push to `master` | `mise run setup`, `mise run check` |
| `publish-facts.yml` | Manual `workflow_dispatch` on `master` | `mise run setup`, `mise run facts:publish` (`facts/<patch>-<n>`, zero PRs for routine patches) |

## Commits and pull requests

- One branch and worktree per change. Never `git stash`: worktrees share it.
- Subjects `type(scope): imperative lowercase summary` (`fix(release): …`,
  `docs: …`, `refactor(native): …`); the body says why.
- PRs state the problem, the result, what was run and what was not.
- Merge with a merge commit once the branch is up to date with `master` and CI
  passed on its head. Releases and tags are published from `master` only
  ([RELEASING.md](RELEASING.md)).
- Code, comments and documentation are in English; `README.zh-CN.md` mirrors
  `README.md` in Simplified Chinese, with the language switcher under both
  titles.
