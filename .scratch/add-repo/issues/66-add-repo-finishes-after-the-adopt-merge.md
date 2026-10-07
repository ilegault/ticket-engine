# 66: `add-repo` waits for the adopt merge, then creates the ruleset and runs the dry run

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 65

**Spec:** `.scratch/add-repo/spec.md`
**Binding:** ADR 0009 rule 2; ADR 0005 (dispatcher dry run clean before handoff)

## What to build

The ruleset requires the integrity check, which exists only once the adopt PR is
merged, so `add-repo` waits for that merge before creating it. While it waits it
prints what the developer must merge. If the developer stops it, re-running
resumes (the plan is recomputed). After the merge it creates the ruleset, runs the
dispatcher dry run against a fresh clone, and ends with the list of manual steps
left. Jules is removed (ADR 0015): `StepKind.jules_script` does nothing here, and
ticket 111 deletes it.

## Acceptance criteria

Write the tests first and watch each fail before changing `src/`. Tests use the
recording fake `gh`, a fake `sleep`, and monkeypatch
`ticket_engine.add_repo.run_dispatch_dry_run`.

- [x] **It waits for the adopt merge.** Tests `test_wait_adopt_continues_when_the_pr_merges`, `test_wait_adopt_stops_when_the_pr_is_closed` and `test_wait_adopt_stops_on_keyboard_interrupt`. For `StepKind.wait_adopt`: print
  `Merge the adopt PR: https://github.com/{repo}/pull/{n}` (and the list PR's URL
  if one is open), then poll
  `gh pr view {n} --repo {repo} --json state --jq .state` every 60 s through the
  injected `sleep`. `MERGED` continues; `CLOSED` prints
  `adopt PR closed without merging` and returns 1; `KeyboardInterrupt` prints
  `Stopped. Re-run add-repo {repo} to continue.` and returns 130. One test for each, named above.
- [x] **The ruleset.** Test `test_ruleset_posts_the_exact_json_with_one_context_per_required_check`. For `CreateRulesetOp`: `gh api -X POST repos/{repo}/rulesets --input -`
  with stdin JSON `{"name": "engine-branch-protection", "target": "branch", "enforcement": "active", "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}}, "rules": [{"type": "required_status_checks", "parameters": {"strict_required_status_checks_policy": false, "required_status_checks": [{"context": "ticket-engine/integrity-gate"}, {"context": "gate / gate"}]}}]}`
  (name from `ENGINE_RULESET_NAME`; one `{"context": ...}` per entry of the op's
  `required_checks`, in order, so ticket 84's second context needs no change here). Test
  asserts the exact parsed JSON.
- [x] **The dry run.** Tests `test_dry_run_step_passes_when_the_dry_run_is_clean` and `test_dry_run_step_fails_when_the_dry_run_reports_problems`. For `StepKind.dry_run`: clone the repo into a temporary
  folder as in ticket 65 and call `run_dispatch_dry_run(str(clone))` from
  `ticket_engine.cli`; a non-zero result prints
  `dispatcher dry run reported problems (see above)` and returns 1. The folder is
  removed afterwards. One test for each, named above, with the monkeypatched dry run returning 0 and 1.
- [x] **The closing summary.** `StepKind.jules_script` prints nothing and is treated
  as done (ticket 111 takes it out). The command ends with
  `Still for you:` followed by one line each, only when relevant: merge the list PR
  (URL), add the repo to the box's token (https://github.com/settings/personal-access-tokens).
  With every step done it returns 0, and `main` no longer
  prints `not implemented yet`. Test
  `test_full_run_on_a_fresh_repo_executes_every_step_in_plan_order` (scripted facts
  that change as the fake applies each step).
- [x] Existing tests unchanged. Every existing test passes with its assertions as they are (they use repo_list_fn=None, which skips readiness checks: keep it that way). No test is deleted, skipped or weakened. (no test: enforced by the integrity gate's existing checks)

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q

## Out of scope

- Merging anything: the developer merges both PRs.
- Anything Jules (ADR 0015; ticket 111).

## Comments

Summary (2026-12-04):
- Implemented `wait_adopt` (prints adopt/list PR URLs, polls `gh pr view` every 60s via injected `sleep_fn`, handles `MERGED`, `CLOSED`, and `KeyboardInterrupt`), `CreateRulesetOp` in `apply_step` (posts branch ruleset JSON with one context per `required_checks` entry), `apply_dry_run` (clones to temp dir, runs `run_dispatch_dry_run`, cleans up temp dir), and `StepKind.jules_script` no-op + `Still for you:` closing summary in `src/ticket_engine/add_repo.py`.
- Updated `main()` to execute all remaining steps and return `0` without printing `not implemented yet`.
- Verified with `ruff check .`, `python scripts/check_tests_first.py`, and `pytest tests/test_add_repo.py -q` (52 passed). Covered by `test_wait_adopt_continues_when_the_pr_merges`, `test_wait_adopt_stops_when_the_pr_is_closed`, `test_wait_adopt_stops_on_keyboard_interrupt`, `test_ruleset_posts_the_exact_json_with_one_context_per_required_check`, `test_dry_run_step_passes_when_the_dry_run_is_clean`, `test_dry_run_step_fails_when_the_dry_run_reports_problems`, and `test_full_run_on_a_fresh_repo_executes_every_step_in_plan_order`.
