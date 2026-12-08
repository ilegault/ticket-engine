"""Tests for ticket_engine.box_core.

Covers:
- Types: BoxWorld, BoxRepo, BoxPR, and frozen dataclass step types.
- Precedence: individual rule tests and adjacent-pair tests proving precedence.
- Every runner and frontier definition: windows tickets, any tickets, blockers, claims, lint-held.
- Quota timeline: after_quota_error, after_success, asserting at 0h, 1h, 5h01m, 17h01m.
- Purity: no forbidden imports, no clock reads, WHY THIS EXISTS docstring.
"""
from __future__ import annotations

import datetime
import pathlib

import pytest

from ticket_engine.box_core import (
    BoxCore,
    BoxPR,
    BoxRepo,
    BoxWorld,
    ClaimTicket,
    CloseAlert,
    EscalateFixes,
    FixCI,
    PauseRepo,
    PruneRepo,
    RaiseAlert,
    ResumeClaim,
    ResumeRepo,
    UpdateEngine,
    Wait,
    WriteStatus,
)
from ticket_engine.box_status import AlertKind
from ticket_engine.config import RepoConfig
from ticket_engine.parser import Ticket, TicketParser


def ticket(
    number: int,
    status: str,
    blocked_by: str = "None",
    effort: str = "effort-a",
    title: str | None = None,
    runner: str = "any",
    raw_extra: str = "",
) -> Ticket:
    """Parse a real ticket file body, the same way the dispatcher reads the repo."""
    title = title or f"Ticket {number}"
    text = (
        f"# {number}: {title}\n\n"
        f"**Status:** {status}\n\n"
        f"**Blocked by:** {blocked_by}\n\n"
        f"**Runner:** {runner}\n\n"
        f"## Acceptance criteria\n\n- [ ] criterion 1 (by hand)\n\n"
        f"{raw_extra}\n"
    )
    path = pathlib.Path(".scratch") / effort / "issues" / f"{number:02d}-t.md"
    return TicketParser().parse_text(text, filename=path.name, path=path)


def make_world(
    now: datetime.datetime,
    repos: list[BoxRepo] | None = None,
    starts_24h: dict[str, int] | None = None,
    concurrency: int = 1,
    quota_first_failure: datetime.datetime | None = None,
    quota_retry_at: datetime.datetime | None = None,
    weekly_cap_alert_open: bool = False,
    last_status_write: datetime.datetime | None = None,
    status_interval_minutes: int = 30,
    poll_interval_minutes: int = 10,
    weekly_cap_after_hours: int = 5,
    weekly_cap_backoff_hours: int = 12,
    developer_paused: bool = False,
    engine_head: str = "",
    running_commit: str = "",
    bad_commit: str = "",
    last_prune: dict[str, datetime.datetime] | None = None,
) -> BoxWorld:
    repo_list = repos if repos is not None else []
    effective_last_prune = (
        last_prune
        if last_prune is not None
        else {r.repo: now for r in repo_list}
    )
    return BoxWorld(
        repos=repo_list,
        starts_24h=starts_24h if starts_24h is not None else {},
        concurrency=concurrency,
        quota_first_failure=quota_first_failure,
        quota_retry_at=quota_retry_at,
        weekly_cap_alert_open=weekly_cap_alert_open,
        last_status_write=last_status_write,
        status_interval_minutes=status_interval_minutes,
        poll_interval_minutes=poll_interval_minutes,
        weekly_cap_after_hours=weekly_cap_after_hours,
        weekly_cap_backoff_hours=weekly_cap_backoff_hours,
        now=now,
        developer_paused=developer_paused,
        engine_head=engine_head,
        running_commit=running_commit,
        bad_commit=bad_commit,
        last_prune=effective_last_prune,
    )


# ---------------------------------------------------------------------------
# Criterion 1: Types
# ---------------------------------------------------------------------------


