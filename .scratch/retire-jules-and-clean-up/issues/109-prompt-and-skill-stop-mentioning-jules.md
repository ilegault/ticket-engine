# 109: The worker prompt and skill stop mentioning Jules, and a claim always names its worker

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 108

**Deletes tests:** tests/test_prompt.py::test_skill_does_not_promise_jules_the_ci_output, tests/test_prompt.py::test_skill_tells_jules_to_run_every_gate_command_itself

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015 rules 1 and 4; ADR 0004 rule 6; ADR 0005 (Deletes tests)

**Read first:** `src/ticket_engine/prompt.py` (whole module); `src/ticket_engine/resources/ticket_skill.md`; `src/ticket_engine/dispatch.py` (`Handoff`, `insert_claimed_by`); `tests/test_prompt.py`; `tests/test_parser.py` (`test_parser_reads_claimed_by_jules`).

## What to build

Every worker's prompt is assembled from `prompt.py` and the bundled skill
`src/ticket_engine/resources/ticket_skill.md`. Both still talk to Jules.

- `src/ticket_engine/resources/ticket_skill.md`: delete section `## 6. If you are a Jules
  worker` and renumber later sections; reword every other Jules mention (the unattended
  rule near the top, "When running locally (outside of Jules)") so it speaks of "the
  worker" only. The rule that a worker never asks and escalates instead stays.
- `src/ticket_engine/prompt.py`: delete the handoff parameter and section of
  `assemble_prompt` and the import of `Handoff`; delete `Handoff` from `dispatch.py`.
  Rewrite the module docstring so it no longer mentions Jules. A prompt assembled without
  a handoff must stay byte-identical to today's.
- `src/ticket_engine/dispatch.py` `insert_claimed_by`: the `worker` parameter has no
  default and accepts only `"box"`; any other value raises `ValueError`. The parser still
  reads `Claimed-by: jules` without a finding (ADR 0015 rule 4); do not change
  `parser.py`.
- Rewrite in place, same names, the tests that assert the old Jules text:
  `test_ticket_skill_jules_section_and_escalation_format` and
  `test_bundled_skill_tells_jules_workers_to_update_the_ticket` in `tests/test_prompt.py`
  now assert the escalation format and the update-the-ticket rule without a Jules section;
  `test_assemble_prompt_without_handoff_is_byte_identical_to_no_handoff_arg` compares
  against a prompt assembled before this change, recorded as a fixture string in the test.
  Keep each file's assertion count from dropping.

The two tests authorised above assert text that only the Jules section held. `test_assemble_prompt_with_handoff_adds_section_before_final_step` is rewritten in
place under the same name to assert that `assemble_prompt` no longer accepts a `handoff`
argument (`TypeError`).

The skill and prompt are real in the tests; nothing is faked.

## Acceptance criteria

- [x] Test `test_bundled_skill_never_mentions_jules` in `tests/test_prompt.py`: `load_ticket_skill()` contains no `Jules` (any case) and still contains `escalat` and `## Comments`.
- [x] Test `test_assembled_prompt_never_mentions_jules` in `tests/test_prompt.py`: `assemble_prompt(...)` for a sample ticket contains no `Jules` (any case).
- [x] Test `test_insert_claimed_by_requires_box` in `tests/test_dispatch_core.py`: `insert_claimed_by(text, "box")` writes `**Claimed-by:** box` under `Status:` as today; `insert_claimed_by(text, "jules")` raises `ValueError`; calling it without a worker raises `TypeError`.
- [x] Test `test_parser_still_reads_an_old_jules_claim_without_a_finding` in `tests/test_parser.py`: a done ticket with `Claimed-by: jules` parses with `claimed_by == "jules"`, no findings, and `is_done()` true.
- [x] Existing tests still pass. (no test: CI's full suite)

## Out of scope

- `CONTEXT.md` and `docs/agents/issue-tracker.md` (ticket 113). `AGENTS.md` (the developer's).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_prompt.py tests/test_dispatch_core.py tests/test_parser.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

Summary (2026-12-03):
- Removed Jules section and remaining Jules wording from `src/ticket_engine/resources/ticket_skill.md`, renumbered section 6b to section 6, and kept the escalation brief format under `### Escalating`.
- Removed `Handoff` from `src/ticket_engine/dispatch.py` and `src/ticket_engine/prompt.py`, removed the `handoff` parameter from `assemble_prompt`, and updated docstrings in `prompt.py` so Jules is no longer mentioned.
- Updated `insert_claimed_by` in `src/ticket_engine/dispatch.py` to require `worker` with no default and raise `ValueError` for any value other than `"box"`.
- Added named tests (`test_bundled_skill_never_mentions_jules`, `test_assembled_prompt_never_mentions_jules`, `test_insert_claimed_by_requires_box`, `test_parser_still_reads_an_old_jules_claim_without_a_finding`), deleted only the two `Deletes tests:`-listed tests, and rewrote the superseded tests in place in `tests/test_prompt.py` and `tests/test_local_worker.py`.
- Local gate (`ruff check .`, `check_tests_first.py`, `pytest -q tests/test_prompt.py tests/test_dispatch_core.py tests/test_parser.py tests/test_local_worker.py::test_skill_6b_no_push_the_work_no_continue`): 58 passed.
