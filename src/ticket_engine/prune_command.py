"""CLI adapter for `engine-prune`: prune a repository's GitHub leftovers.

WHY THIS EXISTS
---------------
ADR 0016 separates the pure prune decision (`ticket_engine.prune`) from all
git, GitHub, and environment I/O. This module gathers the default-branch
tickets via `git` (never from the working-tree checkout), fetches GitHub state
through `GitHubClient`, prints the pure dry-run plan, and applies actions only
when `--apply` is passed. `gather_prune_world` and `apply_plan` are public so
the box worker (ticket 120) can reuse them without duplicating world-building,
error handling, or ADR 0002 log redaction.
"""
from __future__ import annotations

import argparse
import logging
import os
import pathlib
import re
import subprocess
import sys
import urllib.error
from collections.abc import Callable
from typing import Any

from ticket_engine.config import load_repo_config
from ticket_engine.github import GitHubClient
from ticket_engine.local_worker import GitRunner, _default_git_runner
from ticket_engine.parser import Ticket, TicketParser
from ticket_engine.prune import (
    CloseIssue,
    ClosePull,
    DeleteLocalBranch,
    DeleteRemoteBranch,
    EscalationIssue,
    ForgetMissingWorktrees,
    LocalBranch,
    OpenPull,
    PruneAction,
    PrunePlan,
    PruneWorld,
    RemoveWorktree,
    Worktree,
    plan_prune,
    plan_release,
    render_prune_plan,
)

logger = logging.getLogger(__name__)

_MISSING_TOKEN_MSG = (
    "engine-prune needs a GitHub token: pass --token, "
    "set GITHUB_TOKEN or PIPELINE_TOKEN, or log in with gh"
)
_REMOTE_RE = re.compile(
    r"^(?:https?://[^/]+/|ssh://[^/]+/|git@[^:]+:)([^/]+/[^/]+?)(?:\.git)?/?$"
)
_RELEASE_RE = re.compile(r"^[\w.-]+/\d+$")
_INVALID_RELEASE_MSG = "--release takes <effort>/<NN>, e.g. add-repo/61"


def _default_token_fn() -> str:
    """Return the token from `gh auth token`, or `""` if unavailable."""
    try:
        result = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def _resolve_token(
    cli_token: str | None,
    token_fn: Callable[[], str] | None,
) -> str | None:
    """Resolve a GitHub token in order: `--token`, `GITHUB_TOKEN`, `PIPELINE_TOKEN`, `gh`."""
    candidates = [
        (cli_token or "").strip(),
        os.environ.get("GITHUB_TOKEN", "").strip(),
        os.environ.get("PIPELINE_TOKEN", "").strip(),
    ]
    for token in candidates:
        if token:
            return token
    fn = token_fn if token_fn is not None else _default_token_fn
    gh_token = fn().strip()
    return gh_token or None


def _parse_owner_repo(remote_url: str) -> str:
    """Extract `owner/repo` from an https or ssh git remote URL."""
    match = _REMOTE_RE.match(remote_url.strip())
    if not match:
        msg = f"Could not parse owner/repo from origin remote URL: {remote_url.strip()}"
        raise ValueError(msg)
    return match.group(1)


def _run_git(
    git: GitRunner,
    args: list[str],
    cwd: str,
) -> str:
    """Run a git command and raise RuntimeError on non-zero exit."""
    rc, output = git(args, cwd, None, None)
    if rc != 0:
        msg = f"{' '.join(args)} failed (exit {rc})"
        raise RuntimeError(msg)
    return output


def _read_default_branch_tickets(
    repo_path: str,
    default_branch: str,
    git: GitRunner,
) -> tuple[Ticket, ...]:
    """Read and parse `.scratch/*/issues/*.md` from `origin/<default_branch>`."""
    ref = f"origin/{default_branch}"
    tree_out = _run_git(
        git,
        ["git", "ls-tree", "-r", "--name-only", ref, "--", ".scratch"],
        repo_path,
    )
    parser = TicketParser()
    tickets: list[Ticket] = []
    for raw_line in tree_out.splitlines():
        rel_path = raw_line.strip()
        if not rel_path:
            continue
        parts = pathlib.PurePosixPath(rel_path).parts
        if (
            len(parts) == 4
            and parts[0] == ".scratch"
            and parts[2] == "issues"
            and rel_path.endswith(".md")
        ):
            content = _run_git(git, ["git", "show", f"{ref}:{rel_path}"], repo_path)
            tickets.append(
                parser.parse_text(
                    content,
                    filename=parts[3],
                    path=pathlib.Path(rel_path),
                )
            )
    return tuple(tickets)


