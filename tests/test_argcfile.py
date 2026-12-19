"""Offline regression tests for safety-sensitive Argcfile helper behavior."""
from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
ARGCFILE = ROOT / "Argcfile.sh"


def extract_function(name: str) -> str:
    """Extract one top-level Bash function from Argcfile.sh for isolated tests."""
    lines = ARGCFILE.read_text(encoding="utf-8").splitlines()
    start = next(
        (index for index, line in enumerate(lines) if line.startswith(f"{name}() {{")),
        None,
    )
    if start is None:
        raise AssertionError(f"Could not find {name}() in Argcfile.sh")
    end = next(
        (index for index in range(start + 1, len(lines)) if lines[index].strip() == "}"),
        None,
    )
    if end is None:
        raise AssertionError(f"Could not find the end of {name}() in Argcfile.sh")
    return "\n".join(lines[start : end + 1])


class LinkToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="llm-argcfile-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "tools").mkdir()
        self.script = "\n".join(
            (
                "_is_win() { return 1; }",
                "_die() { echo \"$*\" >&2; exit 1; }",
                extract_function("_link_tool"),
                '_link_tool "$1" "$2"',
            )
        )

    def run_link(self, source: str, target: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", "-c", self.script, "test-link-tool", source, target],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_valid_link_is_relative_and_targets_expected_tool(self):
        original = self.root / "tools" / "web_search_perplexity.sh"
        original.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")

        result = self.run_link("web_search_perplexity.sh", "web_search")

        self.assertEqual(result.returncode, 0, result.stderr)
        link = self.root / "tools" / "web_search.sh"
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.readlink(), Path("web_search_perplexity.sh"))
        self.assertTrue(link.samefile(original))

    def test_rejects_path_traversal_and_unsupported_extensions(self):
        (self.root / "outside.sh").write_text("safe\n", encoding="utf-8")
        traversal = self.run_link("../outside.sh", "web_search")
        self.assertNotEqual(traversal.returncode, 0)
        self.assertIn("source must be a tool filename", traversal.stderr)
        self.assertEqual((self.root / "outside.sh").read_text(), "safe\n")

        unsupported = self.run_link("missing.txt", "web_search")
        self.assertNotEqual(unsupported.returncode, 0)
        self.assertIn("source must be a tool filename", unsupported.stderr)

    def test_rejects_self_link_without_destroying_source(self):
        source = self.root / "tools" / "web_search.sh"
        source.write_text("preserve this file\n", encoding="utf-8")

        result = self.run_link("web_search.sh", "web_search")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("source and generated tool names must differ", result.stderr)
        self.assertFalse(source.is_symlink())
        self.assertEqual(source.read_text(encoding="utf-8"), "preserve this file\n")

    def test_rejects_unapproved_generated_tool_name(self):
        source = self.root / "tools" / "search.sh"
        source.write_text("safe\n", encoding="utf-8")

        result = self.run_link("search.sh", "other")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid generated tool name", result.stderr)
        self.assertFalse((self.root / "tools" / "other.sh").exists())


if __name__ == "__main__":
    unittest.main()
