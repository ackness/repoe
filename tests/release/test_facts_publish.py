"""Offline tests for RePoE.release.facts_publish: the facts/<patch>-<n> publish flow.

Extraction is replaced by a local fixture: the complete neutral facts layout
from tests/release/test_facts_archive, zipped exactly as facts:extract writes
it, so the real ``facts_archive.validate_facts`` runs end to end. Git runs
against a temporary bare origin; ``gh`` is a scripted stub. Nothing touches
the network or a real remote.
"""

import contextlib
import io
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock
import zipfile

from RePoE.client import export_receipt
from RePoE.release.pins import decode, pin, runtime_encoded, sha256, write_zip
from RePoE.release import facts_archive, facts_extract, facts_publish, publish
from tests.release.test_facts_archive import TARGET, TREE, TREE_BYTES, neutral_members, release_members
from tests.release.test_publish import GitRepoCase, Runner, git

PATCH = TARGET["game_patch"]


def reidentity(files, *, commit, rehearsal=False):
    """Rewrite every export receipt as exported from ``commit`` (rehearsal or clean)."""
    identity = {
        "repository": export_receipt.REPOSITORY,
        "commit": commit,
        "dirty": bool(rehearsal),
        "dirty_paths": list(rehearsal and ("RePoE/native/x.py",) or ()),
    }
    changed = dict(files)
    for name, raw in files.items():
        if name.endswith(export_receipt.SUFFIX):
            directory = name[: -len(export_receipt.SUFFIX)]
            exporter = decode(raw)["exporter"]
            changed[name] = export_receipt.receipt_bytes(
                files[f"{directory}/manifest.json"], exporter, identity, rehearsal
            )
    return changed


