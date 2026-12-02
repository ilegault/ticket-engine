# 114: Prune core: the one rule for a resolved ticket, and the plan for its GitHub leftovers

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** None (can start immediately)

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0016 rules 1, 3 and 4; ADR 0002; AGENTS.md §3 (cores are pure)

**Read first:** `src/ticket_engine/dispatch.py` (`ticket_numbers_with_open_prs`: prior art for matching branches to tickets); `src/ticket_engine/box_status.py` (`parse_escalation_issue_title`, `render_escalation_issue`); `src/ticket_engine/parser.py` (`Ticket`, `TicketParser.parse_text`); `tests/test_dispatch_core.py` for building tickets through the parser.

## What to build

A new pure core, `src/ticket_engine/prune.py`, decides what a repo's GitHub side may lose.
It is the **only** definition of *resolved* (`CONTEXT.md`): the prune command, the
cleanup workflow and the box all call it, and nothing else re-implements it. It is
pure (no network, no subprocess, no file or clock reads) because every caller must be
testable from a static snapshot.

Data (frozen dataclasses, exact names):

- `OpenPull(number: int, head: str)`, `EscalationIssue(number: int, title: str)`.
- `PruneWorld(tickets: tuple[Ticket, ...], claim_branches: tuple[str, ...],
  ticket_branches: tuple[str, ...], open_pulls: tuple[OpenPull, ...],
  escalation_issues: tuple[EscalationIssue, ...])`. `tickets` are parsed from the
  default branch.
- Actions: `DeleteRemoteBranch(branch: str, ticket: str)`,
  `CloseIssue(number: int, ticket: str, comment: str)`.
  `Kept(target: str, ticket: str, reason: str)`.
  `PrunePlan(actions: tuple, kept: tuple[Kept, ...])`.
  `ticket` is the label `<effort>/<NN>` (two-digit minimum, e.g. `add-repo/61`).

Functions:

- `is_resolved(ticket: Ticket, open_pulls) -> bool`: `ticket.is_done()` and no open
  pull's head is `claim/<effort>/<NN>` or starts with `ticket/<effort>-<NN>-`.
- `plan_prune(world) -> PrunePlan`:
  - a claim `claim/<effort>/<NN>`: deleted if its ticket exists and is resolved; else
    kept with reason `orphan claim` (no such ticket on the default branch), `escalated`
    (an open escalation issue names it), `open PR` (done with an open pull), or
    `not done`.
  - a ticket branch: matched to a ticket only by the prefix
    `ticket/<effort>-<NN>-` of a ticket that exists (effort names contain hyphens, so
    never parse the branch name on its own); deleted if that ticket is resolved and no
    open pull has it as head; unmatched branches are kept with `orphan ticket branch`.
  - an open escalation issue: matched only through `box_status.parse_escalation_issue_title`;
    closed with comment `Closed by engine-prune: ticket <effort>/<NN> is done on the
    default branch and has no open PR.` if resolved; else kept (`escalated`); a title that
    does not parse is kept with `unrecognised title`.
  - Order: issues closed before branches are deleted; within a kind, by ticket label.
- `render_prune_plan(plan, *, applied: bool) -> str`: first line
  `engine-prune dry run: nothing was changed` or `engine-prune applied`; a `Remote:`
  section with one line per action (`delete branch <name> (<ticket>)`,
  `close issue #<n> (<ticket>)`) then one per kept item (`keep <target> (<ticket>): <reason>`);
  `nothing to do` when both are empty. Fixed text only; no issue titles or bodies are
  echoed (ADR 0002).

Tests build tickets through the real parser and call the real core. Nothing is faked.

## Acceptance criteria

- [x] Test `test_resolved_ticket_loses_its_claim_branch_and_escalation_issue` in `tests/test_prune.py`: ticket `add-repo/61` done, no open pull, with `claim/add-repo/61`, `ticket/add-repo-61-box-checks` and an open issue titled `Escalation: add-repo-61 box-checks`; the plan is exactly: `CloseIssue` for that issue with the stated comment, then `DeleteRemoteBranch` for the ticket branch, then one for the claim, and nothing is kept.
- [x] Test `test_unresolved_ticket_keeps_everything_with_a_reason` in `tests/test_prune.py`: one ready ticket with an open escalation issue (kept `escalated`), one done ticket with an open pull (kept `open PR`), one ready ticket (kept `not done`): no action names any of them.
- [x] Test `test_orphan_claim_and_orphan_ticket_branch_are_listed_never_deleted` in `tests/test_prune.py`: `claim/old/07` and `ticket/old-07-x` with no ticket 07 are kept with `orphan claim` and `orphan ticket branch`.
- [x] Test `test_ticket_branch_of_a_hyphenated_effort_matches_by_prefix` in `tests/test_prune.py`: efforts `phase-1` (ticket 03, done) and `phase` (ticket 1, not done) with branch `ticket/phase-1-03-slug`: it is deleted as `phase-1/03`.
- [x] Test `test_prune_plan_text_lists_actions_then_kept_items` in `tests/test_prune.py`: the rendered dry run for the first scenario equals an exact expected string starting `engine-prune dry run: nothing was changed`; an empty plan renders `nothing to do`.
- [x] Test `test_prune_core_does_no_io` in `tests/test_prune.py`: the source of `src/ticket_engine/prune.py` imports none of `urllib`, `subprocess`, `socket`, `os`, and does not call `open(` or `datetime.now`.

## Out of scope

- Running git or GitHub (ticket 115), local worktrees and branches (ticket 116), releases (ticket 117).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_prune.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

### 2026-12-02 — Completed

- Added pure prune core in `src/ticket_engine/prune.py` (`OpenPull`, `EscalationIssue`, `PruneWorld`, `DeleteRemoteBranch`, `CloseIssue`, `Kept`, `PrunePlan`, `is_resolved`, `plan_prune`, `render_prune_plan`).
- Added `tests/test_prune.py` covering all six named tests (`test_resolved_ticket_loses_its_claim_branch_and_escalation_issue`, `test_unresolved_ticket_keeps_everything_with_a_reason`, `test_orphan_claim_and_orphan_ticket_branch_are_listed_never_deleted`, `test_ticket_branch_of_a_hyphenated_effort_matches_by_prefix`, `test_prune_plan_text_lists_actions_then_kept_items`, `test_prune_core_does_no_io`).
- Verified `python -m ruff check .`, `python scripts/check_tests_first.py`, and `python -m pytest -q tests/test_prune.py` (6 passed).
