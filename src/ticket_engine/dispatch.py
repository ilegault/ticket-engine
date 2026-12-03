"""Pure dispatch core.

WHY THIS EXISTS
---------------
Phase 1 Spec §Implementation Decisions (Dispatch core), §Claims, and ADR 0001/0003
require that the dispatch core is a pure function: given a world snapshot, it returns
start actions with zero I/O (no network, no subprocess, no file writes, no clock reads).
Tunables (concurrency, daily cap, box silent hours) are read strictly from config.
This ensures every scheduling decision, dependency hold, concurrency gate, and
runner partition is testable reproducibly with static snapshots.

ADR 0015 removes Jules and retires the Action dispatcher: the box is the only
dispatcher, and `DispatchCore.evaluate` is used by the dry run, the box, and the
morning report to answer which tickets are on the frontier and what would start next.
`classify_box` remains the one definition of the box's state for the morning report.
`AUTO_REPLY_TEXT` remains for the box's waiting agy runs (ADR 0004 rules 2 and 6).

TICKET LINT (ADR 0005)
----------------------
A frontier ticket for which `ticket_lint.lint_ticket` finds problems is not started:
it would fail the integrity gate however well it is implemented. It is not removed
from the frontier, whose definition of blocked stays the single one in
`compute_frontier`; `DispatchResult.lint_held` names it for the reports.
"""
from __future__ import annotations

import datetime
import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ticket_engine.box_status import BoxState, BoxStatus
from ticket_engine.config import RepoConfig
from ticket_engine.parser import ParseFinding, Ticket
from ticket_engine.ticket_lint import lint_ticket

logger = logging.getLogger(__name__)


class NoBox:
    """Sentinel meaning the repo has no box configured."""

    def __repr__(self) -> str:
        return "NO_BOX"


NO_BOX = NoBox()



@dataclass(frozen=True)
class Claim:
    ref: str
    ticket_number: int
    effort: str = "phase-1"
    # Meaning widens to last progress time (ticket branch head, or fallback to claim branch head).
    last_commit_time: datetime.datetime | None = None
    has_live_session: bool = False
    claimed_by: str = ""  # "" means pre-Phase-2 claim and is treated as jules


@dataclass(frozen=True)
class PRHeadCommit:
    sha: str
    ci_failed: bool = False
    created_at: datetime.datetime | None = None


@dataclass(frozen=True)
class OpenPR:
    number: int
    branch: str
    ticket_number: int
    head_sha: str = ""
    is_draft: bool = False
    labels: tuple[str, ...] = ()
    failed_ci_count: int = 0
    head_commits: tuple[PRHeadCommit, ...] = ()
    jules_session_id: str | None = None
    ci_log_excerpt: str = ""


@dataclass(frozen=True)
class MergedPR:
    """A recently merged pull request, used by the morning report renderer."""

    number: int
    title: str
    ticket_number: int = 0
    merged_at: datetime.datetime | None = None


@dataclass(frozen=True)
class Handoff:
    """A checkpoint a released box ticket left behind, for Jules to continue (ADR 0006 rule 6)."""

    branch: str
    note: str


@dataclass(frozen=True)
class StartTicketAction:
    ticket: Ticket
    runner: str = "any"


AUTO_REPLY_TEXT = (
    "[ticket-engine auto-reply] No human is watching this session and nobody will answer "
    "questions in it. Do not ask for confirmation, approval, or feedback. Make the "
    "decision yourself from the ticket, its ADRs, and AGENTS.md, and carry on to the "
    "end: run the full gate, mark the ticket done, and finish so the pull request "
    "opens. If you are truly blocked (the ticket is ambiguous in a way that changes "
    "the result, or it needs bench work or a human judgement call), set the ticket's "
    "`Status:` to `blocked`, write the escalation brief under `## Comments`, and "
    "finish the session instead of waiting."
)


@dataclass(frozen=True)
class WorldSnapshot:
    tickets: Sequence[Ticket] = field(default_factory=list)
    claims: Sequence[Claim | str] | set[str] = field(default_factory=set)
    open_prs: Sequence[OpenPR | object] = field(default_factory=list)
    # Tickets that already have an open PR, by number. Unlike `open_prs` these take no
    # concurrency slot (a held PR waits for the developer); they are only never restarted.
    tickets_with_open_prs: frozenset[int] = frozenset()
    concurrency_limit: int = 2
    config: RepoConfig = field(default_factory=RepoConfig)
    repo_starts_last_24h: int = 0
    paused: bool = False
    now: datetime.datetime | None = None
    # Morning report fields: set by the live reporter, ignored by the dispatch core.
    repo_name: str = ""
    merged_prs: Sequence[MergedPR | object] = field(default_factory=list)
    box: BoxStatus | None | NoBox = NO_BOX
    box_status_error: str = ""


@dataclass(frozen=True)
class DispatchResult:
    frontier: list[Ticket]
    actions: list[object]
    skipped_windows_tickets: list[Ticket]
    findings: list[ParseFinding]
    # Frontier tickets not started because lint found they cannot land (ADR 0005).
    lint_held: list[Ticket] = field(default_factory=list)



def classify_box(
    box: BoxStatus | None | NoBox,
    now: datetime.datetime,
    box_silent_hours: int,
    repo: str | None = None,
) -> str:
    """Classify the box as ``none``, ``available``, ``paused``, ``silent`` or ``unreadable``.

    The one definition of the box's state (ADR 0006). The dispatcher's overflow gate
    and the morning report both call this, so the two never disagree about the box.
    ``NO_BOX`` means no box is configured; ``None`` means its status could not be read.
    """
    if isinstance(box, NoBox):
        return "none"
    if not isinstance(box, BoxStatus):
        return "unreadable"
    now_utc = now if now.tzinfo is not None else now.replace(tzinfo=datetime.UTC)
    if now_utc - box.checked_in_at >= datetime.timedelta(hours=box_silent_hours):
        return "silent"
    if box.state == BoxState.paused_by_developer:
        return "paused"
    if box.state in (BoxState.working, BoxState.idle):
        if repo and any(nr.repo.strip().lower() == repo.strip().lower() for nr in box.not_ready):
            return "paused"
        return "available"
    if box.state in (BoxState.paused_quota, BoxState.paused_weekly_cap, BoxState.login_expired):
        return "paused"
    return "unreadable"


def ticket_numbers_with_open_prs(
    head_refs: Iterable[str], tickets: Sequence[Ticket]
) -> frozenset[int]:
    """Numbers of the tickets that have an open PR, read from PR head branch names.

    Prefix match, not equality: Jules appends a session id to the slug
    (`ticket/<effort>-<NN>-<slug>-<session id>`). The trailing `-` in the prefix
    keeps ticket 20 from matching `...-200-...`.
    """
    refs = list(head_refs)
    return frozenset(
        ticket.number
        for ticket in tickets
        if any(
            ref.startswith(f"ticket/{ticket.effort or 'phase-1'}-{ticket.number:02d}-")
            for ref in refs
        )
    )


def is_ticket_claimed(ticket: Ticket, claims: Sequence[Claim | str] | set[str]) -> bool:
    """Check if a ticket is already claimed by any claim branch or identifier."""
    num_str_2 = f"{ticket.number:02d}"
    num_str = str(ticket.number)
    for c in claims:
        if isinstance(c, Claim):
            if c.ticket_number == ticket.number:
                return True
            c_str = c.ref
        else:
            c_str = str(c).strip()
        parts = c_str.split("/")
        if parts[-1] in (num_str_2, num_str):
            return True
        if c_str in (num_str_2, num_str):
            return True
    return False


def claim_precheck(ticket: Ticket | None, claim_refs: Sequence[str | Claim]) -> str:
    """Is this ticket still actually free to claim, against a live snapshot?

    Ticket 38: a session working outside the dispatcher's own loop (an ad hoc
    human/agent session) must check claimability against the live remote
    immediately before creating a claim branch, not rely on individual care.
    Reuses `is_ticket_claimed` rather than a second claimed-check (AGENTS.md
    §3 invariant 3's "never write a third copy" applies here too).

    Returns one of: "unreadable" (`ticket` is None), "already-done"
    (`ticket.is_done()`), "already-claimed" (not `ready-for-agent`, or a claim
    ref already names it), "claimable" otherwise.
    """
    if ticket is None:
        return "unreadable"
    if ticket.is_done():
        return "already-done"
    if ticket.status != "ready-for-agent" or is_ticket_claimed(ticket, claim_refs):
        return "already-claimed"
    return "claimable"


def assemble_escalation_brief(
    ticket: Ticket,
    branch: str,
    activities: Sequence[dict[str, Any] | str] | None = None,
    ci_log_excerpt: str = "",
    date: str | datetime.date | datetime.datetime | None = None,
    decision_needed: str | None = None,
) -> str:
    """Assemble an escalation brief matching the format defined in the ticket skill."""
    if date is not None:
        if isinstance(date, (datetime.date, datetime.datetime)):
            date_str = date.strftime("%Y-%m-%d")
        else:
            date_str = str(date)
    else:
        date_str = datetime.datetime.now(datetime.UTC).date().isoformat()

    # Extract goal from What to build
    goal = ""
    raw = ticket.raw_text or ""
    wtb_match = re.search(r"^(?:\*\*)?What to build:(?:\*\*)?\s*(.+)$", raw, re.MULTILINE | re.IGNORECASE)
    if wtb_match:
        full_wtb = wtb_match.group(1).strip()
        # First sentence or full line
        sentences = re.split(r"(?<=[.!?])\s+", full_wtb)
        goal = sentences[0].strip() if sentences else full_wtb
    if not goal:
        goal = ticket.title

    attempt_lines: list[str] = []
    if activities:
        for idx in range(1, 4):
            if idx - 1 < len(activities):
                act = activities[idx - 1]
                if isinstance(act, dict):
                    desc = act.get("description") or act.get("title") or f"Fix attempt {idx}"
                    res = act.get("result") or act.get("outcome") or "CI failed"
                    attempt_lines.append(f"Attempt {idx}: {desc} → {res}")
                elif isinstance(act, (tuple, list)) and len(act) == 2:
                    attempt_lines.append(f"Attempt {idx}: {act[0]} → {act[1]}")
                else:
                    attempt_lines.append(f"Attempt {idx}: {act}")
            else:
                attempt_lines.append(f"Attempt {idx}: Fix attempt {idx} → CI run failed")
    else:
        attempt_lines = [
            "Attempt 1: First fix attempt → CI failed",
            "Attempt 2: Second fix attempt → CI failed",
            "Attempt 3: Third fix attempt → CI failed",
        ]

    dec = decision_needed or "Three attempts failed to pass CI; review and determine necessary changes."

    parts = [
        f"## Escalation — {date_str}",
        f"Ticket: {ticket.number:02d} {ticket.title}   Branch: {branch}",
        f"Goal: {goal}",
        *attempt_lines,
        "Failing output (exact, trimmed to the relevant lines):",
        "```",
        ci_log_excerpt.strip(),
        "```",
        f"Decision needed: {dec}",
    ]
    return "\n".join(parts) + "\n"


def apply_escalation_to_ticket_text(ticket_text: str, brief: str) -> str:
    """Update ticket markdown content to Status: blocked and insert escalation brief."""
    # 1. Update status
    updated = re.sub(
        r"^((\*\*?)?Status:(\*\*?)\s*)[^\r\n]+",
        r"\g<1>blocked",
        ticket_text,
        flags=re.IGNORECASE | re.MULTILINE,
    )

    # 2. Add brief under ## Comments
    if re.search(r"^##\s+Comments", updated, re.MULTILINE | re.IGNORECASE):
        # Insert brief after ## Comments header
        updated = re.sub(
            r"^(##\s+Comments[^\r\n]*)",
            r"\1\n\n" + brief.strip(),
            updated,
            flags=re.MULTILINE | re.IGNORECASE,
        )
    else:
        updated = updated.rstrip() + f"\n\n## Comments\n\n{brief.strip()}\n"

    return updated


def insert_claimed_by(ticket_text: str, worker: str = "jules") -> str:
    """Insert or update a Claimed-by line directly under Status (ADR 0006 rule 4)."""
    if re.search(r"^(?:\*\*)?Claimed-by:", ticket_text, re.MULTILINE | re.IGNORECASE):
        return re.sub(
            r"^((\*\*?)?Claimed-by:(\*\*?)\s*)[^\r\n]+",
            rf"\g<1>{worker}",
            ticket_text,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    pattern = re.compile(
        r"^((\*\*?)?Status:(\*\*?)[^\r\n]*)(\r?\n\r?\n|\r?\n|$)",
        re.IGNORECASE | re.MULTILINE,
    )
    match = pattern.search(ticket_text)
    if match:
        status_line = match.group(1)
        sep = match.group(4) or "\n\n"
        insertion = f"**Claimed-by:** {worker}"
        return (
            ticket_text[: match.start()]
            + status_line
            + sep
            + insertion
            + sep
            + ticket_text[match.end() :]
        )
    return ticket_text



class DispatchCore:
    """Pure dispatch evaluator for ticket-engine."""

    def compute_frontier(self, snapshot: WorldSnapshot) -> list[Ticket]:
        ticket_map = {t.number: t for t in snapshot.tickets}

        frontier: list[Ticket] = []
        for ticket in snapshot.tickets:
            # Only ready-for-agent tickets can appear on the frontier
            if ticket.status != "ready-for-agent":
                continue

            # Check all blockers
            all_blockers_done = True
            for blocker_num in ticket.blocked_by:
                blocker = ticket_map.get(blocker_num)
                if blocker is None or not blocker.is_done():
                    all_blockers_done = False
                    break

            if all_blockers_done:
                frontier.append(ticket)

        # Sort first by number
        frontier.sort(key=lambda t: t.number)
        return frontier

    def evaluate(self, snapshot: WorldSnapshot) -> DispatchResult:
        frontier = self.compute_frontier(snapshot)

        # Gather all parse findings across all tickets
        all_findings: list[ParseFinding] = []
        for ticket in snapshot.tickets:
            all_findings.extend(ticket.findings)

        skipped_windows: list[Ticket] = []
        actions: list[object] = []

        cfg = snapshot.config
        concurrency = cfg.concurrency if snapshot.config else snapshot.concurrency_limit

        # 1. Check if repo is paused
        if snapshot.paused:
            return DispatchResult(
                frontier=frontier,
                actions=actions,
                skipped_windows_tickets=[t for t in frontier if t.runner == "windows"],
                findings=all_findings,
            )

        # 2. Check daily cap
        if snapshot.repo_starts_last_24h >= cfg.daily_cap:
            return DispatchResult(
                frontier=frontier,
                actions=actions,
                skipped_windows_tickets=[t for t in frontier if t.runner == "windows"],
                findings=all_findings,
            )

        # 3. Check available slots
        in_flight_count = len(snapshot.claims) + len(snapshot.open_prs)
        available_slots = max(0, concurrency - in_flight_count)

        remaining_cap = max(0, cfg.daily_cap - snapshot.repo_starts_last_24h)
        available_slots = min(available_slots, remaining_cap)

        open_pr_ticket_numbers = set(snapshot.tickets_with_open_prs) | {
            pr.ticket_number for pr in snapshot.open_prs if isinstance(pr, OpenPR)
        }
        lint_held: list[Ticket] = []
        for ticket in frontier:
            if ticket.runner == "windows":
                skipped_windows.append(ticket)
            elif is_ticket_claimed(ticket, snapshot.claims):
                continue
            elif ticket.number in open_pr_ticket_numbers:
                # A ticket with an open PR is never started again, whatever the PR's
                # labels; the PR holds no slot, so other tickets keep moving.
                continue
            elif lint_ticket(ticket):
                # ADR 0005: a ticket that cannot land as written is not started. It
                # stays on the frontier (one definition of blocked) and is reported.
                lint_held.append(ticket)
            else:
                if len(actions) < available_slots:
                    actions.append(
                        StartTicketAction(
                            ticket=ticket,
                            runner=ticket.runner,
                        )
                    )

        return DispatchResult(
            frontier=frontier,
            actions=actions,
            skipped_windows_tickets=skipped_windows,
            findings=all_findings,
            lint_held=lint_held,
        )

    dispatch = evaluate
