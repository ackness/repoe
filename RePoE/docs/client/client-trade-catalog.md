# Fixed PoE2 trade catalog snapshot acquisition

Implementation: `RePoE/client/trade_catalog.py` (`mise run client:trade`).

`client:trade` captures and verifies fixed read-only snapshots of the official
international PoE2 trade API endpoints:

- `https://www.pathofexile.com/api/trade2/data/items`
- `https://www.pathofexile.com/api/trade2/data/stats`

It uses only the Python standard library plus `RePoE.client.source_io` and
`RePoE.client.limits`, and runs under isolated mode (`python -I -B`). Offline
commands (`import-raw` and `verify`) never import `urllib.request`.

## Separation from `facts/<patch>-<n>`

Official trade API responses are a **separate source category** from client CDN
bundles:

- Trade endpoints do not carry a numeric `game_patch`. HTTP `Last-Modified` is
  not a game patch and can move independently of client patch releases.
- `facts/<patch>-<n>` archives are deterministic client-patch bundles extracted
  unattended by `publish-facts.yml`. Live web API calls against Cloudflare-fronted
  endpoints do not belong in `facts:extract` or `facts:publish`.
- Raw downloaded JSON payloads stay in gitignored `.cache/` directories; only
  the lightweight provenance receipt (`sources/trade-catalog-receipt.json`) is
  tracked in Git without modifying `sources/sources.lock.json`.

## Request policy and fail-closed safety

```sh
# Live fetch (1 read-only GET per endpoint, spaced by 5 seconds by default):
mise run client:trade -- fetch --out .cache/trade-snapshots/<id>

# Seal an existing raw download directory offline:
mise run client:trade -- import-raw --raw-dir .cache/trade-raw/<id> --out .cache/trade-snapshots/<id>

# Verify a sealed snapshot offline against a pinned receipt SHA-256:
mise run client:trade -- verify --snapshot .cache/trade-snapshots/<id> \
  --expected-receipt-sha256 <64-hex>
```

Safety invariants enforced by `fetch`:

- **Generic client identity**: default User-Agent is `repoe-facts-snapshot/1.0`;
  values containing `@` or control characters are rejected so no email or
  personal information is sent.
- **No session state**: no cookies, no credentials, no redirects (`3xx` fails
  immediately) and zero automatic retries.
- **Request spacing**: `items` is fetched first, followed by an explicit wait
  (`--interval`, default `5.0` seconds, allowed range `1..60`), then `stats`.
- **Fail-closed on blocks**: HTTP `403`, `429`, any non-`200` status, redirects,
  `cf-mitigated` headers, non-JSON content types or HTML/Cloudflare challenge
  markers abort immediately without retrying or requesting the second endpoint,
  and without writing `receipt.json`.
- **Bounded bodies**: each response (and any `Content-Encoding: gzip`
  decompression) is capped at `MAX_TRADE_BODY_BYTES` (16 MiB).

## Output layout and receipt

The output directory must be absent, symlink-free and separate from repository
code, `data/`, `schema/` and `sources/`. A completed snapshot contains exactly:

| Path | Contents |
| --- | --- |
| `raw/items.json` | Unmodified bytes from `/api/trade2/data/items` |
| `raw/stats.json` | Unmodified bytes from `/api/trade2/data/stats` |
| `SHA256SUMS` | GNU `sha256sum` lines pinning `raw/items.json` and `raw/stats.json` |
| `receipt.json` | Completion marker (`repoe-trade-catalog-snapshot/v1`), written last |

`receipt.json` records `schema`, `status` (`unreviewed-trade-snapshot`),
`production_ready: false`, `game: "poe2"`, `game_patch: null`,
`realm: "international"`, `language: "English"`, `captured_at_utc`,
`request_policy`, per-endpoint `url`, `started_at_utc`, `fetched_at_utc`,
`status`, `bytes`, `sha256` and allowlisted response headers, plus producer
file hashes. No local machine paths are recorded.

For offline validation and deterministic projection into unique base-type
mappings and stat catalog metrics, see
[native trade catalog export](../native/native_trade_catalog.md).

## Focused offline validation

```sh
mise exec -- uv run --locked --offline python -B -m unittest tests.client.test_trade_catalog -v
```
