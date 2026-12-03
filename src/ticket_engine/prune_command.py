"""CLI adapter for `engine-prune`: prune a repository's GitHub leftovers.

WHY THIS EXISTS
---------------
ADR 0016 separates the pure prune decision (`ticket_engine.prune`) from all
git, GitHub, and environment I/O. This module gathers the default-branch
tickets via `git` (never from the working-tree checkout), fetches GitHub state
through `GitHubClient`, prints the pure dry-run plan, and applies actions only
when `--apply` is passed. `apply_plan` is public so the box worker (ticket 120)
can reuse it without duplicating error handling or ADR 0002 log redaction.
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
    DeleteRemoteBranch,
    EscalationIssue,
    OpenPull,
    PrunePlan,
    PruneWorld,
    plan_prune,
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


def _action_label(action: CloseIssue | DeleteRemoteBranch) -> str:
    if isinstance(action, CloseIssue):
        return f"close issue #{action.number}"
    return f"delete branch {action.branch}"


def apply_plan(plan: PrunePlan, repo: str, github: Any) -> list[str]:
    """Execute a `PrunePlan` against GitHub, continuing past individual failures.

    Returns a list of `failed: <action> (<error class or HTTP code>)` lines.
    Never logs or returns response bodies or tokens (ADR 0002).
    """
    failures: list[str] = []
    for action in plan.actions:
        label = _action_label(action)
        try:
            if isinstance(action, CloseIssue):
                github.comment_on_issue(repo, action.number, action.comment)
                github.close_issue(repo, action.number)
            elif isinstance(action, DeleteRemoteBranch):
                github.delete_branch(repo, action.branch)
        except urllib.error.HTTPError as exc:
            detail = f"HTTP {exc.code}"
            logger.warning("Prune action failed (%s on %s): %s", label, repo, detail)
            failures.append(f"failed: {label} ({detail})")
        except (urllib.error.URLError, OSError, ValueError, RuntimeError) as exc:
            detail = type(exc).__name__
            logger.warning("Prune action failed (%s on %s): %s", label, repo, detail)
            failures.append(f"failed: {label} ({detail})")
    return failures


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
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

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

    _run_git(git, ["git", "fetch", "--prune", "origin"], repo_path)
    remote_url = _run_git(git, ["git", "remote", "get-url", "origin"], repo_path)
    repo = _parse_owner_repo(remote_url)
    default_branch = load_repo_config(repo_path).default_branch
    tickets = _read_default_branch_tickets(repo_path, default_branch, git)

    claim_branches = tuple(client.list_claim_branches(repo))
    ticket_branches = tuple(client.list_branches(repo, "ticket/"))
    open_pulls = tuple(
        OpenPull(number=num, head=head) for num, head in client.list_open_pulls(repo)
    )
    escalation_issues = tuple(
        EscalationIssue(number=int(item["number"]), title=str(item.get("title", "")))
        for item in client.list_open_issues(repo, "escalation")
        if isinstance(item, dict) and "number" in item
    )

    world = PruneWorld(
        tickets=tickets,
        claim_branches=claim_branches,
        ticket_branches=ticket_branches,
        open_pulls=open_pulls,
        escalation_issues=escalation_issues,
    )
    plan = plan_prune(world)
    print(render_prune_plan(plan, applied=args.apply), end="")

    if not args.apply:
        return 0

    failures = apply_plan(plan, repo, client)
    for line in failures:
        print(line)
    return 1 if failures else 0
