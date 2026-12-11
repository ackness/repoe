"""Offline architectural and boundary invariants for RePoE.

Replaces prose-only rules in AGENTS.md / docs with executable CI checks:
- Pure Python fork (no Rust crate/adapter files).
- Strict package layering: client/ (acquisition) -> native/ (decoding) -> release/ (packaging/publication).
- Every module in RePoE/parser/poe2/ is an exporter (Parser_Base subclass).
- No local machine paths in tracked RePoE/ or schema/ files.
- Immutability of historical capture requests and accepted entries in sources/sources.lock.json.
"""

import ast
import hashlib
import json
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]

FROZEN_CAPTURE_REQUESTS = {
    "RePoE/client/china-names-request-1.json": "7abce2e828e06e5b8a84f1064428bcacfdfcc9877b762951515bbbb96ea8dc0a",
    "RePoE/client/china-text-request.json": "31a997fa26dbd6e62d7292c662b637fac4cb5bf3ba07243ae79d531c2f67ff1d",
    "RePoE/client/china-text-request-2.json": "7e29c451f7f2b5e3c9ffb5e808fbc1a1f0a0054b9e564d8468756180b028d7ce",
}

FROZEN_SOURCES_LOCK_ENTRIES = {
    ("sources", "official-client-0.5.5.5"): "6fffef543494438d821640cbac9ff2a7ea1e08a9210cf41e0295c845bfc87d91",
    ("sources", "official-passive-tree"): "68efa50db32e30635eaf4a10ec8243e39915ce50dda6c87c4e1e66fea436eb7f",
    (
        "acquisition_acceptances",
        "actor-ot-0.5.5.5-international",
    ): "ac4e155a278dc6fd910ba925ff6abf700ca27faa8889df681caa5c556638502d",
    (
        "acquisition_acceptances",
        "description-relations-0.5.5.5-international",
    ): "c0e7543255aedb93da88e538ec5f1d96758663dee737c732f1ad0e46f11c8a8e",
    (
        "acquisition_acceptances",
        "f77-0.5.5.5-international",
    ): "314dc3ba1feaf833c9e4781e9bea07702473000ba51c2ea66846a4aa4b1a854b",
    (
        "acquisition_acceptances",
        "locale-native-tables-0.5.5.5-international",
    ): "3248529d28c5081b10c457449bd3e1ece0014a59968e6868e525ade92697f009",
    (
        "acquisition_acceptances",
        "six-supplement-dat-0.5.5.5-international",
    ): "802795bc53fadd1d02e1d2266d805d9b84d6c3dd5db1fb9ecc3c426ecc3a11e2",
    (
        "acquisition_acceptances",
        "ten-csd-0.5.5.5-international",
    ): "f98852fdeea0852ad3c0edbaa1a2c65b60eafccc058a21083bd9a4bd848d7c9b",
    (
        "acquisition_acceptances",
        "tree-and-inheritance-0.5.5.5-international",
    ): "1ca72fcb913f337187ea5db7fbc5fbd4e641925666742a822ca433345821de66",
}


def _resolve_relative_import(py_path: Path, level: int, module: str | None, names: list[str]) -> set[str]:
    rel = py_path.relative_to(ROOT).with_suffix("")
    pkg_parts = list(rel.parts[:-1])
    if level > len(pkg_parts):
        return set()
    base = pkg_parts[: len(pkg_parts) - (level - 1)]
    if module:
        return {".".join([*base, module])}
    return {".".join([*base, name]) for name in names}


def _imported_modules(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                modules.update(
                    _resolve_relative_import(py_path, node.level, node.module, [alias.name for alias in node.names])
                )
            elif node.module:
                modules.add(node.module)
    return modules


class ArchitectureTests(unittest.TestCase):
    def test_pure_python_repository_has_no_rust_files(self):
        tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
        rust_files = [p for p in tracked if p.endswith(".rs") or Path(p).name == "Cargo.toml"]
        self.assertEqual(rust_files, [], f"RePoE must remain pure Python; found: {rust_files}")

    def test_client_package_does_not_import_native_or_release(self):
        violations: list[str] = []
        for path in sorted((ROOT / "RePoE/client").glob("*.py")):
            for mod in sorted(_imported_modules(path)):
                if mod.startswith(("RePoE.native", "RePoE.release")):
                    violations.append(f"{path.relative_to(ROOT)} imports {mod}")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_native_package_does_not_import_release_or_http(self):
        violations: list[str] = []
        for path in sorted((ROOT / "RePoE/native").glob("*.py")):
            for mod in sorted(_imported_modules(path)):
                if mod.startswith(("RePoE.release", "requests", "urllib.request")):
                    violations.append(f"{path.relative_to(ROOT)} imports {mod}")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_parser_poe2_contains_only_exporter_modules(self):
        violations: list[str] = []
        for path in sorted((ROOT / "RePoE/parser/poe2").glob("*.py")):
            if path.name == "__init__.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            has_parser_class = any(
                isinstance(node, ast.ClassDef)
                and any(
                    (isinstance(base, ast.Name) and base.id == "Parser_Module")
                    or (isinstance(base, ast.Attribute) and base.attr == "Parser_Module")
                    for base in node.bases
                )
                for node in tree.body
            )
            if not has_parser_class:
                violations.append(str(path.relative_to(ROOT)))
        self.assertEqual(
            violations,
            [],
            f"Non-exporter modules in RePoE/parser/poe2/ are auto-loaded as exporters: {violations}",
        )

    def test_no_local_machine_paths_in_tracked_code_or_schema(self):
        tracked = subprocess.check_output(["git", "ls-files", "RePoE/", "schema/"], cwd=ROOT, text=True).splitlines()
        hits: list[str] = []
        for rel in tracked:
            if not rel.endswith((".py", ".json", ".ps1")):
                continue
            text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
            for marker in ("/Users/", "/home/"):
                if marker in text:
                    hits.append(f"{rel} contains {marker!r}")
        self.assertEqual(hits, [], "\n".join(hits))

    def test_frozen_capture_requests_are_immutable(self):
        for rel, expected in FROZEN_CAPTURE_REQUESTS.items():
            actual = hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()
            self.assertEqual(actual, expected, f"Frozen capture request modified: {rel}")

    def test_sources_lock_historical_entries_are_append_only(self):
        doc = json.loads((ROOT / "sources/sources.lock.json").read_text(encoding="utf-8"))
        for (section, key), expected in FROZEN_SOURCES_LOCK_ENTRIES.items():
            self.assertIn(key, doc.get(section, {}), f"Missing historical entry {section}.{key}")
            actual = hashlib.sha256(
                json.dumps(doc[section][key], sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            self.assertEqual(actual, expected, f"Historical sources.lock entry modified: {section}.{key}")

    def test_relative_import_resolution_catches_layer_violations(self):
        sample_path = ROOT / "RePoE/client/sample.py"
        self.assertEqual(_resolve_relative_import(sample_path, 2, "native", ["facts"]), {"RePoE.native"})
        self.assertEqual(
            _resolve_relative_import(sample_path, 2, None, ["native", "release"]), {"RePoE.native", "RePoE.release"}
        )
        self.assertEqual(_resolve_relative_import(sample_path, 1, "helper", ["x"]), {"RePoE.client.helper"})


if __name__ == "__main__":
    unittest.main()
