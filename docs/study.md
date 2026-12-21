# Validation study — do new tests actually fail on base?

**Date:** 2026-12-21
**Tool:** failfirst 0.1.0
**Environment:** Windows, Python 3.12.10, pytest 9.2.0, git 2.55.0

## Question

When a change adds or edits tests, how often do those tests already pass on the base commit — i.e. how often do they fail to demonstrate the change?

## Sources

The sample mixes two kinds of change sets:

- **A. PR heads** in `pallets/click` (5) and `tqdm/tqdm` (3), fetched from `refs/pull/<n>/head` and compared against the base sha reported by the GitHub API. Large PR #3924 was capped with `--max 10`.
- **B. Main-branch commits** in `pallets/jinja` (6) and `pallets/werkzeug` (4): commits that touch both tests and source, fetched from the default branch and compared against their parent. These are the squashed/merged versions of changes.

`pallets/flask` was attempted (8 commits) and **excluded**: the installed Werkzeug main raises a `DeprecationWarning` for `ImmutableDict` that older Flask commits turn into an error via `filterwarnings = ["error"]`. tqdm PRs #1989 and #1976 could not be fetched (network reset), and click #3919 / werkzeug `e7090bf4a8` changed no detected tests; all excluded.

Environment notes: click and tqdm were installed editable; tqdm also needed `pytest-asyncio`, `pytest-timeout`, `pytest-cov`; jinja needed `trio`; werkzeug needed `ephemeral_port_reserve`. For jinja and werkzeug, runs used `PYTEST_ADDOPTS="-o asyncio_default_fixture_loop_scope=function"` because the installed pytest-asyncio emits a deprecation warning that `filterwarnings = ["error"]` turns into an INTERNALERROR.

## Results — pallets/click (PR heads)

| PR | Title | Label | Evaluated | proven | weak |
| --- | --- | --- | ---: | ---: | ---: |
| 3902 | Help pages no longer break a line within a hyphenated word | fix | 7 | 4 | 3 |
| 3921 | Python 3.11 cleanups | refactor | 6 | 0 | 6 |
| 3924 | Parser rewrite 2 | refactor | 10 of 37 | 6 | 4 |
| 3929 | Remove deprecations 9.0 | refactor | 3 | 0 | 3 |
| 3920 | Drop support for Python 3.10 | refactor | 1 | 0 | 1 |

## Results — tqdm/tqdm (PR heads)

| PR | Title | Label | Evaluated | proven | weak |
| --- | --- | --- | ---: | ---: | ---: |
| 1765 | [codex] Parse boolean env overrides correctly | fix | 1 | 0 | 1 |
| 1982 | Let positional arguments override envwrap defaults | fix | 3 | 2 | 1 |
| 1984 | contrib.logging: skip non-console handling | fix | 6 | 2 | 4 |

## Results — pallets/jinja (main-branch commits)

| Commit | Date | Subject | Label | Evaluated | proven | weak |
| --- | --- | --- | --- | ---: | ---: | ---: |
| `66587ce989` | 2022-05-02 | Fix bug where set would sometimes fail within if | fix | 1 | 1 | 0 |
| `e45bc745a7` | 2024-12-19 | Bugfix: wrong default argument for `Environment.overlay(enable_async)` | fix | 1 | 0 | 1 |
| `56a724644b` | 2023-05-26 | fix f-string syntax error in code generation | fix | 1 | 1 | 0 |
| `227edfd372` | 2024-12-19 | clean up message, add test | refactor | 1 | 1 | 0 |
| `065334d1ee` | 2025-03-05 | attr filter uses env.getattr | other | 1 | 1 | 0 |
| `0cd6948192` | 2023-07-20 | don't apply `urlize` to `@a@b` | other | 1 | 1 | 0 |

## Results — pallets/werkzeug (main-branch commits)

