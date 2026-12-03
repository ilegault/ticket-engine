# 116: `engine-prune` cleans a resolved ticket's worktree and local branch, never unpushed work

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 115

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0016 rules 1 and 3

**Read first:** `src/ticket_engine/prune.py` and `src/ticket_engine/prune_command.py` (tickets 114 and 115); `src/ticket_engine/local_worker.py` (`_create_worktree`, `_cleanup_worktree`: how the box already checks a worktree is clean and pushed before removing it).

## What to build

Clones collect dead worktrees and local `ticket/*` branches (the developer's clone has
dozens; so does the box's). Extend the core and the command to remove a resolved
ticket's local leftovers, and only when nothing would be lost.

Core (`src/ticket_engine/prune.py`, still pure):

- New data: `Worktree(path: str, branch: str, clean: bool, pushed: bool, missing: bool)`,
  `LocalBranch(name: str, pushed: bool)`. `PruneWorld` gains
  `worktrees: tuple[Worktree, ...] = ()` and `local_branches: tuple[LocalBranch, ...] = ()`.
- New actions: `RemoveWorktree(path, branch, ticket)`, `DeleteLocalBranch(name, ticket)`,
  `ForgetMissingWorktrees()` (one action for all registrations whose folder is gone).
- A worktree on `ticket/<effort>-<NN>-...` of a resolved ticket is removed only when
  `clean` and `pushed`; otherwise kept with `uncommitted changes` or `unpushed commits`.
  A local `ticket/*` branch of a resolved ticket that no worktree has checked out is
  deleted only when `pushed`. Branches and worktrees of unresolved or unmatched tickets
  are kept with the same reasons as remote ones. The main checkout is never a candidate.
- `render_prune_plan` adds a `Local:` section after `Remote:` (`remove worktree <path>
  (<ticket>)`, `delete local branch <name> (<ticket>)`, `forget missing worktrees`).

Command (`prune_command.py`): unless `--remote-only`, read `git worktree list --porcelain`
(location-agnostic: worktrees may be inside or outside the repo folder), `git -C <wt>
status --porcelain` (empty = clean), `git rev-list --count <branch> --not --remotes`
(`0` = pushed, after the fetch) and `git for-each-ref --format=%(refname:short)
refs/heads/ticket/`. Apply with `git worktree remove <path>` (**never `--force`**), then
`git branch -D <name>` (safe: `pushed` was checked), and `git worktree prune` for
`ForgetMissingWorktrees`. `apply_plan` gains the git runner and clone path as arguments.

Tests: core tests are pure; command tests use the fake git runner.

## Acceptance criteria

- [x] Test `test_resolved_tickets_clean_pushed_worktree_and_branch_are_removed` in `tests/test_prune.py`: the plan holds `RemoveWorktree` then `DeleteLocalBranch` for it.
- [x] Test `test_dirty_or_unpushed_worktree_is_kept_with_its_reason` in `tests/test_prune.py`: a resolved ticket's dirty worktree is kept `uncommitted changes`; a clean one with unpushed commits is kept `unpushed commits`; neither branch is deleted.
- [x] Test `test_main_checkout_and_unresolved_worktrees_are_never_planned` in `tests/test_prune.py`: the main checkout (on `master`) and a worktree of a `ready-for-agent` ticket produce no action.
- [x] Test `test_prune_apply_never_forces_a_worktree_removal` in `tests/test_prune_command.py`: with `--apply`, the fake git runner's recorded calls are, in order: the `worktree` removal of the path with no `--force` argument, then `branch -D <name>`, then `worktree prune` when a missing worktree exists.
- [x] Test `test_remote_only_never_runs_a_local_git_change` in `tests/test_prune_command.py`: with `--remote-only --apply`, the fake git runner sees no `worktree` or `branch -D` command.

## Out of scope

- Releasing an unresolved ticket (ticket 117).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_prune.py tests/test_prune_command.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

2026-12-03: Extended `src/ticket_engine/prune.py` with `Worktree`, `LocalBranch`, `RemoveWorktree`, `DeleteLocalBranch`, `ForgetMissingWorktrees`, local planning in `plan_prune`, and the `Local:` section in `render_prune_plan`. Extended `src/ticket_engine/prune_command.py` to read `git worktree list --porcelain`, `git -C <wt> status --porcelain`, `git rev-list --count <branch> --not --remotes`, and `git for-each-ref refs/heads/ticket/` (skipped under `--remote-only`), and updated `apply_plan` to run `git worktree remove` (never `--force`), `git branch -D`, and `git worktree prune`. Covered by the five named tests in `tests/test_prune.py` and `tests/test_prune_command.py`.