def _is_branch_pushed(
    git: GitRunner,
    repo_path: str,
    branch: str,
    cache: dict[str, bool],
) -> bool:
    """Return True iff every commit on `branch` is reachable from a remote ref."""
    if branch in cache:
        return cache[branch]
    rc, output = git(
        ["git", "rev-list", "--count", branch, "--not", "--remotes"],
        repo_path,
        None,
        None,
    )
    pushed = rc == 0 and output.strip() == "0"
    cache[branch] = pushed
    return pushed


def _read_local_worktrees(
    git: GitRunner,
    repo_path: str,
    pushed_cache: dict[str, bool],
) -> tuple[Worktree, ...]:
    """Read non-main git worktrees from `git worktree list --porcelain`."""
    out = _run_git(git, ["git", "worktree", "list", "--porcelain"], repo_path)
    if not out.strip():
        return ()

    stanzas = [s for s in out.strip().split("\n\n") if s.strip()]
    worktrees: list[Worktree] = []
    # First stanza is always the main checkout; never a candidate.
    for stanza in stanzas[1:]:
        wt_path = ""
        branch = ""
        missing = False
        for line in stanza.splitlines():
            if line.startswith("worktree "):
                wt_path = line[len("worktree ") :].strip()
            elif line.startswith("branch "):
                ref = line[len("branch ") :].strip()
                if ref.startswith("refs/heads/"):
                    branch = ref[len("refs/heads/") :]
            elif line.startswith("prunable"):
                missing = True
        if not wt_path:
            continue
        if missing:
            worktrees.append(
                Worktree(
                    path=wt_path,
                    branch=branch,
                    clean=False,
                    pushed=False,
                    missing=True,
                )
            )
            continue
        if not branch.startswith("ticket/"):
            continue
        rc_st, out_st = git(
            ["git", "-C", wt_path, "status", "--porcelain"],
            wt_path,
            None,
            None,
        )
        clean = rc_st == 0 and not out_st.strip()
        pushed = _is_branch_pushed(git, repo_path, branch, pushed_cache)
        worktrees.append(
            Worktree(
                path=wt_path,
                branch=branch,
                clean=clean,
                pushed=pushed,
                missing=False,
            )
        )
    return tuple(worktrees)


def _read_local_branches(
    git: GitRunner,
    repo_path: str,
    pushed_cache: dict[str, bool],
) -> tuple[LocalBranch, ...]:
    """Read local `ticket/*` branches and whether each is fully pushed."""
    out = _run_git(
        git,
        ["git", "for-each-ref", "--format=%(refname:short)", "refs/heads/ticket/"],
        repo_path,
    )
    branches: list[LocalBranch] = []
    for raw_line in out.splitlines():
        name = raw_line.strip()
        if not name:
            continue
        pushed = _is_branch_pushed(git, repo_path, name, pushed_cache)
        branches.append(LocalBranch(name=name, pushed=pushed))
    return tuple(branches)


def _action_label(action: PruneAction) -> str:
    if isinstance(action, ClosePull):
        return f"close PR #{action.number}"
    if isinstance(action, CloseIssue):
        return f"close issue #{action.number}"
    if isinstance(action, DeleteRemoteBranch):
        return f"delete branch {action.branch}"
    if isinstance(action, RemoveWorktree):
        return f"remove worktree {action.path}"
    if isinstance(action, DeleteLocalBranch):
        return f"delete local branch {action.name}"
    return "forget missing worktrees"


def apply_plan(
    plan: PrunePlan,
    repo: str,
    github: Any,
    git_runner: GitRunner | None = None,
    repo_path: str = ".",
) -> list[str]:
    """Execute a `PrunePlan` against GitHub and local git, continuing past failures.

    Returns a list of `failed: <action> (<error class or HTTP code>)` lines.
    Never logs or returns response bodies or tokens (ADR 0002).
    """
    git: GitRunner = git_runner if git_runner is not None else _default_git_runner
    failures: list[str] = []
    for action in plan.actions:
        label = _action_label(action)
        try:
            if isinstance(action, ClosePull):
                github.comment_on_issue(repo, action.number, action.comment)
                github.close_pull(repo, action.number)
            elif isinstance(action, CloseIssue):
                github.comment_on_issue(repo, action.number, action.comment)
                github.close_issue(repo, action.number)
            elif isinstance(action, DeleteRemoteBranch):
                github.delete_branch(repo, action.branch)
            elif isinstance(action, RemoveWorktree):
                _run_git(git, ["git", "worktree", "remove", action.path], repo_path)
            elif isinstance(action, DeleteLocalBranch):
                _run_git(git, ["git", "branch", "-D", action.name], repo_path)
            elif isinstance(action, ForgetMissingWorktrees):
                _run_git(git, ["git", "worktree", "prune"], repo_path)
        except urllib.error.HTTPError as exc:
            detail = f"HTTP {exc.code}"
            logger.warning("Prune action failed (%s on %s): %s", label, repo, detail)
            failures.append(f"failed: {label} ({detail})")
        except (urllib.error.URLError, OSError, ValueError, RuntimeError) as exc:
            detail = type(exc).__name__
            logger.warning("Prune action failed (%s on %s): %s", label, repo, detail)
            failures.append(f"failed: {label} ({detail})")
    return failures