| Commit | Date | Subject | Label | Evaluated | proven | weak |
| --- | --- | --- | --- | ---: | ---: | ---: |
| `c2bc20f673` | 2026-10-25 | deprecate environ to `parse_cookie` | refactor | 2 | 0 | 2 |
| `6c4c680f53` | 2026-10-22 | don't prefix default_exceptions | other | 1 | 1 | 0 |
| `864cde89a2` | 2026-10-16 | refactor exceptions | refactor | 15 | 15 | 0 |
| `5b68c736ff` | 2026-10-22 | modify headers and body in place | other | 9 | 8 | 1 |

## Combined

- **18 change sets, 70 evaluated tests: 43 proven, 27 weak (38.6% weak).**

By heuristic label (keyword match on the PR title / commit subject):

| Label | Evaluated | proven | weak |
| --- | ---: | ---: | ---: |
| fix | 20 | 10 | 10 (50%) |
| refactor | 38 | 22 | 16 (42%) |
| other | 12 | 11 | 1 (8%) |

By repository (weak / evaluated):

| Repo | weak / evaluated | share |
| --- | ---: | ---: |
| pallets/click | 17 / 27 | 63% |
| tqdm/tqdm | 6 / 10 | 60% |
| pallets/jinja | 1 / 6 | 17% |
| pallets/werkzeug | 3 / 27 | 11% |

## Observations

- The weak rate is not a single number: it ranges from 11% (werkzeug) to 63% (click) in this sample. The jinja/werkzeug changes are mostly commits that *change existing tests* alongside behaviour changes, so many tests necessarily fail on base — these are not the same population as "a PR adds a regression test".
- PR #1765 (title flagged `[codex]`) added a test that already passed on base. A manual audit of all 10 `weak` tests across the `fix`-labeled change sets (including `#1765` and `jinja@e45bc745a7`) is in [cases.md](cases.md).
- Environment isolation matters a lot: before `pytest-asyncio` was installed for tqdm, or with the lock-scope warning left unset for jinja/werkzeug, tests were reported `broken`/`error` — never silently as `proven`. That conservative behaviour is intentional.

## Caveats

- Not a random sample; change sets were picked for convenience (recent merged work with both test and source changes). The weak share is a smoke-test of the idea, not a statistic about repositories.
- Labels are heuristics from titles/subjects, not human annotations.
- PR-head results (click, tqdm) and main-branch commit results (jinja, werkzeug) are produced by slightly different means; squashed commits can differ from the PR head.
- Only `pytest` is covered by this study. Only the first 10 targets of #3924 were evaluated.
- "Weak" does not mean the test is bad; it means it does not fail without the change.

## Runner verification (fixtures, not PRs)

- **pytest:** covered by the test suite (end-to-end fixture: one proven, one weak, exit code 1).
- **vitest 5.1.2 / Node 26.14 / Windows:** fixture with `describe`/`it` → `1 proven, 1 weak` (the blank-line-in-diff false positive and a Windows console Unicode print crash were found this way and fixed).
- **jest 30.5.2 / Node 26.14 / Windows:** CommonJS fixture → `1 proven, 1 weak`.

## Reproduction

```bash
# click (python -m pip install -e . pytest)
git fetch origin refs/pull/3902/head:refs/heads/pr-3902   # etc.
python failfirst.py check --base <base_sha> --head pr-3902 --quiet

# tqdm (python -m pip install -e . pytest pytest-asyncio pytest-timeout pytest-cov)
python failfirst.py check --base 1b236dc6329020f6bb9671ea30dc7951bb05cbe4 --head pr-1765 --quiet
python failfirst.py check --base 7deee66bb6171505d682ecc3bfbc9527bc75e699 --head pr-1982 --quiet
python failfirst.py check --base c538811793159c2fe152fc6c0ed7e5b3472197f0 --head pr-1984 --quiet

# jinja / werkzeug (pip install -e . trio ephemeral_port_reserve watchdog;
# export PYTEST_ADDOPTS="-o asyncio_default_fixture_loop_scope=function")
python failfirst.py check --repo jinja --base 66587ce989^ --head 66587ce989 --quiet
python failfirst.py check --repo werkzeug --base 6c4c680f53^ --head 6c4c680f53 --quiet
```
