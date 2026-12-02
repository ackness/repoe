"""Offline tests for RePoE.release.dispatch: verified downstream locale dispatch."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from RePoE.release import dispatch, facts_publish, publish
from RePoE.release.pins import runtime_encoded

PATCH = "0.5.5.10"
TAG = f"facts/{PATCH}-1"
ASSET = f"repoe-facts-{PATCH}.zip"
SHA = "a" * 64
SIZE = 12345


def result_proc(returncode=0, stdout=b"", stderr=b""):
    return subprocess.CompletedProcess(["gh"], returncode, stdout=stdout, stderr=stderr)


def release_meta(
    tag=TAG, *, draft=False, prerelease=False, published_at="2026-12-01T10:00:00Z", digest=f"sha256:{SHA}", size=SIZE
):
    return {
        "tagName": tag,
        "isDraft": draft,
        "isPrerelease": prerelease,
        "publishedAt": published_at,
        "assets": [
            {"name": ASSET, "state": "uploaded", "size": size, "digest": digest},
            {"name": "SHA256SUMS", "state": "uploaded", "size": 90},
        ],
    }


def make_runner(
    *,
    meta=None,
    sums=None,
    releases=None,
    dispatch_status=0,
    dispatch_stderr=b"",
):
    calls = []
    meta_doc = release_meta() if meta is None else meta
    sums_bytes = publish.sha256sums({ASSET: SHA}).encode("ascii") if sums is None else sums
    release_rows = (
        [{"tag_name": TAG, "draft": False, "prerelease": False, "published_at": "2026-12-01T10:00:00Z"}]
        if releases is None
        else releases
    )

    def run(command, *, input_bytes=None, env=None):
        calls.append({"command": list(command), "input": input_bytes, "env": env})
        if command[:3] == ["gh", "release", "view"]:
            return result_proc(0, json.dumps(meta_doc).encode("utf-8"))
        if command[:3] == ["gh", "release", "download"]:
            return result_proc(0, sums_bytes)
        if command[:3] == ["gh", "api", "--paginate"]:
            lines = "\n".join(json.dumps(row) for row in release_rows).encode("utf-8")
            return result_proc(0, lines)
        if command[:4] == ["gh", "api", "--method", "POST"]:
            return result_proc(dispatch_status, b"", dispatch_stderr)
        raise AssertionError(f"Unexpected command: {command}")

    return run, calls


class DispatchTests(unittest.TestCase):
    def write_result(self, root, **overrides):
        doc = {
            "schema": facts_publish.PUBLISH_RESULT_SCHEMA,
            "published": True,
            "repository": publish.REPOSITORY,
            "tag": TAG,
            "patch": PATCH,
            "commit": "c" * 40,
            "outcome": "published",
            "asset": ASSET,
            "package": {"bytes": SIZE, "sha256": SHA},
            "sums_sha256": "b" * 64,
            **overrides,
        }
        path = Path(root) / "result.json"
        path.write_bytes(runtime_encoded(doc))
        return path

    def test_verifies_published_release_and_dispatches_with_dedicated_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            result_path = self.write_result(tmp)
            run, calls = make_runner()
            outcome = dispatch.dispatch_facts(
                result_file=result_path,
                runner=run,
                environ={"GH_TOKEN": "read-only-gh", "LOCALE_DISPATCH_TOKEN": "scoped-dispatch-token"},
            )
            self.assertEqual(outcome["status"], "dispatched")
            self.assertIs(outcome["dispatched"], True)
            self.assertEqual(len(calls), 4)
            post = calls[-1]
            self.assertEqual(
                post["command"],
                ["gh", "api", "--method", "POST", "repos/ackness/poe2-zh-cn-stats/dispatches", "--input", "-"],
            )
            self.assertEqual(post["env"]["GH_TOKEN"], "scoped-dispatch-token")
            payload = json.loads(post["input"].decode("utf-8"))
            self.assertEqual(
                payload,
                {
                    "event_type": "repoe-facts-published",
                    "client_payload": {
                        "facts": TAG,
                        "patch": PATCH,
                        "asset": ASSET,
                        "sha256": SHA,
                    },
                },
            )

    def test_dry_run_verifies_release_without_external_write_or_token(self):
        run, calls = make_runner()
        outcome = dispatch.dispatch_facts(tag=TAG, dry_run=True, runner=run, environ={})
        self.assertEqual(outcome["status"], "dry-run")
        self.assertIs(outcome["dispatched"], False)
        self.assertFalse(any("POST" in call["command"] for call in calls))

    def test_missing_token_skips_cleanly_by_default_and_fails_with_require_token(self):
        run, calls = make_runner()
        outcome = dispatch.dispatch_facts(tag=TAG, runner=run, environ={"GH_TOKEN": "default-github-token"})
        self.assertEqual(outcome["status"], "skipped-no-token")
        self.assertIs(outcome["dispatched"], False)
        self.assertIn("LOCALE_DISPATCH_TOKEN", outcome["note"])
        self.assertFalse(any("POST" in call["command"] for call in calls))

        run2, _ = make_runner()
        with self.assertRaisesRegex(ValueError, "LOCALE_DISPATCH_TOKEN is not configured"):
            dispatch.dispatch_facts(tag=TAG, require_token=True, runner=run2, environ={})

    def test_superseded_facts_sequence_is_skipped_without_dispatch(self):
        releases = [
            {
                "tag_name": f"facts/{PATCH}-1",
                "draft": False,
                "prerelease": False,
                "published_at": "2026-12-01T10:00:00Z",
            },
            {
                "tag_name": f"facts/{PATCH}-2",
                "draft": False,
                "prerelease": False,
                "published_at": "2026-12-01T11:00:00Z",
            },
            {"tag_name": f"facts/{PATCH}-3", "draft": True, "prerelease": False, "published_at": None},
        ]
        run, calls = make_runner(releases=releases)
        outcome = dispatch.dispatch_facts(
            tag=f"facts/{PATCH}-1",
            runner=run,
            environ={"LOCALE_DISPATCH_TOKEN": "scoped-dispatch-token"},
        )
        self.assertEqual(outcome["status"], "skipped-superseded")
        self.assertEqual(outcome["latest_tag"], f"facts/{PATCH}-2")
        self.assertIs(outcome["dispatched"], False)
        self.assertFalse(any("POST" in call["command"] for call in calls))

    def test_refuses_draft_prerelease_digest_mismatch_and_unpublished_result(self):
        for label, kwargs, pattern in (
            ("draft", {"meta": release_meta(draft=True)}, "non-draft"),
            ("prerelease", {"meta": release_meta(prerelease=True)}, "non-prerelease"),
            ("digest mismatch", {"meta": release_meta(digest="sha256:" + "f" * 64)}, "differs from SHA256SUMS"),
            ("missing in sums", {"sums": publish.sha256sums({"other.zip": SHA}).encode("ascii")}, "does not list"),
        ):
            with self.subTest(label=label):
                run, calls = make_runner(**kwargs)
                with self.assertRaisesRegex(ValueError, pattern):
                    dispatch.dispatch_facts(tag=TAG, runner=run, environ={"LOCALE_DISPATCH_TOKEN": "tok"})
                self.assertFalse(any("POST" in call["command"] for call in calls))

        with tempfile.TemporaryDirectory() as tmp:
            bad = self.write_result(tmp, published=False)
            run, calls = make_runner()
            with self.assertRaisesRegex(ValueError, "published=true"):
                dispatch.dispatch_facts(result_file=bad, runner=run, environ={"LOCALE_DISPATCH_TOKEN": "tok"})
            self.assertEqual(calls, [])

            mismatched = self.write_result(tmp, package={"bytes": SIZE + 1, "sha256": SHA})
            run2, calls2 = make_runner()
            with self.assertRaisesRegex(ValueError, "differs from local publish result"):
                dispatch.dispatch_facts(result_file=mismatched, runner=run2, environ={"LOCALE_DISPATCH_TOKEN": "tok"})
            self.assertFalse(any("POST" in call["command"] for call in calls2))

    def test_cli_json_output_and_error_exit(self):
        run, _ = make_runner()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            dispatch.main(["--tag", TAG, "--dry-run", "--json"], runner=run, environ={})
        doc = json.loads(out.getvalue())
        self.assertEqual(doc["status"], "dry-run")
        self.assertEqual(doc["tag"], TAG)

        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            dispatch.main(["--tag", "invalid-tag"], runner=run, environ={})
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("facts/<patch>-<n>", err.getvalue())


if __name__ == "__main__":
    unittest.main()