def test_types_and_fields() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 0, tzinfo=datetime.UTC)
    t = ticket(1, "ready-for-agent")
    pr = BoxPR(ticket_number=1, pr_number=101, ci_failed=True, fix_attempts=0)
    assert pr.ticket_number == 1
    assert pr.pr_number == 101
    assert pr.ci_failed is True
    assert pr.fix_attempts == 0

    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=RepoConfig(),
        paused=False,
        claims={1: "box"},
        open_prs=[pr],
    )
    assert repo.repo == "org/repo-a"
    assert repo.claims[1] == "box"
    assert repo.open_prs == [pr]

    world = make_world(
        now=now,
        repos=[repo],
        starts_24h={"org/repo-a": 2},
        concurrency=1,
        quota_first_failure=now,
        quota_retry_at=now + datetime.timedelta(hours=1),
        weekly_cap_alert_open=False,
        last_status_write=now,
    )
    assert world.repos == [repo]
    assert world.starts_24h == {"org/repo-a": 2}
    assert world.concurrency == 1
    assert world.now == now

    # Step types are frozen dataclasses
    ws = WriteStatus()
    wait = Wait(until=now)
    fix = FixCI(repo="org/repo-a", ticket_number=1, pr_number=101)
    res = ResumeClaim(repo="org/repo-a", ticket_number=1)
    claim = ClaimTicket(repo="org/repo-a", ticket=t)
    raise_alt = RaiseAlert(kind=AlertKind.weekly_cap)
    close_alt = CloseAlert(kind=AlertKind.weekly_cap)

    for step in (ws, wait, fix, res, claim, raise_alt, close_alt):
        with pytest.raises((AttributeError, TypeError)):
            step.anything = "mutate"  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Criterion 2: Precedence (one per rule, one per adjacent pair)
# ---------------------------------------------------------------------------


def test_rule_1_write_status_when_none() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 0, tzinfo=datetime.UTC)
    world = make_world(now=now, last_status_write=None)
    step = BoxCore.next_step(world)
    assert step == WriteStatus()


def test_rule_1_write_status_when_older_than_interval() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 35, tzinfo=datetime.UTC)
    last = datetime.datetime(2026, 9, 26, 12, 0, tzinfo=datetime.UTC)
    world = make_world(now=now, last_status_write=last, status_interval_minutes=30)
    step = BoxCore.next_step(world)
    assert step == WriteStatus()


def test_rule_2_wait_quota_retry_at() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    retry = datetime.datetime(2026, 9, 26, 13, 0, tzinfo=datetime.UTC)
    # last_status_write is fresh (10 mins ago < 30 min interval)
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        quota_retry_at=retry,
    )
    step = BoxCore.next_step(world)
    assert step == Wait(until=retry)


def test_rule_3_fix_ci() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t = ticket(1, "ready-for-agent")
    pr = BoxPR(ticket_number=1, pr_number=101, ci_failed=True, fix_attempts=1)
    cfg = RepoConfig(max_fix_attempts=3)
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=cfg,
        paused=False,
        claims={1: "box"},
        open_prs=[pr],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    step = BoxCore.next_step(world)
    assert step == FixCI(repo="org/repo-a", ticket_number=1, pr_number=101)


def test_rule_4_resume_claim() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t = ticket(1, "ready-for-agent")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=RepoConfig(),
        paused=False,
        claims={1: "box"},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    step = BoxCore.next_step(world)
    assert step == ResumeClaim(repo="org/repo-a", ticket_number=1)


def test_rule_5_claim_ticket() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t = ticket(1, "ready-for-agent")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=RepoConfig(daily_cap=5),
        paused=False,
        claims={},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
        starts_24h={"org/repo-a": 1},
        concurrency=1,
    )
    step = BoxCore.next_step(world)
    assert step == ClaimTicket(repo="org/repo-a", ticket=t)


def test_rule_6_wait_poll_interval() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
        poll_interval_minutes=10,
    )
    step = BoxCore.next_step(world)
    assert step == Wait(until=now + datetime.timedelta(minutes=10))


# --- Adjacent pairs proving higher rule wins ---


def test_precedence_rule_1_beats_rule_2() -> None:
    # last_status_write is None AND quota_retry_at is in future -> WriteStatus wins
    now = datetime.datetime(2026, 9, 26, 12, 0, tzinfo=datetime.UTC)
    retry = now + datetime.timedelta(hours=1)
    world = make_world(now=now, last_status_write=None, quota_retry_at=retry)
    assert BoxCore.next_step(world) == WriteStatus()


