"""Tests for failfirst.  Run with:  python -m pytest tests -q"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


class JsStubEndToEndTests(unittest.TestCase):
    """Exercise the JS code path (detection, worktrees, classification) without npm.

    The real vitest and jest runners were verified manually on Windows; this
    test keeps the JS pipeline covered in CI by stubbing only the runner call.
    """

    def _git(self, repo, *args):
        subprocess.run(["git", "-C", repo, *args], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_js_flow_with_stub_runner(self):
        with tempfile.TemporaryDirectory() as repo:
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "t@example.com")
            self._git(repo, "config", "user.name", "t")
            Path(repo, "package.json").write_text(json.dumps({"devDependencies": {"jest": "^30.0.0"}}))
            Path(repo, "calc.js").write_text("function add(a, b) { return a - b }\nmodule.exports = { add }\n")
            Path(repo, "tests").mkdir()
            Path(repo, "tests", "calc.test.js").write_text(
                "const { add } = require('../calc.js')\n\n"
                "test('handles zero', () => { expect(add(0, 0)).toBe(0) })\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "base")
            base = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()

            Path(repo, "calc.js").write_text("function add(a, b) { return a + b }\nmodule.exports = { add }\n")
            Path(repo, "tests", "calc.test.js").write_text(
                "const { add } = require('../calc.js')\n\n"
                "test('handles zero', () => { expect(add(0, 0)).toBe(0) })\n\n"
                "test('adds two numbers', () => { expect(add(2, 3)).toBe(5) })\n\n"
                "test('smoke', () => { expect(1).toBe(1) })\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "head")
            head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()

            seen_runners = []

            def fake_run_target(target, worktree, kind, args, js_runner):
                seen_runners.append(js_runner)
                on_base = os.path.basename(os.path.normpath(worktree)) == "base"
                if target.name == "adds two numbers":
                    return (1 if on_base else 0), ""
                return 0, ""

            out = io.StringIO()
            with mock.patch.object(failfirst, "run_target", fake_run_target), contextlib.redirect_stdout(out):
                code = failfirst.main(["check", "--repo", repo, "--base", base, "--head", head, "--json"])

            data = json.loads(out.getvalue())
            verdicts = {o["node"].split(" :: ")[-1]: o["verdict"] for o in data["outcomes"]}
            self.assertEqual(verdicts.get("adds two numbers"), "proven", out.getvalue())
            self.assertEqual(verdicts.get("smoke"), "weak", out.getvalue())
            self.assertNotIn("handles zero", verdicts, out.getvalue())
            self.assertEqual(code, 1, out.getvalue())
            self.assertTrue(seen_runners and all(r == "jest" for r in seen_runners), seen_runners)


if __name__ == "__main__":
    unittest.main()
