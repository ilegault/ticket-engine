# 62: The box runs each repo's baseline, and raises one alert per not-ready repo

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 61, 69, 70, 80

**Spec:** `.scratch/add-repo/spec.md`
**Binding:** ADR 0010 rules 4 and 5; ADR 0007 rules 4 and 5

## What to build

A ready-looking repo can still have a red test suite on the box before any ticket
touches it, which would cost three fix attempts per ticket and trip the circuit
breaker. The box runs the repo's own `gate_commands` (the *baseline*) on its
default branch, inside the repo environment, and treats a red baseline as not
ready (`baseline_red`). The result is cached, so the baseline reruns only when the
default branch or the environment changes. Separately, the box opens one
fixed-template alert issue per not-ready repo and closes it when the repo is ready
again.

## Acceptance criteria

Write the tests first and watch each fail before changing `src/`. Tests use the
same fakes as ticket 61, plus a fake command runner for the gate commands
(monkeypatch `ticket_engine.box_worker.default_command_runner`) and a fake
`git_runner` that answers `rev-parse HEAD` with a scripted SHA.

- [x] **The baseline runs when the default branch or environment changed.** After
  the environment is ready, the loop gets `HEAD` with
  `["git", "-C", path, "rev-parse", "HEAD"]` and compares `(sha, env fingerprint)`
  with the entry stored under the repo in `box_readiness.json`
  (`"baseline": {"sha": ..., "fingerprint": ..., "passed": bool}`). When they
  differ it runs `run_gate(repo_config.gate_commands, path, env)` from
  `src/ticket_engine/gate.py` (ticket 69; every command runs, none is skipped after
  a failure), with `env` = `env_vars(...)` merged with the repo's `[test_env]` table, stores
  the result, and passes `baseline_passed` into `RepoFacts`. When they match it reuses
  the stored result without running anything. Tests
  `test_baseline_runs_once_per_head_and_fingerprint`,
  `test_red_baseline_makes_the_repo_not_ready`,
  `test_new_head_reruns_a_red_baseline_and_clears_it_when_green`.
- [x] **Its output stays in the log.** A red baseline logs
  `logger.warning("baseline red for %s at %s:\n%s", repo, sha[:7], format_gate_report(result)[-4000:])`.
  Nothing from the output reaches GitHub. Test
  `test_baseline_output_never_reaches_a_github_request_body` (copy the approach of the existing
  agy-failure privacy test in `tests/test_box_worker.py`).
- [x] **A time limit.** `LocalWorkerConfig` gains
  `baseline_timeout_minutes: int = 30` (read by `load_local_config`). Each gate
  command runs with that timeout; a timeout counts as red. Add
  `baseline_timeout_minutes = 30` to the `toml` block in `docs/box-setup.md` so
  the existing config-example test in `tests/` still passes. Test
  `test_local_config_reads_baseline_timeout`.
- [x] **One alert per not-ready repo, closed when ready.** In `_write_status`, after
  updating the status body, for each repo in this tick's entries: if not ready,
  render `render_repo_not_ready_alert(repo, reason, owner, since)` and create it
  with label `engine:box-alert` unless `find_open_issue(engine_repo, "engine:box-alert", title)`
  already finds it; if ready and that issue is open, close it. `since` is when the
  box first saw the repo not ready this run. Tests
  `test_not_ready_repo_opens_one_alert_across_ticks` and
  `test_alert_closes_when_the_repo_becomes_ready`.
