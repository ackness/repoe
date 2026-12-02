# Contributing to RePoE

This fork is pure Python: it extracts Path of Exile 2 client facts and publishes
neutral fact packages (`facts/<patch>-<n>`) and asynchronous China-realm text
(`china-text/<patch>-<n>`) consumed by [PoBR](https://github.com/ackness/pobr)
and [poe2-zh-cn-stats](https://github.com/ackness/poe2-zh-cn-stats). Repository
rules live in [AGENTS.md](AGENTS.md); releases live in [RELEASING.md](RELEASING.md).

## Which repository owns the fix

| Problem | Repository |
| --- | --- |
| Client acquisition, DAT/PSG/CSD/`.it` decoding, schema updates or `facts`/`china-text` packaging | `ackness/repoe` (here) |
| Chinese game text: affix and stat wording, item and skill names | [ackness/poe2-zh-cn-stats](https://github.com/ackness/poe2-zh-cn-stats) |
| Evergreen domain rules, `pobr-pack` compiler, calculations, build import and Web app | [ackness/pobr](https://github.com/ackness/pobr) |

A fix here reaches downstream consumers when a new `facts/<patch>-<n>` (or
`china-text/<patch>-<n>`) Release is published from `master`.

## A pull request

- Set up with `mise trust && mise install --locked`,
  `mise bootstrap --only packages` and `mise run setup`.
- Keep it to one problem. Put code in the package of its role (`RePoE/client/`,
  `RePoE/native/`, `RePoE/release/`).
- Do not modify pinned bytes (`schema/` outside its update procedure, existing
  `sources/sources.lock.json` acceptances, or published tags); see
  [AGENTS.md](AGENTS.md#never-move-or-rewrite).
- Run the checks for your change ([validation by change type](AGENTS.md#validation-by-change-type)),
  at least `mise run check`, and state in the PR what you ran.
- Commit subjects look like `fix(native): keep the row order`; the body says
  why. Pull requests are merged with a merge commit.
