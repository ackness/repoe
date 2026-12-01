"""Network-free contract tests for RePoE.client.facts_source."""

from pathlib import Path
import struct
import tempfile
import unittest

from RePoE.client import facts_source, index as client_index
from RePoE.client.source_io import sha256


def _bundle_bytes(raw, chunk_size=64, encoder=12):
    chunks = [raw[i : i + chunk_size] for i in range(0, len(raw), chunk_size)]
    count = len(chunks)
    header = struct.pack(
        "<IIIIIQQIIIIII",
        len(raw),
        len(raw),
        48 + count * 4,
        encoder,
        1,
        len(raw),
        len(raw),
        count,
        chunk_size,
        0,
        0,
        0,
        0,
    )
    return header + struct.pack(f"<{count}I", *map(len, chunks)) + b"".join(chunks)


def _index_payload(bundle_name, bundle_raw_size, file_entries, seed=0x1337B33F):
    parts = [struct.pack("<I", 1)]
    name_bytes = bundle_name.encode("ascii")
    parts.append(struct.pack("<I", len(name_bytes)) + name_bytes + struct.pack("<I", bundle_raw_size))
    parts.append(struct.pack("<I", len(file_entries)))
    for path, offset, length in file_entries:
        hashed = client_index.hash64(path.lower().encode("ascii"), seed)
        parts.append(struct.pack("<QIII", hashed, 0, offset, length))
    root_hash = client_index.hash64(b"", seed)
    parts.append(struct.pack("<I", 1))
    parts.append(struct.pack("<QIII", root_hash, 0, 0, 0))
    parts.append(b"\x00" * 32)
    return b"".join(parts)


class _IdentityDecoder:
    def __init__(self):
        self.calls = 0
        self.closed = False
        self.receipt = {
            "distribution": "pyooz",
            "version": "test",
            "module_sha256": "0" * 64,
            "uv_lock_sha256": "1" * 64,
        }

    def decompress(self, raw, size):
        self.calls += 1
        if len(raw) != size:
            raise ValueError("Identity decoder size mismatch")
        return raw

    def close(self):
        self.closed = True


class _FakeResponse:
    def __init__(self, url, status, headers, body):
        self.url = url
        self.status_code = status
        self.headers = headers
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]


class _FakeSession:
    def __init__(self, resources):
        self.resources = dict(resources)
        self.requests = []
        self.closed = False

    def close(self):
        self.closed = True

    def get(self, url, *, headers, allow_redirects, timeout, stream):
        assert allow_redirects is False
        assert stream is True
        self.requests.append((url, dict(headers)))
        if url not in self.resources:
            return _FakeResponse(url, 404, {}, b"")
        blob, etag = self.resources[url]
        if "If-Match" in headers and headers["If-Match"] != etag:
            return _FakeResponse(url, 412, {"ETag": etag}, b"")
        range_header = headers["Range"]
        assert range_header.startswith("bytes=")
        start_s, end_s = range_header[len("bytes=") :].split("-", 1)
        start, end = int(start_s), int(end_s)
        body = blob[start : end + 1]
        resp_headers = {
            "Content-Range": f"bytes {start}-{end}/{len(blob)}",
            "Content-Length": str(len(body)),
            "ETag": etag,
        }
        return _FakeResponse(url, 206, resp_headers, body)


class _FakeFileSystem:
    def __init__(self, files):
        self.files = dict(files)

    def get_file(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]


