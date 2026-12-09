"""Offline verification of Markdown relative links, heading anchors and doc indexes."""

import os
from pathlib import Path
import re
import tempfile
import tomllib
import unicodedata
import unittest
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".cache",
        "target",
        "node_modules",
        "__pycache__",
    }
)
DOC_INDEXES = (("RePoE/docs", "RePoE/docs/README.md", ()),)
EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "tel:", "data:")

FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
CODE_PLACEHOLDER_RE = re.compile(r"\x00CODE(\d+)\x00")
INLINE_LINK_RE = re.compile(r"!?\[[^\[\]]*\]\(([^)\n]+)\)")
REF_LINK_RE = re.compile(r'^\s*\[(?!\^)[^\]]+\]:\s*(<[^>\n]+>|\S+)(?:\s+(?:"[^"]*"|\'[^\']*\'|\([^)]*\)))?\s*$')
HTML_ANCHOR_RE = re.compile(r'<a\s+[^>]*(?:id|name)=["\']([^"\']+)["\']', re.IGNORECASE)
HEADING_RE = re.compile(r"^#{1,6}\s+(.*?)\s*#*\s*$")
HTML_TAG_RE = re.compile(r"<[^>]+>")


def _update_fence(line: str, fence: tuple[str, int] | None) -> tuple[tuple[str, int] | None, bool]:
    match = FENCE_RE.match(line)
    if not match:
        return fence, False
    marker, rest = match.group(1), match.group(2)
    char, length = marker[0], len(marker)
    if fence is None:
        if char == "`" and "`" in rest:
            return None, False
        return (char, length), True
    if char == fence[0] and length >= fence[1] and not rest.strip():
        return None, True
    return fence, False


def _strip_code_spans(line: str) -> str:
    return CODE_SPAN_RE.sub("", line)


def github_slug(heading: str) -> str:
    """Compute GitHub's heading anchor slug while preserving literal `<...>` inside code spans."""
    saved: list[str] = []

    def stash_code(match: re.Match[str]) -> str:
        token = f"\x00CODE{len(saved)}\x00"
        saved.append(match.group(2))
        return token

    text = CODE_SPAN_RE.sub(stash_code, heading.replace("\x00", ""))
    while True:
        replaced = re.sub(r"!?\[([^\[\]]*)\]\([^)\n]+\)", r"\1", text)
        if replaced == text:
            break
        text = replaced
    text = HTML_TAG_RE.sub("", text)
    text = CODE_PLACEHOLDER_RE.sub(lambda match: saved[int(match.group(1))], text)
    text = unicodedata.normalize("NFC", text).strip().lower()
    out: list[str] = []
    for ch in text:
        if ch in (" ", "-"):
            out.append("-")
        elif ch == "_":
            out.append("_")
        elif unicodedata.category(ch)[0] in ("L", "N", "M"):
            out.append(ch)
    return "".join(out)


def collect_anchors(md_path: Path) -> set[str]:
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    fence: tuple[str, int] | None = None
    for line in md_path.read_text(encoding="utf-8", errors="replace").splitlines():
        fence, toggled = _update_fence(line, fence)
        if toggled or fence is not None:
            continue
        cleaned = _strip_code_spans(line)
        for match in HTML_ANCHOR_RE.finditer(cleaned):
            anchors.add(match.group(1))
            anchors.add(match.group(1).lower())
        heading = HEADING_RE.match(line)
        if heading:
            slug = github_slug(heading.group(1))
            if slug:
                if slug in counts:
                    counts[slug] += 1
                    anchors.add(f"{slug}-{counts[slug]}")
                else:
                    counts[slug] = 0
                    anchors.add(slug)
    return anchors


