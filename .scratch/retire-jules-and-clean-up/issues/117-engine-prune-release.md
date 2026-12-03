# 117: `engine-prune --release <effort>/<NN>` releases an unresolved ticket on purpose

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 116

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0016 rule 4; ADR 0002

**Read first:** `src/ticket_engine/prune.py`, `src/ticket_engine/prune_command.py` (tickets 114–116); `src/ticket_engine/github.py` (`close_issue`, `convert_pr_to_draft` for PR endpoints).

## What to build

The developer's (or the escalation skill's) deliberate way to free an unresolved ticket
so it can be claimed again. Nothing else ever releases a claim.

Core (`prune.py`): `plan_release(world, effort: str, number: int) -> PrunePlan`.

- If the ticket exists and is resolved: no actions; one `Kept` with reason
  `already resolved; run engine-prune` .
- Otherwise (unresolved, or an orphan with no ticket on the default branch), in this
  order: `ClosePull(number, ticket, comment)` for each open pull whose head belongs to it;
  `CloseIssue` for its open escalation issue(s); `DeleteRemoteBranch` for its claim and
  each of its ticket branches; then its worktree and local branch, removed only if clean
  and pushed, else kept with the usual reason. Both comments read:
  `Released by the developer with engine-prune --release: the claim and ticket branch were deleted so the ticket can be claimed again.`
- New action `ClosePull(number: int, ticket: str, comment: str)`; renders as
  `close PR #<n> (<ticket>)`.

Command: `--release <effort>/<NN>` (regex `^[\w.-]+/\d+$`; anything else prints
`--release takes <effort>/<NN>, e.g. add-repo/61` and exits 2). Dry run unless
`--apply`. New `GitHubClient.close_pull(repo, number)` (`PATCH /repos/{repo}/pulls/{n}`
with `state: closed`); the comment goes through `comment_on_issue` (PRs are issues).
A PR is closed before its head branch is deleted.

## Acceptance criteria

- [x] Test `test_release_of_an_escalated_ticket_closes_and_deletes_in_order` in `tests/test_prune.py`: an unresolved ticket with a draft pull, an escalation issue, a claim and a ticket branch plans `ClosePull`, `CloseIssue`, then `DeleteRemoteBranch` for the ticket branch and for the claim, each comment exactly as stated.
- [x] Test `test_release_of_a_resolved_ticket_does_nothing` in `tests/test_prune.py`: no actions; the kept reason is `already resolved; run engine-prune`.
- [x] Test `test_release_removes_an_orphan_claim` in `tests/test_prune.py`: a claim with no ticket on the default branch is deleted by its release.
- [x] Test `test_release_flag_is_validated_and_dry_run_by_default` in `tests/test_prune_command.py`: `--release 61` exits 2 with the stated message; `--release add-repo/61` without `--apply` makes no write call; with `--apply` the fake GitHub client sees `comment_on_issue` and `close_pull` before `delete_branch` for the same pull's head.
- [x] Test `test_github_client_closes_a_pull` in `tests/test_github_adapter.py`: `close_pull` sends `PATCH` to `/repos/<repo>/pulls/<n>` with `{"state": "closed"}`.

## Out of scope

- Changing the ticket's own `Status:` on the default branch: re-planning goes through a tickets branch.
- The escalation skill (Claude-only, proposed to the developer separately).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_prune.py tests/test_prune_command.py tests/test_github_adapter.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

2026-12-03: Implemented `engine-prune --release <effort>/<NN>` across `prune.py` (`ClosePull`, `plan_release`, `render_prune_plan`), `prune_command.py` (`--release` validation, dry-run/apply wiring, `ClosePull` execution), and `github.py` (`GitHubClient.close_pull`). Verified all five acceptance-criteria tests (`test_release_of_an_escalated_ticket_closes_and_deletes_in_order`, `test_release_of_a_resolved_ticket_does_nothing`, `test_release_removes_an_orphan_claim`, `test_release_flag_is_validated_and_dry_run_by_default`, `test_github_client_closes_a_pull`) failed before implementation and pass after, with `ruff check .`, `scripts/check_tests_first.py`, and the touched pytest files all green.
