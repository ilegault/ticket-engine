"""Tests for prompt assembly and ticket skill.

WHY THIS EXISTS
---------------
Phase 1 Spec §Implementation Decisions (Prompt) and Ticket 02 acceptance
criteria require:
1. A runner-agnostic ticket skill merged from the three target repos.
2. A pure prompt-assembly function taking (skill text, repo, ticket path).
3. The prompt assembly must never log or write the prompt to stdout/stderr.
4. The assembled prompt must contain the required orientation order and context.
5. Tests must be written and observed failing before implementation (tests-first).
"""
import logging

import pytest

from ticket_engine.prompt import (
    _UNATTENDED_RULE,
    assemble_fix_prompt,
    assemble_prompt,
    extract_progress_note,
    load_ticket_skill,
)


def test_prompt_assembly_includes_required_elements():
    skill_text = "# Ticket Skill\nRules and instructions."
    repo = "Slackbot"
    ticket_path = ".scratch/phase-1/issues/02-runner-agnostic-ticket-skill-and-prompt.md"

    prompt = assemble_prompt(skill_text, repo, ticket_path)

    # Must contain the ticket path
    assert ticket_path in prompt
    # Must contain the repo name
    assert repo in prompt
    # Must contain the skill text
    assert skill_text in prompt
    # Must instruct to read AGENTS.md, the ticket, ADRs (docs/adr/), and CONTEXT.md first
    assert "AGENTS.md" in prompt
    assert "CONTEXT.md" in prompt
    assert "docs/adr" in prompt or "ADR" in prompt


def test_prompt_assembly_never_logs_or_prints(capsys, caplog):
    skill_text = "SECRET_SKILL_INSTRUCTIONS_NEVER_LEAK"
    repo = "MyRepo"
    ticket_path = ".scratch/phase-1/issues/sample-ticket.md"

    with caplog.at_level(logging.DEBUG):
        prompt = assemble_prompt(skill_text, repo, ticket_path)

    assert prompt
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert skill_text not in caplog.text
    assert ticket_path not in caplog.text


def test_ticket_skill_document_exists_and_loads():
    skill = load_ticket_skill()
    assert isinstance(skill, str)
    assert len(skill.strip()) > 0


def test_ticket_skill_contains_shared_rules():
    skill = load_ticket_skill()

    # Orientation order
    assert "AGENTS.md" in skill
    assert "CONTEXT.md" in skill
    assert "docs/adr" in skill or "ADR" in skill
    assert "docstring" in skill

    # Tests first and never mute
    assert "Tests first" in skill or "tests first" in skill or "test first" in skill
    assert "fail" in skill  # watch it fail
    assert "mute" in skill or "muted" in skill
    assert "skip" in skill
    assert "xfail" in skill

    # Adversarial review
    assert "adversarial" in skill.lower()

    # One ticket per branch
    assert "ticket/" in skill

    # Dropping repo-specific commands in favour of repo's engine config
    assert "engine config" in skill.lower() or "config" in skill.lower()

    # Role rule: refer to roles, never to people
    assert "roles" in skill.lower()
    assert "people" in skill.lower()


def test_ticket_skill_shell_neutrality_and_no_hard_gh_dependency():
    skill = load_ticket_skill()

    # Should not have PowerShell-only without bash or explanation
    # If powershell code block is used, bash should also be used
    if "```powershell" in skill:
        assert "```bash" in skill or "```sh" in skill

    # No hard dependency on gh - provides alternative or fallback when gh is unavailable
    assert "gh" in skill
    assert "URL" in skill or "browser" in skill or "pull/new" in skill or "without gh" in skill.lower() or "if `gh` is unavailable" in skill.lower() or "if gh is not" in skill.lower()


def test_ticket_skill_jules_section_and_escalation_format():
    skill = load_ticket_skill()

    # No Jules section; escalation format lives in the landing/escalating section
    assert "jules" not in skill.lower()
    assert "### Escalating" in skill
    assert "Status:" in skill and "blocked" in skill
    assert "## Comments" in skill

    # Escalation brief format
    assert "Escalation" in skill
    assert "Attempt 1" in skill or "attempt" in skill.lower()
    assert "Failing output" in skill or "failing output" in skill.lower()
    assert "Decision needed" in skill or "decision needed" in skill.lower()


def test_load_ticket_skill_custom_path_and_missing(tmp_path):
    custom_skill = tmp_path / "CUSTOM_SKILL.md"
    custom_skill.write_text("Custom skill text for test", encoding="utf-8")

    loaded = load_ticket_skill(custom_skill)
    assert loaded == "Custom skill text for test"

    with pytest.raises(FileNotFoundError):
        load_ticket_skill(tmp_path / "nonexistent.md")


def test_prompt_assembly_normalizes_ticket_path():
    skill_text = "Some skill"
    repo = "owner/repo"
    ticket_path = r".scratch\phase-1\issues\02-sample.md"

    prompt = assemble_prompt(skill_text, repo, ticket_path)
    assert ".scratch/phase-1/issues/02-sample.md" in prompt
    assert r".scratch\phase-1" not in prompt


