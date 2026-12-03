"""Tests for the dispatch CLI.

WHY THIS EXISTS
---------------
Phase 1 Spec §Implementation Decisions and Ticket 01 Acceptance Criterion 6
require a CLI dry-run capability:
`dispatch --dry-run <path-to-clone>`
This command allows the developer or CI to verify the frontier, planned start
actions, skipped windows tickets, and parse findings without performing any
modifications or making live API calls.
"""
from __future__ import annotations

import pathlib
from unittest.mock import MagicMock

import pytest

from ticket_engine.cli import main, run_dispatch_dry_run, run_work_windows
from ticket_engine.config import load_repo_config
from ticket_engine.local_config import LocalWorkerConfig


def test_cli_dry_run_prints_frontier_actions_skipped_and_findings(tmp_path: pathlib.Path, capsys):
    issues_dir = tmp_path / ".scratch" / "test-effort" / "issues"
    issues_dir.mkdir(parents=True)

    # Ticket 01: Done
    (issues_dir / "01-first.md").write_text(
        """# 01: First Ticket
**Status:** done
**Blocked by:** None
""",
        encoding="utf-8",
    )

    # Ticket 02: Ready-for-agent, runner windows
    (issues_dir / "02-windows-task.md").write_text(
        """# 02: Windows Task
**Status:** ready-for-agent
**Blocked by:** 01
**Runner:** windows
""",
        encoding="utf-8",
    )

    # Ticket 03: Ready-for-agent, runner any
    (issues_dir / "03-agent-task.md").write_text(
        """# 03: Agent Task
**Status:** ready-for-agent
**Blocked by:** 01
**Runner:** any
""",
        encoding="utf-8",
    )

    # Ticket 04: Legacy status
    (issues_dir / "04-legacy-task.md").write_text(
        """# 04: Legacy Task
**Status:** human-task
**Blocked by:** None
""",
        encoding="utf-8",
    )

    exit_code = run_dispatch_dry_run(str(tmp_path))
    assert exit_code == 0

    captured = capsys.readouterr().out

    assert "Frontier:" in captured
    assert "02: Windows Task" in captured
    assert "03: Agent Task" in captured
    assert "Start actions:" in captured
    assert "03: Agent Task" in captured
    assert "Skipped windows tickets:" in captured
    assert "02: Windows Task" in captured
    assert "Parse findings:" in captured
    assert "04-legacy-task.md" in captured


# ---------------------------------------------------------------------------
# Ticket 41: run_work_windows wires the optional Sonnet fallback
# ---------------------------------------------------------------------------

def _run_work_windows_with_fake_config(monkeypatch, sonnet_enabled: bool):
    fake_config = LocalWorkerConfig(sonnet_enabled=sonnet_enabled, sonnet_timeout_seconds=3600)
    monkeypatch.setattr(
        "ticket_engine.local_config.load_local_config", lambda path: fake_config
    )
    monkeypatch.setattr("ticket_engine.cli.GitHubClient", lambda token: MagicMock())

    seen_sonnet_drivers = []
    monkeypatch.setattr(
        "ticket_engine.sonnet.SonnetDriver",
        lambda timeout_seconds: seen_sonnet_drivers.append(timeout_seconds) or MagicMock(),
    )
    monkeypatch.setattr("ticket_engine.agy.AgyDriver", lambda **kwargs: MagicMock())

    seen_worker_kwargs = {}

    class FakeWorker:
        def __init__(self, **kwargs):
            seen_worker_kwargs.update(kwargs)

        def run(self) -> int:
            return 0

    monkeypatch.setattr("ticket_engine.local_worker.LocalWorker", FakeWorker)

    exit_code = run_work_windows(config_path=None, pipeline_token="tok")
    assert exit_code == 0
    return seen_worker_kwargs, seen_sonnet_drivers


def test_run_work_windows_sonnet_enabled_passes_sonnet_driver(monkeypatch):
    """sonnet_enabled=True in the loaded config results in a SonnetDriver
    being constructed with the configured timeout and passed to LocalWorker."""
    worker_kwargs, seen_sonnet_drivers = _run_work_windows_with_fake_config(
        monkeypatch, sonnet_enabled=True
    )
    assert seen_sonnet_drivers == [3600]
    assert worker_kwargs["sonnet_driver"] is not None


def test_run_work_windows_sonnet_disabled_passes_none(monkeypatch):
    """sonnet_enabled=False in the loaded config results in sonnet_driver=None,
    and no SonnetDriver is constructed."""
    worker_kwargs, seen_sonnet_drivers = _run_work_windows_with_fake_config(
        monkeypatch, sonnet_enabled=False
    )
    assert seen_sonnet_drivers == []
    assert worker_kwargs["sonnet_driver"] is None


