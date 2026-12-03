# 108: The dispatch core loses its Jules-only parts

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 107

**Deletes tests:** tests/test_session_states.py::test_every_non_terminal_jules_state_is_live, tests/test_session_states.py::test_terminal_and_unknown_states_are_not_live, tests/test_session_states.py::test_waiting_session_keeps_its_claim_from_being_released_as_stale, tests/test_session_states.py::test_finished_session_does_not_protect_a_stale_claim, tests/test_session_states.py::test_count_repo_starts_counts_only_this_repo_in_the_window, tests/test_session_states.py::test_count_repo_starts_ignores_sessions_without_a_usable_timestamp, tests/test_waiting_sessions.py::test_first_question_gets_the_unattended_reply, tests/test_waiting_sessions.py::test_session_that_asks_again_after_one_reply_gets_the_second_reply, tests/test_waiting_sessions.py::test_session_that_asks_again_after_the_last_allowed_reply_is_escalated, tests/test_waiting_sessions.py::test_max_auto_replies_comes_from_config, tests/test_waiting_sessions.py::test_already_stopped_session_is_reported_not_answered_or_escalated_again, tests/test_waiting_sessions.py::test_no_second_reply_while_the_session_has_not_answered_the_first, tests/test_waiting_sessions.py::test_activities_are_ordered_by_create_time_not_list_order, tests/test_waiting_sessions.py::test_unknown_history_is_never_answered, tests/test_waiting_sessions.py::test_other_repos_sessions_and_non_waiting_states_are_left_alone, tests/test_waiting_sessions.py::test_session_whose_ticket_is_not_in_this_repo_or_is_done_is_left_alone, tests/test_waiting_sessions.py::test_same_number_in_another_effort_is_not_this_ticket, tests/test_waiting_sessions.py::test_waiting_session_is_answered_even_when_the_repo_is_paused, tests/test_dispatch_scenarios.py::test_scenario_quota_at_reserve_boundary_allows_start_at_90_stops_at_91, tests/test_dispatch_scenarios.py::test_scenario_second_vs_third_ci_failure, tests/test_dispatch_scenarios.py::test_scenario_two_escalations_in_and_outside_24_hours, tests/test_dispatch_scenarios.py::test_scenario_stale_claim_13_hour_quiet_released_and_11_hour_quiet_kept, tests/test_dispatch_scenarios.py::test_scenario_box_stale_claim_evaluated, tests/test_dispatch_scenarios.py::test_dispatch_box_available_leaves_frontier_for_box_and_starts_nothing, tests/test_dispatch_scenarios.py::test_dispatch_box_paused_quota_overflows_to_jules, tests/test_dispatch_scenarios.py::test_jules_disabled_repo_gets_no_start_even_when_box_paused, tests/test_dispatch_scenarios.py::test_dispatch_box_paused_weekly_cap_overflows_to_jules, tests/test_dispatch_scenarios.py::test_dispatch_box_login_expired_overflows_to_jules, tests/test_dispatch_scenarios.py::test_dispatch_box_silent_when_checked_in_12_hours_ago, tests/test_dispatch_scenarios.py::test_dispatch_box_unreadable_when_box_is_none, tests/test_dispatch_scenarios.py::test_dispatch_box_none_when_default_no_box, tests/test_dispatch_scenarios.py::test_dispatch_windows_ticket_never_started_in_any_box_state, tests/test_dispatch_scenarios.py::test_release_done_claims_released_with_no_sessions, tests/test_dispatch_scenarios.py::test_release_done_claims_kept_by_matching_live_session, tests/test_dispatch_scenarios.py::test_release_done_claims_released_when_live_session_is_another_repo, tests/test_dispatch_scenarios.py::test_release_done_claims_released_when_live_session_is_another_effort, tests/test_dispatch_scenarios.py::test_release_done_claims_kept_for_every_done_claim_when_sessions_is_none, tests/test_dispatch_scenarios.py::test_release_done_claims_ignores_claim_for_ticket_not_done, tests/test_dispatch_core.py::test_dispatch_starts_jules_on_a_not_ready_repo

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015 rules 1 and 3; ADR 0016 rule 4; ADR 0004 rules 2 and 6 (kept for the box); ADR 0005 (Deletes tests)

**Read first:** `src/ticket_engine/dispatch.py` (whole module, especially `DispatchCore.evaluate`, `WorldSnapshot`, `DispatchResult`); `src/ticket_engine/local_worker.py` (its import list from `dispatch`, to see what must stay); `src/ticket_engine/morning_report.py` (its use of `evaluate` and `classify_box`); `scripts/check_claimable.py`.

## What to build

With the live dispatcher gone (ticket 107), the Jules-only rules in the pure dispatch
core have no caller. Remove them so the core holds only what the dry run, the box, the
morning report and `scripts/check_claimable.py` use.

In `src/ticket_engine/dispatch.py`:

- Delete: `release_done_claims`, `evaluate_waiting_sessions`,
  `assemble_waiting_session_brief`, `stop_message_text`, `AUTO_REPLY_MARKER`,
  `STOP_MARKER`, `is_live_session_state`, `_session_source_matches`,
  `session_resource_name`, `count_repo_starts`, `_engine_message`,
  `_ordered_activities`, and the action classes `ReleaseClaimAction`, `PauseRepoAction`,
  `EscalatePRAction`, `AnswerSessionAction`, `EscalateWaitingSessionAction`,
  `EscalatedSessionStillWaiting`. Delete any other name whose only users were these.