def test_precedence_rule_2_beats_rule_3() -> None:
    # Quota paused AND a PR has ci_failed with attempts remaining -> Wait(retry) wins
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    retry = now + datetime.timedelta(minutes=30)
    t = ticket(1, "ready-for-agent")
    pr = BoxPR(ticket_number=1, pr_number=101, ci_failed=True, fix_attempts=0)
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=RepoConfig(max_fix_attempts=3),
        paused=False,
        claims={1: "box"},
        open_prs=[pr],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        quota_retry_at=retry,
        repos=[repo],
    )
    assert BoxCore.next_step(world) == Wait(until=retry)


def test_precedence_rule_3_beats_rule_4() -> None:
    # Both a red PR and another box-claimed ticket without PR -> FixCI wins
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t1 = ticket(1, "ready-for-agent")
    t2 = ticket(2, "ready-for-agent")
    pr1 = BoxPR(ticket_number=1, pr_number=101, ci_failed=True, fix_attempts=0)
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t1, t2],
        config=RepoConfig(max_fix_attempts=3),
        paused=False,
        claims={1: "box", 2: "box"},
        open_prs=[pr1],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    assert BoxCore.next_step(world) == FixCI(repo="org/repo-a", ticket_number=1, pr_number=101)


def test_precedence_rule_4_beats_rule_5() -> None:
    # A box-claimed unfinished ticket with no PR AND an unclaimed frontier ticket -> ResumeClaim wins
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t1 = ticket(1, "ready-for-agent")
    t2 = ticket(2, "ready-for-agent")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t1, t2],
        config=RepoConfig(),
        paused=False,
        claims={1: "box"},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
        concurrency=2,
    )
    assert BoxCore.next_step(world) == ResumeClaim(repo="org/repo-a", ticket_number=1)


def test_precedence_rule_5_beats_rule_6() -> None:
    # Eligible frontier ticket vs fallback wait -> ClaimTicket wins
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t = ticket(1, "ready-for-agent")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    assert BoxCore.next_step(world) == ClaimTicket(repo="org/repo-a", ticket=t)


# ---------------------------------------------------------------------------
# Criterion 3: Every runner, one frontier definition
# ---------------------------------------------------------------------------


def test_runner_windows_is_claimable() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t_win = ticket(1, "ready-for-agent", runner="windows")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t_win],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    step = BoxCore.next_step(world)
    assert step == ClaimTicket(repo="org/repo-a", ticket=t_win)


def test_runner_any_is_claimable() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t_any = ticket(1, "ready-for-agent", runner="any")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t_any],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    step = BoxCore.next_step(world)
    assert step == ClaimTicket(repo="org/repo-a", ticket=t_any)


def test_frontier_respects_blockers() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    # Ticket 2 is ready-for-agent, but blocked by ticket 1 which is in-progress
    t1 = ticket(1, "in-progress")
    t2 = ticket(2, "ready-for-agent", blocked_by="1")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t1, t2],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
        poll_interval_minutes=10,
    )
    # Ticket 2 is NOT on frontier because blocker 1 is not done -> Wait, not ClaimTicket
    step = BoxCore.next_step(world)
    assert step == Wait(until=now + datetime.timedelta(minutes=10))


def test_claimed_ticket_never_claimed_again() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t1 = ticket(1, "ready-for-agent")
    t2 = ticket(2, "ready-for-agent")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t1, t2],
        config=RepoConfig(),
        paused=False,
        # 1 claimed by jules; 2 is unclaimed
        claims={1: "jules"},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    step = BoxCore.next_step(world)
    # 1 is skipped because claimed; 2 is claimed
    assert step == ClaimTicket(repo="org/repo-a", ticket=t2)


def test_lint_held_ticket_skipped_for_next() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    # Ticket 1 has unauthorised test deletion text -> lint findings
    t1 = ticket(1, "ready-for-agent", raw_extra="Please delete `test_unauthorised_removal`.")
    t2 = ticket(2, "ready-for-agent")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t1, t2],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    step = BoxCore.next_step(world)
    # 1 is skipped for lint findings; 2 is claimed
    assert step == ClaimTicket(repo="org/repo-a", ticket=t2)


