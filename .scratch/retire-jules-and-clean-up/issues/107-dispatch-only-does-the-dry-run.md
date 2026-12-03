# 107: `dispatch` only does the dry run: the live dispatcher and the Jules adapter are deleted

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 106, 110

**Deletes tests:** tests/test_live_dispatch.py::test_live_dispatch_claims_and_starts_jules_session, tests/test_live_dispatch.py::test_live_dispatch_claim_collision_skips_and_proceeds_to_next, tests/test_live_dispatch.py::test_live_dispatch_paused_starts_nothing, tests/test_live_dispatch.py::test_live_dispatch_releases_claim_for_done_ticket_with_no_live_session, tests/test_live_dispatch.py::test_live_dispatch_does_not_release_claim_with_live_jules_session, tests/test_live_dispatch.py::test_live_dispatch_releases_done_claim_even_when_paused, tests/test_live_dispatch.py::test_live_dispatch_releases_done_claim_even_when_jules_quota_call_fails, tests/test_live_dispatch.py::test_live_dispatch_records_kept_reason_when_deleting_done_claim_fails, tests/test_live_dispatch.py::test_live_dispatch_writes_claimed_by_jules_to_claim_branch, tests/test_live_dispatch.py::test_live_dispatch_creates_session_even_if_claimed_by_commit_fails, tests/test_live_dispatch.py::test_live_dispatch_releases_stale_box_claim_at_9_hours, tests/test_live_dispatch.py::test_live_dispatch_keeps_box_claim_at_1_hour, tests/test_live_dispatch.py::test_live_dispatch_reads_box_status_when_enabled, tests/test_live_dispatch.py::test_live_dispatch_box_status_read_failure_sets_box_none_and_never_raises, tests/test_live_dispatch.py::test_live_dispatch_box_disabled_passes_no_box_and_makes_no_issues_request, tests/test_live_dispatch.py::test_live_dispatch_repo_list_box_false_means_no_box, tests/test_live_dispatch.py::test_live_dispatch_unreadable_repo_list_sets_box_none, tests/test_live_dispatch.py::test_live_dispatch_does_not_restart_a_ticket_with_an_open_pr, tests/test_live_dispatch.py::test_live_dispatch_starts_nothing_when_open_prs_cannot_be_listed, tests/test_jules_adapter.py::test_create_session_payload_and_auth_header, tests/test_jules_adapter.py::test_list_sessions_parses_recorded_response, tests/test_jules_adapter.py::test_count_recent_sessions_with_reference_time, tests/test_session_states.py::test_live_dispatch_keeps_claim_for_done_ticket_while_its_session_is_waiting, tests/test_session_states.py::test_many_old_and_other_repo_sessions_do_not_hit_the_daily_cap, tests/test_session_states.py::test_daily_cap_still_stops_starts_once_reached, tests/test_waiting_sessions.py::test_live_dispatch_replies_to_a_waiting_session_and_reports_it, tests/test_waiting_sessions.py::test_live_dispatch_escalates_on_the_claim_branch_then_stops_the_session, tests/test_waiting_sessions.py::test_live_dispatch_opens_an_escalation_issue_when_a_session_is_escalated, tests/test_waiting_sessions.py::test_live_dispatch_opens_no_second_issue_when_one_is_already_open, tests/test_waiting_sessions.py::test_failed_escalation_commit_does_not_stop_the_session, tests/test_waiting_sessions.py::test_already_escalated_session_is_reported_every_run, tests/test_waiting_sessions.py::test_failed_activity_fetch_means_no_reply, tests/test_waiting_sessions.py::test_paused_repo_still_answers_its_waiting_session_but_starts_nothing, tests/test_waiting_sessions.py::test_send_message_posts_the_prompt_to_the_session, tests/test_waiting_sessions.py::test_send_message_accepts_a_bare_session_id, tests/test_waiting_sessions.py::test_list_activities_follows_page_tokens, tests/test_escalation.py::test_live_dispatch_orchestrates_escalation_commit_draft_and_label, tests/test_escalation.py::test_pr_escalation_opens_an_escalation_issue_when_none_is_open, tests/test_escalation.py::test_pr_escalation_creates_nothing_when_an_issue_is_already_open, tests/test_escalation.py::test_pr_escalation_issue_never_carries_the_ci_log_excerpt_and_a_failed_create_is_recorded, tests/test_escalation.py::test_dispatch_closes_escalation_issue_once_ticket_is_done_on_default_branch, tests/test_escalation.py::test_dispatch_closes_escalation_issue_once_its_claim_branch_is_gone, tests/test_escalation.py::test_dispatch_leaves_an_unresolved_escalation_issue_open, tests/test_escalation.py::test_live_dispatch_releases_stale_claim_via_github, tests/test_escalation.py::test_live_dispatch_trips_circuit_breaker_and_sets_paused_variable, tests/test_escalation.py::test_clearing_paused_variable_resumes_dispatch_on_next_run, tests/test_cli.py::test_cli_live_dispatch_with_env_tokens, tests/test_run_report.py::test_live_dispatch_records_pause_error_and_counts, tests/test_run_report.py::test_live_dispatch_records_why_it_stopped_early, tests/test_run_report.py::test_cli_live_dispatch_writes_report_to_step_summary, tests/test_ticket_quality.py::test_live_dispatch_reports_lint_findings, tests/test_prompt.py::test_dispatcher_pr_escalation_is_documented_as_jules_only

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015 rules 1 and 2; ADR 0005 (Deletes tests)

