"""Shared Git/GitHub Release publication primitives for RePoE release channels.

Channels (``facts/<patch>-<n>``, ``china-text/<patch>-<n>``)
share the same publication invariants:
- Without ``--yes``, nothing is tagged, pushed or released (staging and plan only).
- ``--yes`` requires a clean tree on ``origin/master``, an authenticated ``gh`` CLI
  and publishable (non-rehearsal, non-dirty) export receipts.
- Existing tags are never moved or deleted; interrupted publishes resume from the
  next unfinished step (push, create, or publish a verified draft).
- Different patches may be published from the same ``master`` commit with zero PRs;
  re-publishing a changed package for the same patch from the same commit requires
  explicit ``--new-sequence``.
"""

import json
from contextlib import contextmanager
from pathlib import Path
import re
import shlex
import tempfile
import subprocess
import sys

from RePoE.client import export_receipt
from RePoE.release.pins import CACHE, display, file_pin, regular, require, safe_path

REPOSITORY = export_receipt.REPOSITORY
REMOTE = "origin"
BRANCH = "master"
STAGE = CACHE / "publish"
MARKER = ".release-publish"
TAG_PREFIX = "facts/"


def log(message, prog="publish"):
    print(f"{prog}: {message}", file=sys.stderr, flush=True)


# --- pure parts (no network, no Git) -------------------------------------------------------------


def tag_name(patch, sequence, prefix=TAG_PREFIX):
    return f"{prefix}{patch}-{sequence}"


def sha256sums(digests):
    """GNU ``sha256sum`` lines (``<hex>  <name>``), sorted by file name."""
    return "".join(f"{digests[name]}  {name}\n" for name in sorted(digests))


def remote_tags(ls_remote):
    """``{tag: commit}`` from ``git ls-remote --tags`` output; annotated tags resolve to their peeled commit."""
    tags = {}
    for line in ls_remote.splitlines():
        if not line.strip():
            continue
        oid, ref = line.split("\t", 1)
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            tags[name[:-3]] = oid
        else:
            tags.setdefault(name, oid)
    return tags


def sequences(tags, patch, prefix=TAG_PREFIX):
    """``{n: tag}`` of the ``<prefix><patch>-<n>`` tags among ``tags`` (other names are ignored)."""
    pattern = re.compile(re.escape(tag_name(patch, "", prefix)) + r"([1-9][0-9]*)")
    return {int(m[1]): tag for tag in tags if (m := pattern.fullmatch(tag))}


def next_sequence(tags, patch, prefix=TAG_PREFIX):
    """One above the highest ``<prefix><patch>-<n>`` tag; 1 for a patch without one."""
    return max(sequences(tags, patch, prefix), default=0) + 1


def commands(staged, tag, commit, remote=REMOTE, repository=REPOSITORY):
    """The commands ``--yes`` runs, in order."""
    directory = staged["directory"]
    assets = [str(directory / "assets" / name) for name in staged["assets"]]
    return [
        ["git", "tag", "--annotate", "--file", str(directory / "tag-message.txt"), tag, commit],
        ["git", "push", remote, f"refs/tags/{tag}"],
        ["gh", "release", "create", tag, "--repo", repository, "--verify-tag", "--title", tag]
        + ["--notes-file", str(directory / "release-notes.md"), *assets],
    ]


@contextmanager
def replace_stage(out, pending, previous):
    """Only replace a matching generated stage; keep it recoverable until validation finishes."""
    out = safe_path(out)
    if out.exists():
        expected = {p.name for p in pending.iterdir()}
        allowed_assets = {p.name for p in (pending / "assets").iterdir()}
        require(
            out.is_dir()
            and {p.name for p in out.iterdir()} == expected
            and all(regular(out / name) for name in expected - {"assets"})
            and (out / MARKER).read_bytes() == (pending / MARKER).read_bytes()
            and safe_path(out / "assets").is_dir()
            and {p.name for p in (out / "assets").iterdir()} == allowed_assets
            and all(regular(out / "assets" / name) for name in allowed_assets),
            f"Refusing to replace a non-publish directory: {out}",
        )
        out.rename(previous)
    try:
        pending.rename(out)
        yield
    except BaseException:
        if not pending.exists() and out.exists():
            out.rename(pending)
        if previous.exists():
            previous.rename(out)
        raise


def bullets(items):
    return "".join(f"  - {item}\n" for item in items)


# --- Git preflight -------------------------------------------------------------------------------


def git(repo, *args, online=False):
    """Run Git; offline calls must not lazily fetch."""
    return export_receipt.git(repo, *args, check=False, online=online)


def off_branch(repo, commit, remote=REMOTE, branch=BRANCH):
    """``merge-base --is-ancestor``: 0 when ``commit`` is on ``<remote>/<branch>``, 1 when not, else one is unknown."""
    return git(repo, "merge-base", "--is-ancestor", commit, f"refs/remotes/{remote}/{branch}").returncode