def extract_links(md_path: Path) -> list[tuple[int, str]]:
    links: list[tuple[int, str]] = []
    fence: tuple[str, int] | None = None
    for lineno, line in enumerate(md_path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        fence, toggled = _update_fence(line, fence)
        if toggled or fence is not None:
            continue
        stripped = _strip_code_spans(line)
        ref_match = REF_LINK_RE.match(stripped)
        if ref_match:
            links.append((lineno, ref_match.group(1).strip()))
            continue
        remaining = stripped
        while True:
            found = list(INLINE_LINK_RE.finditer(remaining))
            if not found:
                break
            for match in found:
                links.append((lineno, match.group(1).strip()))
            remaining = INLINE_LINK_RE.sub("", remaining)
    return links


def _parse_target(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if raw.startswith("<"):
        end = raw.find(">")
        if end != -1:
            return raw[1:end].strip()
    token = raw.split()[0]
    if token.startswith("<") and token.endswith(">"):
        token = token[1:-1]
    return token


def iter_markdown_files(root: Path, skip_dirs: frozenset[str] = SKIP_DIRS) -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(name for name in dirnames if name not in skip_dirs and not (current / name).is_symlink())
        for name in sorted(filenames):
            if not name.endswith(".md"):
                continue
            path = current / name
            if not path.is_symlink():
                files.append(path)
    return files


def check_links(root: Path, skip_dirs: frozenset[str] = SKIP_DIRS) -> list[str]:
    root_resolved = root.resolve()
    anchor_cache: dict[Path, set[str]] = {}
    errors: list[str] = []
    for md_path in iter_markdown_files(root, skip_dirs=skip_dirs):
        rel_path = md_path.relative_to(root).as_posix()
        for lineno, raw in extract_links(md_path):
            token = _parse_target(raw)
            if not token or token.startswith(EXTERNAL_SCHEMES):
                continue
            if token.startswith("/"):
                errors.append(f"{rel_path}:{lineno}: root-relative link not allowed ({token})")
                continue
            target_part, anchor = token.split("#", 1) if "#" in token else (token, None)
            target = md_path.resolve() if not target_part else (md_path.parent / unquote(target_part)).resolve()
            if not target.is_relative_to(root_resolved):
                errors.append(f"{rel_path}:{lineno}: link escapes repository root ({token})")
                continue
            if not target.exists():
                errors.append(f"{rel_path}:{lineno}: missing target ({token})")
                continue
            if anchor is not None:
                if not anchor:
                    errors.append(f"{rel_path}:{lineno}: empty anchor ({token})")
                    continue
                if target.is_dir():
                    errors.append(f"{rel_path}:{lineno}: anchor on directory target ({token})")
                    continue
                if target.is_file() and target.suffix.lower() == ".md":
                    if target not in anchor_cache:
                        anchor_cache[target] = collect_anchors(target)
                    decoded = unquote(anchor)
                    if decoded not in anchor_cache[target] and decoded.lower() not in anchor_cache[target]:
                        target_rel = target.relative_to(root_resolved).as_posix()
                        errors.append(f"{rel_path}:{lineno}: missing anchor #{anchor} in {target_rel}")
    return errors


def check_doc_indexes(
    root: Path,
    indexes: tuple[tuple[str, str, tuple[str, ...]], ...] = DOC_INDEXES,
    skip_dirs: frozenset[str] = SKIP_DIRS,
) -> list[str]:
    root_resolved = root.resolve()
    errors: list[str] = []
    for doc_dir_rel, index_rel, ignore_prefixes in indexes:
        doc_dir = root / doc_dir_rel
        index_path = root / index_rel
        if not index_path.is_file():
            errors.append(f"{index_rel}: missing documentation index")
            continue
        linked: set[Path] = set()
        for _, raw in extract_links(index_path):
            token = _parse_target(raw)
            if not token or token.startswith(EXTERNAL_SCHEMES) or token.startswith("/"):
                continue
            target_part = token.split("#", 1)[0]
            if not target_part:
                continue
            target = (index_path.parent / unquote(target_part)).resolve()
            if target.is_relative_to(root_resolved):
                linked.add(target)
        index_resolved = index_path.resolve()
        for md_path in iter_markdown_files(doc_dir, skip_dirs=skip_dirs):
            if md_path.resolve() == index_resolved:
                continue
            rel = md_path.relative_to(doc_dir).as_posix()
            if any(rel.startswith(prefix) for prefix in ignore_prefixes):
                continue
            if md_path.resolve() not in linked:
                errors.append(f"{index_rel}: unindexed document {rel}")
    return errors


MISE_RUN_RE = re.compile(r"\bmise\s+run\s+([a-zA-Z0-9_:-]+)")
CROSS_REPO_LINE_RE = re.compile(r"(?:cd\s+[^\n]*&&|poe2-zh-cn-stats|pobr|data:bump|locale:)", re.IGNORECASE)


def defined_mise_tasks(root: Path) -> set[str]:
    mise_toml = root / "mise.toml"
    if not mise_toml.is_file():
        return set()
    data = tomllib.loads(mise_toml.read_text(encoding="utf-8"))
    return set(data.get("tasks", {}).keys())


def check_mise_task_references(root: Path, skip_dirs: frozenset[str] = SKIP_DIRS) -> list[str]:
    tasks = defined_mise_tasks(root)
    if not tasks:
        return []
    errors: list[str] = []
    for md_path in iter_markdown_files(root, skip_dirs=skip_dirs):
        rel = md_path.relative_to(root).as_posix()
        for lineno, line in enumerate(md_path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if CROSS_REPO_LINE_RE.search(line):
                continue
            for match in MISE_RUN_RE.finditer(line):
                task = match.group(1)
                if task.startswith("<") or task.endswith(":"):
                    continue
                if task not in tasks:
                    errors.append(f"{rel}:{lineno}: unknown mise task `mise run {task}`")
    return errors


def check_readme_language_switchers(root: Path) -> list[str]:
    en = root / "README.md"
    zh = root / "README.zh-CN.md"
    if not (en.is_file() and zh.is_file()):
        return []
    errors: list[str] = []
    en_head = "\n".join(en.read_text(encoding="utf-8").splitlines()[:15])
    zh_head = "\n".join(zh.read_text(encoding="utf-8").splitlines()[:15])
    if "README.zh-CN.md" not in en_head:
        errors.append("README.md: missing language switcher link to README.zh-CN.md near top")
    if "README.md" not in zh_head:
        errors.append("README.zh-CN.md: missing language switcher link to README.md near top")
    return errors


class DocsTests(unittest.TestCase):
    def make_repo(self, files: dict[str, str]) -> Path:
        temp = tempfile.TemporaryDirectory(prefix="repoe-docs-test-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for rel, content in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return root

    def test_github_slug_preserves_angle_brackets_inside_code_spans(self):
        self.assertEqual(
            github_slug("Configuration: `release/<patch>[-<n>]/domains.json`"),
            "configuration-releasepatch-ndomainsjson",
        )
        self.assertEqual(github_slug("0.5.5.8 `foo` and `1`"), "0558-foo-and-1")
        self.assertEqual(github_slug("[`schema/`](schema/README.md)"), "schema")
        self.assertEqual(github_slug("Foo / Bar"), "foo--bar")

    def test_detects_broken_links_anchors_escapes_and_unindexed_docs(self):
        root = self.make_repo(
            {
                "README.md": "\n".join(
                    [
                        "[ok](RePoE/docs/README.md#docs-index)",
                        "[^note]: Footnote text with [valid](RePoE/docs/guide.md)",
                        "[missing](RePoE/docs/missing.md)",
                        "[bad-anchor](RePoE/docs/guide.md#nope)",
                        "[escape](../outside.md)",
                        "![missing-img](RePoE/docs/img.png)",
                        "```",
                        "[ignored](missing-in-fence.md)",
                        "```",
                    ]
                ),
                "RePoE/docs/README.md": "# Docs index\n\nMentions guide.md without linking it.\n",
                "RePoE/docs/guide.md": "# Guide\n",
            }
        )
        errors = check_links(root) + check_doc_indexes(root, indexes=(("RePoE/docs", "RePoE/docs/README.md", ()),))
        joined = "\n".join(errors)
        self.assertNotIn("Footnote", joined)
        self.assertNotIn("missing-in-fence.md", joined)
        self.assertIn("missing target (RePoE/docs/missing.md)", joined)
        self.assertIn("missing anchor #nope in RePoE/docs/guide.md", joined)
        self.assertIn("link escapes repository root (../outside.md)", joined)
        self.assertIn("missing target (RePoE/docs/img.png)", joined)
        self.assertIn("RePoE/docs/README.md: unindexed document guide.md", joined)

    def test_detects_unknown_mise_tasks_and_missing_language_switchers(self):
        root = self.make_repo(
            {
                "mise.toml": '[tasks.check]\nrun = "echo ok"\n',
                "README.md": "# Title\n\nRun `mise run nope`.\n",
                "README.zh-CN.md": "# 标题\n",
            }
        )
        task_errors = check_mise_task_references(root)
        self.assertTrue(any("mise run nope" in e for e in task_errors))
        switcher_errors = check_readme_language_switchers(root)
        self.assertEqual(len(switcher_errors), 2)

    def test_repository_markdown_links_anchors_and_indexes_are_valid(self):
        errors = (
            check_links(ROOT)
            + check_doc_indexes(ROOT)
            + check_mise_task_references(ROOT)
            + check_readme_language_switchers(ROOT)
        )
        self.assertEqual(errors, [], "\n".join(errors))


if __name__ == "__main__":
    unittest.main()
