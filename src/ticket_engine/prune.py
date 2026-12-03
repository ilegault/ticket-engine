"""Pure prune core: the one definition of resolved and the remote prune plan.

WHY THIS EXISTS
---------------
ADR 0016 mandates that only a resolved ticket (done on the default branch with
no open PR) is ever cleaned up, and that nothing is released automatically.
This module is the single pure core shared by `engine-prune`, the cleanup
workflow, and the box so no caller re-implements the resolved rule or acts on
raw GitHub titles/bodies (ADR 0002, AGENTS.md section 3).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ticket_engine.box_status import parse_escalation_issue_title
from ticket_engine.parser import Ticket


@dataclass(frozen=True)
class OpenPull:
    """Minimal snapshot of an open pull request."""

    number: int
    head: str


@dataclass(frozen=True)
class EscalationIssue:
    """Minimal snapshot of an open escalation issue."""

    number: int
    title: str


@dataclass(frozen=True)
class Worktree:
    """Minimal snapshot of a local git worktree."""

    path: str
    branch: str
    clean: bool
    pushed: bool
    missing: bool


@dataclass(frozen=True)
class LocalBranch:
    """Minimal snapshot of a local `ticket/*` branch."""

    name: str
    pushed: bool


@dataclass(frozen=True)
class PruneWorld:
    """Static snapshot of a repository's default-branch tickets and remote/local state."""

    tickets: tuple[Ticket, ...]
    claim_branches: tuple[str, ...]
    ticket_branches: tuple[str, ...]
    open_pulls: tuple[OpenPull, ...]
    escalation_issues: tuple[EscalationIssue, ...]
    worktrees: tuple[Worktree, ...] = ()
    local_branches: tuple[LocalBranch, ...] = ()


@dataclass(frozen=True)
class DeleteRemoteBranch:
    """Action to delete a remote claim or ticket branch."""

    branch: str
    ticket: str


@dataclass(frozen=True)
class CloseIssue:
    """Action to close a resolved ticket's escalation issue with a fixed comment."""

    number: int
    ticket: str
    comment: str


@dataclass(frozen=True)
class ClosePull:
    """Action to close an open pull request of a released ticket with a comment."""

    number: int
    ticket: str
    comment: str


@dataclass(frozen=True)
class RemoveWorktree:
    """Action to remove a clean, pushed worktree of a resolved ticket."""

    path: str
    branch: str
    ticket: str


@dataclass(frozen=True)
class DeleteLocalBranch:
    """Action to delete a pushed local branch of a resolved ticket."""

    name: str
    ticket: str


@dataclass(frozen=True)
class ForgetMissingWorktrees:
    """Action to prune stale git worktree registrations whose folder is gone."""


@dataclass(frozen=True)
class Kept:
    """A remote or local branch, worktree, or issue that is kept, with its reason."""

    target: str
    ticket: str
    reason: str
    scope: str = "remote"


PruneAction = (
    ClosePull
    | CloseIssue
    | DeleteRemoteBranch
    | RemoveWorktree
    | DeleteLocalBranch
    | ForgetMissingWorktrees
)


_RELEASE_COMMENT = (
    "Released by the developer with engine-prune --release: "
    "the claim and ticket branch were deleted so the ticket can be claimed again."
)


@dataclass(frozen=True)
class PrunePlan:
    """Pure plan of remote and local cleanup actions and kept items."""

    actions: tuple[PruneAction, ...]
    kept: tuple[Kept, ...]


def _ticket_effort(ticket: Ticket) -> str:
    return ticket.effort or "phase-1"


def _ticket_label(effort: str, number: int) -> str:
    return f"{effort}/{number:02d}"


def _ticket_branch_prefix(effort: str, number: int) -> str:
    return f"ticket/{effort}-{number:02d}-"


def _claim_branch_name(effort: str, number: int) -> str:
    return f"claim/{effort}/{number:02d}"


def is_resolved(ticket: Ticket, open_pulls: Iterable[OpenPull]) -> bool:
    """Return True iff the ticket is done on the default branch and has no open PR."""
    if not ticket.is_done():
        return False
    effort = _ticket_effort(ticket)
    claim_name = _claim_branch_name(effort, ticket.number)
    branch_prefix = _ticket_branch_prefix(effort, ticket.number)
    return not any(
        pull.head == claim_name or pull.head.startswith(branch_prefix)
        for pull in open_pulls
    )


