"""Tests for the pure prune core.

WHY THIS EXISTS
---------------
ADR 0016 mandates that only a resolved ticket (done on the default branch with
no open PR) is ever cleaned up, and that the decision is a pure function over
a static snapshot so every caller (engine-prune, cleanup workflow, box) shares
the exact same rule.
"""
from __future__ import annotations

import ast
import pathlib

from ticket_engine.parser import Ticket, TicketParser
from ticket_engine.prune import (
    CloseIssue,
    ClosePull,
    DeleteLocalBranch,
    DeleteRemoteBranch,
    EscalationIssue,
    Kept,
    LocalBranch,
    OpenPull,
    PrunePlan,
    PruneWorld,
    RemoveWorktree,
    Worktree,
    plan_prune,
    plan_release,
    render_prune_plan,
)


def _parse_ticket(effort: str, number: int, slug: str, status: str) -> Ticket:
    content = (
        f"# {number}: {slug.replace('-', ' ')}\n\n"
        f"**Status:** {status}\n\n"
        "**Blocked by:** None\n"
    )
    path = pathlib.Path(f".scratch/{effort}/issues/{number:02d}-{slug}.md")
    return TicketParser().parse_text(content, filename=path.name, path=path)


def test_resolved_ticket_loses_its_claim_branch_and_escalation_issue():
    ticket = _parse_ticket("add-repo", 61, "box-checks", "done")
    world = PruneWorld(
        tickets=(ticket,),
        claim_branches=("claim/add-repo/61",),
        ticket_branches=("ticket/add-repo-61-box-checks",),
        open_pulls=(),
        escalation_issues=(
            EscalationIssue(number=12, title="Escalation: add-repo-61 box-checks"),
        ),
    )

    plan = plan_prune(world)

    assert plan == PrunePlan(
        actions=(
            CloseIssue(
                number=12,
                ticket="add-repo/61",
                comment=(
                    "Closed by engine-prune: ticket add-repo/61 is done on the "
                    "default branch and has no open PR."
                ),
            ),
            DeleteRemoteBranch(
                branch="ticket/add-repo-61-box-checks",
                ticket="add-repo/61",
            ),
            DeleteRemoteBranch(
                branch="claim/add-repo/61",
                ticket="add-repo/61",
            ),
        ),
        kept=(),
    )


def test_unresolved_ticket_keeps_everything_with_a_reason():
    t_esc = _parse_ticket("add-repo", 61, "box-checks", "ready-for-agent")
    t_open_pr = _parse_ticket("add-repo", 62, "baseline", "done")
    t_not_done = _parse_ticket("add-repo", 63, "check", "ready-for-agent")

    world = PruneWorld(
        tickets=(t_esc, t_open_pr, t_not_done),
        claim_branches=(
            "claim/add-repo/61",
            "claim/add-repo/62",
            "claim/add-repo/63",
        ),
        ticket_branches=(
            "ticket/add-repo-61-box-checks",
            "ticket/add-repo-62-baseline",
            "ticket/add-repo-63-check",
        ),
        open_pulls=(OpenPull(number=99, head="ticket/add-repo-62-baseline"),),
        escalation_issues=(
            EscalationIssue(number=10, title="Escalation: add-repo-61 box-checks"),
        ),
    )

    plan = plan_prune(world)

    assert plan.actions == ()
    assert Kept(target="issue #10", ticket="add-repo/61", reason="escalated") in plan.kept
    assert Kept(target="claim/add-repo/61", ticket="add-repo/61", reason="escalated") in plan.kept
    assert Kept(target="ticket/add-repo-61-box-checks", ticket="add-repo/61", reason="escalated") in plan.kept
    assert Kept(target="claim/add-repo/62", ticket="add-repo/62", reason="open PR") in plan.kept
    assert Kept(target="ticket/add-repo-62-baseline", ticket="add-repo/62", reason="open PR") in plan.kept
    assert Kept(target="claim/add-repo/63", ticket="add-repo/63", reason="not done") in plan.kept
    assert Kept(target="ticket/add-repo-63-check", ticket="add-repo/63", reason="not done") in plan.kept


