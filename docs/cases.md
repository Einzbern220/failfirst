# Case report — auditing weak tests in `fix` PRs

**Scope:** Manual audit of all **10 `weak` tests** across every `fix`-labeled change set that produced a weak verdict in [study.md](study.md) (5 of 7 `fix` change sets; the other 2, `pallets/jinja@66587ce989` and `56a724644b`, had 0 weak tests).

In the pilot study, `fix`-labeled changes showed a 50% weak rate (10 / 20 tests). Auditing each case against its upstream diff shows what that number actually consists of: **2 genuine test gaps** (where a merged bug fix shipped without a test that reproduces the bug), **7 legitimate non-failing tests** (1 boundary guard + 6 existing tests adapted to new preconditions), and **1 comment-only diff false alarm**.

## Overview

| Change set | PR / Commit | Proven / Weak | Audited `weak` test(s) | Category |
| --- | --- | ---: | --- | --- |
| `pallets/jinja` | [`e45bc745a7`](https://github.com/pallets/jinja/commit/e45bc745a7) | 0 / 1 | `test_overlay_enable_async` | **Genuine test gap** |
| `tqdm/tqdm` | [#1765](https://github.com/tqdm/tqdm/pull/1765) | 0 / 1 | `test_envwrap_bool` | **Genuine test gap** |
| `pallets/click` | [#3902](https://github.com/pallets/click/pull/3902) | 4 / 3 | `test_wrap_text_rejects_width_below_one`; `test_wrap_text_visible_width`, `test_write_usage_styled_prefix_keeps_arguments_on_one_line` | 1 boundary guard; 2 existing tests updated |
| `tqdm/tqdm` | [#1984](https://github.com/tqdm/tqdm/pull/1984) | 2 / 4 | `test_should_add_and_remove_tqdm_handler`, `test_should_add_and_remove_handler_from_root_logger_by_default`, `test_should_add_and_remove_handler_from_custom_logger`, `test_use_root_logger_by_default_and_write_to_custom_tqdm` | 4 existing tests adapted to new setup |
| `tqdm/tqdm` | [#1982](https://github.com/tqdm/tqdm/pull/1982) | 2 / 1 | `test_envwrap_required_parameters` | **Comment-only diff noise** |

## Breakdown by category

### 1. Genuine test gaps (2 / 10 — true positives)

Both change sets had **0 proven tests** and merged without a test that actually exercises the fixed code path.

- **`pallets/jinja@e45bc745a7` — missing regression assertion (`tests/test_api.py::test_overlay_enable_async`)**
  - *Fix:* Changed `Environment.overlay(..., enable_async: bool = False)` to `enable_async: bool = missing`. Because the body checks `if enable_async is not missing: rv.is_async = enable_async`, omitting `enable_async` on an already-async environment previously reset `is_async` back to `False`.
  - *Why weak:* The added test asserts `not env.overlay().is_async` (on a sync environment), `env.overlay(enable_async=True).is_async`, and `not env_async.overlay(enable_async=False).is_async`. It never calls `env_async.overlay()` without `enable_async` — the one call that triggers the bug. Reverting the one-line fix leaves the test green.

- **`tqdm/tqdm#1765` (`[codex] Parse boolean env overrides correctly`) — test targets pre-existing code (`tests/tests_utils.py::test_envwrap_bool`)**
  - *Fix:* By merge time, `tqdm/utils.py::_cast(value, bool)` was already present on base (`1b236dc6`). The PR's only production diff was in `tqdm/cli.py::cast`, delegating `'bool'` parsing to `_cast(val, bool)`.
  - *Why weak:* The sole added test exercises `envwrap` in `tqdm/utils.py` (which already passed on base) and never calls `tqdm.cli.cast`. After rebase/scope drift, the actual production change in `tqdm/cli.py` shipped with no new regression test.

### 2. Legitimate guard / characterization test (1 / 10)

- **`pallets/click#3902` — `tests/test_formatting.py::test_wrap_text_rejects_width_below_one`**
  - *Why weak:* `TextWrapper._wrap_chunks` already raised `ValueError("invalid width 0 ...")` on base. The author added this boundary test while simplifying `_textwrap.py`. Four sibling tests in the same PR (`test_wrap_text_keeps_words_whole`, `test_wrap_under_indent_wider_than_width_returns`, `test_help_formatter_write_usage_keeps_arguments_whole`, `test_help_formatter_keeps_words_whole`) are `proven` — including catching a real infinite loop on base.

### 3. Existing tests adapted to new preconditions (6 / 10)

- **`pallets/click#3902` (2 tests):** `test_wrap_text_visible_width` dropped an obsolete long-word-break parameter and added a whitespace-invariance check; `test_write_usage_styled_prefix_keeps_arguments_on_one_line` was renamed and changed `"[OPTIONS]"` to `"[OPTIONS] CITY"`. All remaining cases fit within width and already pass on base.
- **`tqdm/tqdm#1984` (4 tests in `tests/tests_contrib_logging.py`):** The fix stops `logging_redirect_tqdm` from injecting `TqdmLoggingHandler` when a logger has no console handler. Four existing tests previously relied on that old behavior and were updated to attach a `StreamHandler(sys.stderr)` (or the new `root_console_handler` fixture). With a console handler attached, base and head behave identically, so those 4 tests pass on base, while 2 sibling tests (`test_should_not_add_tqdm_handler_when_logger_has_no_console_handler` and `test_should_not_remove_stream_handlers_not_for_stdout_or_stderr`) prove the fix.

### 4. Comment-only diff noise (1 / 10)

- **`tqdm/tqdm#1982` — `tests/tests_utils.py::test_envwrap_required_parameters`**
  - *Why weak:* The only change inside this existing test was appending `# pylint: disable=no-value-for-parameter` to an assertion line. Because `failfirst` matches any non-blank added line intersecting a test's AST range, it picked up the untouched test. Both newly added regression tests in the PR (`test_envwrap_positional_override`, `test_envwrap_method_positional_override`) were `proven`.

## Takeaways

1. **Triage `0 proven, >= 1 weak` PRs first.** In this audit, 2 / 2 `fix` changes with zero proven tests were real coverage gaps (`jinja@e45bc745a7`, `tqdm#1765`), whereas all 8 weak tests in PRs that already had `proven` siblings were benign.
2. **`weak` is a review prompt, not a defect label.** Seven of ten weak tests were reasonable tests to keep (guard coverage or precondition updates on existing tests).
3. **Clear improvement target for `failfirst`:** Skipping comment-only / AST-identical edits on existing test functions would remove the `tqdm#1982` class of false alarms without hiding real gaps.
