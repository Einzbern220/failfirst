"""Tests for failfirst.  Run with:  python -m pytest tests -q"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import failfirst  # noqa: E402


class UnitTests(unittest.TestCase):
    def test_is_test_file(self):
        for path in [
            "tests/test_calc.py", "pkg/foo_test.py", "src/__tests__/x.js",
            "a/b.test.ts", "a/b.spec.tsx", "test_thing.py",
        ]:
            self.assertTrue(failfirst.is_test_file(path), path)
        for path in ["calc.py", "src/app.js", "docs/testing.md"]:
            self.assertFalse(failfirst.is_test_file(path), path)

    def test_parse_name_status(self):
        out = "M\0tests/test_a.py\0A\0tests/test_b.py\0R100\0old.py\0new.py\0"
        self.assertEqual(
            failfirst.parse_name_status(out),
            [("M", "tests/test_a.py"), ("A", "tests/test_b.py"), ("R", "new.py")],
        )

    def test_classification(self):
        self.assertEqual(failfirst.classify_pytest(0), "pass")
        self.assertEqual(failfirst.classify_pytest(1), "fail")
        self.assertEqual(failfirst.classify_pytest(5), "notest")
        self.assertEqual(failfirst.classify_pytest(2, "ERROR collecting tests"), "collect_error")
        self.assertEqual(failfirst.verdict("fail", "pass"), "proven")
        self.assertEqual(failfirst.verdict("collect_error", "pass"), "proven")
        self.assertEqual(failfirst.verdict("pass", "pass"), "weak")
        self.assertEqual(failfirst.verdict("fail", "fail"), "broken")
        self.assertEqual(failfirst.verdict("error", "pass"), "error")

    def test_parse_added_lines(self):
        diff = (
            "diff --git a/tests/t.py b/tests/t.py\n"
            "@@ -10,0 +11,2 @@\n"
            "+def test_new():\n"
            "+    pass\n"
            "@@ -40 +45 @@\n"
            "-old\n"
            "+new\n"
        )
        self.assertEqual(failfirst.parse_added_lines(diff), {11, 12, 45})
        blank_diff = (
            "@@ -10,0 +11,3 @@\n"
            "+def test_new():\n"
            "+\n"
            "+    pass\n"
        )
        self.assertEqual(failfirst.parse_added_lines(blank_diff), {11, 13})

    def test_python_targets(self):
        src = (
            "import pytest\n\n"
            "def helper():\n    pass\n\n"
            "def test_new():\n    assert True\n\n"
            "class TestGroup:\n"
            "    def test_method(self):\n        assert True\n"
        )
        targets = failfirst.python_targets_from_source("tests/test_x.py", src, {10, 11})
        self.assertEqual([t.name for t in targets], ["TestGroup::test_method"])
        all_targets = failfirst.python_targets_from_source("tests/test_x.py", src, None)
        self.assertEqual([t.name for t in all_targets], ["test_new", "TestGroup::test_method"])

    def test_js_targets(self):
        src = (
            "test('old', () => { expect(1).toBe(1) })\n"
            "it('new one', () => {\n"
            "  expect(2).toBe(2)\n"
            "})\n"
            "describe('x', () => test('inner', () => {}))\n"
        )
        targets = failfirst.js_targets_from_source("a.test.js", src, {2, 3})
        self.assertIn("new one", [t.name for t in targets])
        self.assertNotIn("old", [t.name for t in targets])


class EndToEndTests(unittest.TestCase):
    def _git(self, repo, *args):
        subprocess.run(["git", "-C", repo, *args], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_proven_weak_and_clean_exit_codes(self):
        with tempfile.TemporaryDirectory() as repo:
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "t@example.com")
            self._git(repo, "config", "user.name", "t")

            Path(repo, "calc.py").write_text("def add(a, b):\n    return a - b\n")
            Path(repo, "tests").mkdir()
            Path(repo, "tests", "test_calc.py").write_text(
                "from calc import add\n\ndef test_existing():\n    assert add(0, 0) == 0\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "base")
            base = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()

            Path(repo, "calc.py").write_text("def add(a, b):\n    return a + b\n")
            Path(repo, "tests", "test_calc.py").write_text(
                "from calc import add\n\n"
                "def test_existing():\n    assert add(0, 0) == 0\n\n"
                "def test_add():\n    assert add(2, 3) == 5\n\n"
                "def test_smoke():\n    assert 1 == 1\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "fix")
            head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()

            proc = subprocess.run(
                [sys.executable, str(ROOT / "failfirst.py"), "check",
                 "--repo", repo, "--base", base, "--head", head, "--json"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            self.assertIn(proc.returncode, (0, 1, 2), proc.stdout)
            data = json.loads(proc.stdout)
            verdicts = {o["node"].split("::")[-1]: o["verdict"] for o in data["outcomes"]}
            self.assertEqual(verdicts.get("test_add"), "proven", proc.stdout)
            self.assertEqual(verdicts.get("test_smoke"), "weak", proc.stdout)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertEqual(data["summary"]["proven"], 1)
            self.assertEqual(data["summary"]["weak"], 1)


if __name__ == "__main__":
    unittest.main()
