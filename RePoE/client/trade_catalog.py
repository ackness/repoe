"""Fixed-input acquisition and offline verification for official PoE2 trade2 API catalogs.

Fetches read-only GET snapshots of ``/api/trade2/data/items`` and
``/api/trade2/data/stats`` with a generic User-Agent, no cookies or credentials,
no redirects, no retries, explicit request spacing, and immediate fail-closed
stop on HTTP 403/429 or Cloudflare challenge responses.

Standard library and sibling ``source_io``/``limits`` only; no JSON schema
projection or gameplay interpretation happens here.
"""

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
import ipaddress
import json
import math
from pathlib import Path
import re
import stat
import sys
import time
from urllib.parse import urlsplit
import zlib

from . import limits, source_io

PACKAGE = Path(__file__).absolute().parent
ROOT = PACKAGE.parents[1]
SOURCE_IO = Path(source_io.__file__).absolute()
LIMITS = Path(limits.__file__).absolute()

SCHEMA = "repoe-trade-catalog-snapshot/v1"
STATUS = "unreviewed-trade-snapshot"
DEFAULT_USER_AGENT = "repoe-facts-snapshot/1.0"
DEFAULT_INTERVAL_SECONDS = 5.0
MIN_INTERVAL_SECONDS = 1.0
MAX_INTERVAL_SECONDS = 60.0
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_TIMEOUT_SECONDS = 60.0
MAX_BODY_BYTES = limits.MAX_TRADE_BODY_BYTES
MAX_RECEIPT_BYTES = limits.MAX_TRADE_RECEIPT_BYTES

OFFICIAL_BASE_URL = "https://www.pathofexile.com"
ENDPOINT_PATHS = (
    ("items", "/api/trade2/data/items"),
    ("stats", "/api/trade2/data/stats"),
)
OFFICIAL_URLS = {key: OFFICIAL_BASE_URL + path for key, path in ENDPOINT_PATHS}
RAW_FILES = {key: f"raw/{key}.json" for key, _ in ENDPOINT_PATHS}
RECEIPT_NAME = "receipt.json"
CHECKSUMS_NAME = "SHA256SUMS"

SAFE_RESPONSE_HEADERS = (
    "cache-control",
    "cf-mitigated",
    "cf-ray",
    "content-encoding",
    "content-length",
    "content-type",
    "date",
    "etag",
    "last-modified",
    "retry-after",
    "server",
)

CHALLENGE_MARKERS = (
    b"just a moment",
    b"cf-browser-verification",
    b"challenge-platform",
    b"cloudflare",
    b"<!doctype html",
    b"<html",
)

ISO_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")
SCOPE = (
    "Fixed official PoE2 international trade API response snapshot only. "
    "HTTP Last-Modified is not a game patch; does not certify client build, "
    "realm parity, gameplay semantics or redistribution rights."
)


class TradeFetchBlockedError(ValueError):
    """Raised immediately on HTTP 403/429, non-200 status, redirects, or Cloudflare challenges."""

    def __init__(self, message, *, url, status=None, headers=None, preview=""):
        super().__init__(message)
        self.url = url
        self.status = status
        self.headers = dict(headers or {})
        self.preview = preview


@dataclass(frozen=True)
class VerifiedSnapshot:
    directory: Path
    receipt_raw: bytes
    receipt: dict
    raw: dict[str, bytes]


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _utc_now():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _valid_utc(value, label):
    _require(isinstance(value, str) and ISO_UTC.fullmatch(value) is not None, f"Invalid UTC timestamp for {label}")
    return value


def _validate_user_agent(user_agent):
    _require(
        isinstance(user_agent, str)
        and 1 <= len(user_agent) <= 128
        and all(32 <= ord(ch) < 127 for ch in user_agent)
        and "@" not in user_agent
        and user_agent.strip() == user_agent,
        "User-Agent must be a generic printable ASCII client name without email or control characters",
    )
    return user_agent


def _validate_number(value, low, high, label):
    _require(
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and low <= value <= high,
        f"{label} must be between {low} and {high}",
    )
    return float(value)


def _is_loopback_base(base_url):
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        return False
    if parsed.hostname is None or parsed.port is None:
        return False
    try:
        return ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def _endpoint_urls(base_url=None):
    if base_url is None:
        return dict(OFFICIAL_URLS)
    _require(
        isinstance(base_url, str) and _is_loopback_base(base_url),
        "Endpoint override is restricted to explicit loopback http://127.0.0.1:<port> or http://[::1]:<port> URLs",
    )
    return {key: base_url + path for key, path in ENDPOINT_PATHS}


