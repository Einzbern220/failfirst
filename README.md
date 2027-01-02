# failfirst

English | [简体中文](README.zh-CN.md)

**New tests should earn their place: they should fail without the fix.**

`failfirst` looks at a pull request, finds the tests added or changed in the diff, runs each one on the base commit and on the head commit, and tells you which tests *actually prove* something — and which ones would have passed anyway.

```
$ python failfirst.py check --base origin/main --head HEAD

merge-base: 8abb77a8  head: 7996a89c
  [OK    ] tests/test_formatting.py::test_wrap_text_keeps_words_whole   (does not pass on base -> passes on head)
  [WEAK  ] tests/test_formatting.py::test_wrap_text_rejects_width_below_one  (already passes on base)
  ...
Summary: 4 proven, 3 weak, 0 broken, 0 error
```

`WEAK` = the test already passed on base, so it does not demonstrate the fix. Exit code is `1` when any weak test is found.

## Why

A PR that says "fixes X" and adds a test is easy to trust and slow to verify. The test might exercise code that already worked, cover a different path, or assert too little. With AI-assisted PRs arriving faster than anyone can review them, "does this test fail without the change?" is the one check that is cheap to automate. This tool does exactly that one check and nothing else.

## Usage

Requires Python 3.8+ and `git`. No third-party Python dependencies.

```bash
git clone https://github.com/OWNER/REPO && cd REPO

# Check a PR (base = merge target)
python /path/to/failfirst.py check --base origin/main --head HEAD

# Only list the detected tests
python /path/to/failfirst.py check --base origin/main --head HEAD --dry-run

# Machine-readable output for CI
python /path/to/failfirst.py check --base origin/main --head HEAD --json
```

Options:

| Flag | Meaning |
| --- | --- |
| `--repo` | Repository path (default: current directory) |
| `--base` | Base revision: branch, tag or sha (required) |
| `--head` | Head revision (default: `HEAD`) |
| `--max N` | Only evaluate the first N detected tests |
| `--timeout S` | Per-test timeout in seconds (default 120) |
| `--python` | Python executable used to run Python tests |
| `--py-runner` | Runner for `TestCase` methods: `auto` (default), `pytest` or `unittest` |
| `--js-runner` | `auto` (default), `node`, `vitest` or `jest` |
| `--dry-run` | List tests, do not run them |
| `--json` | Print JSON |
| `--quiet` | Do not print failing-test output tails |
| `--keep` | Keep temporary worktrees for debugging |

### JSON reports

`failfirst check --json` follows the [v1 JSON Schema](docs/json-schema.json).
Within v1, new fields may be added. Readers should ignore unknown fields.
Removing or renaming a field or changing its type requires a new schema version.
When no tests are detected the CLI can print a message instead of a report.

`merge_base` and `head` identify the revisions compared. Each entry in
`outcomes` identifies the test by file `path`, test `node` and runner `kind`.
`base_tail` and `head_tail` contain the ends of the runner logs. `hints`
lists diagnostic suggestions. `ignored` holds skipped target IDs and
`summary` counts evaluated tests by verdict.

Both statuses use `pass`, `fail`, `collect_error` (collection failed),
`notest` (no test ran) or `error` (evaluation failed).

| head_status | base_status | verdict |
| --- | --- | --- |
| pass | fail or collect_error | proven |
| pass | pass | weak |
| pass | notest or error | error |
| fail or collect_error | any | broken |
| notest or error | any | error |

Any weak result takes precedence (exit 1). Otherwise a broken or error
result exits 2. Ignored targets do not affect the exit code.

Exit codes: `0` all detected tests proven (or nothing to check, or all ignored), `1` at least one weak test, `2` operational error or a test that does not pass on head.

### Ignoring characterization tests

Refactors and cleanups often add tests that are meant to pass on base. List them in a `.failfirstignore` file at the root of the repository, one pattern per line:

```
# Pin the current behaviour before the refactor
tests/test_legacy.py
tests/characterization/
tests/test_parser.py::test_keeps_*
```

- A pattern matches a test file or a single test, written as `path::test` (`path::Class::test` in a class). A pattern ending in `/` covers the whole folder.
- These are simple globs, not `.gitignore` syntax: `*` also matches `/`, and there is no `!`.
- The file is read from the head commit, so a pull request that adds or changes it shows it in the diff.
- Ignored tests are not run and don't affect the exit code. They are still listed in the output, and under `ignored` in `--json`.

