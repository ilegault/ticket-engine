# 120: The box prunes each listed repo once a day

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 116, 62

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0016 rules 2 and 3; ADR 0015 rule 3; ADR 0007 (nothing raw in public); AGENTS.md §3

**Read first:** `src/ticket_engine/box_core.py` (module docstring, `BoxWorld`, `_next_step` rules 1–6); `src/ticket_engine/box_worker.py` (module docstring, the step dispatch around `_do_update_engine`, the existing ledgers `box_ledger.json` and `fix_attempts.json`, `_step_label`); `src/ticket_engine/prune_command.py` (tickets 115–116).

## What to build

The backstop to the cleanup workflow: the box prunes each repo it works, GitHub side
and its own clone, once every 24 hours. This is also how the box closes a resolved
ticket's escalation issue. Blocked by 62 only because both edit the box modules; take
`master` after it lands.

- `src/ticket_engine/box_core.py`: new step `PruneRepo(repo: str)`; `BoxWorld` gains
  `last_prune: dict[str, datetime.datetime]` (default empty). New rule right after
  rule 1b (`UpdateEngine`) and before rule 2 (quota wait): the first repo in
  `world.repos` order whose `last_prune` entry is missing or 24 hours old or older gets
  `PruneRepo`. So pruning still happens while the box waits on quota. Pure, like every
  other rule.
- `src/ticket_engine/box_worker.py`: `_do_prune(step)` builds the repo's `PruneWorld`
  from GitHub and from the repo's clone (`LocalRepoEntry.path`), using the same
  world-building code as `engine-prune` (make it the public function
  `prune_command.gather_prune_world(clone_path, repo, default_branch, github, git_runner,
  *, remote_only)` if tickets 115–116 left it private), then `prune_command.apply_plan`
  with apply. It logs `render_prune_plan(..., applied=True)` and any failures to the
  box's local log only; nothing about the prune goes to an issue or the status issue.
  It records the time in `prune_ledger.json` under `logs_dir`, keyed by repo, even when
  an action failed (failures are logged at ERROR); a missing or unreadable ledger only
  means every repo prunes again (same tolerance as the existing ledgers).
- The status step label for `PruneRepo` is `pruning <repo>`.

Tests: box core tests are pure `BoxWorld` snapshots; box worker tests use the existing
`make_loop`/`make_github` fakes and a fake git runner.

## Acceptance criteria

- [x] Test `test_prune_step_is_chosen_once_a_day_per_repo` in `tests/test_box_core.py`: two repos, one pruned 2 hours ago and one 25 hours ago → `PruneRepo` for the second; both pruned 2 hours ago → no `PruneRepo`.
- [x] Test `test_prune_step_runs_while_waiting_for_quota` in `tests/test_box_core.py`: `quota_retry_at` in the future and a repo due for pruning → `PruneRepo`, not `Wait`.
- [x] Test `test_box_prune_deletes_a_resolved_claim_and_closes_its_escalation_issue` in `tests/test_box_worker.py`: a resolved ticket with a claim and an open escalation issue → the fake GitHub client sees `comment_on_issue`, `close_issue` and `delete_branch` for the claim; no `create_issue` or `update_issue_body` call carries prune text.
- [x] Test `test_box_prune_time_survives_a_restart` in `tests/test_box_worker.py`: a second loop built on the same `logs_dir` does not prune the same repo again within 24 hours.
- [x] Test `test_box_prune_never_touches_an_escalated_ticket` in `tests/test_box_worker.py`: a ticket with an open escalation issue keeps its claim, branch and issue.

## Out of scope

- The circuit breaker (ticket 121) and the stale-claims list (ticket 122).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_box_core.py tests/test_box_worker.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

Summary (2026-12-04):
- Added `PruneRepo(repo: str)`, `BoxWorld.last_prune`, and rule 1c (once every 24 hours per repo, after `UpdateEngine` and before quota `Wait`) in `src/ticket_engine/box_core.py` (covered by `test_prune_step_is_chosen_once_a_day_per_repo` and `test_prune_step_runs_while_waiting_for_quota`).
- Extracted `gather_prune_world(...)` in `src/ticket_engine/prune_command.py`, added `pruning <owner>/<repo>` to `box_status._STEP_RE`, and wired `BoxLoop._do_prune` and `prune_ledger.json` in `src/ticket_engine/box_worker.py` (covered by `test_box_prune_deletes_a_resolved_claim_and_closes_its_escalation_issue`, `test_box_prune_time_survives_a_restart`, and `test_box_prune_never_touches_an_escalated_ticket`).