def _valid_endpoint_url(key, url, *, allow_loopback=False):
    if url == OFFICIAL_URLS[key]:
        return url
    if allow_loopback and isinstance(url, str):
        suffix = dict(ENDPOINT_PATHS)[key]
        if url.endswith(suffix) and _is_loopback_base(url.removesuffix(suffix)):
            return url
    raise ValueError(f"Unexpected endpoint URL for {key}: {url!r}")


def _safe_headers(headers):
    if headers is None:
        return {}
    selected = {}
    for name in SAFE_RESPONSE_HEADERS:
        value = headers.get(name)
        if value is not None:
            _require(isinstance(value, str) and len(value) <= 1024, f"Invalid header value for {name}")
            selected[name] = value
    return selected


def _producer_pins():
    return {
        path.relative_to(ROOT).as_posix(): source_io.sha256(source_io.read_file(path, source_io.MIB))
        for path in (
            PACKAGE.parent / "__init__.py",
            PACKAGE / "__init__.py",
            Path(__file__).absolute(),
            SOURCE_IO,
            LIMITS,
        )
    }


def _claim_fresh_output(out, *, pins, extra_protected=()):
    output = source_io.safe_path(out)
    protected = [
        ROOT / "data",
        ROOT / "RePoE",
        ROOT / "schema",
        ROOT / "sources",
        *(ROOT / rel for rel in pins),
        *(source_io.safe_path(p) for p in extra_protected),
    ]
    for path in protected:
        if output == path or output.is_relative_to(path) or path.is_relative_to(output):
            raise ValueError(f"Snapshot output must be separate from {path}")
    output.parent.mkdir(parents=True, exist_ok=True)
    source_io.safe_path(output)
    output.mkdir()  # Exclusive claim; existing directory or symlink fails immediately.
    return output


