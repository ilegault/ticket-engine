"""Tests for how the dispatcher reads Jules sessions.

WHY THIS EXISTS
---------------
1. The dispatcher only counted made-up state names (RUNNING, ACTIVE, PENDING) as
   live, so a Jules session that was PLANNING or waiting on a question looked dead
   and its claim could be released under it. Every non-terminal Jules state must
   count as live; COMPLETED and FAILED must not.
2. The per-repo daily cap counted every session in the Jules list (any repo, any
   age), so once ten sessions existed anywhere, the repo could never start another
   ticket and the merge -> dispatch cycle stopped. Only this repo's sessions from
   the last 24 hours may count.
"""
from __future__ import annotations

import datetime

import pytest

from ticket_engine.dispatch import (
    Claim,
    DispatchCore,
    ReleaseClaimAction,
    WorldSnapshot,
    count_repo_starts,
    is_live_session_state,
)
from ticket_engine.parser import Ticket

REPO = "owner/Slackbot"
# Real clock, not a fixed date: the live-dispatch tests below count sessions against
# datetime.now(), so a fixed NOW drifts out of the 24h window and the cap test rots.
NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0)


def make_ticket(number: int, status: str = "ready-for-agent") -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        slug=f"ticket-{number}",
        status=status,
        runner="any",
        effort="phase-1",
        blocked_by=[],
    )


def session(state: str = "COMPLETED", number: int = 40, repo: str = REPO, hours_ago: float = 1) -> dict:
    created = NOW - datetime.timedelta(hours=hours_ago)
    return {
        "name": f"sessions/{number}{hours_ago}",
        "state": state,
        "title": f"phase-1-{number:02d}: Some ticket",
        "sourceContext": {"source": f"sources/github/{repo}"},
        "createTime": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


@pytest.mark.parametrize(
    "state",
    [
        "QUEUED",
        "PLANNING",
        "AWAITING_PLAN_APPROVAL",
        "AWAITING_USER_FEEDBACK",
        "IN_PROGRESS",
        "PAUSED",
        "awaiting_user_feedback",
    ],
)
def test_every_non_terminal_jules_state_is_live(state):
    assert is_live_session_state(state) is True


@pytest.mark.parametrize("state", ["COMPLETED", "FAILED", "", None, "STATE_UNSPECIFIED"])
def test_terminal_and_unknown_states_are_not_live(state):
    assert is_live_session_state(state) is False


def _stale_claim_snapshot(state: str) -> WorldSnapshot:
    claim = Claim(
        ref="claim/phase-1/40",
        ticket_number=40,
        last_commit_time=NOW - datetime.timedelta(hours=30),
    )
    return WorldSnapshot(
        tickets=[make_ticket(40, status="in-progress")],
        claims=[claim],
        jules_sessions=[session(state)],
        now=NOW,
    )


def test_waiting_session_keeps_its_claim_from_being_released_as_stale():
    result = DispatchCore().evaluate(_stale_claim_snapshot("AWAITING_USER_FEEDBACK"))
    assert not [a for a in result.actions if isinstance(a, ReleaseClaimAction)]


def test_finished_session_does_not_protect_a_stale_claim():
    result = DispatchCore().evaluate(_stale_claim_snapshot("COMPLETED"))
    released = [a.claim_ref for a in result.actions if isinstance(a, ReleaseClaimAction)]
    assert released == ["claim/phase-1/40"]


# --- per-repo daily start count -------------------------------------------


def test_count_repo_starts_counts_only_this_repo_in_the_window():
    sessions = [
        session(repo=REPO, hours_ago=1),
        session(repo=REPO, hours_ago=23),
        session(repo=REPO, hours_ago=25),  # too old
        session(repo="owner/TDS-T8", hours_ago=1),  # other repo
        session(repo="owner/Slackbot-archive", hours_ago=1),  # prefix, not the repo
    ]
    assert count_repo_starts(sessions, repo=REPO, now=NOW, hours=24) == 2


def test_count_repo_starts_ignores_sessions_without_a_usable_timestamp():
    bad = session()
    bad["createTime"] = "not-a-time"
    missing = session()
    del missing["createTime"]
    assert count_repo_starts([bad, missing], repo=REPO, now=NOW, hours=24) == 0