def test_concurrency_and_daily_cap_and_paused_repo() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t1 = ticket(1, "ready-for-agent")
    t2 = ticket(2, "ready-for-agent")

    # Repo paused -> skipped
    r_paused = BoxRepo(
        repo="org/paused",
        tickets=[t1],
        config=RepoConfig(),
        paused=True,
        claims={},
        open_prs=[],
    )
    # Repo at daily cap -> skipped
    r_cap = BoxRepo(
        repo="org/capped",
        tickets=[t2],
        config=RepoConfig(daily_cap=1),
        paused=False,
        claims={},
        open_prs=[],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[r_paused, r_cap],
        starts_24h={"org/capped": 1},
        poll_interval_minutes=10,
    )
    assert BoxCore.next_step(world) == Wait(until=now + datetime.timedelta(minutes=10))

    # Concurrency reached: 1 box claim unfinished, concurrency=1 -> cannot claim
    t3 = ticket(3, "ready-for-agent")
    t4 = ticket(4, "ready-for-agent")
    pr3 = BoxPR(ticket_number=3, pr_number=103, ci_failed=False, fix_attempts=0)
    r_concur = BoxRepo(
        repo="org/active",
        tickets=[t3, t4],
        config=RepoConfig(),
        paused=False,
        claims={3: "box"},
        open_prs=[pr3],
    )
    world2 = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[r_concur],
        concurrency=1,
        poll_interval_minutes=10,
    )
    # t3 is claimed by box and unfinished (PR open), so unfinished_box_claims == 1 >= concurrency
    assert BoxCore.next_step(world2) == Wait(until=now + datetime.timedelta(minutes=10))


# ---------------------------------------------------------------------------
# Criterion 4: The quota timeline
# ---------------------------------------------------------------------------


def test_quota_timeline_at_0h_1h_5h01m_17h01m() -> None:
    t0 = datetime.datetime(2026, 9, 26, 0, 0, tzinfo=datetime.UTC)

    # 1. At 0h: first failure
    world_0h = make_world(
        now=t0,
        quota_first_failure=None,
        weekly_cap_alert_open=False,
    )
    first, retry, alerts = BoxCore.after_quota_error(world_0h)
    assert first == t0
    assert retry == t0 + datetime.timedelta(hours=1)
    assert alerts == []

    # If reset_at is given at 0h, retry is reset_at + 60s
    reset_at = t0 + datetime.timedelta(minutes=45)
    first_r, retry_r, alerts_r = BoxCore.after_quota_error(world_0h, reset_at=reset_at)
    assert first_r == t0
    assert retry_r == reset_at + datetime.timedelta(seconds=60)
    assert alerts_r == []

    # 2. At 1h: subsequent failure within 5 hours
    t1 = t0 + datetime.timedelta(hours=1)
    world_1h = make_world(
        now=t1,
        quota_first_failure=t0,
        weekly_cap_alert_open=False,
    )
    first, retry, alerts = BoxCore.after_quota_error(world_1h)
    assert first == t0
    assert retry == t1 + datetime.timedelta(hours=1)
    assert alerts == []

    # 3. At 5h 01m: more than weekly_cap_after_hours (5h) after first failure
    t_5h01m = t0 + datetime.timedelta(hours=5, minutes=1)
    world_5h01m = make_world(
        now=t_5h01m,
        quota_first_failure=t0,
        weekly_cap_alert_open=False,
    )
    first, retry, alerts = BoxCore.after_quota_error(world_5h01m)
    assert first == t0
    assert retry == t_5h01m + datetime.timedelta(hours=12)
    assert alerts == [RaiseAlert(kind=AlertKind.weekly_cap)]

    # 4. At 17h 01m: subsequent failure after weekly cap already alerted (alert open)
    t_17h01m = t0 + datetime.timedelta(hours=17, minutes=1)
    world_17h01m = make_world(
        now=t_17h01m,
        quota_first_failure=t0,
        weekly_cap_alert_open=True,
    )
    first, retry, alerts = BoxCore.after_quota_error(world_17h01m)
    assert first == t0
    assert retry == t_17h01m + datetime.timedelta(hours=12)
    assert alerts == []

    # 5. after_success closes alert when open, does nothing when not open
    first_s, retry_s, alerts_s = BoxCore.after_success(world_17h01m)
    assert first_s is None
    assert retry_s is None
    assert alerts_s == [CloseAlert(kind=AlertKind.weekly_cap)]

    first_s2, retry_s2, alerts_s2 = BoxCore.after_success(world_0h)
    assert first_s2 is None
    assert retry_s2 is None
    assert alerts_s2 == []


