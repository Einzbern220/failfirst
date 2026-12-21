# Validation study — do new tests actually fail on base?

**Date:** 2026-12-21
**Tool:** failfirst 0.1.0
**Repositories:**
- `pallets/click` (Python, pytest), main at `656c391b` (2026-12-09)
- `tqdm/tqdm` (Python, pytest), main at `58cfdc63` (2026-12-16)

**Environment:** Windows, Python 3.12.10, pytest 9.2.0, git 2.55.0.
click and tqdm were installed in editable mode so their test suites can read distribution metadata. tqdm's tests also needed `pytest-asyncio`, `pytest-timeout` and `pytest-cov` because its `pyproject.toml` sets `addopts = "... --asyncio-mode=strict"`.

## Question

When a PR adds or changes tests, how often do those tests already pass on the base commit — i.e. how often do they fail to demonstrate a change?

## Method

1. Listed recent merged PRs via the GitHub API and kept those that changed both test files and source files.
2. For each PR, fetched its head with `git fetch origin refs/pull/<n>/head:refs/heads/pr-<n>` and used the base sha reported by the API.
3. Ran `failfirst.py check --repo <repo> --base <base_sha> --head pr-<n> --quiet` and recorded the summary.
4. Large PRs were evaluated with `--max 10` (first 10 detected tests).

## Results — pallets/click

| PR | Title | Detected | Evaluated | proven | weak |
| --- | --- | ---: | ---: | ---: | ---: |
| 3902 | Help pages no longer break a line within a hyphenated word | 7 | 7 | 4 | 3 |
| 3921 | Python 3.11 cleanups | 6 | 6 | 0 | 6 |
| 3924 | Parser rewrite 2 | 37 | 10 | 6 | 4 |
| 3929 | Remove deprecations 9.0 | 3 | 3 | 0 | 3 |
| 3920 | Drop support for Python 3.10 | 1 | 1 | 0 | 1 |
| — | (PR 3919 produced no detected tests) | — | — | — | — |

## Results — tqdm/tqdm

| PR | Title | Detected | Evaluated | proven | weak |
| --- | --- | ---: | ---: | ---: | ---: |
| 1765 | [codex] Parse boolean env overrides correctly | 1 | 1 | 0 | 1 |
| 1982 | Let positional arguments override envwrap defaults | 3 | 3 | 2 | 1 |
| 1984 | contrib.logging: skip non-console handling | 6 | 6 | 2 | 4 |

## Combined

- **9 PRs, 64 tests detected, 37 evaluated: 14 proven, 23 weak.**
- 23 of 37 evaluated tests (62%) already passed on the base commit.

## Observations

- A PR having a test does not by itself show that the test exercises the change.
- PR #3921, #3929 and #3920 are cleanup/deprecation PRs; tests that describe existing behaviour are *expected* to pass on base. failfirst reports them as `weak` relative to the PR, which is the honest reading of "does not prove this change". A CI setup should probably gate only on `fix`-type PRs or accept a PR-level waiver.
- PR #3924 is a behaviour rewrite: 6 of the first 10 tests did not pass on base (most at import/collection time, because the new API did not exist yet), which is the expected pattern for a real behaviour change.
- PR #1765 (title flagged `[codex]`) added a test that already passed on base. A single data point, but exactly the pattern the tool is meant to surface.
- **Environment matters.** Before `pytest-asyncio` was installed, tqdm's new tests were reported `broken` (a collection error on head) — not as `proven`. This is the conservative behaviour we want: dependency problems must not look like evidence.

## Caveats

- Small sample: two repositories, one ecosystem (`pytest`), nine PRs, first 10 tests only for #3924.
- The PR head branch was used rather than the squashed merge commit.
- Python environments had to be able to import the project; missing metadata or test plugins are reported as `error`/`broken`.
- "Weak" is not a claim that the test is bad; it is a claim that this test does not fail without the change.

## What would make the result general

Run the same check on ~20 merged PRs across several repositories and label each PR `fix` or `refactor`. The fraction of weak tests among `fix` PRs is the number that would justify a CI gate.

## Reproduction

```bash
# click (install: python -m pip install -e . pytest)
git clone --depth 120 https://github.com/pallets/click.git click
cd click
git fetch origin refs/pull/3902/head:refs/heads/pr-3902
git fetch origin refs/pull/3921/head:refs/heads/pr-3921
git fetch origin refs/pull/3924/head:refs/heads/pr-3924
git fetch origin refs/pull/3929/head:refs/heads/pr-3929
git fetch origin refs/pull/3920/head:refs/heads/pr-3920
python failfirst.py check --base 8abb77a8432e03ed14a95f972b44f905279415a7 --head pr-3902 --quiet
python failfirst.py check --base e38188e9e205005d5af5f9e59df51904c984586a --head pr-3921 --quiet
python failfirst.py check --base 08b803cf32ceb2ae6a772c62d5da42757a897d44 --head pr-3924 --max 10 --quiet
python failfirst.py check --base 4f776f287abe8ccccad8085ecfd8e1dbf33466f0 --head pr-3929 --quiet
python failfirst.py check --base 8abb77a8432e03ed14a95f972b44f905279415a7 --head pr-3920 --quiet

# tqdm (install: python -m pip install -e . pytest pytest-asyncio pytest-timeout pytest-cov)
git clone --depth 120 https://github.com/tqdm/tqdm.git tqdm
cd tqdm
git fetch origin refs/pull/1765/head:refs/heads/pr-1765
git fetch origin refs/pull/1982/head:refs/heads/pr-1982
git fetch origin refs/pull/1984/head:refs/heads/pr-1984
python failfirst.py check --base 1b236dc6329020f6bb9671ea30dc7951bb05cbe4 --head pr-1765 --quiet
python failfirst.py check --base 7deee66bb6171505d682ecc3bfbc9527bc75e699 --head pr-1982 --quiet
python failfirst.py check --base c538811793159c2fe152fc6c0ed7e5b3472197f0 --head pr-1984 --quiet
```
