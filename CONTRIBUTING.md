# Contributing to RePoE

This fork is pure Python: it extracts Path of Exile 2 client facts (`facts/<patch>-<n>`),
derived WebP visual atlases (`art/<patch>-<n>`), and asynchronous China-realm text
(`china-text/<patch>-<n>`) consumed by [PoBR](https://github.com/ackness/pobr)
and [poe2-zh-cn-stats](https://github.com/ackness/poe2-zh-cn-stats). Repository
rules live in [AGENTS.md](AGENTS.md); releases live in [RELEASING.md](RELEASING.md);
agent contributors can also use the [repoe-workflow skill](.agents/skills/repoe-workflow/SKILL.md).

## Which repository owns the fix

| Problem | Repository |
| --- | --- |
| Client acquisition, DAT/PSG/CSD/`.it` decoding, schema updates, `facts` / `art` / `china-text` packaging | `ackness/repoe` (here) |
| Chinese game text: affix and stat wording, item and skill names (`locale/*`) | [ackness/poe2-zh-cn-stats](https://github.com/ackness/poe2-zh-cn-stats) |
| Evergreen domain rules, `pobr-pack` compiler, calculations, build import, and Web app | [ackness/pobr](https://github.com/ackness/pobr) |

A fix here reaches downstream consumers when a maintainer publishes a new
`facts/<patch>-<n>`, `art/<patch>-<n>`, or `china-text/<patch>-<n>` Release
from `master`.

## Cross-repository changes (external contributors)

You do **not** need push or release permissions in any repository to develop and
verify an end-to-end change across all three repos:

1. Extract a local facts archive under `.cache/` (never commit `.cache/`):
   ```sh
   mise run facts:extract -- --patch latest --rehearsal
   ```
   For visual atlas changes, also run `mise run art:extract -- --patch <patch> --facts <path/to/repoe-facts.zip>`.
2. Test downstream locally against your local ZIP:
   - In a sibling `poe2-zh-cn-stats` checkout: `mise run locale:publish -- --facts /path/to/repoe-facts.zip --pobr-repo /path/to/pobr` (dry run under `.cache/`).
   - In a sibling `pobr` checkout: compile and verify with `tools/pobr-pack` against your local `facts` / `locale` ZIPs (see PoBR's [cross-repo contributor guide](https://github.com/ackness/pobr/blob/master/docs/cross-repo-guide.md)).
3. Open separate PRs in dependency order and cross-link them:
   - **PR 1 (`ackness/repoe`)** merges first → maintainer publishes `facts/<patch>-<n>` (or `art/<patch>-<n>`).
   - **PR 2 (`ackness/poe2-zh-cn-stats`)** merges if locale changes are needed → maintainer publishes `locale/<patch>-<m>`.
   - **PR 3 (`ackness/pobr`)** lands consumer changes (and maintainers adopt the new Releases in `pipeline/data.lock.json` / `web/art.lock.json`).

## A pull request

- Set up with `mise trust && mise install --locked`,
  `mise bootstrap --only packages` and `mise run setup`.
- Keep it to one problem. Put code in the package of its role (`RePoE/client/`,
  `RePoE/native/`, `RePoE/release/`).
- Do not modify pinned bytes (`schema/` outside its update procedure, existing
  `sources/sources.lock.json` acceptances, or published tags); see
  [AGENTS.md](AGENTS.md#never-move-or-rewrite).
- Run the checks for your change ([validation by change type](AGENTS.md#validation-by-change-type)),
  at least `mise run check`, and state in the PR what you ran (and any live CDN
  or Windows capture steps left unrun).
- Commit subjects look like `fix(native): keep the row order`; the body says
  why. Pull requests are merged with a merge commit.
