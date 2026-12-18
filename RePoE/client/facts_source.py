"""Acquisition backends for ``facts:extract`` (official CDN and local GGPK).

Reuses ``RePoE.client.sources`` and ``RePoE.client.index`` directly so dynamic
CDN extraction keeps the same strict range-cache, framing, and isolated-decoder
guarantees as pinned-source acquisition while handling in-place patch hotfixes.
"""

import hashlib
from pathlib import Path
import struct
import sys
import tempfile

from . import index as client_index, sources as client_sources
from .limits import (
    MAX_BUNDLE_COMPRESSED,
    MAX_BUNDLE_RAW,
    MAX_CACHE_BYTES,
    MAX_FACTS_SELECTED_RAW,
    MAX_RANGE,
    MAX_RECORDS,
    MAX_RESOURCE,
)
from .source_io import (
    MIB,
    OFFICIAL_HOST,
    encoded,
    numeric_patch,
    official_url,
    safe_path,
    sha256,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE_ROOT = REPO_ROOT / ".cache" / "release" / "cdn"
DEFAULT_DECODER_LOCK = REPO_ROOT / "uv.lock"
DEFAULT_NETWORK_BUDGET_MIB = 512
DEFAULT_TIMEOUT_SECONDS = 25
INDEX_HEADER_BYTES = 60


class PrefixRangeCache(client_sources.RangeCache):
    """Keep range records separate for each observed version of each bundle."""

    def __init__(self, root, base_url, *, max_cache_bytes=MAX_CACHE_BYTES, max_records=MAX_RECORDS):
        super().__init__(root, {"resources": {}}, max_cache_bytes=max_cache_bytes, max_records=max_records)
        self.prefix = base_url + "Bundles2/"
        self.generations = {}

    def select(self, url, total, etag):
        official_url(url, self.prefix)
        self.urls.add(url)
        generation = index_generation(url, total, etag)
        if self.generations.setdefault(url, generation) != generation:
            raise ValueError("Source total/ETag drift")

    def range_directory(self, url):
        return self.root / "ranges" / self.generations[url]


def index_generation(index_url, total, etag):
    """Stable cache generation key derived from the live ``_.index.bin`` validator."""
    return sha256(encoded({"url": index_url, "total": total, "etag": etag}))


class CdnRanges:
    """Bounded keep-alive HTTP 206 Range client with no-redirect and ETag pinning."""

    def __init__(
        self,
        cache,
        base_url,
        *,
        budget_bytes=DEFAULT_NETWORK_BUDGET_MIB * MIB,
        request_cap=MAX_RANGE,
        session=None,
    ):
        self.cache = cache
        official_url(base_url + "Bundles2/_.index.bin", f"https://{OFFICIAL_HOST}/")
        self.prefix = base_url + "Bundles2/"
        self.budget = client_sources.integer(budget_bytes, 1, 2048 * MIB, "network budget")
        self.request_cap = client_sources.integer(request_cap, 61, MAX_RANGE, "per-request cap")
        self._owns_session = session is None
        if session is None:
            import requests

            session = requests.Session()
            session.trust_env = False
        self.session = session
        self.reserved = 0
        self.downloaded = 0
        self.requests = 0

    def close(self):
        if self._owns_session and self.session is not None:
            self.session.close()

    def _fetch_range(self, url, start, length, *, if_match=None):
        official_url(url, self.prefix)
        client_sources.integer(start, 0, MAX_BUNDLE_COMPRESSED, "range start")
        client_sources.integer(length, 1, self.request_cap - 1, "range length")
        if start + length > MAX_BUNDLE_COMPRESSED:
            raise ValueError("Range exceeds bundle cap")
        if self.reserved + length + 1 > self.budget:
            raise ValueError("CDN network byte budget exhausted")
        self.reserved += length + 1
        self.requests += 1
        headers = {
            "Range": f"bytes={start}-{start + length - 1}",
            "Accept-Encoding": "identity",
            "User-Agent": "RePoE-facts-extract/1",
        }
        if if_match is not None:
            headers["If-Match"] = if_match
        with self.session.get(
            url,
            headers=headers,
            allow_redirects=False,
            timeout=DEFAULT_TIMEOUT_SECONDS,
            stream=True,
        ) as response:
            total, etag = client_sources.response_metadata(
                url, start, length, response.status_code, response.url, response.headers
            )
            data = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                data.extend(chunk)
                if len(data) > length:
                    raise ValueError("HTTP range body exceeded requested length")
            raw = bytes(data)
            self.downloaded += len(raw)
            if len(raw) != length:
                raise ValueError(f"HTTP body length {len(raw)} differs from requested {length}")
        return raw, total, etag

    def probe(self, url, start=0, length=INDEX_HEADER_BYTES):
        """Fetch an uncached range live to observe current ``(total, etag)``."""
        return self._fetch_range(url, start, length, if_match=None)

    def read(self, url, start, length):
        official_url(url, self.prefix)
        client_sources.integer(start, 0, MAX_BUNDLE_COMPRESSED, "range start")
        client_sources.integer(length, 1, self.request_cap - 1, "range length")
        if start + length > MAX_BUNDLE_COMPRESSED:
            raise ValueError("Range exceeds bundle cap")
        if self.cache is None:
            raise ValueError("Range cache is not initialized")
        if url not in self.cache.urls:
            raw, total, etag = self.probe(url)
            self.cache.select(url, total, etag)
            self.cache.add(url, 0, raw, total, etag, {"kind": "http-range-probe"})
        cached = self.cache.read(url, start, length)
        if cached is not None:
            return cached
        info = self.cache.info(url)
        raw, total, etag = self._fetch_range(url, start, length, if_match=info[1] if info else None)
        if info and (total, etag) != info:
            raise ValueError("Source total/ETag drift")
        self.cache.add(url, start, raw, total, etag, {"kind": "http-range"})
        return self.cache.read(url, start, length)


class CdnIndex:
    """Single-pass parsed ``Bundles2/_.index.bin`` retained on a temp file for repeated lookups."""

    def __init__(self, bundle, *, max_selected_raw=MAX_FACTS_SELECTED_RAW):
        self.max_selected_raw = max_selected_raw
        stream = client_index.Stream(bundle)
        (bundle_count,) = stream.unpack("<I")
        client_sources.integer(bundle_count, 1, client_index.MAX_BUNDLES, "index bundle count")
        bundles = []
        for _ in range(bundle_count):
            (name_len,) = stream.unpack("<I")
            client_sources.integer(name_len, 1, 256, "index bundle name length")
            name = stream.take(name_len).decode("ascii")
            (size,) = stream.unpack("<I")
            client_sources.integer(size, 1, MAX_BUNDLE_RAW, "indexed bundle raw bytes")
            bundles.append((name, size))
        (file_count,) = stream.unpack("<I")
        client_sources.integer(file_count, 1, client_index.MAX_FILES, "index file count")
        file_offset = stream.offset
        if file_offset + file_count * 20 + 24 > bundle.size:
            raise ValueError("File table exceeds index framing")
        records = tempfile.TemporaryFile()
        try:
            table_sha = hashlib.sha256()
            remaining = file_count
            while remaining:
                batch = min(50_000, remaining)
                data = stream.take(batch * 20)
                for _, bundle_idx, offset, size in struct.iter_unpack("<QIII", data):
                    if bundle_idx >= bundle_count or offset + size > bundles[bundle_idx][1]:
                        raise ValueError("File record exceeds indexed bundle bounds")
                records.write(data)
                table_sha.update(data)
                remaining -= batch
            (directories,) = stream.unpack("<I")
            client_sources.integer(directories, 1, 250_000, "index directory count")
            root_hash, _, _, _ = stream.unpack("<QIII")
            if stream.offset - 20 + directories * 20 >= bundle.size:
                raise ValueError("Directory table exceeds index framing")
            seed = client_index.seed_from_root(root_hash)
        except Exception:
            records.close()
            raise
        self.bundles = bundles
        self.seed = seed
        self._records = records
        self._selected_raw = {}
        self.framing = {
            "bundle_count": bundle_count,
            "file_count": file_count,
            "file_table_offset": file_offset,
            "file_table_bytes": file_count * 20,
            "file_table_sha256": table_sha.hexdigest(),
            "directory_count": directories,
            "first_directory_hash": root_hash,
            "hash_seed": seed,
            "parsed_prefix_bytes": stream.offset,
            "parsed_prefix_sha256": stream.sha.hexdigest(),
            "decoded_chunks": stream.chunks,
        }

    def close(self):
        if self._records is not None:
            self._records.close()
            self._records = None

    def locate_optional(self, paths):
        wanted = {}
        for name in paths:
            hashed = client_index.hash64(name.lower().encode("ascii"), self.seed)
            if hashed in wanted:
                raise ValueError(f"Requested resource hash collision: {name}")
            wanted[hashed] = name
        found, number = {}, 0
        self._records.seek(0)
        while data := self._records.read(1_000_000):
            for hashed, bundle_idx, offset, size in struct.iter_unpack("<QIII", data):
                if hashed in wanted:
                    name = wanted[hashed]
                    if name in found:
                        raise ValueError(f"Duplicate selected index hash: {name}")
                    client_sources.integer(size, 1, MAX_RESOURCE, f"selected resource bytes ({name})")
                    bundle_name, bundle_size = self.bundles[bundle_idx]
                    found[name] = {
                        "record_index": number,
                        "path_hash": hashed,
                        "bundle_index": bundle_idx,
                        "bundle_name": bundle_name,
                        "bundle_raw_bytes": bundle_size,
                        "offset": offset,
                        "length": size,
                    }
                number += 1
        missing = [name for name in paths if name not in found]
        for name, record in found.items():
            self._selected_raw[name] = record["length"]
        client_sources.integer(sum(self._selected_raw.values()), 0, self.max_selected_raw, "selected raw total")
        return found, missing

    def locate(self, paths):
        found, missing = self.locate_optional(paths)
        if missing:
            raise ValueError("Paths not found in CDN index: " + ", ".join(missing))
        return found


def read_bundle_slices(bundle, items):
    """Extract multiple ``(path, offset, length)`` slices from one ``Bundle`` with chunk caching."""
    chunk_cache = {}
    results = {}
    for path, start, length in sorted(items, key=lambda item: item[1]):
        client_sources.integer(length, 1, MAX_RESOURCE, "resource length")
        client_sources.integer(start, 0, bundle.size - length, "resource offset")
        first = start // bundle.chunk_size
        last = (start + length - 1) // bundle.chunk_size
        missing = [idx for idx in range(first, last + 1) if idx not in chunk_cache]
        pos = 0
        while pos < len(missing):
            run_start = missing[pos]
            run_end = run_start + 1
            pos += 1
            while (
                pos < len(missing)
                and missing[pos] == run_end
                and bundle.offsets[run_end + 1] - bundle.offsets[run_start] < bundle.ranges.request_cap
            ):
                run_end += 1
                pos += 1
            compressed = bundle.ranges.read(
                bundle.url,
                bundle.offsets[run_start],
                bundle.offsets[run_end] - bundle.offsets[run_start],
            )
            cursor = 0
            for idx in range(run_start, run_end):
                csize = bundle.sizes[idx]
                expected = min(bundle.chunk_size, bundle.size - idx * bundle.chunk_size)
                raw = bundle.decoder.decompress(compressed[cursor : cursor + csize], expected)
                if len(raw) != expected:
                    raise ValueError("Decoder result length mismatch")
                chunk_cache[idx] = raw
                cursor += csize
        assembled = bytearray()
        for idx in range(first, last + 1):
            raw_chunk = chunk_cache[idx]
            lo = max(start, idx * bundle.chunk_size) - idx * bundle.chunk_size
            hi = min(start + length, (idx + 1) * bundle.chunk_size) - idx * bundle.chunk_size
            assembled.extend(raw_chunk[lo:hi])
        data = bytes(assembled)
        if len(data) != length:
            raise ValueError(f"Assembled length mismatch for {path}")
        results[path] = data
    return results


class CdnFetcher:
    """Fetches client files from official PoE2 CDN using one parsed index and generation-scoped cache."""

    def __init__(
        self,
        patch,
        *,
        cache_root=None,
        budget_mib=DEFAULT_NETWORK_BUDGET_MIB,
        max_selected_raw=MAX_FACTS_SELECTED_RAW,
        max_cache_bytes=MAX_CACHE_BYTES,
        max_records=MAX_RECORDS,
        allowed_encoders=frozenset({8, 9, 12}),
        observation=None,
        decoder=None,
        decoder_pin=None,
        session=None,
        log=None,
    ):
        self.patch = numeric_patch(patch)
        self.base_url = f"https://{OFFICIAL_HOST}/{self.patch}/"
        self.cache_root = safe_path(cache_root or (DEFAULT_CACHE_ROOT / self.patch))
        self.cache = None
        self.max_selected_raw = max_selected_raw
        self.max_cache_bytes = max_cache_bytes
        self.max_records = max_records
        self.allowed_encoders = allowed_encoders
        self.decoder = decoder or client_sources.ExternalDecoder(
            sys.executable, DEFAULT_DECODER_LOCK, {"decoder": decoder_pin}
        )
        self.ranges = CdnRanges(None, self.base_url, budget_bytes=budget_mib * MIB, session=session)
        if observation is not None and (
            observation.get("version") != self.patch or observation.get("cdn") != self.base_url
        ):
            raise ValueError("Patch observation differs from the selected official CDN")
        self._log = log
        self._index = None
        self.generation = None

    def _emit(self, message):
        if self._log is not None:
            self._log(message)

    def __enter__(self):
        try:
            index_url = self.base_url + "Bundles2/_.index.bin"
            self._emit(f"reading index from {index_url}")
            header_raw, total, etag = self.ranges.probe(index_url, 0, INDEX_HEADER_BYTES)
            self.generation = index_generation(index_url, total, etag)
            self.cache = PrefixRangeCache(
                self.cache_root / "generations" / self.generation,
                self.base_url,
                max_cache_bytes=self.max_cache_bytes,
                max_records=self.max_records,
            )
            self.cache.select(index_url, total, etag)
            self.cache.add(index_url, 0, header_raw, total, etag, {"kind": "http-range-probe"})
            self.ranges.cache = self.cache
            index_bundle = client_sources.Bundle(index_url, self.ranges, self.decoder)
            self._index = CdnIndex(index_bundle, max_selected_raw=self.max_selected_raw)
            self._emit(
                f"index ready: {self._index.framing['bundle_count']} bundles, "
                f"{self._index.framing['file_count']} files "
                f"(HTTP requests: {self.ranges.requests}, downloaded: {self.ranges.downloaded / MIB:.1f} MiB)"
            )
        except BaseException:
            self.ranges.close()
            raise
        return self

    def __exit__(self, *_):
        if self._index is not None:
            self._index.close()
        self.ranges.close()

    def evidence(self):
        items = []
        if self._index is not None:
            items.append({"kind": "index-prefix", "sha256": self._index.framing["parsed_prefix_sha256"]})
        receipt = getattr(self.decoder, "receipt", None)
        if receipt is not None:
            stable = {key: receipt[key] for key in ("distribution", "version", "module_sha256", "uv_lock_sha256")}
            items.append({"kind": "decoder-receipt", "sha256": sha256(encoded(stable))})
        return items

    def _fetch_located(self, located):
        by_bundle = {}
        for path, record in located.items():
            by_bundle.setdefault(record["bundle_name"], []).append((path, record))
        fetched = {}
        for bundle_name in sorted(by_bundle):
            bundle_url = f"{self.base_url}Bundles2/{bundle_name}.bundle.bin"
            bundle = client_sources.Bundle(
                bundle_url, self.ranges, self.decoder, allowed_encoders=self.allowed_encoders
            )
            if bundle.size != by_bundle[bundle_name][0][1]["bundle_raw_bytes"]:
                raise ValueError(f"Indexed bundle size differs: {bundle_name}")
            slices = [(path, rec["offset"], rec["length"]) for path, rec in by_bundle[bundle_name]]
            extracted = read_bundle_slices(bundle, slices)
            for path, rec in by_bundle[bundle_name]:
                raw = extracted[path]
                fetched[path] = (
                    raw,
                    {
                        "bytes": len(raw),
                        "sha256": sha256(raw),
                        "bundle_url": bundle_url,
                        "uncompressed_offset": rec["offset"],
                        "uncompressed_length": rec["length"],
                    },
                )
        return fetched

    def fetch(self, paths):
        if self._index is None:
            raise ValueError("CdnFetcher must be entered before fetch()")
        return self._fetch_located(self._index.locate(paths))

    def fetch_optional(self, paths):
        if self._index is None:
            raise ValueError("CdnFetcher must be entered before fetch_optional()")
        located, missing = self._index.locate_optional(paths)
        return self._fetch_located(located), missing


class GgpkFetcher:
    """Fetches client files from a local PoE2 install directory or ``Content.ggpk``."""

    def __init__(self, client_path, *, file_system=None, max_selected_raw=MAX_FACTS_SELECTED_RAW):
        path = Path(client_path).resolve()
        if not (path.is_dir() or (path.is_file() and path.name == "Content.ggpk")):
            raise ValueError(f"Client path does not exist: {client_path}")
        self.root = path.parent if path.is_file() else path
        if file_system is None:
            from PyPoE.poe.file.file_system import FileSystem

            file_system = FileSystem(str(self.root))
        self.fs = file_system
        self.base_url = None
        self.max_selected_raw = max_selected_raw
        self._seen = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def fetch(self, paths):
        fetched = {}
        for path in paths:
            raw = self.fs.get_file(path)
            client_sources.integer(len(raw), 1, MAX_RESOURCE, f"ggpk resource bytes ({path})")
            entry = {"bytes": len(raw), "sha256": sha256(raw)}
            self._seen[path] = entry
            fetched[path] = (raw, entry)
        client_sources.integer(
            sum(entry["bytes"] for entry in self._seen.values()), 0, self.max_selected_raw, "selected raw total"
        )
        return fetched

    def fetch_optional(self, paths):
        fetched, missing = {}, []
        for path in paths:
            try:
                raw = self.fs.get_file(path)
            except FileNotFoundError:
                missing.append(path)
                continue
            client_sources.integer(len(raw), 1, MAX_RESOURCE, f"ggpk resource bytes ({path})")
            entry = {"bytes": len(raw), "sha256": sha256(raw)}
            self._seen[path] = entry
            fetched[path] = (raw, entry)
        client_sources.integer(
            sum(entry["bytes"] for entry in self._seen.values()), 0, self.max_selected_raw, "selected raw total"
        )
        return fetched, missing

    def evidence(self):
        return [{"kind": "client-ggpk-resources", "sha256": sha256(encoded(self._seen))}]
