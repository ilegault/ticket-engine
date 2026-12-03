"""Tests for the shared cleanup workflow (ticket 118, ADR 0016 rule 2).

The workflow file is read as text, the way gate.yml is read in
test_gate_workflow.py; the engine is standard-library only, so no YAML parser.
"""
from __future__ import annotations

import pathlib
import re

WORKFLOW = pathlib.Path(__file__).parent.parent / ".github" / "workflows" / "cleanup.yml"


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_cleanup_workflow_runs_only_on_a_merged_pr() -> None:
    text = _text()
    assert "workflow_call:" in text
    assert "pull_request:" in text
    assert re.search(r"^\s+types:\s*\[closed\]\s*$", text, re.MULTILINE)
    assert re.search(
        r"^\s+if:\s*github\.event\.pull_request\.merged == true\s*$",
        text,
        re.MULTILINE,
    )


def test_cleanup_workflow_has_exactly_the_stated_permissions() -> None:
    text = _text()
    assert re.search(r"^\s+contents:\s*write\s*$", text, re.MULTILINE)
    assert re.search(r"^\s+issues:\s*write\s*$", text, re.MULTILINE)
    assert re.search(r"^\s+pull-requests:\s*read\s*$", text, re.MULTILINE)
    write_perms = re.findall(r"^\s+([\w-]+):\s*write\s*$", text, re.MULTILINE)
    assert sorted(write_perms) == ["contents", "issues"]


def test_cleanup_workflow_prunes_remote_only_with_apply() -> None:
    text = _text()
    assert "actions/checkout@v4" in text
    assert re.search(r"^\s+fetch-depth:\s*0\s*$", text, re.MULTILINE)
    assert "actions/setup-python@v5" in text
    assert 'python-version: "3.12"' in text
    assert "GITHUB_TOKEN: ${{ github.token }}" in text
    assert re.search(
        r"^\s+run:\s*engine-prune \. --remote-only --apply\s*$",
        text,
        re.MULTILINE,
    )
