# 115: `engine-prune` prunes a repo's GitHub side, as a dry run unless told to apply

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 114

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0016 rules 2 and 3; ADR 0002; AGENTS.md §5 (adapters are injectable, never swallow an exception)

**Read first:** `src/ticket_engine/prune.py` (ticket 114); `src/ticket_engine/github.py` (`list_claim_branches`, `list_open_pr_head_refs`, `delete_branch`, `close_issue`, `list_open_issues`, `_request`); `src/ticket_engine/local_worker.py` (`GitRunner`, `_default_git_runner`); `src/ticket_engine/add_repo.py` (`main` and its injected `gh` runner, prior art for a CLI with injected runners); `tests/test_github_adapter.py`.

## What to build

A new adapter module `src/ticket_engine/prune_command.py` and console script
`engine-prune = "ticket_engine.prune_command:main"` in `pyproject.toml`.

`engine-prune [PATH] [--apply] [--remote-only] [--token TOKEN]` (PATH defaults to `.`):

1. `git fetch --prune origin` in PATH. Owner/repo from `git remote get-url origin`
   (https or ssh form). Default branch from `load_repo_config(PATH).default_branch`.
2. Tickets are read from `origin/<default>`, never from the checkout: list
   `.scratch/*/issues/*.md` with `git ls-tree -r --name-only origin/<default> -- .scratch`
   and parse each file's `git show origin/<default>:<path>` text with the real parser.
3. GitHub reads through `GitHubClient`: `list_claim_branches`, and three new client
   methods beside the existing ones: `list_branches(repo, prefix) -> list[str]` (the
   matching-refs endpoint `list_claim_branches` already uses, for `ticket/`),
   `list_open_pulls(repo) -> list[tuple[int, str]]` (number and head ref), and
   `comment_on_issue(repo, number, body)`. Open escalation issues come from
   `list_open_issues(repo, "escalation")`.
4. Build `prune.PruneWorld`, call `prune.plan_prune`, print `prune.render_prune_plan`.
5. Only with `--apply`: carry out each action (`delete_branch`; `comment_on_issue` then
   `close_issue`) through `apply_plan(plan, repo, github) -> list[str]`, a public function
   ticket 120 reuses. A failed action is logged with its target and kept going; the
   final output adds `failed: <action> (<error class or HTTP code>)` lines and the exit
   code is 1. Never print a response body or token.
6. Token: `--token`, else `GITHUB_TOKEN`, else `PIPELINE_TOKEN`, else the stdout of
   `gh auth token`. If none yields a token, print
   `engine-prune needs a GitHub token: pass --token, set GITHUB_TOKEN or PIPELINE_TOKEN, or log in with gh`
   to stderr and exit 2. Never fall back to a local-only run.

`--remote-only` changes nothing yet (ticket 116 adds the local side it skips); accept it.

`main(argv=None, *, github_client=None, git_runner=None, token_fn=None)`: the git runner
has the shape of `local_worker.GitRunner`; tests pass fakes for git, GitHub and
`gh auth token`. The prune core is real.

## Acceptance criteria

- [x] Test `test_prune_without_apply_changes_nothing` in `tests/test_prune_command.py`: with a fake world containing one resolved ticket, `main([path])` prints the dry-run text and the fake GitHub client receives no `delete_branch`, `comment_on_issue` or `close_issue` call; exit 0.
- [x] Test `test_prune_with_apply_makes_exactly_the_planned_calls` in `tests/test_prune_command.py`: the same world with `--apply` produces, in order, `comment_on_issue`, `close_issue`, then `delete_branch` for the ticket branch and the claim, and nothing else; exit 0.
- [x] Test `test_failed_prune_action_is_reported_and_the_rest_still_run` in `tests/test_prune_command.py`: the fake raises `HTTPError` 422 on the first `delete_branch`; the second still runs, the output has a `failed:` line naming the branch and `HTTP 422`, and the exit code is 1.
- [x] Test `test_prune_reads_tickets_from_the_default_branch_not_the_checkout` in `tests/test_prune_command.py`: the fake git runner answers `git show origin/master:<path>` with a done ticket while the working-tree file says `ready-for-agent`; the claim is planned for deletion.
- [x] Test `test_prune_token_falls_back_in_order_and_fails_loudly` in `tests/test_prune_command.py`: with only `PIPELINE_TOKEN` set it is used; with no env and `token_fn` returning `gho_x` that is used; with neither, stderr has the exact message and exit code 2.
- [x] Test `test_github_client_lists_branches_and_open_pulls_and_comments` in `tests/test_github_adapter.py`: with the client's request function faked as the existing tests there do, the three new methods call the expected endpoints and parse their results.

## Out of scope

- Worktrees and local branches (ticket 116), releases (117), the workflow (118), the box (120).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_prune_command.py tests/test_github_adapter.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

### 2026-12-03
- Added `src/ticket_engine/prune_command.py` with `apply_plan` and `main`, and registered `engine-prune = "ticket_engine.prune_command:main"` in `pyproject.toml`.
- Added `GitHubClient.list_branches`, `GitHubClient.list_open_pulls`, and `GitHubClient.comment_on_issue` in `src/ticket_engine/github.py`.
- Covered all six acceptance criteria in `tests/test_prune_command.py` (`test_prune_without_apply_changes_nothing`, `test_prune_with_apply_makes_exactly_the_planned_calls`, `test_failed_prune_action_is_reported_and_the_rest_still_run`, `test_prune_reads_tickets_from_the_default_branch_not_the_checkout`, `test_prune_token_falls_back_in_order_and_fails_loudly`) and `tests/test_github_adapter.py` (`test_github_client_lists_branches_and_open_pulls_and_comments`).