def test_orphan_claim_and_orphan_ticket_branch_are_listed_never_deleted():
    world = PruneWorld(
        tickets=(),
        claim_branches=("claim/old/07",),
        ticket_branches=("ticket/old-07-x",),
        open_pulls=(),
        escalation_issues=(),
    )

    plan = plan_prune(world)

    assert plan.actions == ()
    assert plan.kept == (
        Kept(target="claim/old/07", ticket="old/07", reason="orphan claim"),
        Kept(target="ticket/old-07-x", ticket="", reason="orphan ticket branch"),
    )


def test_ticket_branch_of_a_hyphenated_effort_matches_by_prefix():
    t_done = _parse_ticket("phase-1", 3, "slug", "done")
    t_ready = _parse_ticket("phase", 1, "other", "ready-for-agent")

    world = PruneWorld(
        tickets=(t_done, t_ready),
        claim_branches=(),
        ticket_branches=("ticket/phase-1-03-slug",),
        open_pulls=(),
        escalation_issues=(),
    )

    plan = plan_prune(world)

    assert plan.actions == (
        DeleteRemoteBranch(branch="ticket/phase-1-03-slug", ticket="phase-1/03"),
    )
    assert plan.kept == ()


def test_prune_plan_text_lists_actions_then_kept_items():
    ticket = _parse_ticket("add-repo", 61, "box-checks", "done")
    world = PruneWorld(
        tickets=(ticket,),
        claim_branches=("claim/add-repo/61",),
        ticket_branches=("ticket/add-repo-61-box-checks",),
        open_pulls=(),
        escalation_issues=(
            EscalationIssue(number=12, title="Escalation: add-repo-61 box-checks"),
        ),
    )

    plan = plan_prune(world)
    rendered = render_prune_plan(plan, applied=False)
    assert rendered == (
        "engine-prune dry run: nothing was changed\n"
        "Remote:\n"
        "  close issue #12 (add-repo/61)\n"
        "  delete branch ticket/add-repo-61-box-checks (add-repo/61)\n"
        "  delete branch claim/add-repo/61 (add-repo/61)\n"
    )

    empty_rendered = render_prune_plan(PrunePlan(actions=(), kept=()), applied=False)
    assert empty_rendered == (
        "engine-prune dry run: nothing was changed\n"
        "Remote:\n"
        "  nothing to do\n"
    )


def test_prune_core_does_no_io():
    source = (
        pathlib.Path(__file__).resolve().parents[1]
        / "src"
        / "ticket_engine"
        / "prune.py"
    ).read_text(encoding="utf-8")

    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])

    for forbidden_mod in ("urllib", "subprocess", "socket", "os"):
        assert forbidden_mod not in imported, f"Forbidden import {forbidden_mod!r} in prune.py"

    for forbidden_call in ("open(", "datetime.now"):
        assert forbidden_call not in source, f"Forbidden call {forbidden_call!r} in prune.py"


def test_resolved_tickets_clean_pushed_worktree_and_branch_are_removed():
    ticket = _parse_ticket("add-repo", 61, "box-checks", "done")
    wt_path = "/repo/.worktrees/ticket-add-repo-61-box-checks"
    branch = "ticket/add-repo-61-box-checks"
    world = PruneWorld(
        tickets=(ticket,),
        claim_branches=(),
        ticket_branches=(),
        open_pulls=(),
        escalation_issues=(),
        worktrees=(
            Worktree(path=wt_path, branch=branch, clean=True, pushed=True, missing=False),
        ),
        local_branches=(LocalBranch(name=branch, pushed=True),),
    )

    plan = plan_prune(world)

    assert plan.actions == (
        RemoveWorktree(path=wt_path, branch=branch, ticket="add-repo/61"),
        DeleteLocalBranch(name=branch, ticket="add-repo/61"),
    )
    assert plan.kept == ()
    rendered = render_prune_plan(plan, applied=False)
    assert (
        "Local:\n"
        f"  remove worktree {wt_path} (add-repo/61)\n"
        f"  delete local branch {branch} (add-repo/61)\n"
    ) in rendered