**Read first:** `src/ticket_engine/cli.py` (`main`, `run_live_dispatch_cli`, `run_dispatch_dry_run`); the module docstrings of `src/ticket_engine/live_dispatch.py` and `src/ticket_engine/jules.py`; `tests/test_cli.py` (`test_cli_dry_run_prints_frontier_actions_skipped_and_findings` for the temp-repo setup to copy).

## What to build

The live dispatcher only ever started Jules. With Jules gone it runs, finds no Jules
key, and silently falls back to a dry run. Delete it, so `dispatch` is honestly a dry
run and nothing pretends to dispatch.

- Delete `src/ticket_engine/live_dispatch.py`, `src/ticket_engine/jules.py`,
  `tests/fixtures/jules/`, `tests/test_live_dispatch.py` and `tests/test_jules_adapter.py`.
- In `src/ticket_engine/cli.py`: delete `run_live_dispatch_cli` and its imports
  (`JulesClient`, `LiveDispatcher`, `build_run_report`, `write_step_summary`, and
  `GitHubClient` if nothing else uses it); delete the `--token`, `--jules-key`, `--repo`
  and `--paused` arguments and the `TICKET_ENGINE_PAUSED` read in `main`. `dispatch
  [path]` and `dispatch --dry-run <path>` both call `run_dispatch_dry_run`, exactly as the
  no-token fallback does today. Rewrite the module docstring so it no longer mentions
  Jules or a live mode.
- In every kept test file that imports `ticket_engine.live_dispatch` or
  `ticket_engine.jules` at module level or inside a helper (`tests/test_session_states.py`,
  `tests/test_waiting_sessions.py`, `tests/test_escalation.py`, `tests/test_run_report.py`,
  `tests/test_prompt.py`, `tests/test_ticket_quality.py`), remove that import and any helper
  only the deleted tests used. Delete exactly the tests on the `Deletes tests:` line; every
  other test in those files stays, unchanged.
- `scripts/run_morning_report.py` no longer imports `ticket_engine.jules` once ticket 110 has
  landed; this ticket must not reintroduce it.

`src/ticket_engine/run_report.py` stays as it is (its needs-you table is used by the
morning report). Tests may fake `urllib.request.urlopen`; the CLI and the dry run under
test are real.

## Acceptance criteria

- [x] Test `test_no_engine_code_or_test_imports_jules_or_the_live_dispatcher` in `tests/test_cli.py`: reads every `.py` file under `src/ticket_engine/`, `scripts/` and `tests/` and asserts none contains the text `ticket_engine.` + `jules` or `ticket_engine.` + `live_dispatch` (build both strings by concatenation so the test file does not match itself), and that `src/ticket_engine/jules.py` and `src/ticket_engine/live_dispatch.py` do not exist.
- [x] Test `test_dispatch_with_tokens_set_still_only_dry_runs` in `tests/test_cli.py`: with `PIPELINE_TOKEN`, `JULES_API_KEY` and `GITHUB_REPOSITORY` set in the environment and `urllib.request.urlopen` patched to raise, `main([<temp repo>])` returns 0, prints the `=== Frontier:` heading, and `urlopen` was never called.
- [x] Test `test_dispatch_rejects_the_retired_live_flags` in `tests/test_cli.py`: `main(["--jules-key", "x", <temp repo>])` exits with argparse's usage error (`SystemExit` with code 2).
- [x] Existing tests still pass. (no test: CI's full suite)

## Out of scope

- The dispatch core's Jules-only parts (ticket 108), the prompt and skill (109), the
  morning report (110), bootstrap and `add-repo` (111), the workflow files (112).
- Removing `run_report.build_run_report` and `RunFacts`: the needs-you tests render
  through them; that is a later cleanup.

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_cli.py tests/test_session_states.py tests/test_waiting_sessions.py tests/test_escalation.py tests/test_run_report.py tests/test_prompt.py tests/test_ticket_quality.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

### 2026-12-02 — Summary

- Deleted `src/ticket_engine/live_dispatch.py`, `src/ticket_engine/jules.py`, `tests/fixtures/jules/`, `tests/test_live_dispatch.py`, and `tests/test_jules_adapter.py`.
- Removed `run_live_dispatch_cli`, live-mode imports, `--token`/`--jules-key`/`--repo`/`--paused` flags, and `TICKET_ENGINE_PAUSED` handling from `src/ticket_engine/cli.py`, and updated its docstring so `dispatch` always runs `run_dispatch_dry_run`.
- Removed `ticket_engine.live_dispatch`/`ticket_engine.jules` imports, live-dispatch-only helpers, and the exact `Deletes tests:` tests from `tests/test_cli.py`, `tests/test_session_states.py`, `tests/test_waiting_sessions.py`, `tests/test_escalation.py`, `tests/test_run_report.py`, `tests/test_prompt.py`, and `tests/test_ticket_quality.py`.
- Added `test_no_engine_code_or_test_imports_jules_or_the_live_dispatcher`, `test_dispatch_with_tokens_set_still_only_dry_runs`, and `test_dispatch_rejects_the_retired_live_flags` in `tests/test_cli.py` (all 3 observed failing before the change; 124 passed across the 7 touched test files).