# ---------------------------------------------------------------------------
# Ticket 58: accepting_new and developer_paused
# ---------------------------------------------------------------------------


def test_repo_not_accepting_new_gets_no_claim() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 0, tzinfo=datetime.UTC)
    t = ticket(1, "ready-for-agent")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
        accepting_new=False,
    )
    world = make_world(now=now, repos=[repo], last_status_write=now)
    core = BoxCore()
    step = core.next_step(world)
    assert isinstance(step, Wait)
    assert step.until == now + datetime.timedelta(minutes=world.poll_interval_minutes)


def test_repo_not_accepting_new_still_resumes_its_box_claim() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 0, tzinfo=datetime.UTC)
    t = ticket(1, "in-progress")
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=RepoConfig(),
        paused=False,
        claims={1: "box"},
        open_prs=[],
        accepting_new=False,
    )
    world = make_world(now=now, repos=[repo], last_status_write=now)
    core = BoxCore()
    step = core.next_step(world)
    assert isinstance(step, ResumeClaim)
    assert step.repo == "org/repo-a"
    assert step.ticket_number == 1


def test_developer_pause_blocks_claims_but_not_resume() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 0, tzinfo=datetime.UTC)
    t1 = ticket(1, "in-progress")
    t2 = ticket(2, "ready-for-agent")
    # 1. With an unfinished box claim, developer_paused still resumes it
    repo_with_claim = BoxRepo(
        repo="org/repo-a",
        tickets=[t1, t2],
        config=RepoConfig(),
        paused=False,
        claims={1: "box"},
        open_prs=[],
        accepting_new=True,
    )
    world_with_claim = make_world(
        now=now,
        repos=[repo_with_claim],
        last_status_write=now,
        developer_paused=True,
    )
    core = BoxCore()
    step = core.next_step(world_with_claim)
    assert isinstance(step, ResumeClaim)
    assert step.repo == "org/repo-a"
    assert step.ticket_number == 1

    # 2. With no claims to resume, developer_paused blocks claiming frontier ticket
    repo_frontier_only = BoxRepo(
        repo="org/repo-a",
        tickets=[t2],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
        accepting_new=True,
    )
    world_frontier_only = make_world(
        now=now,
        repos=[repo_frontier_only],
        last_status_write=now,
        developer_paused=True,
    )
    step2 = core.next_step(world_frontier_only)
    assert isinstance(step2, Wait)
    assert step2.until == now + datetime.timedelta(minutes=world_frontier_only.poll_interval_minutes)


# ---------------------------------------------------------------------------
# Ticket 61: Repo readiness
# ---------------------------------------------------------------------------


def test_repo_readiness_reports_the_first_failing_check() -> None:
    from ticket_engine.box_core import RepoFacts, repo_readiness
    from ticket_engine.box_status import NotReadyReason

    # 1. clone_failed wins over all later failures
    facts_clone = RepoFacts(
        cloned=False,
        token_ok=False,
        has_engine_config=False,
        env_ok=False,
        baseline_passed=False,
    )
    assert repo_readiness(facts_clone) == NotReadyReason.clone_failed

    # 2. no_token_access wins over config, env, baseline
    facts_token = RepoFacts(
        cloned=True,
        token_ok=False,
        has_engine_config=False,
        env_ok=False,
        baseline_passed=False,
    )
    assert repo_readiness(facts_token) == NotReadyReason.no_token_access

    # 3. no_engine_config wins over env, baseline
    facts_config = RepoFacts(
        cloned=True,
        token_ok=True,
        has_engine_config=False,
        env_ok=False,
        baseline_passed=False,
    )
    assert repo_readiness(facts_config) == NotReadyReason.no_engine_config

    # 4. env_failed wins over baseline
    facts_env = RepoFacts(
        cloned=True,
        token_ok=True,
        has_engine_config=True,
        env_ok=False,
        baseline_passed=False,
    )
    assert repo_readiness(facts_env) == NotReadyReason.env_failed

    # 5. baseline_red when baseline_passed is False
    facts_baseline = RepoFacts(
        cloned=True,
        token_ok=True,
        has_engine_config=True,
        env_ok=True,
        baseline_passed=False,
    )
    assert repo_readiness(facts_baseline) == NotReadyReason.baseline_red

    # 6. all ready (baseline_passed=True)
    facts_ready_true = RepoFacts(
        cloned=True,
        token_ok=True,
        has_engine_config=True,
        env_ok=True,
        baseline_passed=True,
    )
    assert repo_readiness(facts_ready_true) is None

    # 7. all ready (baseline_passed=None, not checked yet)
    facts_ready_none = RepoFacts(
        cloned=True,
        token_ok=True,
        has_engine_config=True,
        env_ok=True,
        baseline_passed=None,
    )
    assert repo_readiness(facts_ready_none) is None


