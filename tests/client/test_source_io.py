"""Regression tests for RePoE.client.source_io read/write primitives.

Platform-independent behaviour runs everywhere; the Windows tests exercise the
non-following reparse-point boundary with real junctions, the CRT binary fd
and CREATE_NEW exclusivity on a real NTFS directory.
"""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from RePoE.client import source_io


class SourceIoCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)


class ReadFileTests(SourceIoCase):
    def test_reads_exact_bytes_without_translation(self):
        path = self.root / "input.bin"
        payload = "原文\r\nsecond\n".encode()
        path.write_bytes(payload)
        self.assertEqual(source_io.read_file(path, len(payload)), payload)

    def test_cap_is_enforced_by_size_and_by_content(self):
        path = self.root / "input.bin"
        path.write_bytes(b"0123456789")
        with self.assertRaisesRegex(ValueError, "not a bounded regular file"):
            source_io.read_file(path, 9)
        # A regular file exactly at the cap reads fully.
        self.assertEqual(source_io.read_file(path, 10), b"0123456789")

    def test_directories_are_not_regular_files(self):
        with self.assertRaises((ValueError, OSError)):
            source_io.read_file(self.root, 1024)

    def test_symlinked_file_is_refused(self):
        target = self.root / "target.bin"
        target.write_bytes(b"data")
        link = self.root / "link.bin"
        try:
            link.symlink_to(target)
        except OSError as error:
            self.skipTest(f"Symlink privilege unavailable: {error}")
        with self.assertRaises((ValueError, OSError)):
            source_io.read_file(link, 1024)
        with self.assertRaisesRegex(ValueError, "[Ss]ymlink"):
            source_io.safe_path(link)

    def test_symlinked_parent_is_refused(self):
        real = self.root / "real"
        real.mkdir()
        (real / "target.bin").write_bytes(b"data")
        alias = self.root / "alias"
        try:
            alias.symlink_to(real, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"Symlink privilege unavailable: {error}")
        with self.assertRaisesRegex(ValueError, "[Ss]ymlink"):
            source_io.read_file(alias / "target.bin", 1024)
        with self.assertRaisesRegex(ValueError, "[Ss]ymlink"):
            source_io.write_new(alias / "new.bin", b"data")


class WriteNewTests(SourceIoCase):
    def test_writes_exact_bytes_and_refuses_replacement(self):
        path = self.root / "nested" / "receipt.json"
        payload = b'{"complete":true}\n'
        source_io.write_new(path, payload)
        self.assertEqual(path.read_bytes(), payload)
        with self.assertRaises(FileExistsError):
            source_io.write_new(path, b"replacement")
        self.assertEqual(path.read_bytes(), payload)

    def test_a_failed_write_removes_only_its_own_file(self):
        path = self.root / "receipt.json"

        class FailingStream:
            def __init__(self, fd, mode):
                self.fd = fd

            def __enter__(self):
                return self

            def __exit__(self, *args):
                os.close(self.fd)

            def write(self, raw):
                os.write(self.fd, raw[:3])
                raise OSError("simulated interruption")

        with patch.object(source_io.os, "fdopen", FailingStream), self.assertRaisesRegex(OSError, "simulated"):
            source_io.write_new(path, b"completion")
        self.assertFalse(path.exists())


@unittest.skipUnless(os.name == "nt", "Windows reparse-point and CRT fd behaviour")
class WindowsTests(SourceIoCase):
    def test_read_round_trips_crlf_bytes_verbatim(self):
        path = self.root / "input.bin"
        payload = b"one\r\ntwo\r\n"
        path.write_bytes(payload)
        self.assertEqual(source_io.read_file(path, len(payload)), payload)

    def test_junctioned_parent_is_refused_for_read_and_write(self):
        real = self.root / "real"
        real.mkdir()
        (real / "target.bin").write_bytes(b"data")
        junction = self.root / "junction"
        import subprocess

        # Junctions need no privilege on Windows, unlike symlinks.
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(real)],
            capture_output=True,
        )
        if result.returncode:
            self.skipTest(f"mklink /J unavailable: {result.stderr.decode(errors='replace')}")
        with self.assertRaisesRegex(ValueError, "Reparse"):
            source_io.safe_path(junction / "target.bin")
        with self.assertRaises((ValueError, OSError)):
            source_io.read_file(junction / "target.bin", 1024)
        with self.assertRaises((ValueError, OSError)):
            source_io.write_new(junction / "new.bin", b"data")
        self.assertFalse((real / "new.bin").exists())

    def test_final_reparse_point_is_never_followed(self):
        target = self.root / "target.bin"
        target.write_bytes(b"data")
        link = self.root / "hard-or-sym.bin"
        try:
            link.symlink_to(target)
        except OSError as error:
            self.skipTest(f"Symlink privilege unavailable: {error}")
        with self.assertRaises((ValueError, OSError)):
            source_io.read_file(link, 1024)

    def test_exclusive_write_refuses_any_existing_name(self):
        path = self.root / "receipt.json"
        path.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            source_io.write_new(path, b"replacement")
        self.assertEqual(path.read_bytes(), b"existing")
        target = self.root / "elsewhere.bin"
        target.write_bytes(b"data")
        link = self.root / "link.bin"
        try:
            link.symlink_to(target)
        except OSError as error:
            self.skipTest(f"Symlink privilege unavailable: {error}")
        with self.assertRaisesRegex(ValueError, "[Ss]ymlink"):
            source_io.write_new(link, b"replacement")
        self.assertTrue(link.is_symlink())
        self.assertEqual(target.read_bytes(), b"data")

    def test_write_crlf_bytes_verbatim(self):
        path = self.root / "receipt.json"
        payload = b"line\r\nnext\n"
        source_io.write_new(path, payload)
        self.assertEqual(path.read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
