# 122: The box status issue lists stale claims and breaker-paused repos as needing the developer

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 121

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0016 rule 5; ADR 0015 rule 3; ADR 0007 (fixed template)

**Read first:** `src/ticket_engine/box_status.py` (`BoxStatus`, `render_box_status`, `parse_box_status`); `src/ticket_engine/box_core.py`; `src/ticket_engine/box_worker.py` (`list_box_claims` use and status writing); `src/ticket_engine/prune.py` (`is_resolved`, `OpenPull`); `tests/test_box_status.py` (the existing CDT/CST round-trip test to copy).

## What to build

Nothing releases a stale claim (ADR 0016), so the developer must see it. The box status
issue gains two fixed-template lines.

- `src/ticket_engine/box_core.py`: pure
  `stale_claims(repos, now, hours) -> list[StaleClaim]`, `StaleClaim(repo: str,
  ticket_number: int, since: datetime)`: every claim in `BoxRepo.claims` whose claimant
  is not `box`, whose ticket is not resolved (`prune.is_resolved`, with the repo's open
  pulls), and whose last activity is at least `hours` old. `BoxRepo` gains
  `claim_activity: dict[int, datetime]` (last commit time per claimed ticket) and
  `open_pulls: tuple[prune.OpenPull, ...] = ()`. `hours` is `box_stale_claim_hours`.
- `src/ticket_engine/box_worker.py`: fills `claim_activity` from
  `GitHubClient.get_branch_head_time` of the ticket's `ticket/<effort>-<NN>-...` branch,
  or of its claim branch when there is none; fills `open_pulls`.
- `src/ticket_engine/box_status.py`: `BoxStatus` gains `stale_claims` and
  `breaker_paused: list[str]`. `render_box_status` adds
  `Needs you (stale claims): owner/name #61 since <Central time>, ...` (or `none`) and
  `Paused by the circuit breaker: owner/name, ...` (or `none`); `parse_box_status` reads
  both back. Repo names, ticket numbers and times only.

Nothing in this ticket deletes, releases or writes to a claim.

## Acceptance criteria

- [x] Test `test_hand_claim_quiet_for_eight_hours_is_stale` in `tests/test_box_core.py`: a claim with no `Claimed-by` and activity 9 hours ago on an unresolved ticket is listed; at 7 hours it is not.
- [x] Test `test_box_claims_and_resolved_claims_are_never_stale` in `tests/test_box_core.py`: a `box` claim 20 hours quiet, and a hand claim on a resolved ticket 20 hours quiet, are not listed.
- [x] Test `test_status_issue_round_trips_stale_claims_and_paused_repos` in `tests/test_box_status.py`: render then parse returns the same `stale_claims` and `breaker_paused`, in CDT and in CST.
- [x] Test `test_status_issue_says_none_when_nothing_needs_the_developer` in `tests/test_box_status.py`: both lines end in `none`.
- [x] Test `test_box_never_writes_to_a_stale_claim` in `tests/test_box_worker.py`: a loop tick with one stale hand claim makes no `delete_branch`, `commit_file_change` or `close_issue` call naming it.

## Out of scope

- Releasing anything (only `engine-prune --release`, ticket 117).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_box_core.py tests/test_box_status.py tests/test_box_worker.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

2026-12-04: Implemented stale-claim and breaker-paused reporting on the box status issue.
- `box_status.py`: added `StaleClaim`, `BoxStatus.stale_claims`, `BoxStatus.breaker_paused`, and fixed-template rendering/parsing for `Needs you (stale claims): ...` and `Paused by the circuit breaker: ...`.
- `box_core.py`: added `claim_activity` and `open_pulls` to `BoxRepo`, and pure `stale_claims(repos, now, hours)` using `prune.is_resolved`.
- `box_worker.py`: populated `claim_activity` (from `ticket/<effort>-<NN>-...` head time, falling back to `claim/<effort>/<NN>`) and `open_pulls`, and wired `stale_claims` and `breaker_paused` into `_current_box_status`.
- Tests: `test_hand_claim_quiet_for_eight_hours_is_stale`, `test_box_claims_and_resolved_claims_are_never_stale`, `test_status_issue_round_trips_stale_claims_and_paused_repos`, `test_status_issue_says_none_when_nothing_needs_the_developer`, `test_box_never_writes_to_a_stale_claim`, plus updated `render_box_status` / allowlist tests in `tests/test_box_status.py`.