- **Keep** `AUTO_REPLY_TEXT`: the box sends it to a waiting agy run
  (`local_worker.LocalWorker`, ADR 0004 rule 2). Keep `classify_box`, `claim_precheck`,
  `ticket_numbers_with_open_prs`, `is_ticket_claimed`, `assemble_escalation_brief`,
  `apply_escalation_to_ticket_text`, `insert_claimed_by`, `Claim`, `OpenPR`, `MergedPR`,
  `NoBox`, `Handoff` (ticket 109 removes `Handoff`).
- `WorldSnapshot` loses `jules_sessions`, `jules_sessions_count_24h`, `escalations` and
  `checkpoints`. It keeps every other field, including `box` (the morning report) and
  `repo_starts_last_24h`.
- `DispatchResult` loses `left_for_box` and `box_state`. `StartTicketAction` loses
  `handoff`.
- `DispatchCore.evaluate` keeps, unchanged: the frontier, the findings, lint holds,
  windows tickets reported in `skipped_windows_tickets`, the paused check, the daily cap
  from `repo_starts_last_24h`, the concurrency slots, claimed tickets and tickets with an
  open PR never started. It loses: the stale-claim release, waiting sessions, PR
  escalation, the circuit breaker, the `jules_enabled` and Jules-quota checks, and the
  box overflow gate. With those gone its result is "what a worker would start", which is
  what the dry run prints.
- Rewrite the module docstring's Jules sections (STALE CLAIMS, DONE CLAIMS, OVERFLOW,
  the waiting-session text) to say what the module does now, citing ADR 0015.

In `src/ticket_engine/config.py`: delete the `RepoConfig` fields `jules_reserve`,
`jules_limit`, `jules_enabled` and `stale_claim_hours` and their reads in
`load_repo_config`. `retired_keys` (ticket 106) still reports them. `max_auto_replies`
stays.

In `tests/test_config.py`, rewrite `test_repo_config_install_keys_default` and
`test_repo_config_reads_install_keys_from_toml` in place, under the same names, so they no
longer mention `jules_enabled`. The file's assertion count must not drop (integrity check
2): the new test below adds assertions to it.

Tests drive `DispatchCore` and `load_repo_config` with real tickets built through the
real parser. Nothing is faked.

## Acceptance criteria

- [x] Test `test_evaluate_starts_lowest_unclaimed_frontier_tickets_with_no_jules_fields` in `tests/test_dispatch_core.py`: three ready tickets, one claimed and one with an open PR, `concurrency = 2`; `evaluate` returns exactly one `StartTicketAction`, for the third ticket, and the result has no `box_state` or `left_for_box` attribute.
- [x] Test `test_evaluate_never_releases_a_claim_or_pauses_the_repo` in `tests/test_dispatch_core.py`: a snapshot with an old box claim (no commit for 20 hours) and a claim whose ticket is done returns only `StartTicketAction` objects in `actions` (no other action type).
- [x] Test `test_auto_reply_text_stays_for_the_box` in `tests/test_dispatch_core.py`: `dispatch.AUTO_REPLY_TEXT` is a non-empty string and `dispatch` has no attribute `evaluate_waiting_sessions`, `release_done_claims` or `count_repo_starts`.
- [x] Test `test_repo_config_has_no_jules_fields` in `tests/test_config.py`: `RepoConfig()` has no attribute `jules_limit`, `jules_reserve`, `jules_enabled` or `stale_claim_hours`, still has `max_auto_replies == 2` and `box_stale_claim_hours == 8`, and a config file setting `jules_limit = 5` still loads with `retired_keys == ("jules_limit",)`.
- [x] Existing tests still pass, including the kept scenario tests in `tests/test_dispatch_scenarios.py` and `tests/test_dispatch_core.py`, unchanged. (no test: CI's full suite)

## Out of scope

- The prompt, the skill and `Handoff` (ticket 109). The box's circuit breaker (ticket 121).
- `run_report.py` (its Jules lines lose their last caller; a later cleanup).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_dispatch_core.py tests/test_config.py tests/test_dispatch_scenarios.py tests/test_session_states.py tests/test_waiting_sessions.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

2026-12-03: Removed Jules-only dispatch rules, actions, and config fields (ADR 0015, ADR 0016).
- `src/ticket_engine/dispatch.py`: removed `release_done_claims`, `evaluate_waiting_sessions`, `assemble_waiting_session_brief`, `stop_message_text`, `AUTO_REPLY_MARKER`, `STOP_MARKER`, `is_live_session_state`, `_session_source_matches`, `session_resource_name`, `count_repo_starts`, `_engine_message`, `_ordered_activities`, `LIVE_SESSION_STATES`, `_WAITING_STATE`, `_SESSION_TITLE_RE`, `ticket_repo_path`, and Jules-only action classes; trimmed `WorldSnapshot`, `DispatchResult`, `StartTicketAction`, and `DispatchCore.evaluate`; kept `AUTO_REPLY_TEXT` for the box.
- `src/ticket_engine/config.py`: removed `jules_reserve`, `jules_limit`, `jules_enabled`, and `stale_claim_hours` from `RepoConfig` and `load_repo_config`, keeping `retired_keys` and `max_auto_replies`.
- Tests: added `test_evaluate_starts_lowest_unclaimed_frontier_tickets_with_no_jules_fields`, `test_evaluate_never_releases_a_claim_or_pauses_the_repo`, `test_auto_reply_text_stays_for_the_box` (`tests/test_dispatch_core.py`), and `test_repo_config_has_no_jules_fields` (`tests/test_config.py`); deleted the listed Jules tests; rewrote `test_repo_config_install_keys_default`, `test_repo_config_reads_install_keys_from_toml`, and `test_render_morning_report_box_uses_dispatch_classification` in place.
