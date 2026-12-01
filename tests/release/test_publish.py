"""Offline tests for RePoE.release.publish: shared Git/GitHub publication primitives.

Also hosts the shared test fixtures (``GitRepoCase``, ``Runner``,
``forward_receipt``, ``tree_issue``) used by the other release tests and by
``tests/client/test_export_receipt.py``.
"""

import argparse
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

from RePoE.client import export_receipt
from RePoE.release.pins import pin
from RePoE.release import publish

TARGET = {"game": "poe2", "game_patch": "9.9", "realm": "international"}
COMMIT = "c" * 40


def forward_receipt(issues=(), domain="passive-tree"):
    """A forward tree/derived receipt in the coverage format forward_refusal validates."""
    issues = list(issues)
    counts = {action: sum(issue["action"] == action for issue in issues) for action in export_receipt.COVERAGE_ACTIONS}
    totals = dict(counts)
    open_tree = sum(
        issue["domain"] == "passive-tree" and issue["action"] in ("quarantined", "emitted-with-gap") for issue in issues
    )
    return {
        "producer": {"dirty": False},
        "jobs": {
            "renamed-tree": {"kind": "adapter", "domain": domain, "status": "succeeded"},
            "renamed-derived": {"kind": "special-derived", "status": "succeeded"},
        },
        "coverage": {
            "format": "pobr-build-coverage/v1",
            "jobs": {"renamed-tree": {"counts": counts, "issues": issues}},
            "totals": totals,
            "open_tree_issues": open_tree,
        },
    }


def tree_issue(action="quarantined", **fields):
    return {
        "domain": "passive-tree",
        "kind": "missing-text",
        "entity": "NodeA",
        "action": action,
        "message": "gap",
        **fields,
    }


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout.decode()


def write_staged(directory, tag, extra_members=None):
    """A minimal staged publish directory with one zip asset, SHA256SUMS, notes and tag message."""
    directory = Path(directory)
    assets = directory / "assets"
    assets.mkdir(parents=True)
    zip_path = assets / "repoe-facts-9.9.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("manifest.json", b"{}\n")
        for name, raw in (extra_members or {}).items():
            archive.writestr(name, raw)
    zip_pin = pin(zip_path.read_bytes())
    sums = publish.sha256sums({zip_path.name: zip_pin["sha256"]})
    (assets / "SHA256SUMS").write_text(sums)
    (directory / publish.MARKER).write_text("test\n")
    (directory / "release-notes.md").write_text(f"notes for {tag}\n")
    (directory / "tag-message.txt").write_text(f"message for {tag}\n")
    pins = {
        zip_path.name: zip_pin,
        "SHA256SUMS": pin((assets / "SHA256SUMS").read_bytes()),
    }
    return {
        "directory": directory,
        "assets": dict(sorted(pins.items())),
        "packages": {},
        "target": TARGET,
        "receipts": {},
    }


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()


