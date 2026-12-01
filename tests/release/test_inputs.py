"""Offline tests for RePoE.release.inputs: deterministic input packaging and validation.

The inputs/<patch>-<n> publish entry point is retired; publication coverage
lives in tests/release/test_facts_publish.py. These tests cover what capture
tooling keeps using: package(), collect(), staging() and receipt_problems().
"""

import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from RePoE.client import export_receipt
from RePoE.native import crafting_facts
from RePoE.release.pins import decode, encoded, pin, write_zip
from RePoE.release import china_text, inputs, publish
from tests.client.test_export_receipt import DIRTY, candidate, receipt_for, sibling
from tests.release.test_publish import GitRepoCase, Runner, git

TARGET = {"game": "poe2", "game_patch": "9.9", "realm": "international"}


def zip_bytes(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, raw in members.items():
            archive.writestr(name, raw)
    return buffer.getvalue()


def tree(root, files):
    for name, raw in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(raw)
    return root


def receipted(files, **identity):
    """``files`` plus the export receipt beside each candidate directory, exported from ``identity``."""
    receipts = {
        export_receipt.receipt_name(name.rpartition("/")[0]): receipt_for(raw, **identity)
        for name, raw in files.items()
        if name.endswith("/manifest.json")
    }
    return {**files, **receipts}


def china_files():
    """The documented descriptions:candidate / tables:candidate layout, without any raw resources."""
    files = {
        "capture/capture-receipt.json": encoded({"schema": "repoe-client-capture-receipt/v1"}),
        "capture/request.json": encoded({"schema": "repoe-client-capture-request/v1", "resources": []}),
        "capture/SHA256SUMS": b"a" * 64 + b"  Bundles2/_.index.bin\n",
    }
    candidates = {
        "stat-descriptions/china": (
            "repoe-native-descriptions/v1",
            {"descriptions.json": b"{}\n", "diagnostics.json": b"{}\n"},
        ),
        "display-tables/default": ("repoe-native-tables/v1", {"tables.json": b"{}\n"}),
        "display-tables/simplified-chinese": ("repoe-localized-tables/v1", {"tables.json": b"{}\n"}),
    }
    for directory, (format_, payloads) in candidates.items():
        payloads = {**payloads, "source-lock.json": b'{"schema_version": 1}\n'}
        files.update({f"{directory}/{name}": raw for name, raw in payloads.items()})
        files[f"{directory}/manifest.json"] = candidate(
            format_, {**TARGET, "realm": "china"}, files={name: pin(raw) for name, raw in payloads.items()}
        )
    return receipted(files)


def crafting_files(receipted_=True, **receipt_identity):
    """A minimal crafting export directory: its own manifest, one payload, the sibling receipt."""
    payload = b'{"crafting": true}\n'
    manifest = {
        "format": crafting_facts.FORMAT,
        "source_identity": TARGET,
        export_receipt.FIELD: export_receipt.SCHEMA,
        "producer": {"exporter": "RePoE.native.crafting_facts", "files": {}},
        "input_package": {"manifest": pin(b"facts input manifest")},
        "files": {"crafting.json": pin(payload)},
    }
    manifest_raw = encoded(manifest)
    files = {"manifest.json": manifest_raw, "crafting.json": payload}
    receipt = decode(receipt_for(manifest_raw, **receipt_identity))
    return files, receipt


class ChinaPublishTest(GitRepoCase):
    def test_public_cli_stages_derived_assets_on_its_own_channel(self):
        root = Path(self.temporary.name)
        commit = git(self.repo, "rev-parse", "HEAD").strip()
        source = tree(root / "capture", receipted(china_files(), commit=commit))
        output = io.StringIO()
        runner = Runner(self.repo)
        with contextlib.redirect_stdout(output):
            china_text.main(
                [
                    "--repo",
                    str(self.repo),
                    "--stage",
                    str(root / "stage"),
                    "--patch",
                    "9.9",
                    "--dir",
                    str(source),
                    "--dry-run",
                ],
                runner=runner,
            )
        runner.assert_no_publication(self)
        self.assertIn("tag: china-text/9.9-1", output.getvalue())
        assets = root / "stage/china-text-poe2-9.9/assets"
        self.assertEqual({p.name for p in assets.iterdir()}, {"repoe-china-text-9.9.zip", "SHA256SUMS"})


class PackageTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.files = {"facts/a.json": b"{}\n", "supplement/b/c.json": b"[1]\n"}
        self.source = tree(self.root / "source", self.files)

    def tearDown(self):
        self.temporary.cleanup()

    def test_package_bytes_depend_only_on_the_files(self):
        first = inputs.stage({"ordinary": self.source}, TARGET, self.root / "one")
        os.utime(self.source / "facts/a.json", (1, 1))
        copy = tree(self.root / "copy", self.files)
        second = inputs.stage({"ordinary": copy}, TARGET, self.root / "two")
        self.assertEqual(first["assets"], second["assets"])
        spec = first["packages"]["ordinary"]
        self.assertEqual(spec["asset"], "repoe-input-ordinary-9.9.zip")
        self.assertEqual(list(first["assets"]), ["SHA256SUMS", "repoe-input-ordinary-9.9.zip"])
        with zipfile.ZipFile(self.root / "one/assets" / spec["asset"]) as archive:
            self.assertEqual(archive.namelist(), ["facts/a.json", "manifest.json", "supplement/b/c.json"])
            manifest = decode(archive.read("manifest.json"))
        self.assertEqual(manifest["schema"], "repoe-release-input/v1")
        self.assertEqual(manifest["files"], {name: pin(raw) for name, raw in self.files.items()})
        with zipfile.ZipFile(self.root / "one/assets" / spec["asset"]) as archive:
            self.assertEqual(spec["manifest"], pin(archive.read("manifest.json")))
            self.assertEqual(spec["expanded_bytes"], sum(info.file_size for info in archive.infolist()))

    def test_lock_entries_pin_the_staged_packages(self):
        staged = inputs.stage({"ordinary": self.source}, TARGET, self.root / "stage")
        entries = inputs.lock_entries(staged, "inputs/9.9-1")
        (entry,) = entries.values()
        self.assertEqual((entry["repository"], entry["tag"]), ("ackness/repoe", "inputs/9.9-1"))
        self.assertEqual(entry["asset"], staged["packages"]["ordinary"]["asset"])
        self.assertEqual(entry["sha256"], staged["packages"]["ordinary"]["sha256"])
        raw = (self.root / "stage/assets" / entry["asset"]).read_bytes()
        self.assertEqual(pin(raw), {k: entry[k] for k in ("bytes", "sha256")})

    def test_crafting_export_keeps_its_manifest_and_supplies_the_lock_fields(self):
        files, receipt = crafting_files()
        source = tree(self.root / "crafting", files)
        sibling(source).write_bytes(encoded(receipt))
        staged = inputs.stage({"crafting": source}, TARGET, self.root / "crafting-stage", tag="inputs/9.9-1")
        spec = staged["packages"]["crafting"]
        for key in ("publication", "producer", "input_manifest", "export_receipt"):
            self.assertIn(key, spec)
        self.assertEqual(spec["publication"], "published")
        self.assertEqual(spec["producer"], decode(files["manifest.json"])["producer"])
        self.assertEqual(spec["export_receipt"], receipt)
        self.assertEqual(staged["receipts"], {"crafting:export_receipt": receipt})
        archive_path = staged["directory"] / "assets" / spec["asset"]
        with zipfile.ZipFile(archive_path) as archive:
            self.assertEqual(set(archive.namelist()), set(files))
            self.assertEqual(archive.read("manifest.json"), files["manifest.json"])
        # The exported manifest bytes pin the payload: changing it refuses the package.
        sibling(source).unlink()
        with self.assertRaises(FileNotFoundError):
            inputs.stage({"crafting": source}, TARGET, self.root / "missing-crafting-receipt")
        sibling(source).write_bytes(encoded(receipt))
        (source / "crafting.json").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Member size mismatch|Byte pin mismatch"):
            inputs.stage({"crafting": source}, TARGET, self.root / "refused-crafting")

    def test_crafting_source_identity_must_match_the_target(self):
        files, receipt = crafting_files()
        for key, actual in (("game_patch", "8.8"), ("realm", "china")):
            with self.subTest(key=key, actual=actual):
                identity = {**TARGET, key: actual}
                manifest = decode(files["manifest.json"])
                manifest["source_identity"] = identity
                manifest_raw = encoded(manifest)
                changed = {**files, "manifest.json": manifest_raw}
                source = tree(self.root / f"crafting-{key}", changed)
                sibling(source).write_bytes(receipt_for(manifest_raw))
                with self.assertRaisesRegex(ValueError, f"source_identity.{key}: expected"):
                    inputs.stage({"crafting": source}, TARGET, self.root / f"crafting-{key}-stage")

    def test_candidate_patch_and_realm_are_checked_in_every_package_and_envelope(self):
        manifests = (
            ("facts/manifest.json", "repoe-native-facts/v4"),
            ("base-items/supplement/manifest.json", "repoe-item-inheritance/v1"),
            ("passive-tree/supplement/manifest.json", "repoe-native-tables/v1"),
            ("stat-descriptions/item-descriptions/manifest.json", "repoe-native-descriptions/v1"),
            ("display-tables/traditional-chinese/manifest.json", "repoe-localized-tables/v1"),
        )
        for depth in (0, 1, 2):
            for member, format_ in manifests:
                for key, actual in (("game_patch", "8.8"), ("realm", "china"), ("game_patch", None)):
                    with self.subTest(depth=depth, member=member, key=key, actual=actual):
                        source = tree(self.root / "candidates", {"keep.json": b"{}"})
                        identity = {**TARGET, key: actual}
                        if actual is None:
                            del identity[key]
                        raw = encoded({"format": format_, "source_identity": identity})
                        if depth:
                            path = source / "ordinary-input.ZIP"
                            members = {member: raw}
                            for _ in range(depth - 1):
                                members = {"inner.zip": zip_bytes(members)}
                            write_zip(path, members)
                            expected_file = f"{path}!" + "inner.zip!" * (depth - 1) + member
                        else:
                            tree(source, {member: raw})
                            expected_file = str(source / member)
                        with self.assertRaises(ValueError) as error:
                            inputs.stage({"ordinary": source}, TARGET, self.root / "candidate-stage")
                        self.assertIn(expected_file, str(error.exception))
                        self.assertIn(f"expected {TARGET[key]!r}, actual {actual!r}", str(error.exception))
                        if depth:
                            path.unlink()
                        else:
                            (source / member).unlink()
        # All supported candidates can share one target, including additional packages.
        good = receipted({member: candidate(format_) for member, format_ in manifests})
        source = tree(self.root / "valid-candidates", good)
        staged = inputs.stage({"ordinary": self.source, "supplements": source}, TARGET, self.root / "valid-stage")
        self.assertEqual(
            sorted(staged["receipts"]),
            sorted(f"supplements:{name}" for name in good if name.endswith(export_receipt.SUFFIX)),
        )

    def test_a_new_candidate_needs_the_field_and_the_receipt_that_pins_its_manifest(self):
        member, beside = "facts/manifest.json", "facts.export-receipt.json"
        manifest = candidate("repoe-native-facts/v4")
        files = {
            member: manifest,
            beside: receipt_for(manifest),
            # Embedded copies are payloads; a historical envelope zip keeps its frozen producer identity.
            "player/parent-manifest.json": manifest,
            "player/input-manifest.json": encoded({"format": "repoe-native-facts/v4", "source_identity": TARGET}),
        }
        stripped = encoded({"format": "repoe-native-facts/v4", "source_identity": TARGET})
        # The pairing rule itself is tested in tests/client/test_export_receipt.py; here, that packaging applies it
        # with the exporters' formats, so a new export stripped of the field is not taken for a historical one.
        for number, (message, change) in enumerate(
            (
                (f"ordinary: {member}: no export receipt {beside}", {beside: None}),
                (f"ordinary: {member}: candidate manifest lacks producer_receipt", {member: stripped}),
            )
        ):
            with self.subTest(message=message):
                changed = {name: raw for name, raw in {**files, **change}.items() if raw is not None}
                with self.assertRaisesRegex(ValueError, message):
                    inputs.stage({"ordinary": tree(self.root / f"case-{number}", changed)}, TARGET, self.root / "out")
        # Staging accepts a rehearsal, so it can be built and served locally; publishing it is refused.
        rehearsal = {**files, beside: receipt_for(manifest, rehearsal=True, dirty_paths=DIRTY)}
        staged = inputs.stage({"ordinary": tree(self.root / "rehearsal", rehearsal)}, TARGET, self.root / "out")
        self.assertEqual(publish.unpublishable(staged["receipts"]), [f"ordinary:{beside} is a rehearsal"])

    def test_every_export_format_requires_a_receipt_including_inside_an_archive(self):
        for index, format_ in enumerate(sorted(export_receipt.FORMATS)):
            for nested in (False, True):
                with self.subTest(format=format_, nested=nested):
                    raw = encoded({"format": format_, "source_identity": TARGET})
                    source = self.root / f"stripped-{index}-{nested}"
                    files = {"candidate/manifest.json": raw}
                    if nested:
                        source.mkdir()
                        write_zip(source / "envelope.ZIP", files)
                    else:
                        tree(source, files)
                    with self.assertRaisesRegex(ValueError, "candidate/manifest.json: no export receipt"):
                        inputs.stage({"ordinary": source}, TARGET, self.root / "stripped-stage")
        # A copied receipt keeps its rehearsal flag through archive packaging.
        manifest = candidate()
        source = self.root / "nested-rehearsal"
        source.mkdir()
        write_zip(
            source / "envelope.zip", receipted({"candidate/manifest.json": manifest}, rehearsal=True, dirty_paths=DIRTY)
        )
        staged = inputs.stage({"ordinary": source}, TARGET, self.root / "nested-stage")
        self.assertEqual(
            publish.unpublishable(staged["receipts"]),
            ["ordinary:envelope.zip!candidate.export-receipt.json is a rehearsal"],
        )
        # A bare candidate at an archive root is not a release package manifest.
        (source / "envelope.zip").unlink()
        write_zip(source / "envelope.zip", {"manifest.json": manifest})
        with self.assertRaisesRegex(ValueError, "envelope.zip!manifest.json: candidate manifest must be inside"):
            inputs.stage({"ordinary": source}, TARGET, self.root / "bare-stage")

    def test_refuses_dot_files_unreadable_directories_and_overlapping_stages(self):
        (self.source / ".complete").write_text("x")
        with self.assertRaisesRegex(ValueError, "Dot file in an input"):
            inputs.collect(self.source)
        (self.source / ".complete").unlink()
        (self.source / ".git").mkdir()
        with self.assertRaisesRegex(ValueError, "Dot directory in an input"):
            inputs.collect(self.source)
        (self.source / ".git").rmdir()
        with mock.patch.object(os, "scandir", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                inputs.collect(self.source)
        with self.assertRaisesRegex(ValueError, "is inside the input"):
            inputs.stage({"ordinary": self.source}, TARGET, self.source / "stage")
        with self.assertRaisesRegex(ValueError, "is inside the stage"):
            inputs.stage({"ordinary": self.root / "stage/source"}, TARGET, self.root / "stage")
        # Through a symlink too (resolved paths).
        (self.root / "alias").symlink_to(self.source)
        with self.assertRaisesRegex(ValueError, "is inside the input"):
            inputs.stage({"ordinary": self.root / "alias"}, TARGET, self.source / "stage")

    def test_refuses_symlinks_and_a_reserved_manifest(self):
        (self.source / "link.json").symlink_to(self.source / "facts/a.json")
        with self.assertRaisesRegex(ValueError, "Not a regular file"):
            inputs.collect(self.source)
        (self.source / "link.json").unlink()
        (self.source / "manifest.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "reserved"):
            inputs.collect(self.source)
        with self.assertRaisesRegex(ValueError, "Invalid input package name"):
            inputs.package("bad-name", self.source, TARGET, self.root)

    def test_china_text_accepts_the_current_derived_package_layout(self):
        files = china_files()
        source = tree(self.root / "china-text", files)
        staged = inputs.stage({"china_text": source}, {**TARGET, "realm": "china"}, self.root / "china-stage")
        spec = staged["packages"]["china_text"]
        with zipfile.ZipFile(staged["directory"] / "assets" / spec["asset"]) as archive:
            self.assertEqual(set(archive.namelist()), {*files, "manifest.json"})
            self.assertEqual(decode(archive.read("manifest.json"))["files"], {n: pin(r) for n, r in files.items()})

    def test_china_text_refuses_a_capture_directory_before_staging(self):
        source = tree(
            self.root / "capture",
            {
                "raw/Data/StatDescriptions/gem_stat_descriptions.csd": b"raw CSD",
                "raw/Data/Balance/GemEffects.datc64": b"raw DAT",
                "capture-receipt.json": b"{}\n",
                "source-lock.json": b"{}\n",
            },
        )
        out = self.root / "refused-stage"
        with self.assertRaisesRegex(ValueError, r"china_text: unexpected file capture-receipt.json"):
            inputs.stage({"china_text": source}, TARGET, out)
        self.assertFalse(out.exists())

    def test_china_text_refuses_any_extra_member_and_names_it(self):
        for number, member in enumerate(
            (
                "raw/Data/StatDescriptions/gem_stat_descriptions.csd",
                "display-tables/default/GemEffects.datc64",
                "capture/Bundles2/_.index.bin",
                "capture/capture.json",
                "stat-descriptions/china/unknown.json",
            )
        ):
            with self.subTest(member=member):
                source = tree(self.root / f"unsafe-{number}", {**china_files(), member: b"raw client bytes"})
                with self.assertRaises(ValueError) as error:
                    inputs.package("china_text", source, TARGET, self.root)
                self.assertIn(f"china_text: unexpected file {member};", str(error.exception))
                self.assertFalse((self.root / inputs.asset_name("china_text", TARGET["game_patch"])).exists())

    def test_china_text_requires_complete_pinned_candidates_and_receipts(self):
        source = tree(self.root / "china-text", china_files())
        member = "display-tables/default/tables.json"
        (source / member).unlink()
        with self.assertRaisesRegex(ValueError, f"missing derived file {member}"):
            inputs.collect(source, "china_text")
        (source / member).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "derived file pins differ in display-tables/default/manifest.json"):
            inputs.collect(source, "china_text")
        tree(source, china_files())
        (source / "capture/capture-receipt.json").write_bytes(b"not JSON")
        with self.assertRaisesRegex(ValueError, "invalid derived file capture/capture-receipt.json"):
            inputs.collect(source, "china_text")
        tree(source, china_files())
        # One export receipt per candidate directory, derived from the candidate list.
        for directory in inputs.CHINA_CANDIDATES:
            beside = source / export_receipt.receipt_name(directory)
            original = beside.read_bytes()
            beside.unlink()
            with self.assertRaisesRegex(ValueError, f"missing derived file {directory}.export-receipt.json"):
                inputs.collect(source, "china_text")
            beside.write_bytes(original.replace(b'"china"', b'"international"'))
            with self.assertRaisesRegex(ValueError, f"china_text: {directory}/manifest.json: receipt target differs"):
                inputs.stage({"china_text": source}, {**TARGET, "realm": "china"}, self.root / "refused")
            beside.write_bytes(original)


class StagingTest(unittest.TestCase):
    """The staging swap keeps the previous successful stage for later validation."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = tree(self.root / "source", {"a.json": b"{}\n"})

    def tearDown(self):
        self.temporary.cleanup()

    def stage(self):
        return inputs.stage({"ordinary": self.source}, TARGET, self.root / "stage", tag="inputs/9.9-1")

    def test_failed_packaging_keeps_the_previous_successful_stage(self):
        self.stage()
        directory = self.root / "stage"
        before = {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
        invalid = tree(self.root / "invalid", {"manifest.json": b"{}"})
        with self.assertRaisesRegex(ValueError, "manifest.json is reserved"):
            inputs.stage({"ordinary": self.source, "later": invalid}, TARGET, directory)
        after = {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        rename = Path.rename

        def fail_swap(path, target):
            if path.name == "pending":
                raise OSError("swap failed")
            return rename(path, target)

        with mock.patch.object(Path, "rename", fail_swap), self.assertRaises(OSError):
            inputs.stage({"ordinary": self.source}, TARGET, directory, tag="inputs/9.9-1")
        self.assertEqual(
            {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}, before
        )
        # A retry succeeds: the failed swap never half-replaced the stage.
        restaged = inputs.stage({"ordinary": self.source}, TARGET, directory, tag="inputs/9.9-2")
        self.assertIn("inputs/9.9-2", (directory / "release-notes.md").read_text())
        self.assertNotEqual(restaged["assets"]["SHA256SUMS"], before[Path("assets/SHA256SUMS")])

    def test_staging_replaces_only_its_own_directory(self):
        foreign = self.root / "foreign"
        foreign.mkdir()
        (foreign / "keep.txt").write_text("x")
        with self.assertRaisesRegex(ValueError, "non-publish directory"):
            inputs.stage({"ordinary": self.source}, TARGET, foreign)
        self.assertTrue((foreign / "keep.txt").exists())
        inputs.stage({"ordinary": self.source}, TARGET, self.root / "stage")
        inputs.stage({"ordinary": self.source}, TARGET, self.root / "stage")  # its own: replaced


class ReceiptProblemsTest(GitRepoCase):
    """receipt_problems: rehearsal/dirty refusals plus export-commit ancestry against origin/master."""

    def setUp(self):
        super().setUp()
        self.head = git(self.repo, "rev-parse", "HEAD").strip()

    def receipt(self, **identity):
        manifest = candidate("repoe-native-facts/v4")
        raw = receipt_for(manifest, **{"commit": self.head, **identity})
        return {"ordinary:facts.export-receipt.json": decode(raw)}

    def test_clean_receipts_from_master_commits_pass(self):
        self.assertEqual(inputs.receipt_problems(self.repo, self.receipt()), [])

    def test_rehearsal_or_dirty_receipts_are_listed(self):
        problems = inputs.receipt_problems(self.repo, self.receipt(rehearsal=True, dirty_paths=DIRTY))
        self.assertEqual(problems, ["ordinary:facts.export-receipt.json is a rehearsal"])
        problems = inputs.receipt_problems(self.repo, self.receipt(rehearsal=True))
        self.assertEqual(problems, ["ordinary:facts.export-receipt.json is a rehearsal"])

    def test_export_commits_must_be_on_origin_master(self):
        unpushed = self.commit("unpushed.txt")
        git(self.repo, "reset", "-q", "--hard", self.head)
        problems = inputs.receipt_problems(self.repo, self.receipt(commit=unpushed))
        self.assertEqual(
            problems,
            [f"export commit {unpushed} is not on origin/master (1 receipts, e.g. ordinary:facts.export-receipt.json)"],
        )
        problems = inputs.receipt_problems(self.repo, self.receipt(commit="e" * 40))
        self.assertRegex(problems[0], f"export commit {'e' * 40} cannot be checked against origin/master")


if __name__ == "__main__":
    unittest.main()
