"""Tests for failfirst.  Run with:  python -m pytest tests -q"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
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
            "test.js", "test-calc.cjs", "calc-test.mjs", "calc_test.js",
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
        self.assertEqual(failfirst.classify_pytest(1, "python: No module named pytest"), "error")
        self.assertEqual(failfirst.classify_pytest(2, "ERROR collecting tests"), "collect_error")
        self.assertEqual(
            failfirst.classify_pytest(2, "ImportError while importing test module 'tests/test_x.py'."),
            "collect_error",
        )
        self.assertEqual(failfirst.classify_pytest(3, "INTERNALERROR> boom"), "error")
        self.assertEqual(failfirst.classify_pytest(4, "ERROR: unrecognized arguments: --cov"), "error")
        self.assertEqual(failfirst.classify_pytest(5), "notest")
        self.assertEqual(failfirst.classify_pytest(124, "[failfirst] timed out"), "error")
        self.assertEqual(failfirst.classify_js(0, ""), "pass")
        self.assertEqual(failfirst.classify_js(1, "npm error could not determine executable to run"), "error")
        self.assertEqual(failfirst.classify_js(1, "No test files found"), "notest")
        self.assertEqual(failfirst.classify_js(124, "[failfirst] timed out"), "error")
        self.assertEqual(failfirst.verdict("fail", "pass"), "proven")
        self.assertEqual(failfirst.verdict("collect_error", "pass"), "proven")
        self.assertEqual(failfirst.verdict("pass", "pass"), "weak")
        self.assertEqual(failfirst.verdict("fail", "fail"), "broken")
        self.assertEqual(failfirst.verdict("error", "pass"), "error")
        self.assertEqual(failfirst.verdict("error", "error"), "error")
        self.assertEqual(failfirst.verdict("fail", "error"), "error")

    def test_diagnose_environment_python(self):
        hints = failfirst.diagnose_environment(
            "pytest", "error", "error", "", "python: No module named pytest"
        )
        self.assertTrue(any("pip install pytest" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "collect_error", "collect_error", "",
            "ERROR collecting tests/test_a.py\nModuleNotFoundError: No module named 'trio'"
        )
        self.assertTrue(any("pip install trio" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "collect_error", "collect_error", "",
            "importlib.metadata.PackageNotFoundError: No package metadata was found for click"
        )
        self.assertTrue(any("pip install -e ." in h and "click" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "error", "error", "",
            "ERROR: unrecognized arguments: --timeout=30 --cov=pkg"
        )
        self.assertTrue(any("pytest-timeout" in h or "pytest-cov" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "fail", "fail", "",
            "E       fixture 'mocker' not found"
        )
        self.assertTrue(any("pytest-mock" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "fail", "fail", "",
            "E       fixture 'custom_db' not found"
        )
        self.assertTrue(any("conftest.py" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "fail", "fail", "",
            "async def functions are not natively supported."
        )
        self.assertTrue(any("pytest-asyncio" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "error", "error", "",
            "INTERNALERROR> pytest.PytestDeprecationWarning: The configuration option "
            "\"asyncio_default_fixture_loop_scope\" is unset."
        )
        self.assertTrue(any("asyncio_default_fixture_loop_scope=function" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "fail", "fail", "",
            "E       DeprecationWarning: ImmutableDict is deprecated\nfilterwarnings = ['error']"
        )
        self.assertTrue(any("PYTEST_ADDOPTS=\"-W default\"" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "error", "pass",
            "something\n[failfirst] timed out", "1 passed"
        )
        self.assertTrue(any("--timeout" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "pytest", "fail", "fail", "", "E       assert 1 == 2"
        )
        self.assertEqual(hints, [])

    def test_diagnose_environment_js(self):
        hints = failfirst.diagnose_environment(
            "js", "error", "error", "", "npm error could not determine executable to run"
        )
        self.assertTrue(any("npm install" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "js", "fail", "fail", "", "Error: Cannot find module 'lodash'"
        )
        self.assertTrue(any("lodash" in h and "npm install" in h for h in hints), hints)

        hints = failfirst.diagnose_environment(
            "js", "fail", "fail", "", "SyntaxError: Cannot use import statement outside a module"
        )
        self.assertTrue(any("ESM/TypeScript" in h for h in hints), hints)

    def test_diagnose_environment_node(self):
        cases = [
            ("error", "node: bad option: --test-name-pattern", "--test-name-pattern"),
            ("error", "node: bad option: --test-reporter=tap", "--test-reporter=tap"),
            ("error", "SyntaxError: Cannot use import statement outside a module", "ESM/TypeScript"),
            ("error", "Error: Cannot find package 'my-dependency'", "my-dependency"),
            ("notest", "", "unique, literal test names"),
        ]
        for status, message, expected in cases:
            with self.subTest(status=status, message=message):
                hints = failfirst.diagnose_environment(
                    "js", status, status, "", message, js_runner="node"
                )
                self.assertTrue(any(expected in h for h in hints), hints)
                self.assertFalse(any("npm install" in h or "Jest/Vitest" in h for h in hints), hints)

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

    def test_unittest_targets(self):
        src = (
            "import unittest as ut\n"
            "from unittest import IsolatedAsyncioTestCase as AsyncCase\n"
            "class Base(ut.TestCase):\n    def test_old(self): pass\n"
            "class Child(Base):\n    def testNew(self): pass\n"
            "class Async(AsyncCase):\n    async def test_async(self): pass\n"
            "def test_plain(): pass\n"
        )
        targets = failfirst.python_targets_from_source("tests/test_x.py", src, {6, 8, 9})
        self.assertEqual([(t.kind, t.node) for t in targets], [
            ("unittest", "tests.test_x.Child.testNew"),
            ("unittest", "tests.test_x.Async.test_async"),
            ("pytest", "tests/test_x.py::test_plain"),
        ])
        for path in ("test-dir/test_x.py", "test_x.extra.py", "tests/123.py"):
            with self.assertRaisesRegex(failfirst.FailfirstError, "invalid unittest module path"):
                failfirst.Target(path, "Child::testNew", "unittest").node

    def test_unittest_runner_selection(self):
        src = "from unittest import TestCase\nclass C(TestCase):\n    def test_x(self): pass\n"
        for runner, probe, expected in [
            ("auto", (0, ""), "test_x.py::C::test_x"),
            ("auto", (1, "No module named 'pytest'"), "test_x.C.test_x"),
            ("pytest", None, "test_x.py::C::test_x"),
            ("unittest", None, "test_x.C.test_x"),
        ]:
            targets = failfirst.python_targets_from_source("test_x.py", src + "def test_plain(): pass\n", None)
            out = io.StringIO()
            with mock.patch.object(failfirst, "collect_targets", return_value=("base", targets)), \
                    mock.patch.object(failfirst, "read_ignore_patterns", return_value=[]), \
                    mock.patch.object(failfirst, "run_cmd", return_value=probe) as run, \
                    contextlib.redirect_stdout(out):
                code = failfirst.main(["check", "--base", "base", "--dry-run", "--py-runner", runner,
                                       "--python", "other-python"])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue().splitlines()[-2:], ["  " + expected, "  test_x.py::test_plain"])
            if runner == "auto":
                run.assert_called_once_with(["other-python", "-c", "import pytest"], timeout=120)
            else:
                run.assert_not_called()

    def test_unittest_classification(self):
        classify = failfirst.classify_unittest
        self.assertEqual(classify(5, "NO TESTS RAN"), "notest")
        self.assertEqual(classify(0, "Ran 0 tests in 0.000s\n\nOK"), "notest")
        self.assertEqual(classify(0, "Ran 1 test in 0.000s\n\nOK (skipped=1)"), "error")
        self.assertEqual(classify(1, "ImportError: unknown"), "error")
        self.assertEqual(classify(124, "[failfirst] timed out"), "error")
        hints = failfirst.diagnose_environment("unittest", "notest", "pass", "No module named pytest", "")
        self.assertIn("unittest", " ".join(hints))
        self.assertNotIn("pytest", " ".join(hints))
        hints = failfirst.diagnose_environment(
            "unittest", "fail", "fail", "", "ModuleNotFoundError: No module named 'yaml'")
        self.assertIn("pip install PyYAML", " ".join(hints))

    def test_unittest_loader_errors(self):
        with tempfile.TemporaryDirectory() as repo:
            Path(repo, "test_bad.py").write_text("import missing_failfirst_dependency\n")
            Path(repo, "test_case.py").write_text(
                "import unittest\nclass C(unittest.TestCase):\n"
                "    def test_error(self): raise ImportError('inside test')\n"
            )
            for node, expected in [
                ("test_bad.C.test_x", "collect_error"),
                ("test_case.C.test_missing", "notest"),
                ("test_case.Missing.test_x", "notest"),
                ("test_case.C.test_error", "fail"),
            ]:
                rc, out = failfirst.run_cmd([sys.executable, "-m", "unittest", node], cwd=repo)
                self.assertEqual(failfirst.classify_unittest(rc, out), expected, out)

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

    def test_node_test_detection(self):
        for statement in [
            "import test from 'node:test'",
            'import { it, test } from "node:test"',
            "const { test } = require('node:test')",
            "const test = require('node:test')",
        ]:
            targets = failfirst.js_targets_from_source(
                "a.test.js", statement + "\ntest('works', () => {})", None)
            self.assertEqual(targets[0].js_runner, "node", statement)
        other = "// import test from 'node:test'\ntest('works', () => {})"
        self.assertIsNone(failfirst.js_targets_from_source("a.test.js", other, None)[0].js_runner)

        for scripts, deps, expected in [
            ({"test": "node --test ./test"}, {"jest": "30"}, "node"),
            ({"test:unit": "node --test"}, {}, "node"),
            ({"test:unit": "node --test"}, {"vitest": "3"}, "vitest"),
            ({"test": "echo node --test"}, {}, None),
            ({"test": "node --test-reporter=tap"}, {}, None),
        ]:
            package = json.dumps({"scripts": scripts, "devDependencies": deps})
            with mock.patch.object(failfirst, "git", return_value=(0, package)):
                self.assertEqual(failfirst.detect_js_runner(".", "HEAD"), expected, scripts)

    def test_forced_node_runner_without_npx(self):
        args = failfirst.build_parser().parse_args(["check", "--base", "base", "--js-runner", "node"])
        target = failfirst.Target("a.test.js", r"reader\'s [a+b]", "js")
        with mock.patch.object(shutil, "which", return_value=None), mock.patch.object(failfirst, "run_cmd") as run:
            failfirst.run_target(target, ".", "js", args, args.js_runner)
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[:2], ["node", "--test"])
        self.assertIn("--test-name-pattern=^%s$" % re.escape("reader's [a+b]"), cmd)

    def test_node_test_classification(self):
        classify = failfirst.classify_node_test
        passed = "# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n"
        failed = "# pass 0\n# fail 1\n# cancelled 0\n# skipped 0\n# todo 0\n"
        self.assertEqual(classify(0, "ok 1 - adds\n" + passed, "adds"), "pass")
        self.assertEqual(classify(1, "not ok 1 - adds\n  failureType: 'testCodeFailure'\n" + failed,
                                  "adds"), "fail")
        self.assertEqual(classify(0, "1..0\nok 1 - a.test.js\n" + passed, "adds"), "notest")
        self.assertEqual(classify(0, "ok 1 - adds more\n" + passed, "adds"), "notest")
        for rc, output in [
            (0, "ok 1 - adds # SKIP\n" + passed),
            (0, "ok 1 - adds # TODO\n" + passed),
            (0, "ok 1 - adds\nok 2 - adds\n" + passed),
            (0, "ok 1 - adds\n" + passed.replace("pass 1", "pass 2")),
            (1, "not ok 1 - adds\n  failureType: 'hookFailed'\n" + failed),
            (1, "not ok 1 - adds\n  failureType: 'testCodeFailure'\n  error: Cannot find module 'a'\n"
             + failed),
            (1, "not ok 1 - a.test.js\n" + failed),
            (124, "[failfirst] timed out"),
        ]:
            self.assertEqual(classify(rc, output, "adds"), "error", output)


class EndToEndTests(unittest.TestCase):
    def _git(self, repo, *args):
        subprocess.run(["git", "-C", repo, *args], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_node_test_proven_and_weak(self):
        with tempfile.TemporaryDirectory() as repo:
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "t@example.com")
            self._git(repo, "config", "user.name", "t")
            Path(repo, "calc.cjs").write_text("module.exports = (a, b) => a - b\n")
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "base")

            Path(repo, "calc.cjs").write_text("module.exports = (a, b) => a + b\n")
            Path(repo, "calc.test.cjs").write_text(
                "const test = require('node:test')\n"
                "const assert = require('node:assert/strict')\n"
                "const add = require('./calc.cjs')\n"
                "test('adds (2+3) [ok]? #1', () => assert.equal(add(2, 3), 5))\n"
                "test('adds', () => assert.equal(add(2, 0), 2))\n"
                "test('reader\\'s choice', () => assert.equal(add(1, 0), 1))\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "fix")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = failfirst.main(["check", "--repo", repo, "--base", "HEAD~1", "--json"])
            results = json.loads(out.getvalue())["outcomes"]
            self.assertEqual(code, 1, results)
            self.assertEqual([(r["base_status"], r["head_status"], r["verdict"]) for r in results],
                             [("fail", "pass", "proven"), ("pass", "pass", "weak"),
                              ("pass", "pass", "weak")], results)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_node_test_skipped_duplicate_and_missing_names(self):
        with tempfile.TemporaryDirectory() as repo:
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "t@example.com")
            self._git(repo, "config", "user.name", "t")
            Path(repo, "package.json").write_text('{"scripts":{"test":"node --test"}}')
            Path(repo, "harness.cjs").write_text("module.exports = require('node:test')\n")
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "base")
            Path(repo, "test").mkdir()
            Path(repo, "test", "cases.cjs").write_text(
                "const test = require('../harness.cjs')\n"
                "test.skip('later', () => {})\n"
                "test('same', () => {})\n"
                "test('same', () => {})\n"
                "if (false) test('missing', () => {})\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "tests")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = failfirst.main(["check", "--repo", repo, "--base", "HEAD~1", "--json"])
            self.assertEqual(code, 2, out.getvalue())
            results = json.loads(out.getvalue())["outcomes"]
            self.assertEqual([r["verdict"] for r in results], ["error"] * 3, results)
            self.assertEqual(results[-1]["head_status"], "notest", results)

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
            schema = json.loads((ROOT / "docs" / "json-schema.json").read_text(encoding="utf-8"))
            self.assertEqual(set(data), set(schema["properties"]))
            self.assertEqual(set(data["summary"]), set(schema["properties"]["summary"]["properties"]))
            for outcome in data["outcomes"]:
                self.assertEqual(set(outcome), set(schema["$defs"]["outcome"]["properties"]))
            verdicts = {o["node"].split("::")[-1]: o["verdict"] for o in data["outcomes"]}
            self.assertEqual(verdicts.get("test_add"), "proven", proc.stdout)
            self.assertEqual(verdicts.get("test_smoke"), "weak", proc.stdout)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertEqual(data["summary"]["proven"], 1)
            self.assertEqual(data["summary"]["weak"], 1)
            for outcome in data["outcomes"]:
                self.assertEqual(outcome["hints"], [])

    def test_unittest_proven_and_weak(self):
        with tempfile.TemporaryDirectory() as repo:
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "t@example.com")
            self._git(repo, "config", "user.name", "t")
            Path(repo, "calc.py").write_text("def add(a, b): return a - b\n")
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "base")

            Path(repo, "calc.py").write_text("def add(a, b): return a + b\n")
            Path(repo, "tests").mkdir()
            Path(repo, "tests", "__init__.py").touch()
            Path(repo, "tests", "test_calc.py").write_text(
                "import unittest\nfrom calc import add\n"
                "class Base(unittest.TestCase): pass\n"
                "class Calc(Base):\n"
                "    def test_add(self): self.assertEqual(add(2, 3), 5)\n"
                "    def test_zero(self): self.assertEqual(add(2, 0), 2)\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "fix")
            for runner, kind, prefix in [
                ("unittest", "unittest", "tests.test_calc.Calc."),
                ("auto", "pytest", "tests/test_calc.py::Calc::"),
            ]:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = failfirst.main(["check", "--repo", repo, "--base", "HEAD~1",
                                           "--py-runner", runner, "--json"])
                outcomes = json.loads(out.getvalue())["outcomes"]
                self.assertEqual(code, 1, outcomes)
                self.assertEqual([(o["kind"], o["node"], o["verdict"]) for o in outcomes], [
                    (kind, prefix + "test_add", "proven"),
                    (kind, prefix + "test_zero", "weak"),
                ], outcomes)

    def test_environment_hints_in_cli_and_json(self):
        with tempfile.TemporaryDirectory() as repo:
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "t@example.com")
            self._git(repo, "config", "user.name", "t")
            Path(repo, "tests").mkdir()
            Path(repo, "tests", "test_env.py").write_text("def test_old():\n    assert True\n")
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "base")
            base = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()

            Path(repo, "tests", "test_env.py").write_text(
                "import nonexistent_pkg_for_failfirst_test\n\n"
                "def test_old():\n    assert True\n\n"
                "def test_one():\n    assert True\n\n"
                "def test_two():\n    assert True\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "head")
            head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()

            proc_json = subprocess.run(
                [sys.executable, str(ROOT / "failfirst.py"), "check",
                 "--repo", repo, "--base", base, "--head", head, "--json"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            self.assertEqual(proc_json.returncode, 2, proc_json.stdout)
            data = json.loads(proc_json.stdout)
            self.assertEqual(data["summary"]["broken"], 2, proc_json.stdout)
            for outcome in data["outcomes"]:
                self.assertTrue(
                    any("nonexistent_pkg_for_failfirst_test" in h for h in outcome["hints"]),
                    outcome,
                )

            proc_text = subprocess.run(
                [sys.executable, str(ROOT / "failfirst.py"), "check",
                 "--repo", repo, "--base", base, "--head", head, "--quiet"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            self.assertEqual(proc_text.returncode, 2, proc_text.stdout)
            self.assertIn("Environment hints:", proc_text.stdout)
            self.assertEqual(
                proc_text.stdout.count("Missing Python module 'nonexistent_pkg_for_failfirst_test'"),
                1,
                proc_text.stdout,
            )


class IgnoreFileTests(unittest.TestCase):
    def test_patterns(self):
        target = failfirst.Target("tests/legacy/test_calc.py", "TestCalc::test_add", "pytest")
        for pattern in ("tests/legacy/test_calc.py", "tests/legacy/", "tests/*", "*/test_calc.py",
                        "tests/legacy/test_calc.py::TestCalc::test_add", "*::test_a*"):
            self.assertTrue(failfirst.is_ignored(target, [pattern]), pattern)
        for pattern in ("test_calc.py", "tests/leg", "tests/legacy", "Tests/legacy/", "test_add",
                        "tests/legacy/test_calc.py::test_add"):
            self.assertFalse(failfirst.is_ignored(target, [pattern]), pattern)

    def _git(self, repo, *args):
        subprocess.run(["git", "-C", repo, *args], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _check(self, repo, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = failfirst.main(["check", "--repo", repo, "--base", "HEAD~1", *args])
        return code, out.getvalue()

    def test_ignored_tests_are_listed_but_not_run(self):
        with tempfile.TemporaryDirectory() as repo:
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "t@example.com")
            self._git(repo, "config", "user.name", "t")
            Path(repo, "tests").mkdir()
            Path(repo, "calc.py").write_text("def add(a, b):\n    return a - b\n")
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "base")

            Path(repo, "calc.py").write_text("def add(a, b):\n    return a + b\n")
            Path(repo, "tests", "test_calc.py").write_text(
                "from calc import add\n\n"
                "def test_add():\n    assert add(2, 3) == 5\n\n"
                "def test_zero():\n    assert add(0, 0) == 0\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "fix")
            self.assertEqual(self._check(repo, "--quiet")[0], 1)

            ignore = Path(repo, ".failfirstignore")
            ignore.write_text("# passes on base on purpose\n\ntests/test_calc.py::test_zero\n")
            code, out = self._check(repo, "--quiet")
            self.assertEqual(code, 1, "an uncommitted ignore file must not count\n" + out)

            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "--amend", "-m", "fix")
            code, out = self._check(repo, "--quiet")
            self.assertEqual(code, 0, out)
            self.assertIn("[IGNORE] tests/test_calc.py::test_zero", out)
            self.assertIn("1 proven, 0 weak, 0 broken, 0 error, 1 ignored", out)

            code, out = self._check(repo, "--json")
            data = json.loads(out)
            self.assertEqual(data["ignored"], ["tests/test_calc.py::test_zero"])
            self.assertEqual([o["node"] for o in data["outcomes"]], ["tests/test_calc.py::test_add"])

            code, out = self._check(repo, "--dry-run")
            self.assertIn("1 changed test(s):\n  tests/test_calc.py::test_add\n", out)
            self.assertIn("1 ignored by .failfirstignore:\n  tests/test_calc.py::test_zero\n", out)

            ignore.write_text("tests/\n")
            self._git(repo, "commit", "-q", "-a", "--amend", "-m", "fix")
            code, out = self._check(repo, "--json")
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(out)["outcomes"], [])
            self.assertEqual(len(json.loads(out)["ignored"]), 2)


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
            Path(repo, "native.test.mjs").write_text(
                "import { it } from 'node:test'\nit('native', () => {})\n"
            )
            self._git(repo, "add", ".")
            self._git(repo, "commit", "-q", "-m", "head")
            head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()

            seen_runners = []

            def fake_run_target(target, worktree, kind, args, js_runner):
                seen_runners.append((target.name, js_runner))
                if js_runner == "node":
                    return 0, "1..0\n# pass 0\n# fail 0\n# cancelled 0\n"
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
            self.assertEqual(verdicts.get("native"), "error", out.getvalue())
            native = next(o for o in data["outcomes"] if o["node"].endswith(" :: native"))
            self.assertTrue(any("unique, literal test names" in h for h in native["hints"]), native)
            self.assertNotIn("handles zero", verdicts, out.getvalue())
            self.assertEqual(code, 1, out.getvalue())
            self.assertEqual(set(seen_runners), {
                ("adds two numbers", "jest"), ("smoke", "jest"), ("native", "node"),
            })
            seen_runners.clear()
            with mock.patch.object(failfirst, "run_target", fake_run_target), contextlib.redirect_stdout(out):
                failfirst.main(["check", "--repo", repo, "--base", base, "--js-runner", "vitest"])
            self.assertEqual({runner for _, runner in seen_runners}, {"vitest"})


if __name__ == "__main__":
    unittest.main()
