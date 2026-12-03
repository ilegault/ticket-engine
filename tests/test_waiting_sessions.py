"""Tests for max_auto_replies config and unattended worker skill phrasing (ADR 0004)."""
from __future__ import annotations

import pathlib

from ticket_engine.config import load_repo_config
from ticket_engine.prompt import load_ticket_skill


def test_config_file_sets_max_auto_replies(tmp_path):
    (tmp_path / ".ticket-engine.toml").write_text("max_auto_replies = 5\n", encoding="utf-8")
    assert load_repo_config(tmp_path).max_auto_replies == 5
    assert load_repo_config(tmp_path / "missing").max_auto_replies == 2


# --- the skill every worker receives ---------------------------------------------


def test_bundled_skill_tells_the_worker_never_to_ask_and_has_no_hand_back_phrasing():
    bundled = pathlib.Path(__file__).parents[1] / "src/ticket_engine/resources/ticket_skill.md"
    skill = load_ticket_skill(bundled)
    assert "**You are unattended.**" in skill
    assert "- Ask for confirmation, approval or feedback, or wait for a reply." in skill
    # Phrasing that reads as talking to a listener, and made a Jules worker pause.
    for phrase in ("stop and report", "Stop and report", "say so and stop",
                   "State your split decision", "flag it;"):
        assert phrase not in skill, phrase