class PurePartsTest(unittest.TestCase):
    def test_sha256sums_is_gnu_format_sorted_by_name(self):
        text = publish.sha256sums({"z.zip": "1" * 64, "a.json": "2" * 64})
        self.assertEqual(text, f"{'2' * 64}  a.json\n{'1' * 64}  z.zip\n")

    def test_tag_name_and_sequences(self):
        self.assertEqual(publish.tag_name("9.9", 3), "facts/9.9-3")
        self.assertEqual(publish.tag_name("9.9", 2, "china-text/"), "china-text/9.9-2")
        self.assertEqual(publish.next_sequence([], "0.5.5.5"), 1)
        tags = [
            "facts/0.5.5.5-1",
            "facts/0.5.5.5-10",
            "facts/0.5.5.5-2",
            "facts/0.5.5.5.1-40",  # another patch
            "facts/0.5.5-99",  # another patch
            "facts/0.5.5.5-03",  # not a sequence number
            "facts/0.5.5.5-4-rc",
            "china-text/0.5.5.5-50",  # another channel
        ]
        self.assertEqual(publish.next_sequence(tags, "0.5.5.5"), 11)
        self.assertEqual(publish.next_sequence(tags, "0.5.5.5", prefix="china-text/"), 51)
        self.assertEqual(publish.next_sequence(tags, "0.6.0"), 1)

    def test_remote_tags_peel_annotated_tags(self):
        output = (
            f"{'1' * 40}\trefs/tags/facts/9.9-1\n"
            f"{'2' * 40}\trefs/tags/facts/9.9-1^{{}}\n"
            f"{'3' * 40}\trefs/tags/facts/9.9-2\n"
        )
        self.assertEqual(publish.remote_tags(output), {"facts/9.9-1": "2" * 40, "facts/9.9-2": "3" * 40})

    def test_commands_tag_push_create_in_order(self):
        staged_dir = Path("/unused/stage")
        staged = {
            "directory": staged_dir,
            "assets": {"SHA256SUMS": {}, "repoe-facts-9.9.zip": {}},
        }
        steps = publish.commands(staged, "facts/9.9-1", COMMIT)
        self.assertEqual(steps[0][:2], ["git", "tag"])
        self.assertEqual(steps[0][-2:], ["facts/9.9-1", COMMIT])
        self.assertEqual(steps[1], ["git", "push", "origin", "refs/tags/facts/9.9-1"])
        self.assertEqual(steps[2][:4], ["gh", "release", "create", "facts/9.9-1"])
        self.assertIn("--verify-tag", steps[2])
        attached = [Path(a).name for a in steps[2] if a.startswith(str(staged_dir / "assets"))]
        self.assertEqual(attached, ["SHA256SUMS", "repoe-facts-9.9.zip"])