def _parse_claim_branch(branch: str) -> tuple[str, int] | None:
    if not branch.startswith("claim/"):
        return None
    rest = branch[len("claim/") :]
    parts = rest.split("/")
    if len(parts) != 2:
        return None
    effort, num_str = parts
    if not effort or not num_str.isdigit():
        return None
    return effort, int(num_str)


def _match_ticket_branch(
    branch: str, tickets: tuple[Ticket, ...]
) -> Ticket | None:
    for ticket in tickets:
        prefix = _ticket_branch_prefix(_ticket_effort(ticket), ticket.number)
        if branch.startswith(prefix):
            return ticket
    return None


def plan_prune(world: PruneWorld) -> PrunePlan:
    """Compute the remote prune plan from a static repository snapshot."""
    tickets_by_key: dict[tuple[str, int], Ticket] = {
        (_ticket_effort(t), t.number): t for t in world.tickets
    }

    parsed_issues: list[tuple[EscalationIssue, tuple[str, int] | None]] = []
    escalated_keys: set[tuple[str, int]] = set()
    for issue in world.escalation_issues:
        parsed = parse_escalation_issue_title(issue.title)
        if parsed is None:
            parsed_issues.append((issue, None))
        else:
            effort, number, _ = parsed
            key = (effort, number)
            escalated_keys.add(key)
            parsed_issues.append((issue, key))

    def unresolved_reason(key: tuple[str, int], ticket: Ticket) -> str:
        if key in escalated_keys:
            return "escalated"
        if ticket.is_done():
            return "open PR"
        return "not done"

    close_actions: list[CloseIssue] = []
    branch_actions: list[DeleteRemoteBranch] = []
    kept_items: list[Kept] = []

    for issue, key in parsed_issues:
        if key is None:
            kept_items.append(
                Kept(
                    target=f"issue #{issue.number}",
                    ticket="",
                    reason="unrecognised title",
                )
            )
            continue
        effort, number = key
        label = _ticket_label(effort, number)
        ticket = tickets_by_key.get(key)
        if ticket is not None and is_resolved(ticket, world.open_pulls):
            close_actions.append(
                CloseIssue(
                    number=issue.number,
                    ticket=label,
                    comment=(
                        f"Closed by engine-prune: ticket {label} is done on the "
                        "default branch and has no open PR."
                    ),
                )
            )
        else:
            kept_items.append(
                Kept(
                    target=f"issue #{issue.number}",
                    ticket=label,
                    reason="escalated",
                )
            )

    for branch in world.claim_branches:
        parsed_claim = _parse_claim_branch(branch)
        if parsed_claim is None:
            kept_items.append(
                Kept(target=branch, ticket="", reason="orphan claim")
            )
            continue
        effort, number = parsed_claim
        key = (effort, number)
        label = _ticket_label(effort, number)
        ticket = tickets_by_key.get(key)
        if ticket is None:
            kept_items.append(
                Kept(target=branch, ticket=label, reason="orphan claim")
            )
        elif is_resolved(ticket, world.open_pulls):
            branch_actions.append(
                DeleteRemoteBranch(branch=branch, ticket=label)
            )
        else:
            kept_items.append(
                Kept(
                    target=branch,
                    ticket=label,
                    reason=unresolved_reason(key, ticket),
                )
            )

    open_heads = {pull.head for pull in world.open_pulls}
    for branch in world.ticket_branches:
        ticket = _match_ticket_branch(branch, world.tickets)
        if ticket is None:
            kept_items.append(
                Kept(target=branch, ticket="", reason="orphan ticket branch")
            )
            continue
        effort = _ticket_effort(ticket)
        key = (effort, ticket.number)
        label = _ticket_label(effort, ticket.number)
        if is_resolved(ticket, world.open_pulls) and branch not in open_heads:
            branch_actions.append(
                DeleteRemoteBranch(branch=branch, ticket=label)
            )
        else:
            kept_items.append(
                Kept(
                    target=branch,
                    ticket=label,
                    reason=unresolved_reason(key, ticket),
                )
            )

    close_actions.sort(key=lambda a: (a.ticket, a.number))
    branch_actions.sort(
        key=lambda a: (a.ticket, 0 if a.branch.startswith("ticket/") else 1, a.branch)
    )

    has_missing = False
    kept_worktree_branches: set[str] = set()
    remove_worktree_actions: list[RemoveWorktree] = []
    delete_local_branch_actions: list[DeleteLocalBranch] = []

    for wt in world.worktrees:
        if wt.missing:
            has_missing = True
            continue
        if not wt.branch.startswith("ticket/"):
            continue
        ticket = _match_ticket_branch(wt.branch, world.tickets)
        if ticket is None:
            kept_items.append(
                Kept(
                    target=wt.path,
                    ticket="",
                    reason="orphan ticket branch",
                    scope="local",
                )
            )
            kept_worktree_branches.add(wt.branch)
            continue
        effort = _ticket_effort(ticket)
        key = (effort, ticket.number)
        label = _ticket_label(effort, ticket.number)
        if is_resolved(ticket, world.open_pulls):
            if not wt.clean:
                kept_items.append(
                    Kept(
                        target=wt.path,
                        ticket=label,
                        reason="uncommitted changes",
                        scope="local",
                    )
                )
                kept_worktree_branches.add(wt.branch)
            elif not wt.pushed:
                kept_items.append(
                    Kept(
                        target=wt.path,
                        ticket=label,
                        reason="unpushed commits",
                        scope="local",
                    )
                )
                kept_worktree_branches.add(wt.branch)
            else:
                remove_worktree_actions.append(
                    RemoveWorktree(path=wt.path, branch=wt.branch, ticket=label)
                )
        else:
            kept_items.append(
                Kept(
                    target=wt.path,
                    ticket=label,
                    reason=unresolved_reason(key, ticket),
                    scope="local",
                )
            )
            kept_worktree_branches.add(wt.branch)

    for lb in world.local_branches:
        if not lb.name.startswith("ticket/"):
            continue
        if lb.name in kept_worktree_branches:
            continue
        ticket = _match_ticket_branch(lb.name, world.tickets)
        if ticket is None:
            kept_items.append(
                Kept(
                    target=lb.name,
                    ticket="",
                    reason="orphan ticket branch",
                    scope="local",
                )
            )
            continue
        effort = _ticket_effort(ticket)
        key = (effort, ticket.number)
        label = _ticket_label(effort, ticket.number)
        if is_resolved(ticket, world.open_pulls):
            if lb.pushed:
                delete_local_branch_actions.append(
                    DeleteLocalBranch(name=lb.name, ticket=label)
                )
            else:
                kept_items.append(
                    Kept(
                        target=lb.name,
                        ticket=label,
                        reason="unpushed commits",
                        scope="local",
                    )
                )
        else:
            kept_items.append(
                Kept(
                    target=lb.name,
                    ticket=label,
                    reason=unresolved_reason(key, ticket),
                    scope="local",
                )
            )

    remove_worktree_actions.sort(key=lambda a: (a.ticket, a.path))
    delete_local_branch_actions.sort(key=lambda a: (a.ticket, a.name))
    local_actions: list[PruneAction] = [
        *remove_worktree_actions,
        *delete_local_branch_actions,
    ]
    if has_missing:
        local_actions.append(ForgetMissingWorktrees())

    return PrunePlan(
        actions=tuple(close_actions) + tuple(branch_actions) + tuple(local_actions),
        kept=tuple(kept_items),
    )