def gather_prune_world(
    clone_path: str,
    repo: str,
    default_branch: str,
    github: Any,
    git_runner: GitRunner | None = None,
    *,
    remote_only: bool = False,
) -> PruneWorld:
    """Build a `PruneWorld` snapshot from `origin/<default_branch>`, GitHub, and local git."""
    git: GitRunner = git_runner if git_runner is not None else _default_git_runner
    _run_git(git, ["git", "fetch", "--prune", "origin"], clone_path)
    tickets = _read_default_branch_tickets(clone_path, default_branch, git)

    claim_branches = tuple(github.list_claim_branches(repo))
    ticket_branches = tuple(github.list_branches(repo, "ticket/"))
    open_pulls = tuple(
        OpenPull(number=num, head=head) for num, head in github.list_open_pulls(repo)
    )
    escalation_issues = tuple(
        EscalationIssue(number=int(item["number"]), title=str(item.get("title", "")))
        for item in github.list_open_issues(repo, "escalation")
        if isinstance(item, dict) and "number" in item
    )

    worktrees: tuple[Worktree, ...] = ()
    local_branches: tuple[LocalBranch, ...] = ()
    if not remote_only:
        pushed_cache: dict[str, bool] = {}
        worktrees = _read_local_worktrees(git, clone_path, pushed_cache)
        local_branches = _read_local_branches(git, clone_path, pushed_cache)

    return PruneWorld(
        tickets=tickets,
        claim_branches=claim_branches,
        ticket_branches=ticket_branches,
        open_pulls=open_pulls,
        escalation_issues=escalation_issues,
        worktrees=worktrees,
        local_branches=local_branches,
    )


def main(
    argv: list[str] | None = None,
    *,
    github_client: Any = None,
    git_runner: GitRunner | None = None,
    token_fn: Callable[[], str] | None = None,
) -> int:
    """CLI entry point for `engine-prune`."""
    parser = argparse.ArgumentParser(
        prog="engine-prune",
        description="Prune resolved tickets' GitHub leftovers (dry run unless --apply).",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Path to the git clone (default: .)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply the prune plan (default: dry run only)",
    )
    parser.add_argument(
        "--remote-only",
        action="store_true",
        help="Prune only remote GitHub state",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="GitHub token (defaults to GITHUB_TOKEN, PIPELINE_TOKEN, or gh auth token)",
    )
    parser.add_argument(
        "--release",
        default=None,
        help="Release one unresolved ticket (<effort>/<NN>) so it can be claimed again",
    )
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    release_target: tuple[str, int] | None = None
    if args.release is not None:
        if not _RELEASE_RE.match(args.release):
            print(_INVALID_RELEASE_MSG, file=sys.stderr)
            return 2
        effort_part, num_part = args.release.split("/", 1)
        release_target = (effort_part, int(num_part))

    if github_client is not None:
        client = github_client
    else:
        token = _resolve_token(args.token, token_fn)
        if not token:
            print(_MISSING_TOKEN_MSG, file=sys.stderr)
            return 2
        client = GitHubClient(token=token)

    git: GitRunner = git_runner if git_runner is not None else _default_git_runner
    repo_path = str(pathlib.Path(args.path))

    remote_url = _run_git(git, ["git", "remote", "get-url", "origin"], repo_path)
    repo = _parse_owner_repo(remote_url)
    default_branch = load_repo_config(repo_path).default_branch
    world = gather_prune_world(
        repo_path,
        repo,
        default_branch,
        client,
        git,
        remote_only=args.remote_only,
    )
    plan = (
        plan_release(world, release_target[0], release_target[1])
        if release_target is not None
        else plan_prune(world)
    )
    print(render_prune_plan(plan, applied=args.apply), end="")

    if not args.apply:
        return 0

    failures = apply_plan(plan, repo, client, git_runner=git, repo_path=repo_path)
    for line in failures:
        print(line)
    return 1 if failures else 0