class GitRepoCase(unittest.TestCase):
    """Temporary repositories: ``origin`` is a local bare repository."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.origin, self.repo = root / "origin.git", root / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.repo)], check=True, capture_output=True)
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "test")
        git(self.repo, "checkout", "-q", "-b", "master")
        self.commit("a.txt")
        git(self.repo, "push", "-q", "origin", "master")

    def tearDown(self):
        self.temporary.cleanup()

    def commit(self, name):
        (self.repo / name).write_text(name)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)
        return git(self.repo, "rev-parse", "HEAD").strip()


class PreflightTest(GitRepoCase):
    def test_clean_commit_on_master_passes(self):
        commit, problems, warnings = publish.preflight(self.repo)
        self.assertEqual((commit, problems, warnings), (git(self.repo, "rev-parse", "HEAD").strip(), [], []))

    def test_refuses_a_dirty_tree(self):
        (self.repo / "a.txt").write_text("changed")
        self.assertRegex(publish.preflight(self.repo)[1][0], "working tree is not clean")
        git(self.repo, "checkout", "a.txt")
        (self.repo / "untracked.txt").write_text("x")
        self.assertRegex(publish.preflight(self.repo)[1][0], "working tree is not clean.*untracked.txt")
        (self.repo / "untracked.txt").unlink()
        (self.repo / "a spaced 路径.txt").write_text("x")
        self.assertEqual(
            publish.preflight(self.repo)[1],
            ["the working tree is not clean (1 paths, e.g. a spaced 路径.txt)"],
        )

    def test_refuses_a_commit_not_on_origin_master(self):
        commit = self.commit("b.txt")
        self.assertEqual(publish.preflight(self.repo)[1], [f"HEAD {commit} is not on origin/master"])
        # The check uses the fetched remote state, not a stale local ref.
        git(self.repo, "push", "-q", "origin", "master")
        git(self.repo, "update-ref", "refs/remotes/origin/master", "HEAD~1")
        self.assertEqual(publish.preflight(self.repo)[1], [])
        self.assertEqual(publish.preflight(self.repo, fetch=False)[1], [])

    def test_unreachable_remote_is_a_warning(self):
        git(self.repo, "remote", "set-url", "origin", str(Path(self.temporary.name) / "missing.git"))
        commit, problems, warnings = publish.preflight(self.repo)
        self.assertEqual(problems, [])
        self.assertRegex(warnings[0], "could not fetch origin/master")
        self.assertIsNone(publish.list_remote_tags(self.repo))
        decision = publish.plan(self.repo, "9.9", commit, None)
        self.assertEqual((decision["action"], decision["sequence"]), (None, None))
        self.assertRegex(decision["problems"][0], "could not be listed")


class PlanTest(GitRepoCase):
    def test_plan_from_remote_and_local_tags(self):
        first = git(self.repo, "rev-parse", "HEAD").strip()
        self.assertEqual(publish.list_remote_tags(self.repo), {})
        self.assertEqual(publish.plan(self.repo, "9.9", first, {}), {"action": "new", "sequence": 1, "problems": []})
        git(self.repo, "tag", "-a", "-m", "one", "facts/9.9-1")
        # An unpushed tag on HEAD is resumed, never replaced by a new number.
        self.assertEqual(
            publish.plan(self.repo, "9.9", first, {}), {"action": "resume-push", "sequence": 1, "problems": []}
        )
        git(self.repo, "push", "-q", "origin", "refs/tags/facts/9.9-1")
        tags = publish.list_remote_tags(self.repo)
        self.assertEqual(tags, {"facts/9.9-1": first})
        self.assertEqual(
            publish.plan(self.repo, "9.9", first, tags), {"action": "remote-tag", "sequence": 1, "problems": []}
        )
        second = self.commit("b.txt")
        self.assertEqual(publish.plan(self.repo, "9.9", second, tags), {"action": "new", "sequence": 2, "problems": []})
        git(self.repo, "tag", "facts/9.9-2", first)  # local only, on another commit
        self.assertRegex(publish.plan(self.repo, "9.9", second, tags)["problems"][0], "local tag facts/9.9-2")

    def test_new_sequence_allocates_above_the_existing_remote_tag_on_head(self):
        first = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "tag", "-a", "-m", "one", "facts/9.9-1")
        git(self.repo, "push", "-q", "origin", "refs/tags/facts/9.9-1")
        tags = publish.list_remote_tags(self.repo)
        self.assertEqual(
            publish.plan(self.repo, "9.9", first, tags), {"action": "remote-tag", "sequence": 1, "problems": []}
        )
        decision = publish.plan(self.repo, "9.9", first, tags, allow_new_sequence=True)
        self.assertEqual(decision, {"action": "new", "sequence": 2, "problems": []})


class Runner:
    """Runs git for real in the test repository; answers gh from ``gh``."""

    def __init__(self, repo, gh=None):
        self.repo, self.gh, self.calls = repo, gh or {}, []

    def __call__(self, command, capture=False):
        self.calls.append(command)
        if command[0] == "git":
            return subprocess.run(command, cwd=self.repo, capture_output=True, check=False)
        answer = self.gh.get(command[1] if command[1] == "auth" else command[2], (0, b""))
        if callable(answer):
            answer = answer(command)
        # (returncode, stderr[, stdout])
        return subprocess.CompletedProcess(command, answer[0], answer[2] if len(answer) > 2 else b"", answer[1])

    def commands(self):
        return [" ".join(c[:3]) for c in self.calls]

    def assert_no_publication(self, test):
        test.assertFalse(any(command[0] == "git" for command in self.calls), self.calls)
        test.assertFalse(
            any(
                command[:2] == ["gh", "release"] and command[2] in ("create", "edit", "upload")
                for command in self.calls
            ),
            self.calls,
        )


class ReleaseStepsTest(GitRepoCase):
    def setUp(self):
        super().setUp()
        self.staged = write_staged(Path(self.temporary.name) / "stage", "facts/9.9-1")
        self.commit_hex = git(self.repo, "rev-parse", "HEAD").strip()

    def steps(self, action, runner=None):
        runner = runner or Runner(self.repo)
        return publish.release_steps(runner, self.staged, "facts/9.9-1", self.commit_hex, action)

    def download_matching(self, change=False):
        assets = self.staged["directory"] / "assets"

        def download(command):
            out = Path(command[command.index("--dir") + 1])
            for path in assets.iterdir():
                raw = path.read_bytes()
                if change and path.name == "SHA256SUMS":
                    raw = b"changed\n"
                (out / path.name).write_bytes(raw)
            return 0, b""

        return download

    def test_new_and_resume_push_actions_keep_their_commands(self):
        steps, action = self.steps("new")
        self.assertEqual(len(steps), 3)
        self.assertEqual(action, "new")
        steps, action = self.steps("resume-push")
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0][:2], ["git", "push"])

    def test_a_remote_tag_without_a_release_only_creates(self):
        runner = Runner(self.repo, {"view": (1, b"release not found")})
        steps, action = self.steps("remote-tag", runner)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0][:3], ["gh", "release", "create"])

    def test_a_published_release_with_matching_assets_needs_no_steps(self):
        runner = Runner(
            self.repo,
            {"view": (0, b"", b'{"tagName":"facts/9.9-1","isDraft":false}'), "download": self.download_matching()},
        )
        steps, action = self.steps("remote-tag", runner)
        self.assertIsNone(steps)
        self.assertEqual(action, "published")

    def test_a_published_release_with_other_assets_is_an_error(self):
        runner = Runner(
            self.repo,
            {
                "view": (0, b"", b'{"tagName":"facts/9.9-1","isDraft":false}'),
                "download": self.download_matching(change=True),
            },
        )
        with self.assertRaisesRegex(ValueError, "already released with other assets"):
            self.steps("remote-tag", runner)

    def test_a_complete_draft_is_published_not_recreated(self):
        runner = Runner(
            self.repo,
            {"view": (0, b"", b'{"tagName":"facts/9.9-1","isDraft":true}'), "download": self.download_matching()},
        )
        steps, action = self.steps("remote-tag", runner)
        self.assertEqual(action, "draft")
        self.assertEqual(
            steps, [["gh", "release", "edit", "facts/9.9-1", "--repo", publish.REPOSITORY, "--draft=false"]]
        )

    def test_an_incomplete_draft_asks_to_delete_it(self):
        runner = Runner(
            self.repo,
            {
                "view": (0, b"", b'{"tagName":"facts/9.9-1","isDraft":true}'),
                "download": self.download_matching(change=True),
            },
        )
        with self.assertRaisesRegex(ValueError, "unfinished draft Release"):
            self.steps("remote-tag", runner)


class CarryOutTest(GitRepoCase):
    def setUp(self):
        super().setUp()
        self.staged = write_staged(Path(self.temporary.name) / "stage", "facts/9.9-1")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()

    def carry_out(self, steps, action="new", problems=(), warnings=(), yes=False, runner=None, receipts=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        runner = runner or Runner(self.repo)
        staged = {**self.staged, "receipts": receipts if receipts is not None else self.staged["receipts"]}
        parser = argparse.ArgumentParser(prog="facts:publish")
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                publish.carry_out(
                    parser, runner, staged, "facts/9.9-1", self.head, steps, action, list(problems), list(warnings), yes
                )
                code = 0
            except SystemExit as exit:
                code = exit.code
        return code, stdout.getvalue() + stderr.getvalue(), runner

    def steps(self):
        return publish.commands(self.staged, "facts/9.9-1", self.head)

    def test_dry_run_prints_the_staged_assets_and_plan_without_mutating(self):
        code, output, runner = self.carry_out(self.steps())
        self.assertEqual(code, 0, output)
        self.assertIn("staged:", output)
        self.assertIn("repoe-facts-9.9.zip", output)
        self.assertIn("SHA256SUMS:", output)
        self.assertIn(f"tag: facts/9.9-1 -> {self.head}", output)
        self.assertIn("git tag --annotate", output)
        self.assertIn("gh release create facts/9.9-1", output)
        self.assertIn("dry run: nothing was tagged, pushed or released", output)
        runner.assert_no_publication(self)
        self.assertEqual(git(self.repo, "tag", "--list"), "")

    def test_problems_print_and_exit_before_any_mutation_even_with_yes(self):
        code, output, runner = self.carry_out(self.steps(), problems=["something is wrong"], yes=True)
        self.assertEqual(code, 1)
        self.assertIn("publish refused:\n  - something is wrong", output)
        runner.assert_no_publication(self)

    def test_resumed_actions_are_named_in_the_plan(self):
        for action, text in (
            ("resume-push", "tagged locally; resuming from the push"),
            ("remote-tag", "pushed; resuming"),
            ("draft", "draft Release has every asset; publishing it"),
        ):
            with self.subTest(action=action):
                code, output, _ = self.carry_out(self.steps(), action=action)
                self.assertEqual(code, 0, output)
                self.assertIn(text, output)

    def test_yes_runs_the_steps_in_order_and_reports_the_release_url(self):
        code, output, runner = self.carry_out(self.steps(), yes=True)
        self.assertEqual(code, 0, output)
        self.assertEqual(runner.commands(), ["git tag --annotate", "git push origin", "gh release create"])
        self.assertIn("published https://github.com/ackness/repoe/releases/tag/facts/9.9-1", output)

    def test_a_failed_step_prints_the_remaining_commands_for_manual_resume(self):
        runner = Runner(self.repo, {"create": (1, b"boom")})
        code, output, _ = self.carry_out(self.steps(), yes=True, runner=runner)
        self.assertEqual(code, 1)
        self.assertIn("step failed: gh release create facts/9.9-1", output)
        self.assertIn("run by hand:\n  gh release create facts/9.9-1", output)
        self.assertNotIn("Traceback", output)
        # The tag step ran for real: the tag now names HEAD, so a rerun resumes.
        self.assertEqual(
            git(self.repo, "rev-parse", "facts/9.9-1^{commit}").strip(),
            self.head,
        )

    def test_a_missing_gh_binary_fails_the_step_cleanly(self):
        def missing(command):
            raise FileNotFoundError("gh")

        code, output, _ = self.carry_out(self.steps(), yes=True, runner=Runner(self.repo, {"create": missing}))
        self.assertEqual(code, 1)
        self.assertIn("step failed: gh release create", output)

    def test_rehearsal_or_dirty_receipts_are_never_published(self):
        dirty_receipt = {"x.zip:facts.export-receipt.json": {"producer": {"dirty": True}, "rehearsal": False}}
        rehearsal_receipt = {"x.zip:facts.export-receipt.json": {"producer": {"dirty": False}, "rehearsal": True}}
        # A dry run still prints the preview: print-time problems are forward-only (D40);
        # rehearsal/dirty refusals are the caller's problems, enforced for --yes by the final guard.
        code, output, runner = self.carry_out(self.steps(), receipts=rehearsal_receipt)
        self.assertEqual(code, 0)
        self.assertIn("commands:", output)
        runner.assert_no_publication(self)
        code, output, runner = self.carry_out(self.steps(), receipts=rehearsal_receipt, yes=True)
        self.assertEqual(code, 1)
        self.assertIn("is a rehearsal", output)
        runner.assert_no_publication(self)
        code, output, runner = self.carry_out(self.steps(), receipts=dirty_receipt, yes=True)
        self.assertEqual(code, 1)
        self.assertIn("was produced from a dirty checkout", output)
        runner.assert_no_publication(self)
        # The final guard reads the staged receipts itself, whatever the caller listed.
        runner = Runner(self.repo)
        with (
            mock.patch.object(
                publish, "unpublishable", side_effect=[[], ["facts.export-receipt.json is a rehearsal"]]
            ) as check,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            publish.carry_out(
                argparse.ArgumentParser(prog="facts:publish"),
                runner,
                self.staged,
                "t",
                self.head,
                [["git", "tag", "t"]],
                "new",
                [],
                [],
                True,
            )
        self.assertEqual(check.call_count, 2)
        runner.assert_no_publication(self)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    unittest.main()