# ---------------------------------------------------------------------------
# Criterion 5: Purity
# ---------------------------------------------------------------------------


def test_purity() -> None:
    import inspect

    import ticket_engine.box_core as box_core_mod

    source = inspect.getsource(box_core_mod)

    # Asserts module docstring has WHY THIS EXISTS
    doc = box_core_mod.__doc__ or ""
    assert "WHY THIS EXISTS" in doc
    assert "snapshot-testable" in doc.lower() or "pure" in doc.lower()

    # Asserts datetime.now( does not appear in source
    assert "datetime.now(" not in source

    # Asserts none of forbidden modules appear in import lines
    forbidden = ["github", "jules", "agy", "local_worker", "subprocess", "urllib", "time"]
    for line in source.splitlines():
        line_clean = line.strip()
        if line_clean.startswith(("import ", "from ")):
            for bad in forbidden:
                # check as word/token in import line
                parts = line_clean.replace(",", " ").split()
                assert bad not in parts, f"Forbidden import '{bad}' found in: {line_clean}"


# ---------------------------------------------------------------------------
# Ticket 70: Fix attempts run out into escalation; escalated PR is left alone
# ---------------------------------------------------------------------------


def test_fix_attempts_at_budget_escalate_instead_of_fixing() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t = ticket(1, "ready-for-agent")
    pr = BoxPR(ticket_number=1, pr_number=101, ci_failed=True, fix_attempts=3)
    cfg = RepoConfig(max_fix_attempts=3)
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=cfg,
        paused=False,
        claims={1: "box"},
        open_prs=[pr],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    step = BoxCore.next_step(world)
    assert step == EscalateFixes(repo="org/repo-a", ticket_number=1, pr_number=101)


def test_escalate_fixes_beats_claiming_a_new_ticket() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t1 = ticket(1, "in-progress")
    t2 = ticket(2, "ready-for-agent")
    pr = BoxPR(ticket_number=1, pr_number=101, ci_failed=True, fix_attempts=3)
    cfg = RepoConfig(max_fix_attempts=3, daily_cap=5)
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t1, t2],
        config=cfg,
        paused=False,
        claims={1: "box"},
        open_prs=[pr],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
        starts_24h={"org/repo-a": 0},
        concurrency=1,
    )
    step = BoxCore.next_step(world)
    assert step == EscalateFixes(repo="org/repo-a", ticket_number=1, pr_number=101)


def test_escalated_pr_gets_neither_fix_nor_escalation() -> None:
    now = datetime.datetime(2026, 9, 26, 12, 10, tzinfo=datetime.UTC)
    t = ticket(1, "done")
    pr = BoxPR(ticket_number=1, pr_number=101, ci_failed=True, fix_attempts=3, escalated=True)
    cfg = RepoConfig(max_fix_attempts=3)
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t],
        config=cfg,
        paused=False,
        claims={1: "box"},
        open_prs=[pr],
    )
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=10),
        repos=[repo],
    )
    step = BoxCore.next_step(world)
    assert not isinstance(step, (FixCI, EscalateFixes))
    assert step == Wait(until=now + datetime.timedelta(minutes=world.poll_interval_minutes))


# ---------------------------------------------------------------------------
# Ticket 80: the box updates its own engine between runs
# ---------------------------------------------------------------------------

_NEW = "b" * 40
_OLD = "a" * 40