def test_dirty_or_unpushed_worktree_is_kept_with_its_reason():
    t_dirty = _parse_ticket("add-repo", 61, "dirty", "done")
    t_unpushed = _parse_ticket("add-repo", 62, "unpushed", "done")
    wt_dirty = "/repo/.worktrees/ticket-add-repo-61-dirty"
    br_dirty = "ticket/add-repo-61-dirty"
    wt_unpushed = "/repo/.worktrees/ticket-add-repo-62-unpushed"
    br_unpushed = "ticket/add-repo-62-unpushed"

    world = PruneWorld(
        tickets=(t_dirty, t_unpushed),
        claim_branches=(),
        ticket_branches=(),
        open_pulls=(),
        escalation_issues=(),
        worktrees=(
            Worktree(path=wt_dirty, branch=br_dirty, clean=False, pushed=True, missing=False),
            Worktree(path=wt_unpushed, branch=br_unpushed, clean=True, pushed=False, missing=False),
        ),
        local_branches=(
            LocalBranch(name=br_dirty, pushed=True),
            LocalBranch(name=br_unpushed, pushed=False),
        ),
    )

    plan = plan_prune(world)

    assert plan.actions == ()
    assert Kept(target=wt_dirty, ticket="add-repo/61", reason="uncommitted changes", scope="local") in plan.kept
    assert Kept(target=wt_unpushed, ticket="add-repo/62", reason="unpushed commits", scope="local") in plan.kept


def test_main_checkout_and_unresolved_worktrees_are_never_planned():
    t_ready = _parse_ticket("add-repo", 61, "ready", "ready-for-agent")
    wt_ready = "/repo/.worktrees/ticket-add-repo-61-ready"
    br_ready = "ticket/add-repo-61-ready"

    world = PruneWorld(
        tickets=(t_ready,),
        claim_branches=(),
        ticket_branches=(),
        open_pulls=(),
        escalation_issues=(),
        worktrees=(
            Worktree(path="/repo", branch="master", clean=True, pushed=True, missing=False),
            Worktree(path=wt_ready, branch=br_ready, clean=True, pushed=True, missing=False),
        ),
        local_branches=(LocalBranch(name=br_ready, pushed=True),),
    )

    plan = plan_prune(world)

    assert plan.actions == ()
    assert plan.kept == (
        Kept(target=wt_ready, ticket="add-repo/61", reason="not done", scope="local"),
    )


def test_release_of_an_escalated_ticket_closes_and_deletes_in_order():
    t_blocked = _parse_ticket("add-repo", 61, "box-checks", "blocked")
    expected_comment = (
        "Released by the developer with engine-prune --release: "
        "the claim and ticket branch were deleted so the ticket can be claimed again."
    )
    world = PruneWorld(
        tickets=(t_blocked,),
        claim_branches=("claim/add-repo/61", "claim/add-repo/62"),
        ticket_branches=("ticket/add-repo-61-box-checks", "ticket/add-repo-62-other"),
        open_pulls=(
            OpenPull(number=44, head="ticket/add-repo-61-box-checks"),
            OpenPull(number=45, head="ticket/add-repo-62-other"),
        ),
        escalation_issues=(
            EscalationIssue(number=10, title="Escalation: add-repo-61 box-checks"),
            EscalationIssue(number=11, title="Escalation: add-repo-62 other"),
        ),
    )

    plan = plan_release(world, "add-repo", 61)

    assert plan == PrunePlan(
        actions=(
            ClosePull(number=44, ticket="add-repo/61", comment=expected_comment),
            CloseIssue(number=10, ticket="add-repo/61", comment=expected_comment),
            DeleteRemoteBranch(branch="ticket/add-repo-61-box-checks", ticket="add-repo/61"),
            DeleteRemoteBranch(branch="claim/add-repo/61", ticket="add-repo/61"),
        ),
        kept=(),
    )
    rendered = render_prune_plan(plan, applied=False)
    assert "  close PR #44 (add-repo/61)" in rendered


def test_release_of_a_resolved_ticket_does_nothing():
    t_done = _parse_ticket("add-repo", 61, "box-checks", "done")
    world = PruneWorld(
        tickets=(t_done,),
        claim_branches=("claim/add-repo/61",),
        ticket_branches=(),
        open_pulls=(),
        escalation_issues=(),
    )

    plan = plan_release(world, "add-repo", 61)

    assert plan.actions == ()
    assert len(plan.kept) == 1
    assert plan.kept[0].reason == "already resolved; run engine-prune"


def test_release_removes_an_orphan_claim():
    world = PruneWorld(
        tickets=(),
        claim_branches=("claim/old/07",),
        ticket_branches=(),
        open_pulls=(),
        escalation_issues=(),
    )

    plan = plan_release(world, "old", 7)

    assert plan == PrunePlan(
        actions=(DeleteRemoteBranch(branch="claim/old/07", ticket="old/07"),),
        kept=(),
    )
