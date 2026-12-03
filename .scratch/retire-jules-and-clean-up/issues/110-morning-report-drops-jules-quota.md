# 110: The morning report drops its Jules quota line

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** None (can start immediately)

**Deletes tests:** tests/test_morning_report.py::test_render_morning_report_shows_jules_quota, tests/test_morning_report.py::test_render_morning_report_quota_shows_remaining

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015 rule 1; ADR 0002; ADR 0005 (Deletes tests)

**Read first:** `src/ticket_engine/morning_report.py` (`MorningReportData`, `render_morning_report`); `scripts/run_morning_report.py` (`_count_jules_sessions`, `main`); `tests/test_morning_report.py` (the `_data` helper and `test_run_morning_report_main_passes_box_status`).

## What to build

The morning report still prints `**Jules quota:**` from the Jules API. Remove it and
everything that feeds it.

- `src/ticket_engine/morning_report.py`: delete the `jules_sessions_24h` and
  `jules_limit` fields of `MorningReportData`, the Jules quota block in
  `render_morning_report`, and the Jules wording in the module docstring. Nothing
  replaces the line.
- `scripts/run_morning_report.py`: delete `_count_jules_sessions`, the `JULES_API_KEY`
  read and the two arguments passed to `MorningReportData`. The script no longer imports
  anything Jules.
- `tests/test_morning_report.py`: the `_data` helper and every test that passes
  `jules_sessions_24h` or `jules_limit` stop passing them (rewrite in place, same names,
  same assertions otherwise).
- `.github/workflows/morning-report.yml` still passes `JULES_API_KEY`; ticket 112 removes
  that line. An unused environment variable is harmless until then.

Tests render the report from real data objects; the script's GitHub reads stay faked as
the existing script tests do.

## Acceptance criteria

- [x] Test `test_morning_report_has_no_jules_line` in `tests/test_morning_report.py`: a rendered report for one clean repo contains no `Jules` (any case) and no `quota` line.
- [x] Test `test_morning_report_script_never_reads_a_jules_key` in `tests/test_morning_report.py`: with `JULES_API_KEY` set in the environment and the script's GitHub calls faked the way the existing box-status script test fakes them, the body the script writes contains no `Jules` (any case), and the source of `scripts/run_morning_report.py` contains no `jules` (any case).
- [x] Existing tests still pass. (no test: CI's full suite)

## Out of scope

- The workflow file (ticket 112). The box section of the report, which stays.

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_morning_report.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

### 2026-12-02 — Summary

- Removed `jules_sessions_24h` and `jules_limit` from `MorningReportData`, the `**Jules quota:**` block from `render_morning_report`, and Jules wording from `src/ticket_engine/morning_report.py`'s docstring.
- Removed `_count_jules_sessions`, `JULES_API_KEY` reading, and the two `MorningReportData` arguments from `scripts/run_morning_report.py` (plus Jules wording from its docstring).
- Deleted `test_render_morning_report_shows_jules_quota` and `test_render_morning_report_quota_shows_remaining` per `Deletes tests:`, updated `_data` and `test_render_morning_report_contains_date_in_header` in place, and added `test_morning_report_has_no_jules_line` and `test_morning_report_script_never_reads_a_jules_key` in `tests/test_morning_report.py` (both seen failing before the implementation, now 32 passed).