def test_engine_moved_gives_update_step() -> None:
    now = datetime.datetime(2026, 10, 8, 12, 0, tzinfo=datetime.UTC)
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=5),
        engine_head=_NEW,
        running_commit=_OLD,
    )
    assert BoxCore.next_step(world) == UpdateEngine(commit=_NEW)

    # Same commit, or either side unknown: no update.
    for head, running in ((_OLD, _OLD), ("", _OLD), (_NEW, "")):
        quiet = make_world(
            now=now,
            last_status_write=now - datetime.timedelta(minutes=5),
            engine_head=head,
            running_commit=running,
        )
        assert not isinstance(BoxCore.next_step(quiet), UpdateEngine)


def test_update_comes_after_write_status_and_before_quota_wait() -> None:
    now = datetime.datetime(2026, 10, 8, 12, 0, tzinfo=datetime.UTC)
    due = make_world(
        now=now,
        last_status_write=None,
        engine_head=_NEW,
        running_commit=_OLD,
        quota_retry_at=now + datetime.timedelta(hours=1),
    )
    assert BoxCore.next_step(due) == WriteStatus()

    waiting = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=5),
        engine_head=_NEW,
        running_commit=_OLD,
        quota_retry_at=now + datetime.timedelta(hours=1),
    )
    assert BoxCore.next_step(waiting) == UpdateEngine(commit=_NEW)


def test_bad_commit_is_not_updated_to() -> None:
    now = datetime.datetime(2026, 10, 8, 12, 0, tzinfo=datetime.UTC)
    world = make_world(
        now=now,
        last_status_write=now - datetime.timedelta(minutes=5),
        engine_head=_NEW,
        running_commit=_OLD,
        bad_commit=_NEW,
    )
    assert not isinstance(BoxCore.next_step(world), UpdateEngine)


def test_prune_step_is_chosen_once_a_day_per_repo() -> None:
    now = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=datetime.UTC)
    repo_a = BoxRepo(
        repo="org/repo-a",
        tickets=[],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
    )
    repo_b = BoxRepo(
        repo="org/repo-b",
        tickets=[],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
    )
    world_due = make_world(
        now=now,
        repos=[repo_a, repo_b],
        last_status_write=now - datetime.timedelta(minutes=5),
        last_prune={
            "org/repo-a": now - datetime.timedelta(hours=2),
            "org/repo-b": now - datetime.timedelta(hours=25),
        },
    )
    assert BoxCore.next_step(world_due) == PruneRepo(repo="org/repo-b")

    world_recent = make_world(
        now=now,
        repos=[repo_a, repo_b],
        last_status_write=now - datetime.timedelta(minutes=5),
        last_prune={
            "org/repo-a": now - datetime.timedelta(hours=2),
            "org/repo-b": now - datetime.timedelta(hours=2),
        },
    )
    assert not isinstance(BoxCore.next_step(world_recent), PruneRepo)


def test_prune_step_runs_while_waiting_for_quota() -> None:
    now = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=datetime.UTC)
    repo_a = BoxRepo(
        repo="org/repo-a",
        tickets=[],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
    )
    world = make_world(
        now=now,
        repos=[repo_a],
        last_status_write=now - datetime.timedelta(minutes=5),
        quota_retry_at=now + datetime.timedelta(hours=1),
        last_prune={},
    )
    assert BoxCore.next_step(world) == PruneRepo(repo="org/repo-a")


# ---------------------------------------------------------------------------
# Ticket 121: Circuit breaker
# ---------------------------------------------------------------------------


def test_breaker_pauses_a_repo_at_two_escalations_in_a_day() -> None:
    now = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=datetime.UTC)
    repo_two = BoxRepo(
        repo="org/repo-a",
        tickets=[],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
        escalation_times=(
            now - datetime.timedelta(hours=3),
            now - datetime.timedelta(hours=20),
        ),
    )
    world_two = make_world(
        now=now,
        repos=[repo_two],
        last_status_write=now - datetime.timedelta(minutes=5),
    )
    assert BoxCore.next_step(world_two) == PauseRepo(repo="org/repo-a")

    repo_one_old = BoxRepo(
        repo="org/repo-a",
        tickets=[],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
        escalation_times=(
            now - datetime.timedelta(hours=3),
            now - datetime.timedelta(hours=30),
        ),
    )
    world_one_old = make_world(
        now=now,
        repos=[repo_one_old],
        last_status_write=now - datetime.timedelta(minutes=5),
    )
    assert not isinstance(BoxCore.next_step(world_one_old), PauseRepo)


