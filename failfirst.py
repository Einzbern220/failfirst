#!/usr/bin/env python3
"""failfirst -- make new tests prove the fix.

For a pull request, find the tests added or modified in the diff, run them on
the base commit (with the head version of the changed test files overlaid) and
then on the head commit.  A useful regression test fails on base and passes on
head.

Exit codes:
    0  every detected test was proven (or nothing to check)
    1  at least one detected test already passed on base (a "weak" test)
    2  operational error, or a test did not pass on head

The tool is stdlib-only and never touches the working tree: it uses temporary
git worktrees and removes them afterwards.
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import keyword
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

__version__ = "0.1.0"

IGNORE_FILE = ".failfirstignore"

HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
PY_TEST_FILE_RE = re.compile(r"(^|/)(tests?|__tests__)/|(^|/)test_.*\.py$|_test\.py$")
JS_TEST_FILE_RE = re.compile(
    r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)__tests__/|"
    r"(?:^|/)(?:tests?/.*|test|test-.+|[^/]+[-_]test)\.[cm]?js$"
)
NODE_TEST_IMPORT_RE = re.compile(
    r"""(?:^|;)[ \t]*(?:import\s+(?:[^;'"]*?\bfrom\s*)?|"""
    r"""(?:(?:const|let|var)\s+[^;=]+=\s*)?(?:await\s+)?(?:require|import)\s*\(\s*)"""
    r"""['"]node:test['"]""", re.M,
)
NODE_TEST_SCRIPT_RE = re.compile(r"(?:^|&&|\|\||;)\s*node\s+--test(?:\s|$)")
JS_TEST_CALL_RE = re.compile(
    r"""(?<![\w$.])(?:it|test)(?:\.(?:only|skip|concurrent|todo))?\s*\(\s*(['"`])((?:\\.|(?!\1).)+)\1""",
    re.S,
)
JS_EXT_RE = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")
NO_TEST_RE = re.compile(r"No test files found|No tests found|No test suite found", re.I)

NO_PYTEST_RE = re.compile(r"No module named ['\"]?pytest['\"]?")
PY_MOD_NOT_FOUND_RE = re.compile(
    r"(?:ModuleNotFoundError|ImportError): No module named ['\"]?([A-Za-z0-9_.-]+)['\"]?"
)
PKG_NOT_FOUND_RE = re.compile(
    r"(?:PackageNotFoundError|DistributionNotFound):\s*(?:No package metadata was found for\s+)?['\"]?([A-Za-z0-9_.-]+)['\"]?"
)
PYTEST_UNRECOGNIZED_ARG_RE = re.compile(r"ERROR:\s*unrecognized arguments:\s*([^\r\n]+)")
PYTEST_UNKNOWN_INI_RE = re.compile(r"Unknown config option:\s*([^\r\n]+)")
PYTEST_FIXTURE_NOT_FOUND_RE = re.compile(r"fixture '([^']+)' not found")
PYTEST_MARKER_NOT_FOUND_RE = re.compile(r"'([^']+)' not found in `markers` configuration option")
WARNING_ERROR_RE = re.compile(
    r"(?:PytestDeprecationWarning|PytestConfigWarning|DeprecationWarning|PendingDeprecationWarning)"
)
PYTEST_WARNING_EXC_RE = re.compile(
    r"(?:^|\n)E\s+(?:Pytest)?(?:Pending)?DeprecationWarning:|(?:^|\n)E\s+PytestConfigWarning:"
)
JS_RUNNER_MISSING_RE = re.compile(
    r"could not determine executable to run|is not recognized as an internal or external command|command not found",
    re.I,
)
JS_MOD_NOT_FOUND_RE = re.compile(
    r"(?:Cannot find (?:module|package)|Failed to resolve import)\s+['\"]([^'\"]+)['\"]"
)
JS_TRANSFORM_RE = re.compile(
    r"Cannot use import statement outside a module|Unexpected token 'export'|"
    r"Must use import to load ES Module|Unknown file extension \"\.ts\"",
    re.I,
)
TIMEOUT_RE = re.compile(r"\[failfirst\] timed out")

PY_MODULE_TO_PACKAGE = {
    "pytest_asyncio": "pytest-asyncio",
    "pytest_timeout": "pytest-timeout",
    "pytest_cov": "pytest-cov",
    "pytest_mock": "pytest-mock",
    "pytest_xdist": "pytest-xdist",
    "yaml": "PyYAML",
    "PIL": "Pillow",
    "cv2": "opencv-python",
    "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn",
}
PYTEST_OPT_TO_PLUGIN = (
    ("asyncio", "pytest-asyncio"),
    ("--cov", "pytest-cov"),
    ("cov", "pytest-cov"),
    ("--timeout", "pytest-timeout"),
    ("timeout", "pytest-timeout"),
    ("-n", "pytest-xdist"),
    ("--dist", "pytest-xdist"),
    ("--tx", "pytest-xdist"),
    ("--benchmark", "pytest-benchmark"),
    ("--rerun", "pytest-rerunfailures"),
    ("--randomly", "pytest-randomly"),
    ("--mypy", "pytest-mypy"),
    ("--flake8", "pytest-flake8"),
)
PYTEST_FIXTURE_TO_PLUGIN = {
    "mocker": "pytest-mock",
    "benchmark": "pytest-benchmark",
    "event_loop": "pytest-asyncio",
    "anyio_backend": "anyio",
    "httpserver": "pytest-httpserver",
    "responses": "pytest-responses",
    "freezer": "pytest-freezer",
    "snapshot": "syrupy",
    "qtbot": "pytest-qt",
    "aiohttp_client": "pytest-aiohttp",
    "django_db": "pytest-django",
}


class FailfirstError(RuntimeError):
    pass


@dataclass
class Target:
    path: str
    name: str
    kind: str  # "pytest" | "unittest" | "js"
    js_runner: Optional[str] = None  # file-specific hint for auto mode

    @property
    def id(self) -> str:
        """The name used in .failfirstignore, the same for every runner."""
        return self.path + "::" + self.name

    @property
    def node(self) -> str:
        if self.kind == "pytest":
            return self.path + "::" + self.name
        if self.kind == "unittest":
            parts = self.path[:-3].split("/")
            if not all(part.isidentifier() and not keyword.iskeyword(part) for part in parts):
                raise FailfirstError("invalid unittest module path: %s" % self.path)
            return ".".join(parts + self.name.split("::"))
        return self.path + " :: " + self.name


@dataclass
class Outcome:
    path: str
    node: str
    kind: str
    base_status: str
    head_status: str
    verdict: str
    base_tail: str = ""
    head_tail: str = ""
    hints: List[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# process helpers
# --------------------------------------------------------------------------- #

def run_cmd(cmd: Sequence[str], cwd: Optional[str] = None, timeout: Optional[float] = None,
            env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    """Run a command, merging stderr into stdout.  Returns (returncode, text)."""
    try:
        proc = subprocess.run(
            list(cmd), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, env=env,
        )
    except FileNotFoundError as exc:
        raise FailfirstError("command not found: %r" % (cmd[0],)) from exc
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        if isinstance(out, str):
            out = out.encode("utf-8", "replace")
        return 124, out.decode("utf-8", "replace") + "\n[failfirst] timed out"
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def git(repo: str, args: Sequence[str], check: bool = True) -> Tuple[int, str]:
    code, out = run_cmd(["git", "-C", str(repo)] + list(args))
    if check and code != 0:
        raise FailfirstError("git %s failed (exit %d)\n%s" % (" ".join(args), code, out.strip()))
    return code, out


def merge_base(repo: str, base: str, head: str) -> str:
    code, out = git(repo, ["merge-base", base, head], check=False)
    if code == 0 and out.strip():
        return out.strip().splitlines()[0].strip()
    return base


# --------------------------------------------------------------------------- #
# diff analysis
# --------------------------------------------------------------------------- #

def parse_name_status(output: str) -> List[Tuple[str, str]]:
    """Parse ``git diff --name-status -z`` output into (status, new_path)."""
    parts = output.split("\0")
    result: List[Tuple[str, str]] = []
    i = 0
    while i < len(parts):
        status = parts[i]
        if not status:
            i += 1
            continue
        letter = status[0]
        if letter in ("R", "C"):
            if i + 2 >= len(parts):
                break
            result.append((letter, parts[i + 2]))
            i += 3
        else:
            if i + 1 >= len(parts):
                break
            result.append((letter, parts[i + 1]))
            i += 2
    return result


def parse_added_lines(diff_text: str) -> Set[int]:
    """Return the new-file line numbers of non-blank added lines.

    Blank added lines are ignored on purpose: a blank line inserted between two
    sibling tests must not make the earlier test look "changed".
    """
    added: Set[int] = set()
    new_line = 0
    for line in diff_text.splitlines():
        match = HUNK_RE.match(line)
        if match:
            new_line = int(match.group(1))
            continue
        if line.startswith("+++"):
            continue
        if line.startswith("+"):
            if line[1:].strip():
                added.add(new_line)
            new_line += 1
        elif line.startswith("-"):
            continue
        elif line.startswith(" "):
            new_line += 1
    return added


def is_test_file(path: str) -> bool:
    path = path.replace("\\", "/")
    return bool(PY_TEST_FILE_RE.search(path) or JS_TEST_FILE_RE.search(path))


# --------------------------------------------------------------------------- #
# test discovery
# --------------------------------------------------------------------------- #

def python_targets_from_source(path: str, source: str, added_lines: Optional[Set[int]]) -> List[Target]:
    """Find test functions/classes whose source range intersects added lines."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    targets: List[Target] = []

    modules: Set[str] = set()
    case_types = {"TestCase", "IsolatedAsyncioTestCase"}
    cases: Set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            modules.update(a.asname or a.name for a in stmt.names if a.name == "unittest")
        elif isinstance(stmt, ast.ImportFrom) and stmt.module == "unittest" and not stmt.level:
            if any(a.name == "*" for a in stmt.names):
                cases.update(case_types)
            cases.update(a.asname or a.name for a in stmt.names if a.name in case_types)

    def is_case(base: ast.expr) -> bool:
        if isinstance(base, ast.Name):
            return base.id in cases
        return (isinstance(base, ast.Attribute) and base.attr in case_types
                and isinstance(base.value, ast.Name) and base.value.id in modules)

    def visit(body: Sequence[ast.stmt], prefix: List[str], kind: str = "pytest") -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                unittest_case = any(is_case(base) for base in node.bases)
                if unittest_case and not prefix:
                    cases.add(node.name)
                visit(node.body, prefix + [node.name], "unittest" if unittest_case else "pytest")
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                start = node.lineno
                for dec in node.decorator_list:
                    start = min(start, getattr(dec, "lineno", start))
                end = getattr(node, "end_lineno", None) or node.lineno
                if added_lines is None or added_lines.intersection(range(start, end + 1)):
                    targets.append(Target(path=path, name="::".join(prefix + [node.name]), kind=kind))

    visit(tree.body, [])
    return targets


def js_targets_from_source(path: str, source: str, added_lines: Optional[Set[int]]) -> List[Target]:
    matches = list(JS_TEST_CALL_RE.finditer(source))
    if not matches:
        return []
    runner = "node" if NODE_TEST_IMPORT_RE.search(source) else None
    starts = [source[:m.start()].count("\n") + 1 for m in matches]
    total_lines = source.count("\n") + 1
    targets: List[Target] = []
    for idx, match in enumerate(matches):
        start = starts[idx]
        end = (starts[idx + 1] - 1) if idx + 1 < len(matches) else total_lines
        if added_lines is None or added_lines.intersection(range(start, end + 1)):
            targets.append(Target(path=path, name=match.group(2), kind="js", js_runner=runner))
    return targets


def collect_targets(repo: str, base: str, head: str) -> Tuple[str, List[Target]]:
    """Return (merge_base, targets) for added/modified tests between base and head."""
    mb = merge_base(repo, base, head)
    code, out = git(repo, ["diff", "--name-status", "-z", "--find-renames", mb, head])
    files = [path for status, path in parse_name_status(out) if status[0] in ("A", "M", "R", "C")]
    test_files = [p for p in files if is_test_file(p)]

    targets: List[Target] = []
    for path in test_files:
        if path.endswith(".py"):
            kind = "py"
        elif JS_EXT_RE.search(path) or JS_TEST_FILE_RE.search(path):
            kind = "js"
        else:
            continue
        code, diff = git(repo, ["diff", "-U0", "--no-color", mb, head, "--", path], check=False)
        added = parse_added_lines(diff) if code == 0 else None
        code, source = git(repo, ["show", "%s:%s" % (head, path)], check=False)
        if code != 0:
            continue
        if kind == "py":
            targets.extend(python_targets_from_source(path, source, added))
        else:
            targets.extend(js_targets_from_source(path, source, added))
    # de-duplicate, keep order
    seen = set()
    unique: List[Target] = []
    for target in targets:
        key = (target.path, target.name, target.kind)
        if key not in seen:
            seen.add(key)
            unique.append(target)
    return mb, unique


# --------------------------------------------------------------------------- #
# running
# --------------------------------------------------------------------------- #

def read_ignore_patterns(repo: str, head: str) -> List[str]:
    code, content = git(repo, ["show", "%s:%s" % (head, IGNORE_FILE)], check=False)
    if code != 0:
        return []
    lines = [line.strip() for line in content.lstrip("\ufeff").splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def is_ignored(target: Target, patterns: Iterable[str]) -> bool:
    """Match a pattern against the test file or `file::test`.  `dir/` covers everything below it."""
    for pattern in patterns:
        if pattern.endswith("/"):
            pattern += "*"
        if fnmatch.fnmatchcase(target.path, pattern) or fnmatch.fnmatchcase(target.id, pattern):
            return True
    return False


def classify_pytest(rc: int, output: str = "") -> str:
    if rc == 0:
        return "pass"
    if rc == 124 or NO_PYTEST_RE.search(output) or "INTERNALERROR>" in output:
        return "error"
    if rc == 1:
        return "fail"
    if rc == 5:
        return "notest"
    if (
        "error during collection" in output
        or "ERROR collecting" in output
        or "ImportError while importing test module" in output
    ):
        return "collect_error"
    return "error"


def classify_unittest(rc: int, output: str) -> str:
    # Before 3.12 an empty suite exited successfully. A skip also exits 0.
    if rc == 5 or (rc == 0 and re.search(r"^Ran 0 tests in ", output, re.M)):
        return "notest"
    summary = re.search(r"^Ran 1 test in [^\n]+\s+([^\r\n]+)", output, re.M)
    if not summary:
        return "error"
    if rc == 0 and summary.group(1) == "OK":
        return "pass"
    if rc != 1 or not summary.group(1).startswith("FAILED ("):
        return "error"
    if re.search(r"^ERROR: .* \(unittest\.loader\._FailedTest[.)]", output, re.M):
        if re.search(r"^ImportError: Failed to import test module:", output, re.M):
            return "collect_error"
        if re.search(r"^AttributeError: .* has no attribute ", output, re.M):
            return "notest"
        return "error"
    if re.search(r"^(FAIL|ERROR): ", output, re.M):
        return "fail"
    return "error"


def classify_js(rc: int, output: str) -> str:
    if rc == 0:
        return "pass"
    if rc == 124 or JS_RUNNER_MISSING_RE.search(output):
        return "error"
    if NO_TEST_RE.search(output):
        return "notest"
    return "fail"


def node_test_name(name: str) -> str:
    """Decode quoted delimiters and backslashes before escaping for JS regex or TAP."""
    return re.sub(r"""\\([\\'"/`])""", r"\1", name)


def classify_node_test(rc: int, output: str, name: str) -> str:
    """Check the named TAP result and the runner's summary together."""
    if rc not in (0, 1):
        return "error"
    counts = re.findall(r"^# (pass|fail|cancelled) (\d+)\r?$", output, re.M)
    summary = dict(counts)
    if len(counts) != 3 or summary.get("cancelled") != "0":
        return "error"
    # Node can report the file itself as passing after an empty test plan.
    if rc == 0 and re.search(r"^1\.\.0\r?$", output, re.M):
        return "notest"
    label = node_test_name(name).replace("\\", "\\\\").replace("#", "\\#")
    results = re.findall(
        r"^[ \t]*(ok|not ok) \d+ - " + re.escape(label) + r"( #[^\r\n]*)?\r?$", output, re.M)
    if not results:
        return "notest" if rc == 0 else "error"
    if len(results) != 1 or results[0][1]:  # duplicate name, SKIP or TODO
        return "error"
    passed, failed = summary.get("pass"), summary.get("fail")
    if (rc, results[0][0], passed, failed) == (0, "ok", "1", "0"):
        return "pass"
    if ((rc, results[0][0], passed, failed) == (1, "not ok", "0", "1")
            and re.search(r"^ +failureType: 'testCodeFailure'\r?$", output, re.M)
            and not JS_MOD_NOT_FOUND_RE.search(output) and not JS_TRANSFORM_RE.search(output)):
        return "fail"
    return "error"


def verdict(base_status: str, head_status: str) -> str:
    if head_status in ("notest", "error"):
        return "error"
    if head_status != "pass":
        return "broken"
    if base_status == "pass":
        return "weak"
    if base_status in ("fail", "collect_error"):
        return "proven"
    return "error"


def _guess_pytest_plugin(option_text: str) -> Optional[str]:
    lower = option_text.lower()
    tokens = re.split(r"[\s=]+", lower)
    for key, plugin in PYTEST_OPT_TO_PLUGIN:
        if key.startswith("-"):
            if any(tok == key or tok.startswith(key + "=") for tok in tokens):
                return plugin
        elif key in lower:
            return plugin
    return None


def diagnose_environment(
    kind: str,
    base_status: str,
    head_status: str,
    base_out: str,
    head_out: str,
    js_runner: Optional[str] = None,
) -> List[str]:
    """Return actionable environment diagnostic hints for error/broken outcomes."""
    texts: List[str] = []
    if head_status != "pass":
        texts.append(head_out)
    if base_status in ("error", "notest") or (head_status == "pass" and base_status != "pass"):
        texts.append(base_out)
    combined = "\n".join(t for t in texts if t)

    hints: List[str] = []

    def add(msg: str) -> None:
        if msg not in hints:
            hints.append(msg)

    if TIMEOUT_RE.search(combined):
        add(
            "Test timed out; increase --timeout <seconds> or check whether the test "
            "hangs waiting on I/O or background threads."
        )

    if kind == "pytest":
        if NO_PYTEST_RE.search(combined):
            add(
                "pytest is not installed for this Python interpreter; install it "
                "('pip install pytest') or pass --python <path>."
            )

        for pkg in PKG_NOT_FOUND_RE.findall(combined):
            add(
                "Missing package metadata for '%s'; install the project in editable mode "
                "('pip install -e .') in this Python environment." % pkg
            )

    if kind in ("pytest", "unittest"):
        for mod in PY_MOD_NOT_FOUND_RE.findall(combined):
            top = mod.split(".")[0]
            if top == "pytest":
                continue
            pkg = PY_MODULE_TO_PACKAGE.get(top, top)
            if top.startswith("pytest_"):
                add(
                    "Missing pytest plugin module '%s'; install '%s' in this Python environment."
                    % (mod, pkg)
                )
            else:
                add(
                    "Missing Python module '%s'; install project/test dependencies in this "
                    "environment (e.g. 'pip install %s' or 'pip install -e .')." % (mod, pkg)
                )

    if kind == "pytest":
        for raw_args in PYTEST_UNRECOGNIZED_ARG_RE.findall(combined):
            arg_str = raw_args.strip()
            plugin = _guess_pytest_plugin(arg_str)
            if plugin:
                add(
                    "Unrecognized pytest argument '%s' (likely from pytest config/addopts); "
                    "install '%s' or override with PYTEST_ADDOPTS." % (arg_str, plugin)
                )
            else:
                add(
                    "Unrecognized pytest argument '%s' (likely from pyproject.toml/pytest.ini "
                    "addopts); install the required pytest plugin or override with PYTEST_ADDOPTS."
                    % arg_str
                )

        for raw_opt in PYTEST_UNKNOWN_INI_RE.findall(combined):
            opt = raw_opt.strip()
            plugin = _guess_pytest_plugin(opt)
            if plugin:
                add(
                    "Unknown pytest config option '%s'; install '%s' or check "
                    "pyproject.toml/pytest.ini." % (opt, plugin)
                )
            else:
                add(
                    "Unknown pytest config option '%s'; a required pytest plugin may be "
                    "missing or pyproject.toml/pytest.ini may be incompatible." % opt
                )

        if "async def functions are not natively supported" in combined:
            add(
                "Async tests are not natively supported by pytest; install "
                "'pytest-asyncio' or 'anyio' (and/or 'trio')."
            )

        for fixture_name in PYTEST_FIXTURE_NOT_FOUND_RE.findall(combined):
            plugin = PYTEST_FIXTURE_TO_PLUGIN.get(fixture_name)
            if plugin:
                add(
                    "Fixture '%s' not found; install the '%s' pytest plugin."
                    % (fixture_name, plugin)
                )
            else:
                add(
                    "Fixture '%s' not found; check that required pytest plugins are installed "
                    "or whether a modified conftest.py / fixture helper is missing."
                    % fixture_name
                )

        for marker in PYTEST_MARKER_NOT_FOUND_RE.findall(combined):
            add(
                "Unregistered pytest marker '%s' under --strict-markers; install the plugin "
                "that defines it or check pyproject.toml/pytest.ini." % marker
            )

        warning_hint_added = False
        if "asyncio_default_fixture_loop_scope" in combined:
            add(
                "pytest-asyncio loop-scope warning escalated to error; try "
                "PYTEST_ADDOPTS=\"-o asyncio_default_fixture_loop_scope=function\" "
                "or relax filterwarnings."
            )
            warning_hint_added = True
        elif WARNING_ERROR_RE.search(combined) and (
            "INTERNALERROR>" in combined
            or "filterwarnings" in combined
            or PYTEST_WARNING_EXC_RE.search(combined)
        ):
            add(
                "A deprecation/config warning was turned into an error (likely via "
                "filterwarnings = ['error']); try PYTEST_ADDOPTS=\"-W default\" or align "
                "dependency/plugin versions."
            )
            warning_hint_added = True

        if "INTERNALERROR>" in combined and not warning_hint_added:
            add(
                "pytest hit an INTERNALERROR; check plugin compatibility and "
                "pyproject.toml/pytest.ini configuration in this environment."
            )

        if "unsupported operand type(s) for |:" in combined:
            add(
                "PEP 604 union syntax (X | Y) failed at runtime; use Python 3.10+ via "
                "--python <path>."
            )
    elif kind == "js" and js_runner == "node":
        if re.search(r"(?:bad|unknown|unrecognized) option[^\n]*--test-(?:name-pattern|reporter)", combined, re.I):
            add(
                "Node's built-in test runner requires a Node version supporting "
                "--test-name-pattern and --test-reporter=tap; check node --version and upgrade Node."
            )
        if JS_RUNNER_MISSING_RE.search(combined):
            add("Node's built-in test runner needs the node executable on PATH; check node --version.")
        for mod in JS_MOD_NOT_FOUND_RE.findall(combined):
            add(
                "Missing JS module '%s'; check the project's imports and required dependencies. "
                "The node:test runner itself is built into Node." % mod
            )
        if JS_TRANSFORM_RE.search(combined):
            add(
                "Node ESM/TypeScript loading error; check package.json type, file extensions, "
                "and the installed Node version's TypeScript support."
            )
    elif kind == "js":
        if JS_RUNNER_MISSING_RE.search(combined):
            add(
                "JS test runner is not installed locally; run 'npm install' (or pnpm/yarn "
                "install) in the repository root so node_modules can be linked into worktrees."
            )
        for mod in JS_MOD_NOT_FOUND_RE.findall(combined):
            add(
                "Missing JS module '%s'; run 'npm install' in the repository root "
                "(and build workspace packages if needed)." % mod
            )
        if JS_TRANSFORM_RE.search(combined):
            add(
                "JS/TS module or transform configuration error; check Jest/Vitest "
                "ESM/TypeScript config or pass --js-runner explicitly."
            )

    if (head_status == "notest" or base_status == "notest") and not hints:
        if kind == "unittest":
            add("No matching unittest test was found; check the module, class and method names.")
            return hints
        if kind == "js" and js_runner == "node":
            add(
                "No matching Node TAP result; use unique, literal test names. "
                "Dynamic names, nested suites and duplicates may not match."
            )
            return hints
        add(
            "No matching test was collected; check runner test-discovery config "
            "(pyproject.toml/pytest.ini/package.json) or dynamic/parametrized test names."
        )

    return hints


def python_env(worktree: str) -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    paths = [worktree]
    src = os.path.join(worktree, "src")
    if os.path.isdir(src):
        paths.append(src)
    existing = env.get("PYTHONPATH")
    if existing:
        paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(paths)
    return env


def detect_js_runner(repo: str, head: str) -> Optional[str]:
    code, text = git(repo, ["show", "%s:package.json" % head], check=False)
    if code != 0:
        return None
    try:
        pkg = json.loads(text)
    except ValueError:
        return None
    if not isinstance(pkg, dict):
        return None
    scripts = pkg.get("scripts")
    node_scripts = {
        key for key, value in scripts.items()
        if isinstance(value, str) and NODE_TEST_SCRIPT_RE.search(value)
    } if isinstance(scripts, dict) else set()
    if "test" in node_scripts:
        return "node"
    deps = {}
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        value = pkg.get(key)
        if isinstance(value, dict):
            deps.update(value)
    if "vitest" in deps:
        return "vitest"
    if "jest" in deps:
        return "jest"
    return "node" if node_scripts else None


def link_node_modules(repo: str, worktree: str) -> None:
    src = os.path.join(repo, "node_modules")
    dst = os.path.join(worktree, "node_modules")
    if not os.path.isdir(src) or os.path.exists(dst):
        return
    try:
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", dst, src],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            os.symlink(src, dst, target_is_directory=True)
    except OSError:
        pass


def run_target(target: Target, worktree: str, kind: str, args, js_runner: Optional[str]) -> Tuple[int, str]:
    if kind == "pytest":
        cmd = [args.python, "-m", "pytest", target.node, "-q", "--no-header", "-p", "no:cacheprovider"]
        return run_cmd(cmd, cwd=worktree, timeout=args.timeout, env=python_env(worktree))
    if kind == "unittest":
        cmd = [args.python, "-m", "unittest", target.node]
        return run_cmd(cmd, cwd=worktree, timeout=args.timeout, env=python_env(worktree))
    env = dict(os.environ)
    env["CI"] = "1"
    if js_runner == "node":
        cmd = ["node", "--test", "--test-reporter=tap",
               "--test-name-pattern=^%s$" % re.escape(node_test_name(target.name)), "--", target.path]
        return run_cmd(cmd, cwd=worktree, timeout=args.timeout, env=env)
    if not js_runner:
        raise FailfirstError(
            "could not detect a JS test runner (pass --js-runner node|vitest|jest to override)"
        )
    npx = shutil.which("npx")
    if not npx:
        raise FailfirstError(
            "npx is required to run Vitest or Jest (install Node.js / npm and ensure npx is on PATH)"
        )
    if js_runner == "vitest":
        cmd = [npx, "--no-install", "vitest", "run", target.path, "-t", target.name]
    else:
        cmd = [npx, "--no-install", "jest", target.path, "-t", target.name]
    return run_cmd(cmd, cwd=worktree, timeout=args.timeout, env=env)


def tail(text: str, limit: int = 12) -> str:
    lines = text.strip().splitlines()
    return "\n".join(lines[-limit:])


def copy_head_files(repo: str, head: str, files: Iterable[str], destination: str) -> None:
    for path in files:
        code, data = git(repo, ["show", "%s:%s" % (head, path)], check=False)
        if code != 0:
            continue
        dest = os.path.join(destination, path)
        os.makedirs(os.path.dirname(dest) or destination, exist_ok=True)
        with open(dest, "w", encoding="utf-8", newline="") as handle:
            handle.write(data)


def run_check(args) -> int:
    repo = os.path.abspath(args.repo or os.getcwd())
    head = args.head or "HEAD"
    base = args.base
    mb, detected = collect_targets(repo, base, head)
    patterns = read_ignore_patterns(repo, head)
    ignored = [target.id for target in detected if is_ignored(target, patterns)]
    targets = [target for target in detected if target.id not in ignored]

    if args.max:
        targets = targets[: args.max]

    cases = [target for target in targets if target.kind == "unittest"]
    if cases and args.py_runner != "unittest":
        runner = args.py_runner
        if runner == "auto":
            rc, out = run_cmd([args.python, "-c", "import pytest"], timeout=args.timeout)
            if rc != 0 and (rc != 1 or "No module named 'pytest'" not in out):
                raise FailfirstError("could not check pytest availability: %s" % out.strip())
            runner = "pytest" if rc == 0 else "unittest"
        for target in cases:
            target.kind = runner

    if args.dry_run:
        print("merge-base: %s" % mb)
        print("%d changed test(s):" % len(targets))
        for target in targets:
            print("  %s" % target.node)
        if ignored:
            print("%d ignored by %s:" % (len(ignored), IGNORE_FILE))
            for name in ignored:
                print("  %s" % name)
        return 0

    if not detected:
        print("No new or modified tests were found between %s and %s." % (mb, head))
        return 0

    code, files = git(repo, ["diff", "--name-only", "-z", "--find-renames", mb, head])
    changed_tests = [p for p in files.split("\0") if p and is_test_file(p)]
    js_runner = args.js_runner
    if js_runner == "auto":
        js_runner = detect_js_runner(repo, head)

    tmp = tempfile.mkdtemp(prefix="failfirst-")
    base_wt = os.path.join(tmp, "base")
    head_wt = os.path.join(tmp, "head")
    outcomes: List[Outcome] = []
    try:
        git(repo, ["worktree", "add", "--detach", base_wt, mb])
        git(repo, ["worktree", "add", "--detach", head_wt, head])
        link_node_modules(repo, base_wt)
        link_node_modules(repo, head_wt)
        copy_head_files(repo, head, changed_tests, base_wt)

        for target in targets:
            kind = target.kind
            runner = target.js_runner if args.js_runner == "auto" and target.js_runner else js_runner
            classify = {"pytest": classify_pytest, "unittest": classify_unittest, "js": classify_js}[kind]

            def execute(worktree: str) -> Tuple[str, str]:
                rc, out = run_target(target, worktree, kind, args, runner)
                if kind == "js" and runner == "node":
                    return classify_node_test(rc, out, target.name), out
                return classify(rc, out), out

            base_status, base_out = execute(base_wt)
            head_status, head_out = execute(head_wt)
            verdict_value = verdict(base_status, head_status)
            hints = (
                diagnose_environment(kind, base_status, head_status, base_out, head_out, js_runner=runner)
                if verdict_value in ("error", "broken")
                else []
            )
            outcomes.append(Outcome(
                path=target.path, node=target.node, kind=target.kind,
                base_status=base_status, head_status=head_status, verdict=verdict_value,
                base_tail=tail(base_out), head_tail=tail(head_out), hints=hints,
            ))
    finally:
        git(repo, ["worktree", "remove", "--force", base_wt], check=False)
        git(repo, ["worktree", "remove", "--force", head_wt], check=False)
        git(repo, ["worktree", "prune"], check=False)
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            print("kept worktrees in %s" % tmp)

    counts = {"proven": 0, "weak": 0, "broken": 0, "error": 0}
    for outcome in outcomes:
        counts[outcome.verdict] = counts.get(outcome.verdict, 0) + 1

    if args.json:
        payload = {
            "merge_base": mb, "head": head,
            "outcomes": [o.__dict__ for o in outcomes],
            "ignored": ignored,
            "summary": counts,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("merge-base: %s  head: %s" % (mb, head))
        for outcome in outcomes:
            label = {"proven": "OK    ", "weak": "WEAK  ", "broken": "BROKEN", "error": "ERROR "}.get(
                outcome.verdict, outcome.verdict)
            detail = {
                "proven": "does not pass on base -> passes on head",
                "weak": "already passes on base",
                "broken": "does not pass on head",
                "error": "could not be evaluated",
            }.get(outcome.verdict, "")
            print("  [%s] %s  (%s)" % (label, outcome.node, detail))
        for name in ignored:
            print("  [IGNORE] %s  (not run, listed in %s)" % (name, IGNORE_FILE))
        print("Summary: %d proven, %d weak, %d broken, %d error%s" % (
            counts["proven"], counts["weak"], counts["broken"], counts["error"],
            ", %d ignored" % len(ignored) if ignored else ""))
        all_hints: List[str] = []
        for outcome in outcomes:
            for hint in outcome.hints:
                if hint not in all_hints:
                    all_hints.append(hint)
        if all_hints:
            print("Environment hints:")
            for hint in all_hints:
                print("  - %s" % hint)
        if not args.quiet:
            for outcome in outcomes:
                if outcome.verdict == "weak":
                    print("\n--- weak: %s (base output tail) ---\n%s" % (outcome.node, outcome.base_tail))
                elif outcome.verdict != "proven":
                    if outcome.head_status == "pass" and outcome.base_tail:
                        print("\n--- %s: %s (base output tail) ---\n%s" % (
                            outcome.verdict, outcome.node, outcome.base_tail))
                    else:
                        print("\n--- %s: %s (head output tail) ---\n%s" % (
                            outcome.verdict, outcome.node, outcome.head_tail))

    if counts["weak"]:
        return 1
    if counts["broken"] or counts["error"]:
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="failfirst", description=__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version="failfirst " + __version__)
    sub = parser.add_subparsers(dest="command")

    check = sub.add_parser("check", help="check that new/changed tests fail on the base commit")
    check.add_argument("--repo", default=None, help="path to the git repository (default: current directory)")
    check.add_argument("--base", required=True, help="base revision (branch, tag or sha)")
    check.add_argument("--head", default="HEAD", help="head revision (default: HEAD)")
    check.add_argument("--json", action="store_true", help="print machine-readable JSON")
    check.add_argument("--dry-run", action="store_true", help="only list the detected tests")
    check.add_argument("--max", type=int, default=None, help="limit the number of tests to run")
    check.add_argument("--timeout", type=float, default=120.0, help="per-test timeout in seconds")
    check.add_argument("--python", default=sys.executable, help="python executable used to run tests")
    check.add_argument("--py-runner", choices=["auto", "pytest", "unittest"], default="auto",
                       help="runner for TestCase methods (default: prefer pytest if installed)")
    check.add_argument("--js-runner", choices=["auto", "node", "vitest", "jest"], default="auto")
    check.add_argument("--keep", action="store_true", help="keep temporary worktrees for debugging")
    check.add_argument("--quiet", action="store_true", help="do not print test output tails")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "check":
        parser.print_help()
        return 2
    try:
        return run_check(args)
    except FailfirstError as exc:
        print("failfirst: error: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
