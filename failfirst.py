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
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

__version__ = "0.1.0"

HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
PY_TEST_FILE_RE = re.compile(r"(^|/)(tests?|__tests__)/|(^|/)test_.*\.py$|_test\.py$")
JS_TEST_FILE_RE = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)__tests__/")
JS_TEST_CALL_RE = re.compile(
    r"""(?<![\w$.])(?:it|test)(?:\.(?:only|skip|concurrent|todo))?\s*\(\s*(['"`])((?:\\.|(?!\1).)+)\1""",
    re.S,
)
JS_EXT_RE = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")
NO_TEST_RE = re.compile(r"No test files found|No tests found|No test suite found", re.I)


class FailfirstError(RuntimeError):
    pass


@dataclass
class Target:
    path: str
    name: str
    kind: str  # "pytest" | "js"

    @property
    def node(self) -> str:
        if self.kind == "pytest":
            return self.path + "::" + self.name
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

    def visit(body: Sequence[ast.stmt], prefix: List[str]) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + [node.name])
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                start = node.lineno
                for dec in node.decorator_list:
                    start = min(start, getattr(dec, "lineno", start))
                end = getattr(node, "end_lineno", None) or node.lineno
                if added_lines is None or added_lines.intersection(range(start, end + 1)):
                    targets.append(Target(path=path, name="::".join(prefix + [node.name]), kind="pytest"))

    visit(tree.body, [])
    return targets


def js_targets_from_source(path: str, source: str, added_lines: Optional[Set[int]]) -> List[Target]:
    matches = list(JS_TEST_CALL_RE.finditer(source))
    if not matches:
        return []
    starts = [source[:m.start()].count("\n") + 1 for m in matches]
    total_lines = source.count("\n") + 1
    targets: List[Target] = []
    for idx, match in enumerate(matches):
        start = starts[idx]
        end = (starts[idx + 1] - 1) if idx + 1 < len(matches) else total_lines
        if added_lines is None or added_lines.intersection(range(start, end + 1)):
            targets.append(Target(path=path, name=match.group(2), kind="js"))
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

def classify_pytest(rc: int, output: str = "") -> str:
    if rc == 0:
        return "pass"
    if rc == 1:
        return "fail"
    if rc == 5:
        return "notest"
    if "error during collection" in output or "ERROR collecting" in output:
        return "collect_error"
    return "error"


def classify_js(rc: int, output: str) -> str:
    if rc == 0:
        return "pass"
    if NO_TEST_RE.search(output):
        return "notest"
    return "fail"


def verdict(base_status: str, head_status: str) -> str:
    if head_status == "notest":
        return "error"
    if head_status != "pass":
        return "broken"
    if base_status == "pass":
        return "weak"
    if base_status in ("fail", "collect_error"):
        return "proven"
    return "error"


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
    deps = {}
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        value = pkg.get(key)
        if isinstance(value, dict):
            deps.update(value)
    if "vitest" in deps:
        return "vitest"
    if "jest" in deps:
        return "jest"
    return None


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
    npx = shutil.which("npx")
    if not npx:
        raise FailfirstError("npx is required to run JavaScript tests")
    if not js_runner:
        raise FailfirstError("could not detect a JS test runner (vitest or jest) in package.json")
    if js_runner == "vitest":
        cmd = [npx, "--no-install", "vitest", "run", target.path, "-t", target.name]
    else:
        cmd = [npx, "--no-install", "jest", target.path, "-t", target.name]
    env = dict(os.environ)
    env["CI"] = "1"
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
    mb, targets = collect_targets(repo, base, head)

    if args.max:
        targets = targets[: args.max]

    if args.dry_run:
        print("merge-base: %s" % mb)
        print("%d changed test(s):" % len(targets))
        for target in targets:
            print("  %s" % target.node)
        return 0

    if not targets:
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
            kind = "pytest" if target.kind == "pytest" else "js"

            def execute(worktree: str) -> Tuple[str, str]:
                rc, out = run_target(target, worktree, kind, args, js_runner)
                status = classify_pytest(rc, out) if kind == "pytest" else classify_js(rc, out)
                return status, out

            base_status, base_out = execute(base_wt)
            head_status, head_out = execute(head_wt)
            verdict_value = verdict(base_status, head_status)
            outcomes.append(Outcome(
                path=target.path, node=target.node, kind=target.kind,
                base_status=base_status, head_status=head_status, verdict=verdict_value,
                base_tail=tail(base_out), head_tail=tail(head_out),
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
        print("Summary: %d proven, %d weak, %d broken, %d error" % (
            counts["proven"], counts["weak"], counts["broken"], counts["error"]))
        if not args.quiet:
            for outcome in outcomes:
                if outcome.verdict == "weak":
                    print("\n--- weak: %s (base output tail) ---\n%s" % (outcome.node, outcome.base_tail))
                elif outcome.verdict != "proven":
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
    check.add_argument("--python", default=sys.executable, help="python executable used to run pytest")
    check.add_argument("--js-runner", choices=["auto", "vitest", "jest"], default="auto")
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
