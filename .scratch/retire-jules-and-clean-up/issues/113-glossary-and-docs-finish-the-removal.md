# 113: The glossary and the issue-tracker doc finish the Jules removal

**Status:** done

**Runner:** any

**Auto-merge:** no

**Blocked by:** 109

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015 rule 4; ADR 0001 check 4 (held)

**Read first:** `CONTEXT.md` (the **Quota reserve** and **Claim** entries); `docs/agents/issue-tracker.md`; `tests/test_phase2_docs.py`; `tests/test_sonnet_fallback_docs.py`.

## What to build

Two documentation tests still pin Jules-era wording, so the planner left it in place.
Remove the wording and rewrite the tests in place.

- `CONTEXT.md`, the **Quota reserve** entry: drop the sentence `Jules: never start a
  session when fewer than 10 of the rolling-24-hour allowance remain.` Keep the
  local-worker sentence word for word (`test_context_quota_reserve_extended_not_replaced`
  in `tests/test_sonnet_fallback_docs.py` asserts it).
- `docs/agents/issue-tracker.md`: replace the line
  ``- A `Claimed-by:` line (`box` or `jules`) is written under `Status:` when a worker claims the ticket. Workers keep it; status words are unchanged.``
  with
  ``- A `Claimed-by: box` line is written under `Status:` when the box claims the ticket. A hand session writes none. Older done tickets may read `Claimed-by: jules`, which stays valid but is never written again. Status words are unchanged.``
  and reword any other Jules mention in that file the same way.
- In `tests/test_phase2_docs.py`, rewrite in place, same names:
  `test_context_quota_reserve_no_pre_flight_for_local_worker` keeps its `20%` and
  local-worker assertions and asserts the Jules sentence is **absent**;
  `test_issue_tracker_documents_claimed_by` asserts the new line above.

It changes `CONTEXT.md` and is held for the developer.

## Acceptance criteria

- [x] Test `test_context_has_no_jules_quota_sentence` in `tests/test_phase2_docs.py`: `CONTEXT.md` contains no `rolling-24-hour allowance`, and the only `jules` (any case) left in it is inside the **Claim** entry's `Claimed-by: jules` sentence.
- [x] Test `test_issue_tracker_says_only_the_box_writes_claimed_by` in `tests/test_phase2_docs.py`: `docs/agents/issue-tracker.md` contains the new line verbatim and no `` (`box` or `jules`) ``.
- [x] Existing tests still pass. (no test: CI's full suite)

## Out of scope

- `AGENTS.md`: the developer's file (ticket 123 lists its Jules passages).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_phase2_docs.py tests/test_sonnet_fallback_docs.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

### 2026-12-03
- Removed the Jules quota-reserve sentence from `CONTEXT.md` (**Quota reserve** entry), keeping the local-worker and Sonnet fallback sentences intact.
- Updated `docs/agents/issue-tracker.md` to state that `Claimed-by: box` is written only by the box, hand sessions write none, and older `Claimed-by: jules` lines stay valid but are never written again.
- Rewrote `test_context_quota_reserve_no_pre_flight_for_local_worker` and `test_issue_tracker_documents_claimed_by` in place in `tests/test_phase2_docs.py`, and added `test_context_has_no_jules_quota_sentence` and `test_issue_tracker_says_only_the_box_writes_claimed_by` (both seen failing before the doc edits, then passing).
- Local gate passed: `ruff check .`, `python scripts/check_tests_first.py`, `pytest -q tests/test_phase2_docs.py tests/test_sonnet_fallback_docs.py` (8 passed).
