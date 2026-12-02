# 112: Retire the dispatch workflow

**Status:** ready-for-agent

**Runner:** any

**Auto-merge:** no

**Blocked by:** 107, 110

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015 rule 2; ADR 0001 check 4 (held)

**Read first:** `.github/workflows/dispatch.yml`; `.github/workflows/morning-report.yml`; `tests/test_gate_workflow.py` for how workflow files are read in tests.

## What to build

The engine's own hourly `Dispatch` workflow now only runs a dry run that nobody reads.
Delete it, and stop the morning report passing a secret it no longer uses.

- Delete `.github/workflows/dispatch.yml`.
- In `.github/workflows/morning-report.yml`, delete the `JULES_API_KEY:` env line.
- `box-silent-check.yml` stays unchanged.

This ticket changes `.github/`, so the integrity gate always holds it for the developer.
Target repos' own dispatch callers and the `JULES_API_KEY` repository secrets are deleted
by the developer (ticket 123); this ticket cannot reach them.

## Acceptance criteria

- [ ] Test `test_engine_has_no_dispatch_workflow` in `tests/test_gate_workflow.py`: `.github/workflows/dispatch.yml` does not exist, and no file under `.github/workflows/` contains `JULES_API_KEY` or `dispatch.yml@`.
- [ ] Test `test_box_silent_check_and_morning_report_workflows_remain` in `tests/test_gate_workflow.py`: `box-silent-check.yml` and `morning-report.yml` exist and `morning-report.yml` still runs `scripts/run_morning_report.py`.
- [ ] Existing tests still pass. (no test: CI's full suite)

## Out of scope

- Any change to `ci.yml`, `gate.yml` or `integrity.yml`. The cleanup workflow (ticket 118).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_gate_workflow.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments
