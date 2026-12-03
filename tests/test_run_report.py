"""Tests for the end-of-run dispatch report.

WHY THIS EXISTS
---------------
A run that starts nothing must say why: paused, a limit reached, or agent tickets
stuck behind `ready-for-developer` tickets. These tests build tickets through the
real parser (so statuses and blockers are read exactly as in production) and assert
on the report text a developer would read on the Actions summary page.

Faked: the GitHub and Jules clients. Real: the parser, LiveDispatcher, the CLI entry
point, and the summary file (a temp file standing in for $GITHUB_STEP_SUMMARY).
"""
from __future__ import annotations

import datetime
import pathlib

from ticket_engine.parser import Ticket, TicketParser
from ticket_engine.run_report import (
    RunFacts,
    build_run_report,
    find_duplicate_numbers,
    held_up_by,
    needs_you_table,
    write_step_summary,
)

REPO = "owner/repo"


def ticket(
    number: int,
    status: str,
    blocked_by: str = "None",
    effort: str = "effort-a",
    title: str | None = None,
) -> Ticket:
    """Parse a real ticket file body, the same way the dispatcher reads the repo."""
    title = title or f"Ticket {number}"
    text = f"# {number}: {title}\n\n**Status:** {status}\n\n**Blocked by:** {blocked_by}\n"
    path = pathlib.Path(".scratch") / effort / "issues" / f"{number:02d}-t.md"
    return TicketParser().parse_text(text, filename=path.name, path=path)


def epif_chain() -> list[Ticket]:
    """The shape that stalled the Slackbot repo: one developer ticket at the root."""
    return [
        ticket(38, "done"),
        ticket(36, "ready-for-developer", title="Commit the blank EPIF template"),
        ticket(37, "ready-for-agent", "36"),
        ticket(45, "ready-for-agent", "37, 38"),
        ticket(46, "ready-for-agent", "45"),
        ticket(41, "ready-for-agent", "45, 46"),
    ]


def table_row(report: str, number: int) -> str:
    rows = [ln for ln in report.splitlines() if ln.startswith(f"| {number:02d} |")]
    assert rows, f"no table row for {number:02d} in:\n{report}"
    return rows[0]


# --- pure report -----------------------------------------------------------


def test_developer_ticket_lists_everything_it_transitively_holds_up():
    tickets = epif_chain()
    assert held_up_by(36, tickets) == [37, 41, 45, 46]

    report = build_run_report(tickets, RunFacts(repo=REPO))

    assert "Needs you (`ready-for-developer`)" in report
    row = table_row(report, 36)
    assert "Commit the blank EPIF template" in row
    assert row.endswith("| 37, 41, 45, 46 |")


def test_needs_you_table_header_and_structure():
    report = build_run_report(epif_chain(), RunFacts(repo=REPO))
    assert "| Ticket | Title | Waiting on | Holding up |" in report
    assert "|---|---|---|---|" in report
    assert needs_you_table([]) == []
    assert needs_you_table([ticket(1, "ready-for-agent")]) == []


def test_needs_you_table_waiting_on_reuses_unfinished_blockers():
    tickets = [
        ticket(34, "ready-for-agent"),
        ticket(35, "in-progress"),
        ticket(36, "done"),
        ticket(43, "ready-for-developer", "34, 35, 36", title="Deploy"),
    ]
    report = build_run_report(tickets, RunFacts())
    assert (
        table_row(report, 43)
        == "| 43 | Deploy | 34 (ready-for-agent), 35 (in-progress) | — |"
    )


def test_needs_you_table_all_blockers_done_says_ready_now():
    report = build_run_report(epif_chain(), RunFacts())
    assert (
        table_row(report, 36)
        == "| 36 | Commit the blank EPIF template | ready now | 37, 41, 45, 46 |"
    )


def test_needs_you_table_missing_and_legacy_blockers():
    t48 = ticket(48, "ready-for-developer", "99", title="Make folder")
    t49 = ticket(49, "human-task", title="Earlier step")
    t50 = ticket(50, "ready-for-developer", "49", title="Bench step")
    report = build_run_report([t48, t49, t50], RunFacts())
    assert table_row(report, 48) == "| 48 | Make folder | 99 (no such ticket) | — |"
    assert table_row(report, 50) == "| 50 | Bench step | 49 (human-task) | — |"


def test_waiting_agent_tickets_name_the_unfinished_blocker_and_its_status():
    report = build_run_report(epif_chain(), RunFacts(repo=REPO))

    assert table_row(report, 37).endswith("| 36 (ready-for-developer) |")
    # 38 is done, so only 37 is named for 45.
    assert table_row(report, 45).endswith("| 37 (ready-for-agent) |")
    assert table_row(report, 41).endswith("| 45 (ready-for-agent), 46 (ready-for-agent) |")


def test_missing_blocker_is_named_as_missing():
    report = build_run_report([ticket(5, "ready-for-agent", "99")], RunFacts())
    assert table_row(report, 5).endswith("| 99 (no such ticket) |")


def test_started_ticket_is_listed_as_started_not_waiting():
    started = ticket(7, "ready-for-agent", title="Do the thing")
    report = build_run_report([started], RunFacts(started=[started]))

    assert "**Started 1 ticket(s):**" in report
    assert "- 07 Do the thing" in report
    assert "waiting on blockers" not in report


def test_duplicate_numbers_are_reported_with_both_files():
    a = ticket(34, "done", effort="purchase-path")
    b = ticket(34, "ready-for-developer", effort="bom-editing")

    assert find_duplicate_numbers([a, b, ticket(1, "done")]) == {34: [a, b]}
    report = build_run_report([a, b], RunFacts())
    assert "Duplicate ticket numbers" in report
    assert "`.scratch/purchase-path/issues/34-t.md`" in report
    assert "`.scratch/bom-editing/issues/34-t.md`" in report


def test_no_duplicate_section_when_numbers_are_unique():
    assert "Duplicate" not in build_run_report(epif_chain(), RunFacts())


def test_403_on_pause_variable_explains_the_missing_permission():
    report = build_run_report(
        [], RunFacts(pause_check_error="HTTP Error 403: Forbidden")
    )
    assert "Could not read `TICKET_ENGINE_PAUSED` (HTTP Error 403: Forbidden)" in report
    assert "Variables: Read and write" in report


def test_other_pause_read_errors_do_not_blame_permissions():
    report = build_run_report([], RunFacts(pause_check_error="timed out"))
    assert "Could not read `TICKET_ENGINE_PAUSED` (timed out)" in report
    assert "Variables: Read and write" not in report


def test_each_reached_limit_is_named_with_its_numbers():
    facts = RunFacts(
        jules_sessions_24h=95,
        jules_limit=100,
        jules_reserve=10,
        repo_starts_24h=3,
        daily_cap=3,
        concurrency=2,
        claims_in_flight=["claim/a/01", "claim/a/02"],
    )
    report = build_run_report([], facts)

    assert "Jules quota reserve reached: 5 session(s) left today, reserve is 10." in report
    assert "Daily cap reached: 3/3 starts in 24h." in report
    assert "Concurrency full: 2/2 tickets already claimed." in report


def test_limits_under_their_thresholds_are_not_flagged():
    facts = RunFacts(jules_sessions_24h=5, repo_starts_24h=1, daily_cap=10, concurrency=2)
    report = build_run_report([], facts)

    assert "🚦" not in report
    assert "starts in this repo (24h): 1/10" in report
    assert "claims in flight: 0/2" in report


def test_released_done_claim_names_ticket_and_ref():
    facts = RunFacts(released_done_claims=[(16, "claim/needs-you-waiting-on/16")])
    report = build_run_report([], facts)
    assert (
        "🧹 Ticket 16 is done; released its claim `claim/needs-you-waiting-on/16`."
        in report
    )


def test_kept_done_claim_names_ticket_ref_and_reason():
    facts = RunFacts(
        kept_done_claims=[
            (16, "claim/needs-you-waiting-on/16", "a live Jules session for this ticket is still open (RUNNING)")
        ]
    )
    report = build_run_report([], facts)
    assert (
        "⚠️ Ticket 16 is done but its claim `claim/needs-you-waiting-on/16` was kept: "
        "a live Jules session for this ticket is still open (RUNNING)." in report
    )


def test_paused_run_report_still_shows_released_done_claim():
    facts = RunFacts(paused=True, released_done_claims=[(16, "claim/needs-you-waiting-on/16")])
    report = build_run_report([], facts)
    assert "Repo is **paused**" in report
    assert (
        "🧹 Ticket 16 is done; released its claim `claim/needs-you-waiting-on/16`."
        in report
    )


def test_paused_repo_says_paused():
    report = build_run_report([], RunFacts(paused=True))
    assert "Repo is **paused**" in report


def test_legacy_status_is_reported_as_unreadable():
    report = build_run_report([ticket(25, "human-task")], RunFacts())
    assert "unreadable Status line" in report
    assert "25 `.scratch/effort-a/issues/25-t.md`: Unknown or legacy status 'human-task'" in report


# --- summary file ----------------------------------------------------------


def test_write_step_summary_appends_to_the_named_file(tmp_path: pathlib.Path):
    target = tmp_path / "summary.md"
    target.write_text("earlier step\n", encoding="utf-8")

    assert write_step_summary("## report\n", {"GITHUB_STEP_SUMMARY": str(target)}) is True
    assert target.read_text(encoding="utf-8") == "earlier step\n## report\n"


def test_write_step_summary_is_a_no_op_outside_actions(tmp_path: pathlib.Path):
    assert write_step_summary("## report\n", {}) is False
    assert list(tmp_path.iterdir()) == []


def test_build_run_report_renders_released_stale_claims():
    facts = RunFacts(
        repo="owner/repo",
        released_stale=[
            (5, "Stale box claim: no checkpoint in 8 hours"),
            (12, "Stale claim: no live Jules session and no ticket-branch commit in 12 hours"),
        ],
    )
    report = build_run_report([], facts)
    assert "**Released stale claims:**" in report
    assert "- 05 — Stale box claim: no checkpoint in 8 hours" in report
    assert "- 12 — Stale claim: no live Jules session and no ticket-branch commit in 12 hours" in report



def test_run_report_renders_box_available_line_after_zero_started():
    dt = datetime.datetime(2026, 9, 26, 3, 12, tzinfo=datetime.UTC)
    facts = RunFacts(
        repo=REPO,
        box_state="available",
        box_checked_in=dt,
        left_for_box=[ticket(21, "ready-for-agent"), ticket(22, "ready-for-agent")],
    )
    report = build_run_report([], facts)
    expected_block = (
        "**Started 0 tickets.**\n"
        "**Box:** available (checked in 2026-09-25 10:12 PM CDT). Left for the box: 21, 22."
    )
    assert expected_block in report


def test_run_report_renders_box_paused():
    facts = RunFacts(repo=REPO, box_state="paused")
    report = build_run_report([], facts)
    assert "**Box:** paused — overflow to Jules is on." in report


def test_run_report_renders_box_silent():
    dt = datetime.datetime(2026, 9, 26, 3, 12, tzinfo=datetime.UTC)
    facts = RunFacts(repo=REPO, box_state="silent", box_checked_in=dt)
    report = build_run_report([], facts)
    assert "**Box:** silent since 2026-09-25 10:12 PM CDT — overflow to Jules is on." in report


def test_run_report_renders_box_unreadable():
    facts = RunFacts(repo=REPO, box_state="unreadable")
    report = build_run_report([], facts)
    assert "**Box:** status unreadable — overflow to Jules is on." in report


def test_run_report_box_state_none_renders_no_box_line():
    facts = RunFacts(repo=REPO, box_state="none")
    report = build_run_report([], facts)
    assert "**Box:**" not in report


def test_run_report_times_are_central():
    summer = datetime.datetime(2026, 7, 1, 20, 11, tzinfo=datetime.UTC)
    winter = datetime.datetime(2026, 1, 15, 20, 11, tzinfo=datetime.UTC)
    avail = build_run_report(
        [], RunFacts(repo=REPO, box_state="available", box_checked_in=summer)
    )
    silent = build_run_report(
        [], RunFacts(repo=REPO, box_state="silent", box_checked_in=winter)
    )
    assert "**Box:** available (checked in 2026-07-01 3:11 PM CDT)." in avail
    assert "**Box:** silent since 2026-01-15 2:11 PM CST — overflow to Jules is on." in silent
    assert "UTC" not in avail
    assert "UTC" not in silent