- [x] Existing tests unchanged. Every existing test passes with its assertions as they are (they use repo_list_fn=None, which skips readiness checks: keep it that way). No test is deleted, skipped or weakened. (no test: enforced by the integrity gate's existing checks)

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q

## Out of scope

- The rest of the runbook (ticket 67).
- Running baselines in parallel with agy.

## Comments

2026-12-03: Implemented per-repo baseline execution, caching, timeout config, and per-repo not-ready alert lifecycle.
- `src/ticket_engine/box_worker.py`: added `_check_baseline`, `_get_baseline`, and `_record_baseline` in `BoxLoop`, running `run_gate(repo_config.gate_commands, entry.path, env)` when `(HEAD, env fingerprint)` changes, logging red baseline output via `logger.warning`, passing `baseline_passed` into `RepoFacts`, and opening/closing `engine:box-alert` issues per not-ready repo in `_write_status`.
- `src/ticket_engine/local_config.py` & `docs/box-setup.md`: added `baseline_timeout_minutes: int = 30` to `LocalWorkerConfig`, `load_local_config`, and the example TOML block.
- `src/ticket_engine/repo_env.py`: added optional `timeout: int = 1800` to `default_command_runner`.
- `tests/test_box_worker.py`: added `test_baseline_runs_once_per_head_and_fingerprint`, `test_red_baseline_makes_the_repo_not_ready`, `test_new_head_reruns_a_red_baseline_and_clears_it_when_green`, `test_baseline_output_never_reaches_a_github_request_body`, `test_local_config_reads_baseline_timeout`, `test_not_ready_repo_opens_one_alert_across_ticks`, and `test_alert_closes_when_the_repo_becomes_ready`.

## Escalation — 2026-12-03
Repo: ilegault/ticket-engine   Ticket: 62 The box runs each repo's baseline, and raises one alert per not-ready repo   Branch: ticket/add-repo-62-box-runs-the-baseline-and-raises-alerts
Goal: Run each repo's `gate_commands` as a baseline on `HEAD` inside its repo environment, cache the result in `box_readiness.json`, and manage one `engine:box-alert` issue per not-ready repo.
Attempt 1: Implemented all 5 acceptance criteria and 7 named tests; `ruff check .`, `check_tests_first.py`, and all 236 selected tests pass; `integrity_runner --local` passed Check 7 (all 7 new tests failed on base code) but failed Check 9 because `origin/master`'s base copy of ticket 62 backticks `test_env`, `test_agy_failure_text_never_reaches_a_github_request_body`, and `test_config_example_is_real` inside acceptance criteria.
Failing output (exact, trimmed to the relevant lines):
```
- Check 7 pass: All 7 new test(s) failed on base code (runtime 20.62s)
- Check 9 fail: criterion "**The baseline runs when the default branch or environment c" names `test_env`, which is not in the PR's tests
- Check 9 fail: `test_agy_failure_text_never_reaches_a_github_request_body` (criterion "**Its output stays in the log.** A red baseline logs `logger") did not fail on the base code, so it does not prove the criterion
- Check 9 fail: `test_config_example_is_real` (criterion "**A time limit.** `LocalWorkerConfig` gains `baseline_timeou") did not fail on the base code, so it does not prove the criterion
```
Decision needed: Update `origin/master`'s copy of `.scratch/add-repo/issues/62-box-runs-the-baseline-and-raises-alerts.md` so `test_env`, `test_agy_failure_text_never_reaches_a_github_request_body`, and `test_config_example_is_real` are not matched as new named tests by Check 9 (or exempt them), then re-run CI on the draft PR.

2026-12-04: Escalation resolved by finishing on this branch. The block was the
ticket's wording, not the code: the base copy backticked `[test_env]` and two
existing tests named only as references, so Check 9 read them as new proof tests.
The base copy was reworded on a tickets branch (wording only; the seven named
tests are unchanged) and this copy matches it. Two fixes in the code:
- `BoxLoop._check_baseline` now always passes `timeout` to the command runner;
  it previously did so only for the real runner, so no test proved the time
  limit. The test fakes take `timeout` as a required argument. New tests
  `test_baseline_commands_run_with_the_configured_timeout` and
  `test_baseline_command_that_times_out_is_red`.
- A failed `git rev-parse HEAD` now logs a warning that the baseline was not run,
  instead of passing silently. New test
  `test_unreadable_head_skips_the_baseline_and_says_so`.