def test_dispatch_dry_run_lists_a_criterion_with_no_named_test(tmp_path: pathlib.Path, capsys):
    issues_dir = tmp_path / ".scratch" / "test-effort" / "issues"
    issues_dir.mkdir(parents=True)
    (tmp_path / ".ticket-engine.toml").write_text("", encoding="utf-8")
    (issues_dir / "05-unnamed.md").write_text(
        """# 05: Unnamed
**Status:** ready-for-agent
**Blocked by:** None

## Acceptance criteria

- [ ] Something is better, and nothing names the test that proves it.
""",
        encoding="utf-8",
    )

    assert run_dispatch_dry_run(str(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "Ticket problems (an agent cannot land these as written):" in out
    assert (
        '05: criterion "Something is better, and nothing names the test that proves " '
        "names no test: name the test that proves it, or tag it (by hand) or (no test: <reason>)"
    ) in out


def test_dispatch_dry_run_lists_source_paths_that_do_not_exist(tmp_path: pathlib.Path, capsys):
    missing = tmp_path / "missing"
    (missing / ".scratch" / "e" / "issues").mkdir(parents=True)
    (missing / ".ticket-engine.toml").write_text("", encoding="utf-8")
    present = tmp_path / "present"
    (present / ".scratch" / "e" / "issues").mkdir(parents=True)
    (present / ".ticket-engine.toml").write_text("", encoding="utf-8")
    (present / "src").mkdir()

    assert run_dispatch_dry_run(str(missing)) == 0
    out = capsys.readouterr().out
    assert "Config problems" in out
    assert "none of source_paths (src) exist" in out

    assert run_dispatch_dry_run(str(present)) == 0
    assert "Config problems" not in capsys.readouterr().out


def test_dispatch_dry_run_lists_a_criterion_naming_an_existing_test(
    tmp_path: pathlib.Path, capsys
):
    issues_dir = tmp_path / ".scratch" / "test-effort" / "issues"
    issues_dir.mkdir(parents=True)
    (tmp_path / ".ticket-engine.toml").write_text("", encoding="utf-8")
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_old_file.py").write_text("def test_old():\n    pass\n", encoding="utf-8")

    criterion = "Prior art: `test_old` proves it."
    (issues_dir / "06-existing.md").write_text(
        f"""# 06: Existing
**Status:** ready-for-agent
**Blocked by:** None

## Acceptance criteria

- [ ] {criterion}
""",
        encoding="utf-8",
    )

    assert run_dispatch_dry_run(str(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "Ticket problems (an agent cannot land these as written):" in out
    expected = (
        f'06: criterion "{criterion[:60]}" names `test_old`, which already exists, '
        "so it cannot fail on the base code and check 9 will fail the PR: "
        "name the new test that proves it, say the criterion rewrites `test_old`, "
        "or move `test_old` out of the criterion"
    )
    assert expected in out


def test_dry_run_names_each_retired_jules_key_as_a_config_problem(
    tmp_path: pathlib.Path, capsys
):
    (tmp_path / ".scratch" / "e" / "issues").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (tmp_path / ".ticket-engine.toml").write_text(
        "jules_reserve = 5\njules_limit = 50\n",
        encoding="utf-8",
    )

    assert run_dispatch_dry_run(str(tmp_path)) == 0

    out = capsys.readouterr().out
    heading = "Config problems (remove these keys from .ticket-engine.toml):"
    limit_line = "  - jules_limit is retired: Jules is removed (ADR 0015)"
    reserve_line = "  - jules_reserve is retired: Jules is removed (ADR 0015)"
    assert heading in out
    assert limit_line in out
    assert reserve_line in out
    assert out.index(heading) < out.index(limit_line) < out.index(reserve_line)


def test_dry_run_without_retired_keys_prints_no_retired_key_heading(
    tmp_path: pathlib.Path, capsys
):
    (tmp_path / ".scratch" / "e" / "issues").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (tmp_path / ".ticket-engine.toml").write_text("daily_cap = 4\n", encoding="utf-8")

    assert load_repo_config(tmp_path).retired_keys == ()
    assert run_dispatch_dry_run(str(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "is retired" not in out


def test_no_engine_code_or_test_imports_jules_or_the_live_dispatcher():
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    jules_mod = "ticket_engine." + "jules"
    live_mod = "ticket_engine." + "live_dispatch"

    assert not (repo_root / "src" / "ticket_engine" / "jules.py").exists()
    assert not (repo_root / "src" / "ticket_engine" / "live_dispatch.py").exists()

    for folder in (
        repo_root / "src" / "ticket_engine",
        repo_root / "scripts",
        repo_root / "tests",
    ):
        for py_file in folder.rglob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            assert jules_mod not in content, f"{py_file} still references {jules_mod}"
            assert live_mod not in content, f"{py_file} still references {live_mod}"


def test_dispatch_with_tokens_set_still_only_dry_runs(
    tmp_path: pathlib.Path, monkeypatch, capsys
):
    issues_dir = tmp_path / ".scratch" / "test-effort" / "issues"
    issues_dir.mkdir(parents=True)
    (issues_dir / "01-test.md").write_text(
        """# 01: Test Ticket
**Status:** ready-for-agent
**Blocked by:** None
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("PIPELINE_TOKEN", "mock_pipeline_token")
    monkeypatch.setenv("JULES_API_KEY", "mock_jules_key")

    mock_urlopen = MagicMock(side_effect=AssertionError("urlopen must not be called"))
    monkeypatch.setattr("urllib.request.urlopen", mock_urlopen)

    exit_code = main([str(tmp_path)])
    assert exit_code == 0
    assert "=== Frontier:" in capsys.readouterr().out
    mock_urlopen.assert_not_called()


def test_dispatch_rejects_the_retired_live_flags(tmp_path: pathlib.Path):
    with pytest.raises(SystemExit) as exc_info:
        main(["--jules-key", "x", str(tmp_path)])
    assert exc_info.value.code == 2