class FactsSourceTests(unittest.TestCase):
    def _make_server(self, patch="0.5.5.10", etag_suffix="v1", body_a=b"alpha-data-v1", body_b=b"beta-data-v1"):
        base = f"https://patch-poe2.poecdn.com/{patch}/"
        bundle_raw = body_a + body_b
        bundle_bin = _bundle_bytes(bundle_raw, chunk_size=16)
        index_raw = _index_payload(
            "data/core",
            len(bundle_raw),
            [
                ("data/a.datc64", 0, len(body_a)),
                ("data/b.datc64", len(body_a), len(body_b)),
            ],
        )
        index_bin = _bundle_bytes(index_raw, chunk_size=64)
        return {
            base + "Bundles2/_.index.bin": (index_bin, f'"idx-{etag_suffix}"'),
            base + "Bundles2/data/core.bundle.bin": (bundle_bin, f'"bnd-{etag_suffix}"'),
        }

    def test_prefix_range_cache_rejects_foreign_url_and_tampered_blob(self):
        base = "https://patch-poe2.poecdn.com/0.5.5.10/"
        url = base + "Bundles2/data/core.bundle.bin"
        with tempfile.TemporaryDirectory() as tmp:
            cache = facts_source.PrefixRangeCache(Path(tmp), base)
            with self.assertRaises(ValueError):
                cache.records("https://patch-poe2.poecdn.com/0.5.5.9/Bundles2/data/core.bundle.bin")
            cache.select(url, 10, '"etag-1"')
            record = cache.add(url, 0, b"hello", 10, '"etag-1"', {"kind": "http-range"})
            self.assertEqual(cache.read(url, 0, 5), b"hello")
            with self.assertRaises(ValueError):
                cache.add(url, 5, b"world", 10, '"etag-2"', {"kind": "http-range"})
            blob = Path(tmp) / "blobs" / (record["sha256"] + ".bin")
            blob.write_bytes(b"HELLO")
            with self.assertRaises(ValueError):
                cache.read(url, 0, 5)

    def test_cdn_fetcher_reuses_cache_then_isolates_in_place_hotfix(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cdn-cache"
            session = _FakeSession(self._make_server(etag_suffix="v1", body_a=b"alpha-v1", body_b=b"beta-v1"))
            decoder1 = _IdentityDecoder()
            with facts_source.CdnFetcher(
                "0.5.5.10",
                cache_root=cache_root,
                observation={"version": "0.5.5.10", "cdn": "https://patch-poe2.poecdn.com/0.5.5.10/"},
                decoder=decoder1,
                session=session,
            ) as fetcher:
                gen1 = fetcher.generation
                res_a = fetcher.fetch(["data/a.datc64"])
                res_b = fetcher.fetch(["data/b.datc64"])
                self.assertEqual(res_a["data/a.datc64"][0], b"alpha-v1")
                self.assertEqual(res_b["data/b.datc64"][0], b"beta-v1")
                self.assertEqual(res_a["data/a.datc64"][1]["sha256"], sha256(b"alpha-v1"))
                kinds = [item["kind"] for item in fetcher.evidence()]
                self.assertEqual(kinds, ["index-prefix", "decoder-receipt"])
            first_requests = len(session.requests)
            self.assertGreater(first_requests, 2)

            # Check each selected URL, including bundles that may change without an index update.
            session.requests.clear()
            with facts_source.CdnFetcher(
                "0.5.5.10",
                cache_root=cache_root,
                decoder=_IdentityDecoder(),
                session=session,
            ) as fetcher:
                self.assertEqual(fetcher.generation, gen1)
                res_both = fetcher.fetch(["data/a.datc64", "data/b.datc64"])
                self.assertEqual(res_both["data/a.datc64"][0], b"alpha-v1")
                self.assertEqual(res_both["data/b.datc64"][0], b"beta-v1")
            self.assertEqual([headers["Range"] for _, headers in session.requests], ["bytes=0-59"] * 2)
            bundle_url = next(url for url in session.resources if not url.endswith("_.index.bin"))
            same_layout = self._make_server(etag_suffix="bundle-only", body_a=b"alpha-v2", body_b=b"beta-v2")
            session.resources[bundle_url] = same_layout[bundle_url]
            with facts_source.CdnFetcher(
                "0.5.5.10", cache_root=cache_root, decoder=_IdentityDecoder(), session=session
            ) as fetcher:
                self.assertEqual(fetcher.generation, gen1)
                self.assertEqual(fetcher.fetch(["data/b.datc64"])["data/b.datc64"][0], b"beta-v2")

            # In-place hotfix under the SAME patch string changes _.index.bin and bundle ETag/body.
            session.resources.update(
                self._make_server(etag_suffix="v2", body_a=b"alpha-hotfix-v2", body_b=b"beta-hotfix-v2")
            )
            session.requests.clear()
            with facts_source.CdnFetcher(
                "0.5.5.10",
                cache_root=cache_root,
                decoder=_IdentityDecoder(),
                session=session,
            ) as fetcher:
                self.assertNotEqual(fetcher.generation, gen1)
                res_hotfix = fetcher.fetch(["data/a.datc64", "data/b.datc64"])
                self.assertEqual(res_hotfix["data/a.datc64"][0], b"alpha-hotfix-v2")
                self.assertEqual(res_hotfix["data/b.datc64"][0], b"beta-hotfix-v2")

    def test_cdn_fetcher_fails_closed_on_mid_run_bundle_drift(self):
        base = "https://patch-poe2.poecdn.com/0.5.5.10/"
        bundle_url = base + "Bundles2/data/core.bundle.bin"
        resources = self._make_server(etag_suffix="v1", body_a=b"A" * 32, body_b=b"B" * 32)
        session = _FakeSession(resources)

        orig_get = session.get
        bundle_hits = {"count": 0}

        def drifting_get(url, **kwargs):
            if url == bundle_url:
                bundle_hits["count"] += 1
                if bundle_hits["count"] == 2:
                    raw, _ = session.resources[bundle_url]
                    session.resources[bundle_url] = (raw, '"bnd-drifted"')
            return orig_get(url, **kwargs)

        session.get = drifting_get
        with tempfile.TemporaryDirectory() as tmp:
            with facts_source.CdnFetcher(
                "0.5.5.10",
                cache_root=Path(tmp) / "cdn",
                decoder=_IdentityDecoder(),
                session=session,
            ) as fetcher:
                with self.assertRaises(ValueError):
                    fetcher.fetch(["data/a.datc64"])

    def test_cdn_fetcher_enforces_budget_and_missing_paths(self):
        session = _FakeSession(self._make_server())
        with tempfile.TemporaryDirectory() as tmp:
            with facts_source.CdnFetcher(
                "0.5.5.10",
                cache_root=Path(tmp) / "cdn",
                decoder=_IdentityDecoder(),
                session=session,
            ) as fetcher:
                with self.assertRaises(ValueError):
                    fetcher.fetch(["data/does-not-exist.datc64"])

    def test_ggpk_fetcher_interface_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            ggpk = Path(tmp) / "Content.ggpk"
            ggpk.write_bytes(b"placeholder")
            fs = _FakeFileSystem({"data/a.datc64": b"payload", "data/empty.datc64": b""})
            with facts_source.GgpkFetcher(ggpk, file_system=fs) as fetcher:
                self.assertEqual(fetcher.root, Path(tmp).resolve())
                self.assertIsNone(fetcher.base_url)
                res = fetcher.fetch(["data/a.datc64"])
                self.assertEqual(res["data/a.datc64"][0], b"payload")
                self.assertEqual(res["data/a.datc64"][1]["sha256"], sha256(b"payload"))
                self.assertEqual(fetcher.evidence()[0]["kind"], "client-ggpk-resources")
                with self.assertRaises(ValueError):
                    fetcher.fetch(["data/empty.datc64"])
            with self.assertRaises(ValueError):
                facts_source.GgpkFetcher(Path(tmp) / "missing.ggpk", file_system=fs)


if __name__ == "__main__":
    unittest.main()
