# 121: The box's circuit breaker: two escalations in a day pause a repo until the developer closes the alert

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 120

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015 rule 3; ADR 0007; AGENTS.md §3

**Read first:** `src/ticket_engine/box_core.py` (`BoxRepo`, `_next_step`); `src/ticket_engine/box_status.py` (`AlertKind`, `render_box_alert`); `src/ticket_engine/box_worker.py` (`_raise_alert`, `_close_alert`, how `paused` is read from `TICKET_ENGINE_PAUSED`, the ledgers); `src/ticket_engine/github.py` (`list_issues`, `find_open_issue`).

## What to build

The circuit breaker used to live in the retired Action dispatcher. The box takes it
over. The pause is kept on the box (its token cannot write repository variables, and
must not be widened) and announced by a box alert; the developer resumes by closing
that alert, for example from GitHub Mobile.

- `src/ticket_engine/box_core.py`:
  - pure `breaker_trips(escalation_times, now, window_hours, limit, resumed_at) -> bool`:
    true when at least `limit` escalation times fall in
    `[max(now - window_hours, resumed_at), now]` (`resumed_at` may be `None`).
  - `BoxRepo` gains `escalation_times: tuple[datetime, ...] = ()`,
    `breaker_paused: bool = False`, `breaker_alert_open: bool = False`,
    `breaker_resumed_at: datetime | None = None`.
  - New steps `PauseRepo(repo)` and `ResumeRepo(repo)`, chosen after rule 1b and before
    rule 2: a repo with `breaker_paused` and no open alert gets `ResumeRepo`; a repo not
    paused whose `breaker_trips(...)` (limit and window from its `RepoConfig`
    `circuit_breaker_escalations_limit` and `circuit_breaker_window_hours`) gets
    `PauseRepo`. Rule 5 skips a `breaker_paused` repo; rules 3 and 4 (in-flight work)
    still run for it.
- `src/ticket_engine/box_status.py`: `AlertKind.repo_paused`; `render_box_alert` gains a
  keyword `repo: str | None = None`, required for this kind and validated as
  `owner/name`; title `Box alert: <owner/name> paused by the circuit breaker`; body is the
  usual `@owner` and `Since:` lines plus `Close this issue to resume.` Fixed text only.
- `src/ticket_engine/box_worker.py`: escalation times are the `created_at` of the repo's
  issues labelled `escalation` (open and closed) inside the window; state lives in
  `circuit_breaker.json` under `logs_dir` (`{repo: {"paused_at": iso, "resumed_at": iso
  or null}}`). `PauseRepo` writes `paused_at` and raises the alert once
  (`find_open_issue` first); `ResumeRepo` clears `paused_at` and sets `resumed_at` to now.
  `breaker_alert_open` is read with `find_open_issue` on the engine repo.

## Acceptance criteria

- [x] Test `test_breaker_pauses_a_repo_at_two_escalations_in_a_day` in `tests/test_box_core.py`: two escalation times 3 and 20 hours ago → `PauseRepo`; one at 3 hours and one at 30 hours → no `PauseRepo`.
- [x] Test `test_breaker_ignores_escalations_from_before_the_resume` in `tests/test_box_core.py`: two escalations 5 and 4 hours ago with `breaker_resumed_at` 2 hours ago → no `PauseRepo`.
- [x] Test `test_breaker_paused_repo_claims_nothing_but_finishes_in_flight_work` in `tests/test_box_core.py`: a paused repo with a frontier ticket and a box claim to resume → `ResumeClaim`, never `ClaimTicket` for that repo.
- [x] Test `test_closing_the_breaker_alert_resumes_the_repo` in `tests/test_box_worker.py`: paused state on disk and the fake `find_open_issue` returning none → the loop records `resumed_at`, and a second loop on the same `logs_dir` claims in that repo again.
- [x] Test `test_repo_paused_alert_names_the_repo_and_nothing_else` in `tests/test_box_status.py`: the title is exactly `Box alert: owner/name paused by the circuit breaker`; `render_box_alert(AlertKind.repo_paused, ...)` without `repo` raises `ValueError`.

## Out of scope

- Showing paused repos on the status issue (ticket 122).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_box_core.py tests/test_box_worker.py tests/test_box_status.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

- 2026-12-04: Implemented the box's per-repo circuit breaker:
  - `src/ticket_engine/box_core.py`: added `breaker_trips`, `PauseRepo`, `ResumeRepo`, and `BoxRepo` fields (`escalation_times`, `breaker_paused`, `breaker_alert_open`, `breaker_resumed_at`); `PauseRepo`/`ResumeRepo` are chosen after rule 1b and before rule 2, and rule 5 skips `breaker_paused` repos while rules 3–4 still run. Covered by `test_breaker_pauses_a_repo_at_two_escalations_in_a_day`, `test_breaker_ignores_escalations_from_before_the_resume`, and `test_breaker_paused_repo_claims_nothing_but_finishes_in_flight_work` in `tests/test_box_core.py`.
  - `src/ticket_engine/box_status.py`: added `AlertKind.repo_paused` and `repo` keyword argument on `render_box_alert`. Covered by `test_repo_paused_alert_names_the_repo_and_nothing_else` in `tests/test_box_status.py`.
  - `src/ticket_engine/box_worker.py`: persisted circuit breaker state in `circuit_breaker.json` under `logs_dir`, gathered escalation issue `created_at` timestamps and alert state in `_build_world`, and implemented `_do_pause_repo` / `_do_resume_repo`. Covered by `test_closing_the_breaker_alert_resumes_the_repo` in `tests/test_box_worker.py`.
