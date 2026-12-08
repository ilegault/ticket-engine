# 119: Bootstrap writes the cleanup caller, and `add-repo` turns on head-branch deletion

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 111

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0016 rule 2; ADR 0009; ADR 0005

**Read first:** `src/ticket_engine/bootstrap.py` (`caller_integrity_workflow` and how `adopt`/`new` write it; `EnableAutoMergeOp`, `GitHubSetupInput`, `github_setup`); `src/ticket_engine/add_repo.py` (`RepoFacts`, `gather_facts`, the `allow_auto_merge=true` apply step, `--check` output); ticket 118's caller YAML.

## What to build

Every future repo gets the cleanup caller and GitHub's "automatically delete head
branches" setting without the developer remembering.

`src/ticket_engine/bootstrap.py`:
- `caller_cleanup_workflow(engine_version: str) -> str` returns the caller YAML given in
  ticket 118, with `@{engine_version}` in place of `@v1`.
- `new` writes `.github/workflows/cleanup.yml`; `adopt` writes it when absent and leaves
  an existing one alone, the way `caller_integrity_workflow` is handled.
- `GitHubSetupInput` gains `delete_branch_on_merge: bool`; `github_setup` plans a new
  `EnableDeleteBranchOnMergeOp` when it is false, next to `EnableAutoMergeOp`.

`src/ticket_engine/add_repo.py`:
- `RepoFacts` gains `delete_branch_on_merge`, read from the same `repos/{repo}` call
  that reads `allow_auto_merge`; `gather_facts` stays read-only.
- Applying `EnableDeleteBranchOnMergeOp` runs
  `gh api -X PATCH repos/{repo} -F delete_branch_on_merge=true`, copying the
  `allow_auto_merge=true` step.
- `--check` prints `automatically delete head branches is off: add-repo will turn it on`
  when false, and `cleanup workflow missing: the adopt PR adds .github/workflows/cleanup.yml`
  when the repo's default branch has no `.github/workflows/cleanup.yml`.

Tests use the recording fake `gh` and fixture-repo copies; adopt runs twice to prove the
second run changes nothing.

## Acceptance criteria

- [x] Test `test_adopt_writes_the_cleanup_caller_once` in `tests/test_bootstrap_adopt.py`: adopt writes `.github/workflows/cleanup.yml` containing `uses: ilegault/ticket-engine/.github/workflows/cleanup.yml@<version>` and `github.event.pull_request.merged == true`; a second run writes nothing.
- [x] Test `test_new_repo_gets_the_cleanup_caller` in `tests/test_bootstrap_new.py`: `new` writes `.github/workflows/cleanup.yml` with the same `uses:` line and merged-PR condition.
- [x] Test `test_github_setup_turns_on_delete_branch_on_merge_only_when_off` in `tests/test_bootstrap_github.py`: false plans one `EnableDeleteBranchOnMergeOp`; true plans none.
- [x] Test `test_add_repo_applies_delete_branch_on_merge` in `tests/test_add_repo.py`: the recording fake `gh` sees `api -X PATCH repos/owner/repo -F delete_branch_on_merge=true`.
- [x] Test `test_add_repo_check_warns_about_cleanup_and_head_branch_deletion` in `tests/test_add_repo.py`: both warning lines, verbatim, when both are missing; neither when both are present.

## Out of scope

- The reusable workflow itself (ticket 118). Existing repos (ticket 123).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_bootstrap_adopt.py tests/test_bootstrap_new.py tests/test_bootstrap_github.py tests/test_add_repo.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

2026-12-08: Added `caller_cleanup_workflow` to `src/ticket_engine/bootstrap.py` and wired it into `adopt`, `run_adopt`, and `new` so `.github/workflows/cleanup.yml` is written when absent. Added `EnableDeleteBranchOnMergeOp` and `GitHubSetupInput.delete_branch_on_merge` in `bootstrap.py`, and wired `RepoFacts.delete_branch_on_merge`, `gather_facts`, `plan_add_repo`, `apply_step`, and `--check` warnings in `src/ticket_engine/add_repo.py`. Covered by `test_adopt_writes_the_cleanup_caller_once`, `test_new_repo_gets_the_cleanup_caller`, `test_github_setup_turns_on_delete_branch_on_merge_only_when_off`, `test_add_repo_applies_delete_branch_on_merge`, and `test_add_repo_check_warns_about_cleanup_and_head_branch_deletion` (`ruff check .`, `check_tests_first.py`, and 169 tests across the 5 touched test files green).
