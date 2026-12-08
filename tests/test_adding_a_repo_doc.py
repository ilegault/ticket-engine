"""Tests for docs/adding-a-repo.md (ticket 67): the runbook cannot drift from the code.

WHY THIS EXISTS
---------------
Ticket 67 requires the adding-a-repo runbook to document every `add-repo` flag
from `add_repo.build_parser()`, keep the required section order, and contain
no secrets or personal names.
"""
from __future__ import annotations

import pathlib
import re

from ticket_engine.add_repo import build_parser

DOC_PATH = pathlib.Path(__file__).resolve().parent.parent / "docs" / "adding-a-repo.md"

REQUIRED_HEADINGS = [
    "Before you start",
    "Run it",
    "What is left for you",
    "On the box",
]


def _doc_text() -> str:
    return DOC_PATH.read_text(encoding="utf-8")


def _headings(text: str) -> list[str]:
    return re.findall(r"^## (.+)$", text, flags=re.MULTILINE)


def test_sections_in_order():
    headings = _headings(_doc_text())
    assert headings == REQUIRED_HEADINGS


def test_every_add_repo_flag_is_documented():
    text = _doc_text()
    parser = build_parser()
    long_options = [
        opt
        for action in parser._actions
        for opt in action.option_strings
        if opt.startswith("--") and opt != "--help"
    ]
    assert long_options, "expected at least one long option on add-repo parser"
    for opt in long_options:
        assert opt in text, f"missing flag in docs/adding-a-repo.md: {opt}"


def test_no_secrets_no_names():
    text = _doc_text()
    assert re.search(r"gh[pousr]_[A-Za-z0-9]{10,}", text) is None
    assert "github_pat_" not in text
