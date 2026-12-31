# Contributing to failfirst

Thanks for taking a look! This project is intentionally small. The goal is to keep it a single, dependency-free check that anyone can run in a CI job in under a minute.

## Ways to help

- **Add a runner adapter.** `unittest`, `go test`, `cargo test`, `pytest-xdist` are all welcome. Keep each adapter small and add fixture repositories under `tests/` that cover the happy path and one failure path.
- **Report a false positive or false negative.** Open an issue with the repository, PR number, base/head revisions, and the command you ran. Minimal reproductions are gold.
- **Improve test discovery.** Better handling of parametrized tests, fixtures, JS `describe` blocks, nested suites, etc.
- **Docs and examples.** Real-world runs and pitfalls are useful.

## Before you start

- Use the issue tracker to claim an item or describe what you plan to change. This avoids duplicate work on the small set of open tasks.
- For behaviour changes, explain the trade-off in the issue first; the tool values conservative classification over guessing.

## Development setup

```bash
python -m pytest tests -q
```

The only Python test dependency is `pytest`. The `node:test` fixture tests also use Node.js when it is on `PATH`. The tool itself uses only the Python standard library and git.

## Adding a runner adapter

1. Teach `collect_targets` to extract test targets for the language (and to map added lines to test ranges).
2. Teach `run_target` to run a single target in a worktree.
3. Teach the classifier the runner's exit-code semantics.
4. Add a fixture repository test to `tests/test_failfirst.py` — one test that fails on base, one that passes on base.

## Pull request checklist

- [ ] `python -m pytest tests -q` passes
- [ ] New behaviour is covered by a test
- [ ] No new runtime dependencies
- [ ] CHANGELOG-worthy changes described in the PR body

## Code of conduct

Be kind. Assume good intent. Critique the change, not the person.
