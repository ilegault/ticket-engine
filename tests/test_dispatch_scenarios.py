"""Scenario tests for live dispatch logic, quota reserve, daily cap, claim collision, and paused state.

WHY THIS EXISTS
---------------
Phase 1 Spec §Testing Decisions and Ticket 06 Acceptance Criteria 3, 4, 6, 8 mandate:
- Scenario tests: quota at the reserve boundary (stops a start at 91 sessions),
  daily cap reached, concurrency enforced from repo config, claim collision,
  and paused repo (`TICKET_ENGINE_PAUSED` set).
- Pure dispatch core: world snapshot in, actions out, zero I/O, zero clock reads.
"""
from __future__ import annotations

from ticket_engine.config import RepoConfig, load_repo_config
from ticket_engine.dispatch import (
    Claim,
    DispatchCore,
    StartTicketAction,
    WorldSnapshot,
    claim_precheck,
    ticket_numbers_with_open_prs,
)
from ticket_engine.parser import Ticket


def make_ticket(
    number: int,
    status: str = "ready-for-agent",
    blocked_by: list[int] | None = None,
    runner: str = "any",
    auto_merge: bool = True,
    effort: str = "phase-1",
) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        slug=f"ticket-{number}",
        status=status,
        blocked_by=blocked_by or [],
        runner=runner,
        auto_merge=auto_merge,
        effort=effort,
    )


def test_scenario_daily_cap_reached():
    config = RepoConfig(daily_cap=3, concurrency=2)
    core = DispatchCore()

    tickets = [make_ticket(1), make_ticket(2)]

    # Cap is 3. Repo already has 3 starts in last 24h -> 0 actions
    snapshot_cap_reached = WorldSnapshot(
        tickets=tickets,
        config=config,
        repo_starts_last_24h=3,
    )
    result_cap_reached = core.evaluate(snapshot_cap_reached)
    assert len(result_cap_reached.actions) == 0

    # Cap is 3. Repo has 2 starts in last 24h -> can start 1 ticket (since cap limit allows 1 more start)
    snapshot_cap_one_left = WorldSnapshot(
        tickets=tickets,
        config=config,
        repo_starts_last_24h=2,
    )
    result_cap_one_left = core.evaluate(snapshot_cap_one_left)
    assert len(result_cap_one_left.actions) == 1
    assert result_cap_one_left.actions[0].ticket.number == 1


def test_scenario_concurrency_limit_from_config():
    # Concurrency from repo config: 3
    config = RepoConfig(concurrency=3)
    core = DispatchCore()

    tickets = [make_ticket(1), make_ticket(2), make_ticket(3), make_ticket(4)]

    # 1 claim in flight -> can start 2
    snapshot = WorldSnapshot(
        tickets=tickets,
        claims={"claim/phase-1/99"},
        config=config,
    )
    result = core.evaluate(snapshot)
    assert len(result.actions) == 2
    assert [a.ticket.number for a in result.actions if isinstance(a, StartTicketAction)] == [1, 2]


def test_scenario_paused_repo_starts_nothing():
    config = RepoConfig(concurrency=2)
    core = DispatchCore()

    tickets = [make_ticket(1), make_ticket(2)]

    # TICKET_ENGINE_PAUSED set / paused=True
    snapshot_paused = WorldSnapshot(
        tickets=tickets,
        config=config,
        paused=True,
    )
    result = core.evaluate(snapshot_paused)
    assert [t.number for t in result.frontier] == [1, 2]
    # Starts nothing
    assert len(result.actions) == 0


def test_scenario_claim_collision_skips_claimed_ticket():
    core = DispatchCore()

    # Ticket 1 already has an active claim branch: claim/phase-1/01
    tickets = [make_ticket(1), make_ticket(2)]
    snapshot = WorldSnapshot(
        tickets=tickets,
        claims={"claim/phase-1/01"},
        config=RepoConfig(concurrency=2),
    )

    result = core.evaluate(snapshot)
    assert [t.number for t in result.frontier] == [1, 2]
    # Ticket 1 is skipped because it is already claimed; ticket 2 is started
    assert len(result.actions) == 1
    assert result.actions[0].ticket.number == 2


def test_scenario_held_or_escalated_blocker_keeps_dependents_off_frontier_independent_dispatched():
    core = DispatchCore()
    tickets = [
        make_ticket(1, status="blocked"),  # escalated ticket
        make_ticket(2, status="ready-for-agent", blocked_by=[1]),  # dependent on escalated
        make_ticket(3, status="ready-for-agent", blocked_by=[]),  # independent ticket
    ]
    snapshot = WorldSnapshot(
        tickets=tickets,
        config=RepoConfig(concurrency=2),
    )
    result = core.evaluate(snapshot)
    assert [t.number for t in result.frontier] == [3]
    assert len(result.actions) == 1
    assert result.actions[0].ticket.number == 3


def test_config_loads_box_stale_claim_hours(tmp_path):
    config_file = tmp_path / ".ticket-engine.toml"
    config_file.write_text("box_stale_claim_hours = 6\n", encoding="utf-8")
    cfg = load_repo_config(tmp_path)
    assert cfg.box_stale_claim_hours == 6

    assert RepoConfig().box_stale_claim_hours == 8
    default_cfg = load_repo_config(tmp_path / "nonexistent")
    assert default_cfg.box_stale_claim_hours == 8


def test_claim_claimed_by_default():
    claim = Claim(ref="claim/phase-1/01", ticket_number=1)
    assert claim.claimed_by == ""


# ---------------------------------------------------------------------------
# claim_precheck (ticket 38): live-remote claimability check before claiming
# ---------------------------------------------------------------------------

def test_claim_precheck_unreadable_ticket_is_none():
    assert claim_precheck(None, []) == "unreadable"


def test_claim_precheck_already_done():
    t = make_ticket(38, status="done")
    assert claim_precheck(t, []) == "already-done"


def test_claim_precheck_already_claimed_by_claim_ref():
    t = make_ticket(38, status="ready-for-agent")
    assert claim_precheck(t, ["claim/box-primary-worker/38"]) == "already-claimed"


def test_claim_precheck_already_claimed_by_status_alone():
    t = make_ticket(38, status="in-progress")
    assert claim_precheck(t, []) == "already-claimed"


def test_claim_precheck_claimable():
    t = make_ticket(38, status="ready-for-agent")
    assert claim_precheck(t, []) == "claimable"


def test_scenario_ticket_with_an_open_pr_is_not_started():
    core = DispatchCore()
    snapshot = WorldSnapshot(
        tickets=[make_ticket(1), make_ticket(2)],
        config=RepoConfig(concurrency=1),
        tickets_with_open_prs=frozenset({1}),
    )

    result = core.evaluate(snapshot)

    starts = [a for a in result.actions if isinstance(a, StartTicketAction)]
    assert [a.ticket.number for a in starts] == [2]


def test_ticket_numbers_with_open_prs_matches_suffixed_ticket_branches():
    tickets = [
        make_ticket(19, effort="cold-start-and-traceability"),
        make_ticket(20, effort="cold-start-and-traceability"),
    ]
    refs = [
        "ticket/cold-start-and-traceability-20-simulated-filament-13276867537050285691",
        "ticket/cold-start-and-traceability-200-other",
        "claim/cold-start-and-traceability/19",
    ]

    assert ticket_numbers_with_open_prs(refs, tickets) == frozenset({20})