def plan_release(world: PruneWorld, effort: str, number: int) -> PrunePlan:
    """Compute a deliberate release plan for one unresolved or orphan ticket."""
    label = _ticket_label(effort, number)
    tickets_by_key: dict[tuple[str, int], Ticket] = {
        (_ticket_effort(t), t.number): t for t in world.tickets
    }
    ticket = tickets_by_key.get((effort, number))
    if ticket is not None and is_resolved(ticket, world.open_pulls):
        return PrunePlan(
            actions=(),
            kept=(
                Kept(
                    target=label,
                    ticket="",
                    reason="already resolved; run engine-prune",
                ),
            ),
        )

    claim_name = _claim_branch_name(effort, number)
    branch_prefix = _ticket_branch_prefix(effort, number)

    close_pull_actions = sorted(
        (
            ClosePull(number=pull.number, ticket=label, comment=_RELEASE_COMMENT)
            for pull in world.open_pulls
            if pull.head == claim_name or pull.head.startswith(branch_prefix)
        ),
        key=lambda a: a.number,
    )

    close_issue_actions: list[CloseIssue] = []
    for issue in world.escalation_issues:
        parsed = parse_escalation_issue_title(issue.title)
        if parsed is not None and (parsed[0], parsed[1]) == (effort, number):
            close_issue_actions.append(
                CloseIssue(number=issue.number, ticket=label, comment=_RELEASE_COMMENT)
            )
    close_issue_actions.sort(key=lambda a: a.number)

    branch_actions: list[DeleteRemoteBranch] = [
        DeleteRemoteBranch(branch=branch, ticket=label)
        for branch in sorted(world.ticket_branches)
        if branch.startswith(branch_prefix)
    ]
    if claim_name in world.claim_branches:
        branch_actions.append(DeleteRemoteBranch(branch=claim_name, ticket=label))

    kept_items: list[Kept] = []
    kept_worktree_branches: set[str] = set()
    remove_worktree_actions: list[RemoveWorktree] = []
    delete_local_branch_actions: list[DeleteLocalBranch] = []

    for wt in world.worktrees:
        if wt.missing or not wt.branch.startswith(branch_prefix):
            continue
        if not wt.clean:
            kept_items.append(
                Kept(
                    target=wt.path,
                    ticket=label,
                    reason="uncommitted changes",
                    scope="local",
                )
            )
            kept_worktree_branches.add(wt.branch)
        elif not wt.pushed:
            kept_items.append(
                Kept(
                    target=wt.path,
                    ticket=label,
                    reason="unpushed commits",
                    scope="local",
                )
            )
            kept_worktree_branches.add(wt.branch)
        else:
            remove_worktree_actions.append(
                RemoveWorktree(path=wt.path, branch=wt.branch, ticket=label)
            )

    for lb in world.local_branches:
        if not lb.name.startswith(branch_prefix) or lb.name in kept_worktree_branches:
            continue
        if lb.pushed:
            delete_local_branch_actions.append(
                DeleteLocalBranch(name=lb.name, ticket=label)
            )
        else:
            kept_items.append(
                Kept(
                    target=lb.name,
                    ticket=label,
                    reason="unpushed commits",
                    scope="local",
                )
            )

    remove_worktree_actions.sort(key=lambda a: a.path)
    delete_local_branch_actions.sort(key=lambda a: a.name)

    return PrunePlan(
        actions=(
            tuple(close_pull_actions)
            + tuple(close_issue_actions)
            + tuple(branch_actions)
            + tuple(remove_worktree_actions)
            + tuple(delete_local_branch_actions)
        ),
        kept=tuple(kept_items),
    )


