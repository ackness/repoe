"""Offline tests for RePoE.client.trade_catalog (loopback fake HTTP, fail-closed blocks, import-raw and verify)."""

import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from RePoE.client import source_io, trade_catalog


SAMPLE_ITEMS = json.dumps(
    {
        "result": [
            {
                "id": "armour",
                "label": "Armour",
                "entries": [
                    {"type": "Deified Crest Shield"},
                    {
                        "type": "Deified Crest Shield",
                        "text": "Aegis Aurora Deified Crest Shield",
                        "name": "Aegis Aurora",
                        "flags": {"unique": True},
                    },
                ],
            }
        ]
    }
).encode("utf-8")

SAMPLE_STATS = json.dumps(
    {
        "result": [
            {
                "id": "explicit",
                "label": "Explicit",
                "entries": [
                    {"id": "explicit.stat_1", "text": "+# to maximum Life", "type": "explicit"},
                ],
            }
        ]
    }
).encode("utf-8")


class _FakeTradeServer:
    """Loopback-only HTTP test double recording every incoming request."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server_ref.requests.append({"path": self.path, "headers": dict(self.headers.items())})
                responder = server_ref.routes.get(self.path)
                if responder is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                status, headers, body = responder(self)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def _ok_json(body, *, extra_headers=None):
    def respond(_handler):
        headers = {
            "Content-Type": "application/json",
            "Last-Modified": "Wed, 16 Dec 2026 15:25:09 GMT",
            **(extra_headers or {}),
        }
        return 200, headers, body

    return respond


def _write_raw_capture(raw_dir: Path, items_bytes=SAMPLE_ITEMS, stats_bytes=SAMPLE_STATS, meta_overrides=None):
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "items.json").write_bytes(items_bytes)
    (raw_dir / "stats.json").write_bytes(stats_bytes)
    meta = {
        "captured_at_utc": "2026-12-16T15:30:37.287507Z",
        "interval_seconds": 5,
        "max_body_bytes": trade_catalog.MAX_BODY_BYTES,
        "stopped_early": False,
        "user_agent": trade_catalog.DEFAULT_USER_AGENT,
        "endpoints": {
            "items": {
                "ok": True,
                "url": trade_catalog.OFFICIAL_URLS["items"],
                "file": "items.json",
                "started_at_utc": "2026-12-16T15:30:37.289812Z",
                "fetched_at_utc": "2026-12-16T15:30:37.337117Z",
                "status": 200,
                "bytes": len(items_bytes),
                "sha256": source_io.sha256(items_bytes),
                "headers": {"content-type": "application/json", "last-modified": "Wed, 16 Dec 2026 15:25:09 GMT"},
            },
            "stats": {
                "ok": True,
                "url": trade_catalog.OFFICIAL_URLS["stats"],
                "file": "stats.json",
                "started_at_utc": "2026-12-16T15:30:42.338312Z",
                "fetched_at_utc": "2026-12-16T15:30:42.400913Z",
                "status": 200,
                "bytes": len(stats_bytes),
                "sha256": source_io.sha256(stats_bytes),
                "headers": {"content-type": "application/json", "last-modified": "Wed, 16 Dec 2026 15:20:03 GMT"},
            },
        },
    }
    if meta_overrides:
        meta.update(meta_overrides)
    (raw_dir / "capture-meta.json").write_bytes(source_io.encoded(meta))
    return raw_dir


class TradeCatalogClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="repoe-trade-client-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_fetch_spaces_requests_sends_no_cookies_and_verifies_offline(self):
        sleeps = []
        routes = {
            "/api/trade2/data/items": _ok_json(SAMPLE_ITEMS),
            "/api/trade2/data/stats": _ok_json(SAMPLE_STATS),
        }
        with _FakeTradeServer(routes) as server:
            out = self.root / "snap"
            fetched = trade_catalog.fetch_snapshot(
                out,
                base_url=server.base_url,
                interval=3.0,
                timeout=5.0,
                sleep_fn=sleeps.append,
            )

        self.assertEqual(sleeps, [3.0])
        self.assertEqual([req["path"] for req in server.requests], ["/api/trade2/data/items", "/api/trade2/data/stats"])
        for req in server.requests:
            lower_headers = {k.lower(): v for k, v in req["headers"].items()}
            self.assertEqual(lower_headers["user-agent"], trade_catalog.DEFAULT_USER_AGENT)
            self.assertEqual(lower_headers["accept"], "application/json")
            self.assertNotIn("cookie", lower_headers)
            self.assertNotIn("authorization", lower_headers)

        receipt = fetched.receipt
        self.assertEqual(receipt["schema"], trade_catalog.SCHEMA)
        self.assertEqual(receipt["status"], trade_catalog.STATUS)
        self.assertFalse(receipt["production_ready"])
        self.assertIsNone(receipt["game_patch"])
        self.assertEqual(receipt["endpoints"]["items"]["sha256"], source_io.sha256(SAMPLE_ITEMS))
        self.assertEqual(receipt["endpoints"]["stats"]["sha256"], source_io.sha256(SAMPLE_STATS))

        # Default verify refuses loopback URLs; explicit allow_loopback accepts them.
        with self.assertRaisesRegex(ValueError, "Unexpected endpoint URL"):
            trade_catalog.verify_snapshot(out)
        verified = trade_catalog.verify_snapshot(
            out,
            expected_receipt_sha256=source_io.sha256(fetched.receipt_raw),
            allow_loopback=True,
        )
        self.assertEqual(verified.raw["items"], SAMPLE_ITEMS)
        self.assertEqual(verified.raw["stats"], SAMPLE_STATS)

    def test_fetch_stops_immediately_on_403_429_cloudflare_or_redirect(self):
        cases = (
            ("403", lambda _h: (403, {"Content-Type": "text/html", "cf-mitigated": "challenge"}, b"Forbidden")),
            ("429", lambda _h: (429, {"Content-Type": "text/plain", "Retry-After": "120"}, b"Rate limited")),
            (
                "cf-200-html",
                lambda _h: (200, {"Content-Type": "text/html"}, b"<!DOCTYPE html><title>Just a moment...</title>"),
            ),
            (
                "cf-header",
                lambda _h: (200, {"Content-Type": "application/json", "cf-mitigated": "challenge"}, SAMPLE_ITEMS),
            ),
            (
                "redirect",
                lambda _h: (302, {"Location": "https://evil.invalid/items"}, b""),
            ),
        )
        for label, responder in cases:
            with self.subTest(case=label):
                routes = {
                    "/api/trade2/data/items": responder,
                    "/api/trade2/data/stats": _ok_json(SAMPLE_STATS),
                }
                sleeps = []
                out = self.root / f"blocked-{label}"
                with _FakeTradeServer(routes) as server:
                    with self.assertRaises(trade_catalog.TradeFetchBlockedError):
                        trade_catalog.fetch_snapshot(
                            out, base_url=server.base_url, interval=2.0, sleep_fn=sleeps.append
                        )
                # Never retry and never request the second endpoint.
                self.assertEqual(len(server.requests), 1)
                self.assertEqual(sleeps, [])
                self.assertFalse((out / trade_catalog.RECEIPT_NAME).exists())

    def test_fetch_handles_gzip_and_rejects_gzip_oversize(self):
        compressed = gzip.compress(SAMPLE_ITEMS)
        routes = {
            "/api/trade2/data/items": _ok_json(compressed, extra_headers={"Content-Encoding": "gzip"}),
            "/api/trade2/data/stats": _ok_json(SAMPLE_STATS),
        }
        with _FakeTradeServer(routes) as server:
            out = self.root / "gzip-ok"
            snap = trade_catalog.fetch_snapshot(out, base_url=server.base_url, interval=1.0, sleep_fn=lambda _: None)
        self.assertEqual(snap.raw["items"], SAMPLE_ITEMS)

        # Gzip bomb exceeding cap fails cleanly.
        bomb = gzip.compress(b"a" * 2048)
        with self.assertRaisesRegex(ValueError, "Decompressed response exceeds"):
            trade_catalog._decompress_gzip_bounded(bomb, 1024)

    def test_rejects_unsafe_user_agent_and_non_loopback_base_url(self):
        for bad_ua in ("", "bot@example.com", "bad\r\nheader", " leading"):
            with self.subTest(user_agent=bad_ua):
                with self.assertRaisesRegex(ValueError, "User-Agent"):
                    trade_catalog.fetch_snapshot(self.root / "ua", user_agent=bad_ua)
        for bad_base in ("https://evil.invalid", "http://example.com:80", "http://127.0.0.1:8080/prefix"):
            with self.subTest(base_url=bad_base):
                with self.assertRaisesRegex(ValueError, "loopback"):
                    trade_catalog.fetch_snapshot(self.root / "base", base_url=bad_base)

    def test_import_raw_and_verify_are_offline_and_reject_tampering(self):
        raw_dir = _write_raw_capture(self.root / "raw-in")
        out = self.root / "sealed"
        with mock.patch.dict("sys.modules", {"urllib.request": None}):
            sealed = trade_catalog.import_raw_snapshot(raw_dir, out)
            receipt_sha = source_io.sha256(sealed.receipt_raw)
            verified = trade_catalog.verify_snapshot(out, expected_receipt_sha256=receipt_sha)
        self.assertEqual(verified.raw["items"], SAMPLE_ITEMS)
        self.assertEqual(verified.raw["stats"], SAMPLE_STATS)

        # Wrong expected digest.
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            trade_catalog.verify_snapshot(out, expected_receipt_sha256="0" * 64)

        # Tampered raw file.
        tampered = self.root / "tampered"
        trade_catalog.import_raw_snapshot(raw_dir, tampered)
        (tampered / "raw/items.json").write_bytes(SAMPLE_ITEMS + b" ")
        with self.assertRaisesRegex(ValueError, "pin mismatch"):
            trade_catalog.verify_snapshot(tampered)

        # Extra unexpected file in snapshot directory.
        extra = self.root / "extra"
        trade_catalog.import_raw_snapshot(raw_dir, extra)
        (extra / "notes.txt").write_text("unexpected")
        with self.assertRaisesRegex(ValueError, "must contain exactly"):
            trade_catalog.verify_snapshot(extra)

        # Symlink in snapshot directory.
        linked = self.root / "linked"
        trade_catalog.import_raw_snapshot(raw_dir, linked)
        (linked / "raw/items.json").unlink()
        (linked / "raw/items.json").symlink_to(raw_dir / "items.json")
        with self.assertRaisesRegex(ValueError, "Unsafe raw entry"):
            trade_catalog.verify_snapshot(linked)

        # Incomplete raw capture refused by import-raw.
        incomplete_raw = _write_raw_capture(self.root / "incomplete-raw", meta_overrides={"stopped_early": True})
        with self.assertRaisesRegex(ValueError, "stopped_early"):
            trade_catalog.import_raw_snapshot(incomplete_raw, self.root / "incomplete-out")

        # Existing output refused.
        with self.assertRaises(FileExistsError):
            trade_catalog.import_raw_snapshot(raw_dir, out)


if __name__ == "__main__":
    unittest.main()
