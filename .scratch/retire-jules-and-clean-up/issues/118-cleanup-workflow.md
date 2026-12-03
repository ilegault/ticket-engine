# 118: The cleanup workflow prunes a repo's GitHub side whenever a PR merges

**Status:** done

**Runner:** any

**Auto-merge:** no

**Blocked by:** 115

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0016 rule 2; ADR 0002; ADR 0001 check 4 (held)

**Read first:** `.github/workflows/gate.yml` (a reusable workflow and its header comment) and `.github/workflows/dispatch.yml` (the install step to copy); `tests/test_gate_workflow.py` (how workflow files are tested as text; the engine is standard-library only, so no YAML parser).

## What to build

A reusable workflow `.github/workflows/cleanup.yml` that target repos call, which also
runs for the engine repo itself (the engine is worked by hand and has the most leftover
claims).

- Triggers: `workflow_call:` and `pull_request: types: [closed]`.
- One job `cleanup`, `runs-on: ubuntu-latest`, with
  `if: github.event.pull_request.merged == true` (true for the caller's merged PR too:
  a called workflow sees the caller's event).
- `permissions: contents: write, issues: write, pull-requests: read`.
- Steps: `actions/checkout@v4` with `fetch-depth: 0`; `actions/setup-python@v5` with
  `python-version: "3.12"`; install the engine exactly as `dispatch.yml`'s
  "Install ticket-engine" step does (editable from the checkout when `pyproject.toml`
  names `ticket-engine`, else `ticket-engine @ git+https://github.com/ilegault/ticket-engine.git@v1`);
  then `engine-prune . --remote-only --apply` with env `GITHUB_TOKEN: ${{ github.token }}`.
- A header comment says what it does and cites ADR 0016, like `gate.yml`'s.

The caller a target repo adds (ticket 119 writes it, ticket 123 adds it by hand to the
existing repos) is:

```yaml
name: Cleanup
on:
  pull_request:
    types: [closed]
permissions:
  contents: write
  issues: write
  pull-requests: read
jobs:
  cleanup:
    if: github.event.pull_request.merged == true
    uses: ilegault/ticket-engine/.github/workflows/cleanup.yml@v1
```

It prunes the whole repo, not only the merged ticket, so a missed run is caught up by
the next merge. Held: it changes `.github/`.

## Acceptance criteria

- [x] Test `test_cleanup_workflow_runs_only_on_a_merged_pr` in `tests/test_cleanup_workflow.py`: the file has `workflow_call:`, `types: [closed]` and the job condition `github.event.pull_request.merged == true`.
- [x] Test `test_cleanup_workflow_has_exactly_the_stated_permissions` in `tests/test_cleanup_workflow.py`: `contents: write`, `issues: write`, `pull-requests: read`, and no other `write` permission.
- [x] Test `test_cleanup_workflow_prunes_remote_only_with_apply` in `tests/test_cleanup_workflow.py`: it runs `engine-prune . --remote-only --apply` with `GITHUB_TOKEN: ${{ github.token }}` and checks out with `fetch-depth: 0`.
- [x] Existing tests still pass. (no test: CI's full suite)

## Out of scope

- Target repos' callers (tickets 119 and 123). Moving `v1` (ticket 123).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_cleanup_workflow.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

2026-12-03: Added `.github/workflows/cleanup.yml` (reusable `workflow_call` + `pull_request: types: [closed]`, `if: github.event.pull_request.merged == true`, `contents: write`, `issues: write`, `pull-requests: read`, `fetch-depth: 0`, Python 3.12, editable install on `ticket-engine` or `@v1` elsewhere, `engine-prune . --remote-only --apply` with `GITHUB_TOKEN: ${{ github.token }}`) and `tests/test_cleanup_workflow.py` (`test_cleanup_workflow_runs_only_on_a_merged_pr`, `test_cleanup_workflow_has_exactly_the_stated_permissions`, `test_cleanup_workflow_prunes_remote_only_with_apply`). Local gate (`ruff check .`, `check_tests_first.py`, `pytest -q tests/test_cleanup_workflow.py tests/test_gate_workflow.py`: 8 passed) green. Note: `Auto-merge: no` and touches `.github/`, so this PR is held for developer merge.