def test_breaker_ignores_escalations_from_before_the_resume() -> None:
    now = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=datetime.UTC)
    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
        escalation_times=(
            now - datetime.timedelta(hours=5),
            now - datetime.timedelta(hours=4),
        ),
        breaker_resumed_at=now - datetime.timedelta(hours=2),
    )
    world = make_world(
        now=now,
        repos=[repo],
        last_status_write=now - datetime.timedelta(minutes=5),
    )
    assert not isinstance(BoxCore.next_step(world), PauseRepo)

    paused_closed = BoxRepo(
        repo="org/repo-a",
        tickets=[],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
        breaker_paused=True,
        breaker_alert_open=False,
    )
    assert BoxCore.next_step(
        make_world(
            now=now,
            repos=[paused_closed],
            last_status_write=now - datetime.timedelta(minutes=5),
        )
    ) == ResumeRepo(repo="org/repo-a")


def test_breaker_paused_repo_claims_nothing_but_finishes_in_flight_work() -> None:
    now = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=datetime.UTC)
    t_claimed = ticket(1, "in-progress")
    t_ready = ticket(2, "ready-for-agent")
    repo_with_claim = BoxRepo(
        repo="org/repo-a",
        tickets=[t_claimed, t_ready],
        config=RepoConfig(),
        paused=False,
        claims={1: "box"},
        open_prs=[],
        breaker_paused=True,
        breaker_alert_open=True,
    )
    world_resume = make_world(
        now=now,
        repos=[repo_with_claim],
        last_status_write=now - datetime.timedelta(minutes=5),
    )
    assert BoxCore.next_step(world_resume) == ResumeClaim(repo="org/repo-a", ticket_number=1)

    repo_no_claim = BoxRepo(
        repo="org/repo-a",
        tickets=[t_ready],
        config=RepoConfig(),
        paused=False,
        claims={},
        open_prs=[],
        breaker_paused=True,
        breaker_alert_open=True,
    )
    world_no_claim = make_world(
        now=now,
        repos=[repo_no_claim],
        last_status_write=now - datetime.timedelta(minutes=5),
    )
    step = BoxCore.next_step(world_no_claim)
    assert not isinstance(step, ClaimTicket)
    assert isinstance(step, Wait)


def test_hand_claim_quiet_for_eight_hours_is_stale() -> None:
    from ticket_engine.box_core import StaleClaim, stale_claims

    now = datetime.datetime(2026, 12, 4, 18, 0, tzinfo=datetime.UTC)
    nine_hours_ago = now - datetime.timedelta(hours=9)
    seven_hours_ago = now - datetime.timedelta(hours=7)
    t1 = ticket(1, "ready-for-agent")
    t2 = ticket(2, "ready-for-agent")

    repo_stale = BoxRepo(
        repo="org/repo-a",
        tickets=[t1],
        config=RepoConfig(),
        paused=False,
        claims={1: ""},
        open_prs=[],
        claim_activity={1: nine_hours_ago},
    )
    assert stale_claims([repo_stale], now, 8) == [
        StaleClaim(repo="org/repo-a", ticket_number=1, since=nine_hours_ago)
    ]

    repo_fresh = BoxRepo(
        repo="org/repo-a",
        tickets=[t2],
        config=RepoConfig(),
        paused=False,
        claims={2: ""},
        open_prs=[],
        claim_activity={2: seven_hours_ago},
    )
    assert stale_claims([repo_fresh], now, 8) == []


def test_box_claims_and_resolved_claims_are_never_stale() -> None:
    from ticket_engine.box_core import stale_claims

    now = datetime.datetime(2026, 12, 4, 18, 0, tzinfo=datetime.UTC)
    twenty_hours_ago = now - datetime.timedelta(hours=20)
    t_unresolved = ticket(1, "ready-for-agent")
    t_done = ticket(2, "done")

    repo = BoxRepo(
        repo="org/repo-a",
        tickets=[t_unresolved, t_done],
        config=RepoConfig(),
        paused=False,
        claims={1: "box", 2: ""},
        open_prs=[],
        claim_activity={1: twenty_hours_ago, 2: twenty_hours_ago},
    )
    assert stale_claims([repo], now, 8) == []