def _read_bounded(stream, cap):
    chunks = []
    total = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > cap:
            raise ValueError(f"Response body exceeds {cap} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _decompress_gzip_bounded(raw_wire, cap):
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        body = decoder.decompress(raw_wire, cap + 1)
        if len(body) > cap:
            raise ValueError(f"Decompressed response exceeds {cap} bytes")
        tail = decoder.flush()
        if len(body) + len(tail) > cap:
            raise ValueError(f"Decompressed response exceeds {cap} bytes")
        if decoder.unconsumed_tail:
            raise ValueError(f"Decompressed response exceeds {cap} bytes")
        if not decoder.eof:
            raise ValueError("Truncated gzip response")
        return body + tail
    except zlib.error as error:
        raise ValueError(f"Malformed gzip response: {error}") from error


def _challenge_reason(headers, body_prefix):
    if headers.get("cf-mitigated"):
        return f"cf-mitigated={headers['cf-mitigated']}"
    content_type = (headers.get("content-type") or "").lower()
    lower = body_prefix.lstrip()[:512].lower()
    if "html" in content_type:
        return f"HTML content-type ({content_type})"
    for marker in CHALLENGE_MARKERS:
        if marker in lower:
            return f"challenge/HTML marker {marker.decode('ascii', errors='replace')!r}"
    if "json" not in content_type:
        return f"non-JSON content-type ({content_type!r})"
    return None


def _fetch_one(url, *, user_agent, timeout, max_bytes=MAX_BODY_BYTES):
    import urllib.error
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise urllib.error.HTTPError(req.full_url, code, f"Redirect refused ({msg})", headers, fp)

    opener = urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(
        url,
        method="GET",
        headers={
            "User-Agent": user_agent,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    started = _utc_now()
    try:
        with opener.open(request, timeout=timeout) as response:
            status = response.status
            headers = _safe_headers(response.headers)
            raw_wire = _read_bounded(response, max_bytes)
    except urllib.error.HTTPError as error:
        try:
            headers = _safe_headers(error.headers)
            preview = ""
            try:
                preview = error.read(512).decode("utf-8", errors="replace")
            except OSError:
                pass
            detail = f"HTTP {error.code} fetching {url}"
            if error.code in (403, 429) or headers.get("cf-mitigated"):
                detail = f"Blocked ({detail}); stopping immediately without retry"
            raise TradeFetchBlockedError(detail, url=url, status=error.code, headers=headers, preview=preview) from None
        finally:
            error.close()
    fetched = _utc_now()

    if status != 200:
        preview = raw_wire[:512].decode("utf-8", errors="replace")
        raise TradeFetchBlockedError(
            f"Unexpected HTTP {status} fetching {url}; stopping immediately without retry",
            url=url,
            status=status,
            headers=headers,
            preview=preview,
        )

    encoding = (headers.get("content-encoding") or "").strip().lower()
    if encoding in ("", "identity"):
        body = raw_wire
    elif encoding == "gzip":
        body = _decompress_gzip_bounded(raw_wire, max_bytes)
    else:
        raise ValueError(f"Unsupported Content-Encoding {encoding!r} for {url}")

    _require(len(body) > 0, f"Empty response body from {url}")
    reason = _challenge_reason(headers, body[:512])
    if reason is not None:
        raise TradeFetchBlockedError(
            f"Challenge or non-JSON response from {url} ({reason}); stopping immediately without retry",
            url=url,
            status=status,
            headers=headers,
            preview=body[:512].decode("utf-8", errors="replace"),
        )
    return {
        "url": url,
        "started_at_utc": started,
        "fetched_at_utc": fetched,
        "status": status,
        "bytes": len(body),
        "sha256": source_io.sha256(body),
        "headers": headers,
    }, body


def _sha256sums_bytes(endpoints):
    lines = [f"{endpoints[key]['sha256']}  {endpoints[key]['file']}\n" for key in sorted(endpoints)]
    return "".join(lines).encode("ascii")


def _write_snapshot(output, *, captured_at_utc, request_policy, endpoints, bodies, pins):
    for key, _ in ENDPOINT_PATHS:
        source_io.write_new(output / RAW_FILES[key], bodies[key])
    sums_raw = _sha256sums_bytes(endpoints)
    source_io.write_new(output / CHECKSUMS_NAME, sums_raw)

    for key, _ in ENDPOINT_PATHS:
        reread = source_io.read_file(output / RAW_FILES[key], MAX_BODY_BYTES)
        _require(reread == bodies[key], f"Written raw file changed before completion: {RAW_FILES[key]}")
    _require(_producer_pins() == pins, "Producer files changed during snapshot creation")

    receipt = {
        "schema": SCHEMA,
        "status": STATUS,
        "production_ready": False,
        "game": "poe2",
        "game_patch": None,
        "realm": "international",
        "language": "English",
        "captured_at_utc": captured_at_utc,
        "request_policy": request_policy,
        "endpoints": endpoints,
        "producer": {
            "module": "RePoE.client.trade_catalog",
            "code_sha256": pins,
            "python": sys.version,
        },
        "scope": SCOPE,
    }
    receipt_raw = source_io.encoded(receipt)
    source_io.write_new(output / RECEIPT_NAME, receipt_raw)
    return receipt_raw, receipt


def fetch_snapshot(
    out,
    *,
    user_agent=DEFAULT_USER_AGENT,
    interval=DEFAULT_INTERVAL_SECONDS,
    timeout=DEFAULT_TIMEOUT_SECONDS,
    base_url=None,
    sleep_fn=time.sleep,
):
    """Fetch ``items`` and ``stats`` once each into a fresh directory and seal with ``receipt.json``."""
    user_agent = _validate_user_agent(user_agent)
    interval = _validate_number(interval, MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS, "interval")
    timeout = _validate_number(timeout, 0.1, MAX_TIMEOUT_SECONDS, "timeout")
    urls = _endpoint_urls(base_url)
    pins = _producer_pins()
    output = _claim_fresh_output(out, pins=pins)

    captured_at = _utc_now()
    endpoints = {}
    bodies = {}
    for index, (key, _) in enumerate(ENDPOINT_PATHS):
        if index > 0:
            sleep_fn(interval)
        meta, body = _fetch_one(urls[key], user_agent=user_agent, timeout=timeout, max_bytes=MAX_BODY_BYTES)
        endpoints[key] = {"file": RAW_FILES[key], **meta}
        bodies[key] = body

    request_policy = {
        "method": "GET",
        "user_agent": user_agent,
        "interval_seconds": interval,
        "max_body_bytes": MAX_BODY_BYTES,
        "cookies": False,
        "redirects": False,
        "retries": 0,
    }
    receipt_raw, receipt = _write_snapshot(
        output,
        captured_at_utc=captured_at,
        request_policy=request_policy,
        endpoints=endpoints,
        bodies=bodies,
        pins=pins,
    )
    return VerifiedSnapshot(directory=output, receipt_raw=receipt_raw, receipt=receipt, raw=bodies)


def import_raw_snapshot(raw_dir, out):
    """Seal an already-downloaded raw directory (``items.json``, ``stats.json``, ``capture-meta.json``) offline."""
    source_dir = source_io.safe_path(raw_dir)
    _require(source_dir.is_dir(), f"Raw snapshot directory does not exist: {source_dir}")
    meta_raw = source_io.read_file(source_dir / "capture-meta.json", MAX_RECEIPT_BYTES)
    meta = source_io.decode(meta_raw)
    _require(isinstance(meta, dict), "capture-meta.json must be a JSON object")
    _require(meta.get("stopped_early") is False, "Cannot import an incomplete capture (stopped_early is not false)")
    captured_at = _valid_utc(meta.get("captured_at_utc"), "captured_at_utc")
    user_agent = _validate_user_agent(meta.get("user_agent"))
    interval = _validate_number(meta.get("interval_seconds"), MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS, "interval")
    max_body = meta.get("max_body_bytes")
    _require(type(max_body) is int and 1 <= max_body <= MAX_BODY_BYTES, "Invalid max_body_bytes in capture-meta.json")

    raw_endpoints = meta.get("endpoints")
    _require(
        isinstance(raw_endpoints, dict) and set(raw_endpoints) == {key for key, _ in ENDPOINT_PATHS},
        "capture-meta.json must contain exactly 'items' and 'stats' endpoints",
    )

    endpoints = {}
    bodies = {}
    for key, _ in ENDPOINT_PATHS:
        entry = raw_endpoints[key]
        _require(isinstance(entry, dict) and entry.get("ok") is True, f"Endpoint {key} did not succeed")
        url = _valid_endpoint_url(key, entry.get("url"))
        started = _valid_utc(entry.get("started_at_utc"), f"{key}.started_at_utc")
        fetched = _valid_utc(entry.get("fetched_at_utc"), f"{key}.fetched_at_utc")
        _require(type(entry.get("status")) is int and entry["status"] == 200, f"Endpoint {key} status must be 200")
        filename = entry.get("file")
        _require(filename == f"{key}.json", f"Unexpected raw filename for {key}: {filename!r}")
        raw_bytes = source_io.read_file(source_dir / filename, MAX_BODY_BYTES)
        actual_sha = source_io.sha256(raw_bytes)
        _require(
            type(entry.get("bytes")) is int
            and entry["bytes"] == len(raw_bytes)
            and source_io.digest(entry.get("sha256")) == actual_sha,
            f"Raw file pin mismatch for {key}",
        )
        headers = entry.get("headers")
        _require(isinstance(headers, dict), f"Missing headers for {key}")
        safe_hdrs = _safe_headers(headers)
        challenge = _challenge_reason(safe_hdrs, raw_bytes[:512])
        _require(challenge is None, f"Refusing blocked/non-JSON raw capture for {key}: {challenge}")
        endpoints[key] = {
            "url": url,
            "file": RAW_FILES[key],
            "started_at_utc": started,
            "fetched_at_utc": fetched,
            "status": 200,
            "bytes": len(raw_bytes),
            "sha256": actual_sha,
            "headers": safe_hdrs,
        }
        bodies[key] = raw_bytes

    pins = _producer_pins()
    output = _claim_fresh_output(out, pins=pins, extra_protected=(source_dir,))
    request_policy = {
        "method": "GET",
        "user_agent": user_agent,
        "interval_seconds": interval,
        "max_body_bytes": max_body,
        "cookies": False,
        "redirects": False,
        "retries": 0,
    }
    receipt_raw, receipt = _write_snapshot(
        output,
        captured_at_utc=captured_at,
        request_policy=request_policy,
        endpoints=endpoints,
        bodies=bodies,
        pins=pins,
    )
    return VerifiedSnapshot(directory=output, receipt_raw=receipt_raw, receipt=receipt, raw=bodies)


def _check_inventory(directory):
    top_entries = sorted(directory.iterdir(), key=lambda p: p.name)
    _require(
        [entry.name for entry in top_entries] == sorted([CHECKSUMS_NAME, "raw", RECEIPT_NAME]),
        "Snapshot directory must contain exactly receipt.json, SHA256SUMS and raw/",
    )
    for entry in top_entries:
        _require(not entry.is_symlink(), f"Symlink in snapshot directory: {entry}")
        mode = entry.lstat().st_mode
        if entry.name == "raw":
            _require(stat.S_ISDIR(mode), "raw must be a plain directory")
        else:
            _require(stat.S_ISREG(mode), f"Expected regular file: {entry.name}")
    raw_entries = sorted((directory / "raw").iterdir(), key=lambda p: p.name)
    _require(
        [entry.name for entry in raw_entries] == sorted(f"{key}.json" for key, _ in ENDPOINT_PATHS),
        "Snapshot raw/ directory must contain exactly items.json and stats.json",
    )
    for entry in raw_entries:
        _require(not entry.is_symlink() and stat.S_ISREG(entry.lstat().st_mode), f"Unsafe raw entry: {entry.name}")


def verify_snapshot(directory, *, expected_receipt_sha256=None, allow_loopback=False):
    """Verify a fixed trade-catalog snapshot directory offline and return its raw bytes and receipt."""
    snapshot_dir = source_io.safe_path(directory)
    _require(snapshot_dir.is_dir(), f"Snapshot directory does not exist: {snapshot_dir}")
    _check_inventory(snapshot_dir)

    receipt_raw = source_io.read_file(snapshot_dir / RECEIPT_NAME, MAX_RECEIPT_BYTES)
    receipt_sha = source_io.sha256(receipt_raw)
    if expected_receipt_sha256 is not None:
        _require(
            source_io.digest(expected_receipt_sha256) == receipt_sha,
            f"Snapshot receipt SHA-256 {receipt_sha} differs from expected {expected_receipt_sha256}",
        )
    receipt = source_io.decode(receipt_raw)
    expected_top_keys = {
        "schema",
        "status",
        "production_ready",
        "game",
        "game_patch",
        "realm",
        "language",
        "captured_at_utc",
        "request_policy",
        "endpoints",
        "producer",
        "scope",
    }
    _require(
        isinstance(receipt, dict)
        and set(receipt) == expected_top_keys
        and receipt["schema"] == SCHEMA
        and receipt["status"] == STATUS
        and receipt["production_ready"] is False
        and receipt["game"] == "poe2"
        and receipt["game_patch"] is None
        and receipt["realm"] == "international"
        and receipt["language"] == "English"
        and isinstance(receipt["scope"], str)
        and bool(receipt["scope"]),
        "Invalid trade-catalog snapshot receipt metadata",
    )
    _valid_utc(receipt["captured_at_utc"], "captured_at_utc")

    policy = receipt["request_policy"]
    _require(
        isinstance(policy, dict)
        and set(policy)
        == {"method", "user_agent", "interval_seconds", "max_body_bytes", "cookies", "redirects", "retries"}
        and policy["method"] == "GET"
        and policy["cookies"] is False
        and policy["redirects"] is False
        and type(policy["retries"]) is int
        and policy["retries"] == 0
        and type(policy["max_body_bytes"]) is int
        and 1 <= policy["max_body_bytes"] <= MAX_BODY_BYTES,
        "Invalid trade-catalog request_policy",
    )
    _validate_user_agent(policy["user_agent"])
    _validate_number(policy["interval_seconds"], MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS, "interval_seconds")

    endpoints = receipt["endpoints"]
    _require(
        isinstance(endpoints, dict) and set(endpoints) == {key for key, _ in ENDPOINT_PATHS},
        "Receipt endpoints must be exactly items and stats",
    )

    bodies = {}
    for key, _ in ENDPOINT_PATHS:
        entry = endpoints[key]
        _require(
            isinstance(entry, dict)
            and set(entry)
            == {"url", "file", "started_at_utc", "fetched_at_utc", "status", "bytes", "sha256", "headers"}
            and entry["file"] == RAW_FILES[key]
            and type(entry["status"]) is int
            and entry["status"] == 200
            and type(entry["bytes"]) is int
            and 1 <= entry["bytes"] <= MAX_BODY_BYTES,
            f"Invalid receipt endpoint record: {key}",
        )
        _valid_endpoint_url(key, entry["url"], allow_loopback=allow_loopback)
        _valid_utc(entry["started_at_utc"], f"{key}.started_at_utc")
        _valid_utc(entry["fetched_at_utc"], f"{key}.fetched_at_utc")
        expected_sha = source_io.digest(entry["sha256"])
        headers = entry["headers"]
        _require(
            isinstance(headers, dict) and set(headers) <= set(SAFE_RESPONSE_HEADERS),
            f"Unexpected headers in receipt endpoint: {key}",
        )
        raw_bytes = source_io.read_file(snapshot_dir / entry["file"], MAX_BODY_BYTES)
        _require(
            len(raw_bytes) == entry["bytes"] and source_io.sha256(raw_bytes) == expected_sha,
            f"Raw file pin mismatch for {entry['file']}",
        )
        bodies[key] = raw_bytes

    sums_raw = source_io.read_file(snapshot_dir / CHECKSUMS_NAME, 4096)
    _require(sums_raw == _sha256sums_bytes(endpoints), "SHA256SUMS differs from receipt endpoint pins")

    producer = receipt["producer"]
    _require(
        isinstance(producer, dict)
        and set(producer) == {"module", "code_sha256", "python"}
        and producer["module"] == "RePoE.client.trade_catalog"
        and isinstance(producer["python"], str)
        and bool(producer["python"])
        and isinstance(producer["code_sha256"], dict)
        and bool(producer["code_sha256"])
        and all(isinstance(k, str) and source_io.digest(v) for k, v in producer["code_sha256"].items()),
        "Invalid receipt producer record",
    )

    return VerifiedSnapshot(directory=snapshot_dir, receipt_raw=receipt_raw, receipt=receipt, raw=bodies)


def _summary(verified):
    return {
        "schema": verified.receipt["schema"],
        "captured_at_utc": verified.receipt["captured_at_utc"],
        "receipt": {
            "bytes": len(verified.receipt_raw),
            "sha256": source_io.sha256(verified.receipt_raw),
        },
        "endpoints": {
            key: {
                "url": entry["url"],
                "fetched_at_utc": entry["fetched_at_utc"],
                "bytes": entry["bytes"],
                "sha256": entry["sha256"],
            }
            for key, entry in verified.receipt["endpoints"].items()
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="client:trade",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    fetch_cmd = sub.add_parser("fetch", help="Fetch /api/trade2/data/items and /stats once each into a fresh directory")
    fetch_cmd.add_argument("--out", type=Path, required=True, help="Fresh empty output directory")
    fetch_cmd.add_argument("--user-agent", default=DEFAULT_USER_AGENT, help="Generic ASCII User-Agent (no email/PII)")
    fetch_cmd.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_INTERVAL_SECONDS,
        help="Seconds between items and stats GET requests (1..60)",
    )
    fetch_cmd.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP timeout per request in seconds (<=60)",
    )
    fetch_cmd.add_argument("--base-url", default=None, help="Loopback test base URL override only")

    import_cmd = sub.add_parser("import-raw", help="Seal an already-downloaded raw directory offline")
    import_cmd.add_argument(
        "--raw-dir", type=Path, required=True, help="Directory with items.json, stats.json, capture-meta.json"
    )
    import_cmd.add_argument("--out", type=Path, required=True, help="Fresh empty output directory")

    verify_cmd = sub.add_parser("verify", help="Verify a sealed trade-catalog snapshot directory offline")
    verify_cmd.add_argument("--snapshot", type=Path, required=True, help="Snapshot directory to verify")
    verify_cmd.add_argument("--expected-receipt-sha256", default=None, help="Optional expected SHA-256 of receipt.json")
    verify_cmd.add_argument("--allow-loopback", action="store_true", help=argparse.SUPPRESS)

    args = parser.parse_args(argv)
    try:
        if args.command == "fetch":
            verified = fetch_snapshot(
                args.out,
                user_agent=args.user_agent,
                interval=args.interval,
                timeout=args.timeout,
                base_url=args.base_url,
            )
        elif args.command == "import-raw":
            verified = import_raw_snapshot(args.raw_dir, args.out)
        else:
            verified = verify_snapshot(
                args.snapshot,
                expected_receipt_sha256=args.expected_receipt_sha256,
                allow_loopback=args.allow_loopback,
            )
    except (OSError, ValueError) as error:
        parser.exit(1, f"client_trade_catalog: {error}\n")
    print(json.dumps(_summary(verified), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