def _format_kept_line(item: Kept) -> str:
    if item.ticket:
        return f"  keep {item.target} ({item.ticket}): {item.reason}"
    return f"  keep {item.target}: {item.reason}"


def render_prune_plan(plan: PrunePlan, *, applied: bool) -> str:
    """Render a PrunePlan as fixed-template text (no raw titles or bodies)."""
    header = (
        "engine-prune applied"
        if applied
        else "engine-prune dry run: nothing was changed"
    )
    remote_actions = [
        a
        for a in plan.actions
        if isinstance(a, (ClosePull, CloseIssue, DeleteRemoteBranch))
    ]
    local_actions = [
        a
        for a in plan.actions
        if isinstance(a, (RemoveWorktree, DeleteLocalBranch, ForgetMissingWorktrees))
    ]
    remote_kept = [item for item in plan.kept if item.scope != "local"]
    local_kept = [item for item in plan.kept if item.scope == "local"]

    lines = [header, "Remote:"]
    if not remote_actions and not remote_kept:
        lines.append("  nothing to do")
    else:
        for action in remote_actions:
            if isinstance(action, ClosePull):
                lines.append(f"  close PR #{action.number} ({action.ticket})")
            elif isinstance(action, CloseIssue):
                lines.append(f"  close issue #{action.number} ({action.ticket})")
            elif isinstance(action, DeleteRemoteBranch):
                lines.append(f"  delete branch {action.branch} ({action.ticket})")
        for item in remote_kept:
            lines.append(_format_kept_line(item))

    if local_actions or local_kept:
        lines.append("Local:")
        for action in local_actions:
            if isinstance(action, RemoveWorktree):
                lines.append(f"  remove worktree {action.path} ({action.ticket})")
            elif isinstance(action, DeleteLocalBranch):
                lines.append(f"  delete local branch {action.name} ({action.ticket})")
            elif isinstance(action, ForgetMissingWorktrees):
                lines.append("  forget missing worktrees")
        for item in local_kept:
            lines.append(_format_kept_line(item))

    return "\n".join(lines) + "\n"