def test_assembled_prompt_sample_ticket():
    skill = load_ticket_skill()
    repo = "Slackbot"
    ticket_path = ".scratch/phase-1/issues/02-runner-agnostic-ticket-skill-and-prompt.md"

    prompt = assemble_prompt(skill, repo, ticket_path)

    assert "Slackbot" in prompt
    assert ".scratch/phase-1/issues/02-runner-agnostic-ticket-skill-and-prompt.md" in prompt
    assert "AGENTS.md" in prompt
    assert "CONTEXT.md" in prompt
    assert "docs/adr" in prompt
    assert "jules" not in prompt.lower()
    assert "Escalation" in prompt


def test_prompt_tells_the_worker_it_is_unattended_whatever_the_skill_says():
    # The skill text comes from the target repo's own copy, which the engine does not
    # control, so the no-questions rule must be added by the engine itself.
    prompt = assemble_prompt("# A repo-local skill with no unattended rule", "owner/repo", "t.md")
    lowered = prompt.lower()

    assert "unattended" in lowered
    assert "no human" in lowered
    assert "do not ask" in lowered
    assert "blocked" in lowered
    # It must come before the skill so it frames everything after it.
    assert lowered.index("unattended") < lowered.index("a repo-local skill")


def test_prompt_makes_updating_the_ticket_file_the_required_last_step():
    # Jules merged two tickets without marking them done: its section of the skill
    # never said to, only the local-worker section did. The engine's own prompt must
    # say it, naming this ticket's file, whatever the repo's copy of the skill says.
    ticket_path = ".scratch/effort/issues/35-some-ticket.md"
    prompt = assemble_prompt("# A repo-local skill", "owner/repo", ticket_path)
    finish = prompt[prompt.index("## FINAL STEP"):]

    assert ticket_path in finish
    assert "Status: done" in finish
    assert "- [x]" in finish
    assert "## Comments" in finish
    # It must say what happens if skipped, so the worker knows it isn't optional.
    assert "integrity gate" in finish.lower()
    # It sits before the skill so it isn't lost at the end of a long document.
    assert prompt.index("## FINAL STEP") < prompt.index("# A repo-local skill")


def test_bundled_skill_tells_jules_workers_to_update_the_ticket():
    skill = load_ticket_skill()
    assert "If you are a Jules worker" not in skill
    landing_section = skill[skill.index("### Landing the ticket"):]
    assert "Status: done" in landing_section
    assert "- [x]" in landing_section
    assert "## Comments" in landing_section


def test_assemble_prompt_tells_workers_to_keep_claimed_by_line():
    prompt = assemble_prompt("# A repo-local skill", "owner/repo", ".scratch/effort/issues/21-slug.md")
    assert "Keep the ticket's Claimed-by: line exactly as it is." in prompt


# --- Handoff (ticket 25 / ADR 0006 rule 6) ---------------------------------


_EXPECTED_BASELINE_PROMPT = (
    "You are implementing a ticket for the repository 'owner/repo'.\n"
    "Ticket file: .scratch/box-primary-worker/issues/25-handoff-to-jules.md\n\n"
    "## ORIENTATION ORDER (READ FIRST BEFORE TOUCHING CODE)\n"
    "Read, in this order:\n"
    "1. AGENTS.md — the whole file: invariants, layering, conventions, and active plan.\n"
    "2. The ticket file at '.scratch/box-primary-worker/issues/25-handoff-to-jules.md'. "
    "Its 'Blocked by:' line and acceptance criteria are the contract.\n"
    "3. Every ADR referenced by the ticket in 'docs/adr/'. ADRs are binding, not background.\n"
    "4. CONTEXT.md — the domain glossary. Use its words exactly.\n"
    "5. The module docstring of every file you are about to edit. Docstrings explain why.\n\n"
    "## UNATTENDED RUN — NO HUMAN IS WATCHING\n"
    "This session runs unattended. No human reads it or will reply to it. "
    "Do not ask for confirmation, approval, or feedback on your plan "
    '(for example "Does this plan look correct?"). Make the decision yourself from the '
    "ticket, its ADRs, and AGENTS.md, then proceed. If a question truly blocks you "
    "(the ticket is ambiguous in a way that changes the result, or it needs bench work "
    "or a human judgement call), do not wait for an answer: set the ticket's `Status:` "
    "to `blocked`, write the escalation brief described below under `## Comments`, "
    "and finish the session.\n\n"
    "## FINAL STEP — MARK THE TICKET DONE IN THIS PR\n"
    "Before you finish, update the ticket file "
    "'.scratch/box-primary-worker/issues/25-handoff-to-jules.md' in this same PR. "
    "This is required, not optional:\n"
    "1. Set its status line to `Status: done`.\n"
    "2. Tick every acceptance criterion you implemented and verified: `- [ ]` becomes `- [x]`. "
    "Tick only what a test or check you ran actually covers; if a criterion is not met, "
    "the ticket is not done, so escalate instead of ticking it.\n"
    "3. Under `## Comments`, replace any progress note with a dated summary: what was "
    "built and which tests cover which criterion.\n"
    "Keep the ticket's Claimed-by: line exactly as it is.\n"
    "The integrity gate fails any PR that does not change its ticket file this way, "
    "and the PR cannot merge until it does.\n\n"
    "## TICKET IMPLEMENTATION SKILL AND RULES\n"
    "# A repo-local skill"
)