def preflight(repo, remote=REMOTE, branch=BRANCH, fetch=True, *, preview=False):
    """Check HEAD is publishable: a clean tree on a commit of ``<remote>/<branch>``.

    Returns ``(commit, problems, warnings)``. With ``fetch``, the branch is
    fetched first; a failed fetch is a warning and the local remote-tracking
    ref is used (a real publish treats warnings as problems).
    """
    problems, warnings = [], []
    head = git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    require(head.returncode == 0, f"{repo}: no HEAD commit")
    commit = head.stdout.decode().strip()
    paths = sorted(export_receipt.changed_paths(repo))
    if paths:
        message = f"the working tree is not clean ({len(paths)} paths, e.g. {paths[0]})"
        if preview:
            warnings.append(f"formal publication blocked: {message}")
        else:
            problems.append(message)
    tracking = f"refs/remotes/{remote}/{branch}"
    if fetch:
        fetched = git(repo, "fetch", "--quiet", "--no-tags", remote, f"+refs/heads/{branch}:{tracking}", online=True)
        if fetched.returncode:
            warnings.append(
                f"could not fetch {remote}/{branch} ({fetched.stderr.decode().strip()}); using the local ref"
            )
    status = off_branch(repo, commit, remote, branch)
    if status == 1:
        problems.append(f"HEAD {commit} is not on {remote}/{branch}")
    elif status:
        problems.append(f"no {remote}/{branch} ref to check HEAD against")
    return commit, problems, warnings


def list_remote_tags(repo, remote=REMOTE, prefix=TAG_PREFIX):
    """``{tag: commit}`` of the remote's ``<prefix>*`` tags, or None when the remote cannot be listed."""
    result = git(repo, "ls-remote", "--tags", remote, f"refs/tags/{prefix}*", online=True)
    if result.returncode:
        log(f"could not list {remote}'s tags: {result.stderr.decode().strip()}")
        return None
    return remote_tags(result.stdout.decode())


def plan(repo, patch, commit, tags, prefix=TAG_PREFIX, *, allow_new_sequence=False):
    """Decide what publishing HEAD means, before anything is staged.

    Returns ``{"action", "sequence", "problems"}``. ``action`` is ``new`` (tag
    ``<prefix><patch>-<n>`` with the next ``n``), ``resume-push`` (an unpushed
    local tag already names HEAD), ``remote-tag`` (the remote already has a
    tag on HEAD: create its Release if missing, else check it) or None when
    the remote's tags are unknown.

    By default, HEAD reuses its latest remote tag for ``patch`` so reruns are
    idempotent; pass ``allow_new_sequence=True`` to allocate the next sequence
    on the same commit when upstream bytes changed under the same patch number.
    """
    if tags is None:
        problem = f"the remote's {prefix}{patch}-* tags could not be listed, so <n> is unknown"
        return {"action": None, "sequence": None, "problems": [problem]}
    remote = sequences(tags, patch, prefix)
    listed = git(repo, "tag", "--points-at", commit, "--list", f"{prefix}{patch}-*").stdout.decode().split()
    local = sorted(sequences(listed, patch, prefix))
    local_conflicts = [
        f"{tag_name(patch, n, prefix)} names another commit on the remote"
        for n in local
        if n in remote and tags[remote[n]] != commit
    ]
    local_unpushed = [n for n in local if n not in remote]
    if local_unpushed:
        names = [tag_name(patch, n, prefix) for n in local_unpushed]
        problems = list(local_conflicts)
        if len(local_unpushed) > 1:
            problems.append(f"HEAD carries several unpushed local tags: {names}")
        return {"action": "resume-push", "sequence": local_unpushed[-1], "problems": problems}
    at_head = sorted(n for n, tag in remote.items() if tags[tag] == commit)
    if at_head and not allow_new_sequence:
        return {"action": "remote-tag", "sequence": at_head[-1], "problems": local_conflicts}
    sequence = next_sequence(tags, patch, prefix)
    problems = list(local_conflicts)
    tag = tag_name(patch, sequence, prefix)
    if git(repo, "rev-parse", "--quiet", "--verify", f"refs/tags/{tag}").returncode == 0:
        problems.append(
            f"a local tag {tag} exists that the remote does not have; verify the conflicting tag before publishing"
        )
    return {"action": "new", "sequence": sequence, "problems": problems}


# --- GitHub --------------------------------------------------------------------------------------


def default_runner(repo):
    """Run a command in the repository; ``capture`` returns its output instead of showing it."""

    def run(command, capture=False):
        return subprocess.run(command, cwd=repo, capture_output=capture, check=False)

    return run


def gh_problem(run):
    """Why ``gh`` cannot publish (missing or not authenticated), or None."""
    try:
        result = run(["gh", "auth", "status"], capture=True)
    except OSError as error:
        return f"gh is not available: {error}"
    return None if result.returncode == 0 else f"gh is not authenticated: {result.stderr.decode().strip()}"