def extract_dir(root, target, commit, *, rehearsal=False):
    """Write a facts:extract output directory: the zip, SHA256SUMS and facts-summary.json."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    members = reidentity(neutral_members(), commit=commit, rehearsal=rehearsal)
    archive_members = release_members("facts", members)
    out = root / "extract"
    out.mkdir()
    asset = facts_extract.asset_name(target["game_patch"])
    write_zip(out / asset, archive_members)
    spec = {
        "asset": asset,
        **pin((out / asset).read_bytes()),
        "manifest": pin(archive_members["manifest.json"]),
        "expanded_bytes": sum(len(raw) for raw in archive_members.values()),
    }
    # Byte-written like facts_extract: verification compares raw bytes, so newline translation must never apply.
    (out / "SHA256SUMS").write_bytes(publish.sha256sums({asset: spec["sha256"]}).encode("ascii"))
    sub = {}
    for key in facts_archive.GROUPS:
        sub[key] = pin(members[f"{key}/manifest.json"])
    summary = {
        "schema": facts_extract.SUMMARY_SCHEMA,
        "target": target,
        "backend": {"kind": "test"},
        "package": spec,
        "sub_manifests": sub,
        "receipt_count": sum(name.endswith(export_receipt.SUFFIX) for name in members),
        "rehearsal": rehearsal,
    }
    (out / "facts-summary.json").write_bytes(runtime_encoded(summary))
    return out, summary


class TreeReferenceCase(unittest.TestCase):
    """Every test pins the official-tree lookup to the fixture bytes, like test_facts_archive."""

    def setUp(self):
        patcher = mock.patch.object(facts_archive, "_tree_reference", return_value=(TREE, sha256(TREE_BYTES)))
        patcher.start()
        self.addCleanup(patcher.stop)


class VerifyTest(TreeReferenceCase):
    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_verifies_a_complete_extract_directory_with_the_real_validate_facts(self):
        out, summary = extract_dir(self.root, TARGET, "c" * 40)
        patch, zip_path, spec, receipts, read = facts_publish.verify_facts_directory(out)
        self.assertEqual(patch, PATCH)
        self.assertEqual(zip_path.name, "repoe-facts-0.5.5.8.zip")
        self.assertEqual(read["package"]["sha256"], summary["package"]["sha256"])
        self.assertEqual(len(receipts), 11)
        self.assertIn("facts.export-receipt.json", receipts)
        self.assertEqual(receipts["facts.export-receipt.json"]["producer"]["commit"], "c" * 40)

    def test_outer_identity_and_pin_checks(self):
        out, _ = extract_dir(self.root, TARGET, "c" * 40)
        # A corrupted zip pin in the summary refuses before any archive reading.
        summary = decode((out / "facts-summary.json").read_bytes())
        summary["package"]["sha256"] = "0" * 64
        (out / "facts-summary.json").write_bytes(runtime_encoded(summary))
        with self.assertRaisesRegex(ValueError, "differs from facts-summary.json"):
            facts_publish.verify_facts_directory(out)
        # A truncated SHA256SUMS refuses.
        out, _ = extract_dir(self.root / "second", TARGET, "c" * 40)
        (out / "SHA256SUMS").write_text("")
        with self.assertRaisesRegex(ValueError, "SHA256SUMS differs"):
            facts_publish.verify_facts_directory(out)
        # A foreign schema refuses.
        out, _ = extract_dir(self.root / "third", TARGET, "c" * 40)
        summary = decode((out / "facts-summary.json").read_bytes())
        summary["schema"] = "other/v1"
        (out / "facts-summary.json").write_bytes(runtime_encoded(summary))
        with self.assertRaisesRegex(ValueError, "unexpected summary schema"):
            facts_publish.verify_facts_directory(out)

    def test_summary_cannot_substitute_a_root_manifest_pin(self):
        out, summary = extract_dir(self.root, TARGET, "c" * 40)
        summary["package"]["manifest"]["sha256"] = "0" * 64
        (out / "facts-summary.json").write_bytes(runtime_encoded(summary))
        with self.assertRaisesRegex(ValueError, "manifest pin differs"):
            facts_publish.verify_facts_directory(out)

    def test_validate_facts_errors_refuse_the_directory(self):
        out, _ = extract_dir(self.root, TARGET, "c" * 40)
        asset = out / "repoe-facts-0.5.5.8.zip"
        # Drop a payload inside the zip: validate_facts catches the inventory change.
        with zipfile.ZipFile(asset) as archive:
            members = {name: archive.read(name) for name in archive.namelist() if name != "facts/skills.json"}
        asset.unlink()
        write_zip(asset, members)
        # Repin the zip in the summary so only the archive-internal check can catch it.
        summary = decode((out / "facts-summary.json").read_bytes())
        summary["package"]["bytes"], summary["package"]["sha256"] = (
            pin(asset.read_bytes())["bytes"],
            pin(asset.read_bytes())["sha256"],
        )
        (out / "facts-summary.json").write_bytes(runtime_encoded(summary))
        (out / "SHA256SUMS").write_bytes(publish.sha256sums({asset.name: summary["package"]["sha256"]}).encode("ascii"))
        with self.assertRaisesRegex(ValueError, "inventory|missing|Mismatch|mismatch"):
            facts_publish.verify_facts_directory(out)

    def test_a_staged_publish_directory_verifies_from_its_assets(self):
        out, _ = extract_dir(self.root, TARGET, "c" * 40)
        staged_dir = self.root / "staged"
        with facts_publish.stage_facts(out, staged_dir, "facts/0.5.5.8-1"):
            pass
        patch, zip_path, _, receipts, _ = facts_publish.verify_facts_directory(staged_dir)
        self.assertEqual(patch, PATCH)
        self.assertEqual(zip_path.parent.name, "assets")
        self.assertEqual(len(receipts), 11)

    def test_sha256sums_is_byte_written_and_rejects_crlf_translation(self):
        # Windows newline translation once wrote CRLF here; verification reads raw bytes and must refuse it.
        out, summary = extract_dir(self.root, TARGET, "c" * 40)
        staged_dir = self.root / "staged"
        with facts_publish.stage_facts(out, staged_dir, "facts/0.5.5.8-1"):
            pass
        asset = "repoe-facts-0.5.5.8.zip"
        expected = publish.sha256sums({asset: summary["package"]["sha256"]}).encode("ascii")
        sums = (staged_dir / "assets/SHA256SUMS").read_bytes()
        self.assertEqual(sums, expected)
        self.assertNotIn(b"\r", sums)
        (staged_dir / "assets/SHA256SUMS").write_bytes(sums.replace(b"\n", b"\r\n"))
        with self.assertRaisesRegex(ValueError, "SHA256SUMS differs"):
            facts_publish.verify_facts_directory(staged_dir)

    def test_a_crlf_sums_extract_directory_is_refused_verbatim(self):
        # A directory extracted before the byte-write fix carries CRLF sums on Windows;
        # verification must refuse it verbatim instead of accepting translated bytes.
        out, _ = extract_dir(self.root, TARGET, "c" * 40)
        sums = (out / "SHA256SUMS").read_bytes()
        self.assertNotIn(b"\r", sums)
        (out / "SHA256SUMS").write_bytes(sums.replace(b"\n", b"\r\n"))
        with self.assertRaisesRegex(ValueError, "SHA256SUMS differs"):
            facts_publish.verify_facts_directory(out)


class MainTest(GitRepoCase, TreeReferenceCase):
    def setUp(self):
        GitRepoCase.setUp(self)
        TreeReferenceCase.setUp(self)
        self.head = git(self.repo, "rev-parse", "HEAD").strip()
        self.stage = Path(self.temporary.name) / "stage"
        self.build_root = Path(self.temporary.name) / "build"
        self.build_root.mkdir()

    def make_extract(self, root, **kwargs):
        return extract_dir(root, TARGET, self.head, **kwargs)[0]

    def main(self, *extra, runner=None, extract=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        runner = runner or Runner(self.repo)
        argv = ["--repo", str(self.repo), "--stage", str(self.stage), *extra]
        extract = extract if extract is not None else self.default_extract
        with (
            mock.patch.object(facts_publish.facts_extract, "extract", extract),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            try:
                facts_publish.main(argv, runner=runner)
                code = 0
            except SystemExit as exit:
                code = exit.code
        return code, stdout.getvalue() + stderr.getvalue(), runner

    def default_extract(self, **kwargs):
        out = self.build_root / "extract"
        if not out.exists():
            self.make_extract(self.build_root)
        return PATCH, out, None

    def remote_tag(self, tag):
        ref = f"refs/tags/{tag}^{{commit}}"
        return git(self.repo, f"--git-dir={self.origin}", "rev-parse", "--verify", ref).strip()

    def download_matching_assets(self):
        def download(command):
            out = Path(command[command.index("--dir") + 1])
            assets = self.stage / "facts-poe2-international-0.5.5.8/assets"
            for path in assets.iterdir():
                shutil.copyfile(path, out / path.name)
            return 0, b""

        return download

    def test_from_extract_dry_run_stages_and_prints_the_full_plan(self):
        directory = self.make_extract(self.build_root)
        code, output, runner = self.main("--from-extract", str(directory), "--patch", PATCH)
        self.assertEqual(code, 0, output)
        staged = self.stage / "facts-poe2-international-0.5.5.8"
        self.assertTrue((staged / publish.MARKER).is_file())
        self.assertTrue((staged / "assets/repoe-facts-0.5.5.8.zip").is_file())
        self.assertTrue((staged / "assets/SHA256SUMS").is_file())
        for text in (
            "staged:",
            "repoe-facts-0.5.5.8.zip",
            f"tag: facts/0.5.5.8-1 -> {self.head}",
            "warning: --from-extract can only preview:",
            "formal publication requires a trusted capture",
            "dry run: nothing was tagged, pushed or released",
        ):
            self.assertIn(text, output)
        notes = (staged / "release-notes.md").read_text()
        self.assertIn("RePoE neutral facts for poe2 0.5.5.8 (international)", notes)
        self.assertIn("```json", notes)
        self.assertIn('"tag": "facts/0.5.5.8-1"', notes)
        self.assertIn("facts/manifest.json", notes)
        runner.assert_no_publication(self)
        self.assertEqual(git(self.repo, "tag", "--list"), "")

    def test_from_extract_is_refused_for_formal_publish_before_any_work(self):
        directory = self.make_extract(self.build_root)
        code, output, runner = self.main("--from-extract", str(directory), "--yes")
        self.assertEqual(code, 1)
        self.assertIn("--from-extract is a preview source:", output)
        self.assertIn("formal publication requires a trusted capture", output)
        self.assertNotIn("staged:", output)
        runner.assert_no_publication(self)
        self.assertFalse((self.stage / "facts-poe2-international-0.5.5.8").exists())

    def test_from_stage_repreviews_a_staged_directory(self):
        directory = self.make_extract(self.build_root)
        code, output, _ = self.main("--from-extract", str(directory), "--patch", PATCH)
        self.assertEqual(code, 0, output)
        staged = self.stage / "facts-poe2-international-0.5.5.8"
        code, output, runner = self.main("--from-stage", str(staged), "--patch", PATCH)
        self.assertEqual(code, 0, output)
        self.assertIn("warning: --from-stage can only preview:", output)
        self.assertIn("dry run: nothing was tagged", output)
        code, output, runner = self.main("--from-stage", str(staged), "--yes")
        self.assertEqual(code, 1)
        self.assertIn("--from-stage is a preview source:", output)
        runner.assert_no_publication(self)

    def test_a_local_from_inputs_directory_is_preview_only(self):
        inputs_dir = Path(self.temporary.name) / "inputs-mirror"
        inputs_dir.mkdir()
        code, output, runner = self.main("--patch", PATCH, "--from-inputs", str(inputs_dir))
        self.assertEqual(code, 0, output)
        self.assertIn("warning: a local --from-inputs directory can only preview:", output)
        self.assertIn("dry run: nothing was tagged", output)
        code, output, _ = self.main("--patch", PATCH, "--from-inputs", str(inputs_dir), "--yes")
        self.assertEqual(code, 1)
        self.assertIn("preview source", output)

    def test_a_published_inputs_tag_is_a_trusted_capture(self):
        self.assertIsNone(facts_publish.untrusted_source(None, None, f"inputs/{PATCH}-3"))
        for untrusted in (f"inputs/{PATCH}-0", f"inputs/{PATCH}", "mirror/inputs/0.5.5.8-3"):
            with self.subTest(untrusted=untrusted):
                self.assertEqual(
                    facts_publish.untrusted_source(None, None, untrusted), "a local --from-inputs directory"
                )
        captures = []

        def extract(**kwargs):
            captures.append(kwargs.get("from_inputs"))
            return self.default_extract(**kwargs)

        code, output, runner = self.main(
            "--patch", PATCH, "--from-inputs", "inputs/0.5.5.8-3", "--yes", extract=extract
        )
        self.assertEqual(code, 0, output)
        self.assertEqual(captures, ["inputs/0.5.5.8-3"])
        self.assertNotIn("can only preview", output)
        self.assertIn("gh release create", runner.commands())

    def test_a_fresh_capture_publishes_end_to_end(self):
        code, output, runner = self.main("--patch", PATCH, "--yes")
        self.assertEqual(code, 0, output)
        self.assertEqual(
            runner.commands(), ["gh auth status", "git tag --annotate", "git push origin", "gh release create"]
        )
        self.assertEqual(self.remote_tag("facts/0.5.5.8-1"), self.head)
        self.assertIn("published https://github.com/ackness/repoe/releases/tag/facts/0.5.5.8-1", output)
        staged = self.stage / "facts-poe2-international-0.5.5.8"
        notes = (staged / "release-notes.md").read_text()
        self.assertIn('"tag": "facts/0.5.5.8-1"', notes)
        message = (staged / "tag-message.txt").read_text()
        self.assertIn("repoe-facts-0.5.5.8.zip", message)

    def test_a_rerun_is_idempotent_and_reports_already_published(self):
        code, _, runner = self.main("--patch", PATCH, "--yes")
        self.assertEqual(
            runner.commands(), ["gh auth status", "git tag --annotate", "git push origin", "gh release create"]
        )
        gh = {
            "view": (0, b"", b'{"tagName":"facts/0.5.5.8-1","isDraft":false}'),
            "download": self.download_matching_assets(),
        }
        runner = Runner(self.repo, gh)
        code, output, runner = self.main("--patch", PATCH, "--yes", runner=runner)
        self.assertEqual(code, 0, output)
        self.assertIn("already published: facts/0.5.5.8-1", output)
        self.assertEqual(runner.commands(), ["gh auth status", "gh release view", "gh release download"])

    def test_new_sequence_allocates_the_next_number_on_the_same_commit(self):
        git(self.repo, "tag", "-a", "-m", "earlier", "facts/0.5.5.8-1")
        git(self.repo, "push", "-q", "origin", "refs/tags/facts/0.5.5.8-1")
        gh = {
            "view": (0, b"", b'{"tagName":"facts/0.5.5.8-1","isDraft":false}'),
            "download": self.download_matching_assets(),
        }
        # Without --new-sequence the rerun is the same release: nothing new is tagged.
        code, output, runner = self.main("--patch", PATCH, "--yes", runner=Runner(self.repo, gh))
        self.assertIn("already published: facts/0.5.5.8-1", output)
        # With --new-sequence, facts/0.5.5.8-2 names the same commit.
        code, output, runner = self.main("--patch", PATCH, "--yes", "--new-sequence")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.remote_tag("facts/0.5.5.8-2"), self.head)
        self.assertIn("facts/0.5.5.8-2", runner.calls[-1])

    def test_a_failed_publish_resumes_from_the_push(self):
        runner = Runner(self.repo, {"create": (1, b"boom")})
        code, output, _ = self.main("--patch", PATCH, "--yes", runner=runner)
        self.assertEqual(code, 1)
        self.assertIn("step failed: gh release create facts/0.5.5.8-1", output)
        self.assertEqual(self.remote_tag("facts/0.5.5.8-1"), self.head)
        # Rerun: the pushed tag is kept; only the Release is created.
        runner = Runner(self.repo, {"view": (1, b"release not found")})
        code, output, runner = self.main("--patch", PATCH, "--yes", runner=runner)
        self.assertEqual(code, 0, output)
        self.assertEqual(runner.commands(), ["gh auth status", "gh release view", "gh release create"])
        self.assertIn("(pushed; resuming)", output)

    def test_an_unpushed_local_tag_resumes_from_the_push(self):
        git(self.repo, "tag", "-a", "-m", "earlier run", "facts/0.5.5.8-1")
        code, output, runner = self.main("--patch", PATCH, "--yes")
        self.assertEqual(code, 0, output)
        self.assertEqual(runner.commands(), ["gh auth status", "git push origin", "gh release create"])
        self.assertIn("(tagged locally; resuming from the push)", output)

    def test_yes_refuses_a_dirty_tree_before_any_mutation(self):
        (self.repo / "a.txt").write_text("changed")
        code, output, runner = self.main("--patch", PATCH, "--yes")
        self.assertEqual(code, 1)
        self.assertIn("refusing to publish", output)
        self.assertIn("working tree is not clean", output)
        self.assertEqual(runner.commands(), ["gh auth status"])
        self.assertEqual(git(self.repo, "tag", "--list"), "")

    def test_yes_requires_gh_authentication(self):
        runner = Runner(self.repo, {"auth": (1, b"not logged in")})
        code, output, runner = self.main("--patch", PATCH, "--yes", runner=runner)
        self.assertEqual(code, 1)
        self.assertIn("gh is not authenticated: not logged in", output)
        self.assertEqual(runner.commands(), ["gh auth status"])

    def test_yes_refuses_a_head_not_on_origin_master(self):
        commit = self.commit("unpushed.txt")
        code, output, runner = self.main("--patch", PATCH, "--yes")
        self.assertEqual(code, 1)
        self.assertIn(f"HEAD {commit} is not on origin/master", output)
        self.assertNotIn("git tag --annotate", runner.commands())

    def test_a_dirty_tree_dry_run_previews_as_rehearsal_and_names_the_refusal(self):
        captures = []

        def extract(**kwargs):
            captures.append(kwargs.get("rehearsal"))
            root = self.build_root / "rehearsal-build"
            directory = extract_dir(root, TARGET, self.head, rehearsal=True)[0]
            return PATCH, directory, None

        # Dirty in the exporter sense: checkout_identity() and preflight both see it.
        dirty_file = self.repo / "RePoE/native/facts.py"
        dirty_file.parent.mkdir(parents=True, exist_ok=True)
        dirty_file.write_text("changed")
        code, output, runner = self.main("--patch", PATCH, extract=extract)
        self.assertEqual(captures, [True])
        self.assertEqual(code, 0, output)
        self.assertIn("staged:", output)
        self.assertIn("commands:", output)
        self.assertIn("is a rehearsal", output)
        self.assertIn("formal publication blocked:", output)
        self.assertNotIn("already published", output)
        runner.assert_no_publication(self)
        self.assertEqual(git(self.repo, "tag", "--list"), "")

    def test_receipts_from_unreviewed_or_unknown_commits_are_listed(self):
        unpushed = self.commit("unpushed.txt")
        git(self.repo, "reset", "-q", "--hard", self.head)
        for commit_hex, expected in (
            (unpushed, f"export commit {unpushed} is not on origin/master"),
            ("e" * 40, f"export commit {'e' * 40} cannot be checked against origin/master"),
        ):
            with self.subTest(commit=commit_hex):
                root = Path(self.temporary.name) / f"build-{commit_hex[:8]}"
                directory = extract_dir(root, TARGET, commit_hex)[0]

                def extract(**kwargs):
                    return PATCH, directory, None

                for mode in ((), ("--yes",)):
                    with self.subTest(mode=mode):
                        code, output, runner = self.main("--patch", PATCH, *mode, extract=extract)
                        self.assertEqual(code, 1, output)
                        self.assertIn("publish refused:", output)
                        self.assertIn(expected, output)
                        self.assertFalse(any(c.startswith("git tag") for c in runner.commands()))
        self.assertEqual(git(self.repo, "tag", "--list"), "")

    def test_a_complete_draft_release_is_finished(self):
        code, output, _ = self.main("--patch", PATCH, "--yes")
        self.assertEqual(code, 0, output)
        gh = {
            "view": (0, b"", b'{"tagName":"facts/0.5.5.8-1","isDraft":true}'),
            "download": self.download_matching_assets(),
        }
        runner = Runner(self.repo, gh)
        code, output, runner = self.main("--patch", PATCH, "--yes", runner=runner)
        self.assertEqual(code, 0, output)
        self.assertEqual(runner.commands()[-1], "gh release edit")
        self.assertIn("--draft=false", runner.calls[-1])
        self.assertNotIn("gh release create", runner.commands())

    def test_result_out_writes_only_on_formal_yes_and_idempotent_rerun(self):
        dry_result = Path(self.temporary.name) / "dry-result.json"
        code, output, _ = self.main("--patch", PATCH, "--dry-run", "--result-out", str(dry_result))
        self.assertEqual(code, 0, output)
        self.assertFalse(dry_result.exists())

        pub_result = Path(self.temporary.name) / "pub-result.json"
        code, output, _ = self.main("--patch", PATCH, "--yes", "--result-out", str(pub_result))
        self.assertEqual(code, 0, output)
        doc = decode(pub_result.read_bytes())
        self.assertEqual(doc["schema"], facts_publish.PUBLISH_RESULT_SCHEMA)
        self.assertIs(doc["published"], True)
        self.assertEqual(doc["tag"], "facts/0.5.5.8-1")
        self.assertEqual(doc["patch"], PATCH)
        self.assertEqual(doc["outcome"], "published")
        self.assertEqual(doc["asset"], "repoe-facts-0.5.5.8.zip")

        # Existing --result-out is refused instead of silently overwritten.
        code, output, _ = self.main("--patch", PATCH, "--yes", "--result-out", str(pub_result))
        self.assertEqual(code, 1)
        self.assertIn("--result-out already exists", output)

        # Idempotent already-published rerun writes outcome="already-published".
        rerun_result = Path(self.temporary.name) / "rerun-result.json"
        gh = {
            "view": (0, b"", b'{"tagName":"facts/0.5.5.8-1","isDraft":false}'),
            "download": self.download_matching_assets(),
        }
        code, output, _ = self.main(
            "--patch", PATCH, "--yes", "--result-out", str(rerun_result), runner=Runner(self.repo, gh)
        )
        self.assertEqual(code, 0, output)
        rerun_doc = decode(rerun_result.read_bytes())
        self.assertIs(rerun_doc["published"], True)
        self.assertEqual(rerun_doc["outcome"], "already-published")
        self.assertEqual(rerun_doc["package"], doc["package"])


if __name__ == "__main__":
    unittest.main()