## How it works

1. `git merge-base base head`, then diff. Keep test files that were added or modified.
2. Find the test functions whose source range intersects the added lines: Python test functions via `ast`, JavaScript `test()` / `it()` blocks by matching the declaration line ranges.
3. Create two detached temporary worktrees: one at merge-base, one at head. Overlay the head versions of the changed test files onto the base worktree.
4. Run each specific test in both worktrees and classify:

| Verdict | Meaning |
| --- | --- |
| `proven` | does not pass on base, passes on head |
| `weak` | already passes on base |
| `broken` | does not pass on head |
| `error` | could not be evaluated |

5. Remove the temporary worktrees and exit.

## Supported today

- Python tests with `pytest` — covered by the test suite and the pilot study
- Python `unittest.TestCase` and `IsolatedAsyncioTestCase` methods, including subclasses defined in the same file. In `auto` mode, failfirst prefers pytest when the selected Python interpreter can import it. Otherwise it runs these methods with `python -m unittest`. Other Python tests always use pytest.
- Node.js built-in tests with `--js-runner node`. In `auto` mode, a file that imports or requires `node:test` uses Node. Otherwise failfirst checks the root `package.json` for a `test` script using `node --test`, then Vitest or Jest dependencies, then other scripts using `node --test`. The adapter runs `node --test` directly with an exact name filter and the TAP reporter. It never runs the package scripts.
- JavaScript/TypeScript tests with `vitest` or `jest` (auto-detected from `package.json`; `node_modules` is linked into the worktrees from the repository root). Both were verified end-to-end on Windows with small fixtures (one test proven, one weak each); neither fixture is automated in CI yet — see the roadmap.

Environment details are on you: the test runner and the project dependencies must already be installed for the current interpreter. For projects that read their own distribution metadata, install the project itself first (for example `pip install -e .`).

## Limitations (read before trusting a green run)

- **Small scope on purpose.** It only checks "passes on base?". It is not a mutation tester, not an agent, and not a code reviewer.
- **Environment errors can look like failures.** If a test cannot be collected because dependencies, pytest plugins, or `node_modules` are missing, or because `filterwarnings = ["error"]` escalates a plugin warning, that is reported as `error`/`broken` (never as `proven`) alongside an `Environment hints:` diagnostic (also exposed per outcome as `hints` in `--json`).
- **unittest uses dotted names.** For example, `tests/test_calc.py` must be importable as `tests.test_calc` from the repository root. Skipped tests give an `error`.
- **Tests that are not fix-proving tests get flagged too.** Refactor or feature PRs often add characterization tests that legitimately pass on base; they will be reported as `weak`. Interpret per PR, or list them in [`.failfirstignore`](#ignoring-characterization-tests).
- **`merge-base` is the base by default.** Pass `--base` pointing at the merge base if you need exact control.
- **Node.js needs a unique, literal test name.** Use a Node version with `--test-name-pattern` and `--test-reporter=tap`. Missing, skipped, TODO or ambiguous results give `error`. Dynamic names and nested suites may not match. The built-in runner itself needs no npm package or `node_modules`; install only dependencies required by the project. Diagnostics for unsupported Node flags and module loading refer to Node rather than Jest or Vitest.

## Pilot study

A small pilot on 18 change sets across `pallets/click`, `tqdm/tqdm`, `pallets/jinja` and `pallets/werkzeug` (December 2026): **70 evaluated tests → 43 proven, 27 weak**. Details, commands, and caveats are in [docs/study.md](docs/study.md), and a manual audit of all 10 `weak` tests in `fix`-labeled changes is in [docs/cases.md](docs/cases.md). Treat it as a smoke test of the idea, not a general claim about repositories.

## Roadmap / good first issues

These are deliberately small, self-contained and welcome as first PRs:

- turn the manual vitest / jest fixtures into automated CI tests
- `go test` and `cargo test` adapters
- `conftest` / fixture directory handling when copying test files
- parallel execution of tests
- JSON schema and documentation
- Windows test matrix coverage

## Development

```bash
python -m pytest tests -q          # unit tests + an end-to-end fixture repository
python failfirst.py --help
```

The implementation is a single stdlib-only file, `failfirst.py`. Keep it that way unless there is a good reason not to. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).