def release_state(run, tag, repository=REPOSITORY):
    """``None`` (no Release), ``"draft"`` or ``"published"``.

    ``gh release create`` uploads into a draft first; a run killed mid-upload
    leaves one behind, and a draft is not downloadable anonymously.
    """
    result = run(["gh", "release", "view", tag, "--repo", repository, "--json", "tagName,isDraft"], capture=True)
    if result.returncode == 0:
        return "draft" if json.loads(result.stdout or b"{}").get("isDraft") is True else "published"
    require(b"not found" in result.stderr.lower(), f"gh release view {tag} failed: {result.stderr.decode().strip()}")
    return None


def published_assets(run, tag, directory, repository=REPOSITORY):
    """Download a Release's assets into ``directory``; ``{name: pin}``."""
    with tempfile.TemporaryDirectory(prefix=".release-assets-", dir=Path(directory).parent) as fresh:
        result = run(["gh", "release", "download", tag, "--repo", repository, "--dir", fresh], capture=True)
        require(result.returncode == 0, f"gh release download {tag} failed: {result.stderr.decode().strip()}")
        return {path.name: file_pin(regular(path)) for path in sorted(Path(fresh).iterdir())}


def release_steps(run, staged, tag, commit, action, repository=REPOSITORY):
    """The steps still to run for ``action`` and the resulting action.

    Steps are None when ``tag`` is already released with exactly the staged
    assets. A draft left by an interrupted create is published only if every
    staged asset arrived intact; any other existing Release must equal the
    staged assets.
    """
    steps = commands(staged, tag, commit, repository=repository)
    if action == "resume-push":
        return steps[1:], action
    if action != "remote-tag":
        return steps, action
    state = release_state(run, tag, repository)
    if state is None:
        return steps[2:], action
    published = published_assets(run, tag, staged["directory"] / "published", repository)
    expected = staged["assets"]
    if state == "draft":
        require(
            published == expected,
            f"{tag} has an unfinished draft Release with other assets: {sorted(published)}; delete it "
            f"(gh release delete {tag} --repo {repository} --yes keeps the tag) and rerun",
        )
        return [["gh", "release", "edit", tag, "--repo", repository, "--draft=false"]], "draft"
    require(
        published == expected,
        f"{tag} is already released with other assets: {sorted(published)} differ from the staged "
        f"{sorted(expected)} (or their SHA-256); pass --new-sequence if upstream bytes changed",
    )
    return None, "published"


def unpublishable(receipts, *, forward_only=False):
    """Central staged-receipt refusal."""
    refusal = export_receipt.forward_refusal if forward_only else export_receipt.refusal
    return [f"{name} {reason}" for name, receipt in receipts.items() if (reason := refusal(receipt))]


def carry_out(parser, run, staged, tag, commit, steps, action, problems, warnings, yes, repository=REPOSITORY):
    """Print the staged assets and the plan; with ``yes`` and no problems, run the steps."""
    problems = [*problems, *unpublishable(staged["receipts"], forward_only=True)]
    directory = staged["directory"]
    print(f"staged: {display(directory)}")
    for name, value in staged["assets"].items():
        print(f"  {name}  {value['bytes']} bytes  sha256 {value['sha256']}")
    sums = (directory / "assets/SHA256SUMS").read_text().splitlines()
    print("SHA256SUMS:\n" + "".join(f"  {line}\n" for line in sums))
    resumed = {
        "resume-push": " (tagged locally; resuming from the push)",
        "remote-tag": " (pushed; resuming)",
        "draft": " (draft Release has every asset; publishing it)",
    }
    print(f"tag: {tag} -> {commit}{resumed.get(action, '')}")
    print(f"release body: {display(directory / 'release-notes.md')}")
    print("commands:\n" + "".join(f"  {shlex.join(step)}\n" for step in steps))
    for warning in warnings:
        print(f"warning: {warning}")
    if problems:
        print("publish refused:\n" + bullets(problems))
        raise SystemExit(1)
    if not yes:
        print("dry run: nothing was tagged, pushed or released")
        return
    # The one refusal every publishing command passes: it reads the staged receipts, so no option overrides it.
    if refused := unpublishable(staged["receipts"]):
        parser.exit(1, f"{parser.prog}: refusing to publish:\n" + bullets(refused))
    for index, step in enumerate(steps):
        log(shlex.join(step), prog=parser.prog)
        try:
            failed = run(step).returncode != 0
        except OSError as error:
            failed = f"{error}"
        if failed:
            remaining = "".join(f"  {shlex.join(s)}\n" for s in steps[index:])
            parser.exit(
                1,
                f"{parser.prog}: step failed: {shlex.join(step)}"
                f"{f' ({failed})' if isinstance(failed, str) else ''}\n"
                "rerun to resume (it keeps the tag), or run by hand:\n" + remaining,
            )
    print(f"published https://github.com/{repository}/releases/tag/{tag}")