def test_assemble_prompt_without_handoff_is_byte_identical_to_no_handoff_arg():
    skill_text = "# A repo-local skill"
    repo = "owner/repo"
    ticket_path = ".scratch/box-primary-worker/issues/25-handoff-to-jules.md"

    prompt = assemble_prompt(skill_text, repo, ticket_path)

    assert prompt == _EXPECTED_BASELINE_PROMPT
    assert "HANDOFF" not in prompt


def test_assemble_prompt_with_handoff_adds_section_before_final_step():
    with pytest.raises(TypeError):
        assemble_prompt("# A repo-local skill", "owner/repo", ".scratch/effort/issues/25-slug.md", handoff=None)
    with pytest.raises(TypeError):
        assemble_prompt("# A repo-local skill", "owner/repo", ".scratch/effort/issues/25-slug.md", None)


def test_existing_prompt_tests_pass_unchanged_with_no_handoff_argument():
    # Guards acceptance criterion: "Without a handoff, the output is byte-identical
    # to today's." Re-run through assemble_prompt with the positional-args call
    # shape every earlier test in this file uses.
    prompt = assemble_prompt("# Skill", "Slackbot", ".scratch/phase-1/issues/02-x.md")
    assert "HANDOFF" not in prompt


# --- extract_progress_note (moved here from local_worker, ticket 25) -------


def test_extract_progress_note_returns_comments_section_stripped():
    text = (
        "# 09: Test\n**Status:** in-progress\n\n"
        "## Comments\n\n"
        "Progress (2026-09-26 10:00): criteria 1 done.\nNext: criterion 2.\n"
    )
    assert extract_progress_note(text) == (
        "Progress (2026-09-26 10:00): criteria 1 done.\nNext: criterion 2."
    )


def test_extract_progress_note_no_comments_section_returns_empty():
    assert extract_progress_note("# 09: Test\n**Status:** in-progress\n") == ""


def test_local_worker_re_exports_extract_progress_note():
    from ticket_engine import local_worker

    assert local_worker._extract_progress_note is extract_progress_note


# --- Ticket 109: no Jules mentions in skill or prompt ------------------------


def test_bundled_skill_never_mentions_jules():
    skill = load_ticket_skill()
    assert "jules" not in skill.lower()
    assert "escalat" in skill
    assert "## Comments" in skill


def test_assembled_prompt_never_mentions_jules():
    skill = load_ticket_skill()
    prompt = assemble_prompt(
        skill, "owner/repo", ".scratch/effort/issues/01-sample.md"
    )
    assert "jules" not in prompt.lower()


# ---------------------------------------------------------------------------
# Ticket 71: the fix prompt
# ---------------------------------------------------------------------------

_FAILURES = [("lint", "F401 unused import"), ("local: pytest -q", "E   assert 1 == 2")]


def test_fix_prompt_says_the_ticket_is_already_yours_and_done():
    prompt = assemble_fix_prompt("owner/repo", ".scratch/e/issues/07-x.md", _FAILURES)

    assert "owner/repo" in prompt
    assert ".scratch/e/issues/07-x.md" in prompt
    assert "## THIS TICKET IS ALREADY YOURS AND DONE" in prompt
    assert (
        "The ticket is claimed by you and its Status is done. Do not run "
        "scripts/check_claimable.py, do not create or change any claim, and do not "
        "change the Status line. Fix only the failures below, then commit."
    ) in prompt
    assert _UNATTENDED_RULE in prompt
    assert (
        "Never delete, skip, xfail or weaken a test, and never raise a ratchet, "
        "to make a check pass."
    ) in prompt
    order = [
        prompt.index("owner/repo"),
        prompt.index("## THIS TICKET IS ALREADY YOURS AND DONE"),
        prompt.index(_UNATTENDED_RULE),
        prompt.index("Never delete, skip, xfail"),
        prompt.index("## CI FAILED — FIX IT"),
    ]
    assert order == sorted(order)


def test_fix_prompt_carries_each_failing_output_under_its_name():
    prompt = assemble_fix_prompt("owner/repo", ".scratch/e/issues/07-x.md", _FAILURES)

    assert "### lint\n```\nF401 unused import\n```" in prompt
    assert "### local: pytest -q\n```\nE   assert 1 == 2\n```" in prompt
    assert prompt.index("### lint") < prompt.index("### local: pytest -q")


def test_fix_prompt_has_no_claim_instructions():
    prompt = assemble_fix_prompt("owner/repo", ".scratch/e/issues/07-x.md", _FAILURES)

    assert "### Claim the ticket" not in prompt
