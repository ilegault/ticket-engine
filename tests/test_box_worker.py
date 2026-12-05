"""Tests for ticket_engine.box_worker.

Covers ticket 31's acceptance criteria:
- AC1: entry point and config (main --once, LocalWorkerConfig fields).
- AC2: tick builds the world and dispatches each step type.
- AC3: the status issue is created/locked/pinned once, then only updated.
- AC4: quota and alert wiring (after_quota_error/after_success, RaiseAlert/
  CloseAlert, an auth outcome raising login_expired).
- AC5: logs stay local (RotatingFileHandler, .gitignore, no leaked text).

Fakes: the GitHub client and a recording fake `LocalWorker` exposing
run_one/fix_ci/list_box_claims. `BoxCore`, `box_status`, the parser, and the
ledger/pause-record files (on tmp_path) are real.
"""
from __future__ import annotations

import datetime
import json
import logging
import pathlib
from unittest.mock import MagicMock

import pytest

import ticket_engine
from ticket_engine import box_worker
from ticket_engine.box_core import BoxCore, ClaimTicket, CloseAlert, RaiseAlert
from ticket_engine.box_status import (
    AlertKind,
    BoxState,
    NotReady,
    NotReadyReason,
    parse_box_status,
    render_box_alert,
)
from ticket_engine.local_config import (
    BoxConfigError,
    LocalRepoEntry,
    LocalWorkerConfig,
    load_box_config,
)
from ticket_engine.parser import Ticket, TicketParser
from ticket_engine.repo_list import RepoListEntry
from ticket_engine.sonnet import SonnetDriver

_NOW = datetime.datetime(2026, 9, 26, 12, 0, tzinfo=datetime.UTC)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_ticket(
    number: int,
    status: str = "ready-for-agent",
    blocked_by: str = "None",
    effort: str = "phase-1",
    title: str | None = None,
    runner: str = "any",
) -> Ticket:
    title = title or f"Ticket {number}"
    text = (
        f"# {number}: {title}\n\n"
        f"**Status:** {status}\n\n"
        f"**Blocked by:** {blocked_by}\n\n"
        f"**Runner:** {runner}\n\n"
        f"## Acceptance criteria\n\n- [ ] criterion 1 (by hand)\n"
    )
    path = pathlib.Path(".scratch") / effort / "issues" / f"{number:02d}-t.md"
    return TicketParser().parse_text(text, filename=path.name, path=path)


def make_entry(repo: str = "owner/repo", path: str = "/fake/repo") -> LocalRepoEntry:
    return LocalRepoEntry(path=path, repo=repo)


def make_config(tmp_path: pathlib.Path, **kwargs) -> LocalWorkerConfig:
    defaults = {
        "repos": [make_entry()],
        "engine_repo": "owner/engine",
        "logs_dir": str(tmp_path / "logs"),
        "concurrency": 1,
        "poll_interval_minutes": 10,
        "status_interval_minutes": 30,
        "weekly_cap_after_hours": 5,
        "weekly_cap_backoff_hours": 12,
    }
    defaults.update(kwargs)
    return LocalWorkerConfig(**defaults)


class FakeRunResult:
    def __init__(self, outcome: str, reset_at: datetime.datetime | None = None) -> None:
        self.outcome = outcome
        self.success = outcome == "success"
        self.quota_error = outcome == "quota"
        self.reset_at = reset_at


class FakeWorker:
    """Recording fake exposing run_one, fix_ci and list_box_claims (ticket 31)."""

    def __init__(self) -> None:
        self.run_one_calls: list[tuple] = []
        self.fix_ci_calls: list[tuple] = []
        self.escalate_fixes_calls: list[tuple] = []
        self.claims: dict[int, str] = {}
        self.run_one_result: object = FakeRunResult("success")
        self.fix_ci_result: object = FakeRunResult("success")

    def run_one(self, entry, ticket, now=None, box_mode=False):
        self.run_one_calls.append((entry, ticket, box_mode))
        return self.run_one_result

    def fix_ci(self, entry, ticket, pr_number):
        self.fix_ci_calls.append((entry, ticket, pr_number))
        return self.fix_ci_result

    def escalate_fixes(self, entry, ticket, pr_number):
        self.escalate_fixes_calls.append((entry, ticket, pr_number))

    def list_box_claims(self, entry, tickets):
        return dict(self.claims)


def make_github() -> MagicMock:
    gh = MagicMock()
    gh.get_repo_variable.return_value = None
    gh.find_open_pr.return_value = None
    gh.list_check_runs.return_value = []
    gh.find_open_issue.return_value = None
    gh.create_issue.return_value = 101
    gh.list_claim_branches.return_value = []
    gh.list_branches.return_value = []
    gh.list_open_pulls.return_value = []
    gh.list_open_issues.return_value = []
    gh.list_issues.return_value = []
    return gh


def make_loop(
    tmp_path: pathlib.Path,
    worker: FakeWorker,
    github: MagicMock,
    tickets: list[Ticket] | None = None,
    now: datetime.datetime = _NOW,
    repo_list_fn: object | None = None,
    git_runner: object | None = None,
    pruned: bool = True,
    **config_kwargs,
) -> box_worker.BoxLoop:
    config = make_config(tmp_path, **config_kwargs)
    clock = {"now": now}
    loop = box_worker.BoxLoop(
        config=config,
        worker=worker,
        github_client=github,
        git_runner=git_runner if git_runner is not None else (lambda args, cwd, env: (0, "")),
        sleep_fn=lambda s: None,
        now_fn=lambda: clock["now"],
        ticket_loader=lambda entry: list(tickets or []),
        repo_list_fn=repo_list_fn,
    )
    if pruned:
        repo_names = (
            [e.repo for e in repo_list_fn()]
            if repo_list_fn is not None
            else [r.repo for r in config.repos]
        )
        loop._read_prune_ledger = lambda: {name: clock["now"] for name in repo_names}  # type: ignore[method-assign]
    loop._clock = clock  # test-only handle to advance time between ticks
    return loop


# ---------------------------------------------------------------------------
# AC1: entry point and config
# ---------------------------------------------------------------------------

def test_local_worker_config_gains_box_fields(tmp_path):
    cfg = LocalWorkerConfig()
    assert cfg.concurrency == 1
    assert cfg.poll_interval_minutes == 10
    assert cfg.status_interval_minutes == 30
    assert cfg.weekly_cap_after_hours == 5
    assert cfg.weekly_cap_backoff_hours == 12
    assert cfg.engine_repo == "ilegault/ticket-engine"
    assert cfg.logs_dir


def test_local_config_loads_box_fields_from_toml(tmp_path):
    from ticket_engine.local_config import load_local_config

    config_file = tmp_path / "local.toml"
    config_file.write_text(
        "concurrency = 3\n"
        "poll_interval_minutes = 5\n"
        "status_interval_minutes = 15\n"
        "weekly_cap_after_hours = 4\n"
        "weekly_cap_backoff_hours = 8\n"
        'engine_repo = "owner/engine"\n'
        f"logs_dir = '{tmp_path / 'logs'}'\n",
        encoding="utf-8",
    )
    cfg = load_local_config(config_file)
    assert cfg.concurrency == 3
    assert cfg.poll_interval_minutes == 5
    assert cfg.status_interval_minutes == 15
    assert cfg.weekly_cap_after_hours == 4
    assert cfg.weekly_cap_backoff_hours == 8
    assert cfg.engine_repo == "owner/engine"
    assert cfg.logs_dir == str(tmp_path / "logs")


# ---------------------------------------------------------------------------
# Ticket 57: folder settings and strict box config loader
# ---------------------------------------------------------------------------

def test_local_config_reads_projects_and_envs_dirs(tmp_path):
    from ticket_engine.local_config import load_local_config

    default_cfg = LocalWorkerConfig()
    assert default_cfg.projects_dir == str(pathlib.Path.home() / "projects")
    assert default_cfg.envs_dir == str(pathlib.Path.home() / "envs")

    custom_file = tmp_path / "custom.toml"
    custom_file.write_text(
        'projects_dir = "/custom/projects"\n'
        'envs_dir = "/custom/envs"\n',
        encoding="utf-8",
    )
    custom_cfg = load_local_config(custom_file)
    assert custom_cfg.projects_dir == "/custom/projects"
    assert custom_cfg.envs_dir == "/custom/envs"

    empty_file = tmp_path / "empty.toml"
    empty_file.write_text(
        'projects_dir = ""\n'
        'envs_dir = ""\n',
        encoding="utf-8",
    )
    fallback_cfg = load_local_config(empty_file)
    assert fallback_cfg.projects_dir == str(pathlib.Path.home() / "projects")
    assert fallback_cfg.envs_dir == str(pathlib.Path.home() / "envs")


def test_load_box_config_raises_when_missing(tmp_path):
    missing_path = tmp_path / "nonexistent.toml"
    with pytest.raises(BoxConfigError) as exc_info:
        load_box_config(missing_path)
    msg = str(exc_info.value)
    assert str(missing_path) in msg
    assert "not found" in msg


def test_load_box_config_raises_when_unreadable(tmp_path):
    unreadable_path = tmp_path / "corrupt.toml"
    unreadable_path.write_text("invalid = [toml unclosed", encoding="utf-8")
    with pytest.raises(BoxConfigError) as exc_info:
        load_box_config(unreadable_path)
    msg = str(exc_info.value)
    assert str(unreadable_path) in msg
    assert "unreadable" in msg


def test_load_box_config_raises_when_has_repos(tmp_path):
    repos_path = tmp_path / "with_repos.toml"
    repos_path.write_text(
        '[[repos]]\npath = "/a"\nrepo = "b/c"\n',
        encoding="utf-8",
    )
    with pytest.raises(BoxConfigError) as exc_info:
        load_box_config(repos_path)
    msg = str(exc_info.value)
    assert "[[repos]]" in msg
    assert "engine-repos.toml" in msg


def test_load_box_config_accepts_a_config_without_repos(tmp_path):
    valid_path = tmp_path / "valid.toml"
    valid_path.write_text(
        'engine_repo = "owner/custom"\n',
        encoding="utf-8",
    )
    cfg = load_box_config(valid_path)
    assert isinstance(cfg, LocalWorkerConfig)
    assert cfg.engine_repo == "owner/custom"
    assert cfg.repos == []


def test_main_refuses_a_missing_config(tmp_path, monkeypatch, caplog):
    missing_path = tmp_path / "missing.toml"

    def fail_build_loop(config):
        pytest.fail("build_loop should not be called on bad config")

    monkeypatch.setattr(box_worker, "build_loop", fail_build_loop)
    monkeypatch.setattr(box_worker, "_configure_logging", lambda logs_dir: None)

    with caplog.at_level(logging.ERROR, logger="ticket_engine.box_worker"):
        rc = box_worker.main(["--config", str(missing_path)])

    assert rc == 2
    assert any(
        "box-worker refuses to start:" in r.getMessage() and r.levelno == logging.ERROR
        for r in caplog.records
    )


def test_main_refuses_a_config_with_repos(tmp_path, monkeypatch, caplog):
    repos_path = tmp_path / "repos.toml"
    repos_path.write_text(
        '[[repos]]\npath = "/a"\nrepo = "b/c"\n',
        encoding="utf-8",
    )

    def fail_build_loop(config):
        pytest.fail("build_loop should not be called on bad config")

    monkeypatch.setattr(box_worker, "build_loop", fail_build_loop)
    monkeypatch.setattr(box_worker, "_configure_logging", lambda logs_dir: None)

    with caplog.at_level(logging.ERROR, logger="ticket_engine.box_worker"):
        rc = box_worker.main(["--config", str(repos_path)])

    assert rc == 2
    assert any(
        "box-worker refuses to start:" in r.getMessage() and r.levelno == logging.ERROR
        for r in caplog.records
    )


def test_main_once_runs_exactly_one_tick(tmp_path, monkeypatch):
    config_path = tmp_path / "local.toml"
    config_path.write_text(
        f"engine_repo = 'owner/engine'\nlogs_dir = '{tmp_path / 'logs'}'\n",
        encoding="utf-8",
    )

    calls = {"tick": 0}

    class FakeLoop:
        def tick(self) -> None:
            calls["tick"] += 1

    def fake_build_loop(config):
        assert config.engine_repo == "owner/engine"
        return FakeLoop()

    monkeypatch.setattr(box_worker, "build_loop", fake_build_loop)
    monkeypatch.setattr(box_worker, "_configure_logging", lambda logs_dir: None)

    rc = box_worker.main(["--once", "--config", str(config_path)])

    assert rc == 0
    assert calls["tick"] == 1


# ---------------------------------------------------------------------------
# AC2: tick builds the world, dispatches each step type
# ---------------------------------------------------------------------------

def test_claim_ticket_calls_run_one_and_appends_ledger(tmp_path):
    ticket = make_ticket(1)
    worker = FakeWorker()
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW  # skip WriteStatus so ClaimTicket can fire

    loop.tick()

    assert len(worker.run_one_calls) == 1
    _entry, called_ticket, box_mode = worker.run_one_calls[0]
    assert called_ticket.number == 1
    assert box_mode is True

    ledger = json.loads((tmp_path / "logs" / box_worker._LEDGER_FILENAME).read_text())
    assert ledger == [
        {"repo": "owner/repo", "ticket": 1, "started_at": "2026-09-26T12:00:00+00:00"}
    ]


def test_resume_claim_calls_run_one_for_existing_box_claim(tmp_path):
    ticket = make_ticket(2, status="in-progress")
    worker = FakeWorker()
    worker.claims = {2: "box"}
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW

    loop.tick()

    assert len(worker.run_one_calls) == 1
    assert worker.run_one_calls[0][1].number == 2
    # No ledger entry: ResumeClaim never re-records a start.
    assert not (tmp_path / "logs" / box_worker._LEDGER_FILENAME).is_file()


def test_fix_ci_called_for_box_pr_with_red_ci(tmp_path):
    ticket = make_ticket(3, status="in-progress")
    worker = FakeWorker()
    worker.claims = {3: "box"}
    github = make_github()
    github.find_open_pr.return_value = 55
    github.list_check_runs.return_value = [("pytest", "failure")]
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW

    loop.tick()

    assert len(worker.fix_ci_calls) == 1
    _entry, called_ticket, pr_number = worker.fix_ci_calls[0]
    assert called_ticket.number == 3
    assert pr_number == 55
    assert worker.run_one_calls == []


def test_wait_step_sleeps_for_the_difference(tmp_path):
    worker = FakeWorker()
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[])
    loop._last_status_write = _NOW

    slept: list[float] = []
    loop._sleep = slept.append

    loop.tick()

    assert slept == [pytest.approx(600.0)]  # poll_interval_minutes=10 -> 600s


# ---------------------------------------------------------------------------
# AC3: status issue lifecycle
# ---------------------------------------------------------------------------

def test_write_status_creates_locks_pins_and_updates_body(tmp_path):
    worker = FakeWorker()
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[])

    loop.tick()

    github.create_issue.assert_called_once_with(
        "owner/engine", "Box status", "", ["engine:box-status"]
    )
    github.lock_issue.assert_called_once_with("owner/engine", 101)
    github.pin_issue.assert_called_once_with("owner/engine", 101)
    github.update_issue_body.assert_called_once()
    repo_arg, issue_arg, body_arg = github.update_issue_body.call_args[0]
    assert repo_arg == "owner/engine"
    assert issue_arg == 101
    parsed = parse_box_status(body_arg)
    assert parsed is not None
    assert parsed.state == BoxState.idle
    assert loop._last_status_write == _NOW


def test_second_write_status_does_not_recreate_lock_or_pin(tmp_path):
    worker = FakeWorker()
    github = make_github()
    # status_interval_minutes=0 forces WriteStatus on every tick.
    loop = make_loop(tmp_path, worker, github, tickets=[], status_interval_minutes=0)

    loop.tick()
    # Simulate the issue now existing, as the real GitHub API would report.
    github.find_open_issue.return_value = 101

    loop.tick()

    github.create_issue.assert_called_once()
    github.lock_issue.assert_called_once()
    github.pin_issue.assert_called_once()
    assert github.update_issue_body.call_count == 2


# ---------------------------------------------------------------------------
# AC4: quota and alerts
# ---------------------------------------------------------------------------

def test_quota_outcome_applies_after_quota_error_and_writes_pause_record(tmp_path):
    ticket = make_ticket(4)
    worker = FakeWorker()
    worker.run_one_result = FakeRunResult("quota", reset_at=None)
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW

    loop.tick()

    pause = json.loads((tmp_path / "logs" / box_worker._PAUSE_FILENAME).read_text())
    assert pause["first_failure"] == "2026-09-26T12:00:00+00:00"
    assert pause["retry_at"] == "2026-09-26T13:00:00+00:00"
    assert pause["weekly_cap_alert_open"] is False


def test_success_applies_after_success_and_clears_pause_record(tmp_path):
    """After a run_one success, the loop applies BoxCore.after_success,
    clearing any pending quota pause it had recorded (AC4)."""
    worker = FakeWorker()
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[])
    loop._write_pause_record(_NOW, _NOW + datetime.timedelta(hours=1), False)
    world = loop._build_world()

    loop._handle_run_result(FakeRunResult("success"), world)

    pause = json.loads((tmp_path / "logs" / box_worker._PAUSE_FILENAME).read_text())
    assert pause == {"first_failure": None, "retry_at": None, "weekly_cap_alert_open": False}


def test_raise_alert_dedupes_and_close_alert_closes_open_one(tmp_path):
    worker = FakeWorker()
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[])
    world = loop._build_world()

    loop._carry_out(RaiseAlert(kind=AlertKind.weekly_cap), world)

    title, body = render_box_alert(AlertKind.weekly_cap, "owner", _NOW)
    github.create_issue.assert_called_once_with(
        "owner/engine", title, body, ["engine:box-alert"]
    )

    # A second raise, with the issue now open, creates no duplicate.
    github.find_open_issue.return_value = 202
    loop._carry_out(RaiseAlert(kind=AlertKind.weekly_cap), world)
    github.create_issue.assert_called_once()

    loop._carry_out(CloseAlert(kind=AlertKind.weekly_cap), world)
    github.close_issue.assert_called_once_with("owner/engine", 202)


def test_auth_outcome_raises_login_expired(tmp_path):
    ticket = make_ticket(6)
    worker = FakeWorker()
    worker.run_one_result = FakeRunResult("auth")
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW

    loop.tick()

    title, body = render_box_alert(AlertKind.login_expired, "owner", _NOW)
    github.create_issue.assert_called_once_with(
        "owner/engine", title, body, ["engine:box-alert"]
    )
    assert loop._auth_first_failure == _NOW
    assert loop._auth_retry_at == _NOW + datetime.timedelta(hours=1)


def test_login_expired_pauses_ticks_until_retry_but_status_still_writes(tmp_path):
    ticket = make_ticket(7)
    worker = FakeWorker()
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW
    loop._auth_first_failure = _NOW
    loop._auth_retry_at = _NOW + datetime.timedelta(hours=1)

    slept: list[float] = []
    loop._sleep = slept.append

    loop.tick()

    # Still within the retry window: no ticket work, just a wait.
    assert worker.run_one_calls == []
    assert slept == [pytest.approx(3600.0)]


def test_quota_timeline_weekly_cap_alert_opened_once_then_closed(tmp_path):
    """Drive quota failures from 0h to 5h01m: exactly one weekly_cap issue is
    created; a later success closes it (mirrors BoxCore's own quota-timeline
    test, but through BoxLoop's persisted pause-record round trip)."""
    ticket = make_ticket(8)
    worker = FakeWorker()
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW

    times = [
        _NOW,
        _NOW + datetime.timedelta(hours=1),
        _NOW + datetime.timedelta(hours=2),
        _NOW + datetime.timedelta(hours=3),
        _NOW + datetime.timedelta(hours=4),
        _NOW + datetime.timedelta(hours=5, minutes=1),
    ]
    worker.run_one_result = FakeRunResult("quota", reset_at=None)
    for t in times:
        loop._clock["now"] = t
        loop._last_status_write = t  # keep isolating ClaimTicket from WriteStatus
        loop.tick()

    assert github.create_issue.call_count == 1
    title, _ = render_box_alert(AlertKind.weekly_cap, "owner", _NOW)
    assert github.create_issue.call_args[0][1] == title

    # A later success closes the weekly_cap alert.
    github.find_open_issue.return_value = 303
    worker.run_one_result = FakeRunResult("success")
    loop._clock["now"] = times[-1] + datetime.timedelta(hours=12)
    loop._last_status_write = loop._clock["now"]
    loop.tick()

    github.close_issue.assert_called_once_with("owner/engine", 303)


# ---------------------------------------------------------------------------
# AC5: logs stay local
# ---------------------------------------------------------------------------

def test_configure_logging_writes_to_rotating_file_not_stdout(tmp_path, capsys):
    logs_dir = tmp_path / "logs"
    box_worker._configure_logging(str(logs_dir))
    try:
        marker = "FAKE_AGY_SECRET_FAILURE_TEXT_12345"
        logging.getLogger("ticket_engine.local_worker").error("agy said: %s", marker)

        log_file = logs_dir / "box-worker.log"
        assert log_file.is_file()
        assert marker in log_file.read_text(encoding="utf-8")

        captured = capsys.readouterr()
        assert marker not in captured.out
        assert marker not in captured.err
    finally:
        root = logging.getLogger()
        for handler in list(root.handlers):
            if isinstance(handler, logging.handlers.RotatingFileHandler):
                root.removeHandler(handler)
                handler.close()


def test_agy_failure_text_never_reaches_a_github_request_body(tmp_path):
    marker = "FAKE_AGY_SECRET_FAILURE_TEXT_98765"
    ticket = make_ticket(9)
    worker = FakeWorker()
    worker.run_one_result = FakeRunResult("failed")
    worker.run_one_result.raw_output = marker  # attached, never read by box_worker
    github = make_github()
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW

    loop.tick()

    for call in github.mock_calls:
        assert marker not in repr(call)


def test_gitignore_excludes_box_logs_dir():
    gitignore = pathlib.Path(__file__).resolve().parent.parent / ".gitignore"
    assert "logs/" in gitignore.read_text(encoding="utf-8")


def test_module_docstring_explains_local_state_vs_dispatcher_invariant():
    assert "invariant 2" in box_worker.__doc__


# ---------------------------------------------------------------------------
# Ticket 41: build_loop wires the optional Sonnet fallback
# ---------------------------------------------------------------------------

def test_build_loop_sonnet_disabled_by_default():
    """build_loop(config) with sonnet_enabled=False leaves worker.sonnet_driver None."""
    config = LocalWorkerConfig(repos=[LocalRepoEntry(path="/fake", repo="owner/repo")])
    loop = box_worker.build_loop(config)
    assert loop.worker.sonnet_driver is None


def test_build_loop_sonnet_enabled_wiring():
    """build_loop(config) with sonnet_enabled=True passes a SonnetDriver with
    the configured timeout_seconds through to worker.sonnet_driver."""
    config = LocalWorkerConfig(
        repos=[LocalRepoEntry(path="/fake", repo="owner/repo")],
        sonnet_enabled=True,
        sonnet_timeout_seconds=3600,
    )
    loop = box_worker.build_loop(config)
    assert isinstance(loop.worker.sonnet_driver, SonnetDriver)
    assert loop.worker.sonnet_driver.timeout_seconds == 3600


# ---------------------------------------------------------------------------
# Box setup follow-ups (found during the first real box setup):
# - the API token comes from the local config, not only PIPELINE_TOKEN;
# - every tick leaves one log line, so a healthy box is distinguishable from
#   a stuck one;
# - a failed `git pull` is logged, never silently ignored;
# - git calls have a timeout, so a hidden credential prompt cannot hang the box;
# - a tick that raises is logged before it propagates (the scheduled task has
#   no console, so an unlogged traceback is lost).
# ---------------------------------------------------------------------------

def _box_records(caplog, level: int) -> list[logging.LogRecord]:
    return [
        r for r in caplog.records
        if r.name == "ticket_engine.box_worker" and r.levelno == level
    ]


def test_build_loop_uses_the_config_token_for_the_github_api(monkeypatch):
    monkeypatch.delenv("PIPELINE_TOKEN", raising=False)
    config = LocalWorkerConfig(
        repos=[LocalRepoEntry(path="/fake", repo="owner/repo")],
        github_token="tok-from-config",
    )
    loop = box_worker.build_loop(config)
    assert loop.github_client.token == "tok-from-config"
    assert loop.worker.config.github_token == "tok-from-config"


def test_build_loop_config_token_wins_over_the_env_var(monkeypatch):
    monkeypatch.setenv("PIPELINE_TOKEN", "tok-from-env")
    config = LocalWorkerConfig(
        repos=[LocalRepoEntry(path="/fake", repo="owner/repo")],
        github_token="tok-from-config",
    )
    loop = box_worker.build_loop(config)
    assert loop.github_client.token == "tok-from-config"


def test_build_loop_falls_back_to_pipeline_token_for_api_and_pushes(monkeypatch):
    monkeypatch.setenv("PIPELINE_TOKEN", "tok-from-env")
    config = LocalWorkerConfig(repos=[LocalRepoEntry(path="/fake", repo="owner/repo")])
    loop = box_worker.build_loop(config)
    assert loop.github_client.token == "tok-from-env"
    # The worker authenticates its pushes with config.github_token, so the
    # fallback must reach it too, not just the API client.
    assert loop.worker.config.github_token == "tok-from-env"


def test_build_loop_wires_env_for_to_the_repo_environment(tmp_path):
    envs_dir = str(tmp_path / "envs")
    config = LocalWorkerConfig(
        repos=[LocalRepoEntry(path="/fake", repo="owner/repo")],
        envs_dir=envs_dir,
    )
    loop = box_worker.build_loop(config)
    env = loop.worker._env_for(make_entry(repo="o/r"))
    assert env is not None
    assert env["VIRTUAL_ENV"] == str(pathlib.Path(envs_dir) / "r")
    assert env["VIRTUAL_ENV"].endswith("r")



def test_every_tick_logs_the_step_it_took(tmp_path, caplog):
    loop = make_loop(tmp_path, FakeWorker(), make_github(), tickets=[])

    with caplog.at_level(logging.INFO, logger="ticket_engine.box_worker"):
        loop.tick()  # first tick of a run always writes the status issue
        loop.tick()  # then nothing to do: wait one poll interval

    assert [r.getMessage() for r in _box_records(caplog, logging.INFO)] == [
        "tick: write status",
        "tick: wait until 2026-09-26 7:10 AM CDT",
    ]


def test_tick_log_names_the_ticket_it_claims(tmp_path, caplog):
    loop = make_loop(tmp_path, FakeWorker(), make_github(), tickets=[make_ticket(9)])
    loop._last_status_write = _NOW

    with caplog.at_level(logging.INFO, logger="ticket_engine.box_worker"):
        loop.tick()

    assert [r.getMessage() for r in _box_records(caplog, logging.INFO)] == [
        "tick: claim owner/repo #09",
    ]


def test_failed_pull_is_logged_and_the_tick_still_runs(tmp_path, caplog):
    github = make_github()
    loop = make_loop(tmp_path, FakeWorker(), github, tickets=[])
    loop._git_runner = lambda args, cwd, env: (
        128, "fatal: Not possible to fast-forward, aborting."
    )

    with caplog.at_level(logging.WARNING, logger="ticket_engine.box_worker"):
        loop.tick()

    warnings = [r.getMessage() for r in _box_records(caplog, logging.WARNING)]
    assert warnings == [
        (
            "git pull failed in /fake/repo (exit 128): "
            "fatal: Not possible to fast-forward, aborting."
        )
    ]
    github.update_issue_body.assert_called_once()


def test_successful_pull_logs_no_warning(tmp_path, caplog):
    loop = make_loop(tmp_path, FakeWorker(), make_github(), tickets=[])

    with caplog.at_level(logging.WARNING, logger="ticket_engine.box_worker"):
        loop.tick()

    assert _box_records(caplog, logging.WARNING) == []


def test_a_failing_tick_is_logged_then_raised(tmp_path, caplog):
    github = make_github()
    github.update_issue_body.side_effect = RuntimeError("boom")
    loop = make_loop(tmp_path, FakeWorker(), github, tickets=[])

    with (
        caplog.at_level(logging.ERROR, logger="ticket_engine.box_worker"),
        pytest.raises(RuntimeError, match="boom"),
    ):
        loop.tick()

    errors = _box_records(caplog, logging.ERROR)
    assert [r.getMessage() for r in errors] == ["tick failed"]
    assert errors[0].exc_info is not None


def test_local_config_git_timeout_default_and_toml(tmp_path):
    from ticket_engine.local_config import load_local_config

    assert LocalWorkerConfig().git_timeout_seconds == 300
    config_file = tmp_path / "local.toml"
    config_file.write_text("git_timeout_seconds = 45\n", encoding="utf-8")
    assert load_local_config(config_file).git_timeout_seconds == 45


def test_default_git_runner_gives_up_after_its_timeout():
    import sys
    import time

    started = time.monotonic()
    rc, out = box_worker._default_git_runner(
        [sys.executable, "-c", "import time; time.sleep(30)"], None, None, timeout=0.5
    )
    assert rc != 0
    assert "timed out after 0.5s" in out
    assert time.monotonic() - started < 10


def test_box_loop_pulls_with_the_configured_git_timeout(tmp_path, monkeypatch):
    seen: list[tuple[list[str], object]] = []

    def fake_runner(args, cwd=None, env=None, timeout=None):
        seen.append((args, timeout))
        return 0, ""

    monkeypatch.setattr(box_worker, "_default_git_runner", fake_runner)
    loop = box_worker.BoxLoop(
        config=make_config(tmp_path, git_timeout_seconds=42),
        worker=FakeWorker(),
        github_client=make_github(),
        sleep_fn=lambda s: None,
        now_fn=lambda: _NOW,
        ticket_loader=lambda entry: [],
    )

    loop.tick()

    engine_checkout = pathlib.Path(ticket_engine.__file__).resolve().parents[2]
    assert seen == [
        (["git", "-C", "/fake/repo", "pull", "--ff-only"], 42),
        (["git", "-C", str(engine_checkout), "rev-parse", "HEAD"], 42),
    ]


# ---------------------------------------------------------------------------
# Ticket 47: a claim or resume that does nothing must not spin the loop.
# ---------------------------------------------------------------------------

def test_a_resume_that_does_nothing_waits_a_poll_interval(tmp_path, caplog):
    """run_one returning False (refused or could not start) for a ResumeClaim
    makes the loop wait poll_interval_minutes, so the same no-op step is not
    retried in a tight loop against the GitHub API."""
    ticket = make_ticket(2, status="in-progress")
    worker = FakeWorker()
    worker.claims = {2: "box"}
    worker.run_one_result = False
    loop = make_loop(tmp_path, worker, make_github(), tickets=[ticket])
    loop._last_status_write = _NOW
    sleeps: list[float] = []
    loop._sleep = sleeps.append

    with caplog.at_level(logging.WARNING, logger="ticket_engine.box_worker"):
        loop.tick()

    assert len(worker.run_one_calls) == 1
    assert sleeps == [10 * 60]
    assert "did nothing" in caplog.text


def test_a_claim_that_does_nothing_waits_a_poll_interval(tmp_path):
    ticket = make_ticket(3)
    worker = FakeWorker()
    worker.run_one_result = False
    loop = make_loop(tmp_path, worker, make_github(), tickets=[ticket])
    loop._last_status_write = _NOW
    sleeps: list[float] = []
    loop._sleep = sleeps.append

    loop.tick()

    assert len(worker.run_one_calls) == 1
    assert sleeps == [10 * 60]


def test_a_claim_that_worked_does_not_add_a_wait(tmp_path):
    ticket = make_ticket(3)
    worker = FakeWorker()
    loop = make_loop(tmp_path, worker, make_github(), tickets=[ticket])
    loop._last_status_write = _NOW
    sleeps: list[float] = []
    loop._sleep = sleeps.append

    loop.tick()

    assert len(worker.run_one_calls) == 1
    assert sleeps == []


# ---------------------------------------------------------------------------
# Ticket 58: Box works listed repos, clones missing, honours BOX_PAUSED
# ---------------------------------------------------------------------------

def test_box_works_listed_repos_in_list_order(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    (projects_dir / "repo-a").mkdir(parents=True)
    (projects_dir / "repo-b").mkdir(parents=True)

    repo_list = [
        RepoListEntry(repo="org/repo-a", box=True),
        RepoListEntry(repo="org/repo-b", box=True),
    ]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        make_github(),
        repo_list_fn=lambda: repo_list,
        projects_dir=str(projects_dir),
    )
    world = loop._build_world()
    assert [r.repo for r in world.repos] == ["org/repo-a", "org/repo-b"]
    assert world.repos[0].repo == "org/repo-a"
    assert world.repos[1].repo == "org/repo-b"
    entry_a = loop._entry_for("org/repo-a")
    assert entry_a.repo == "org/repo-a"
    assert entry_a.path == str(projects_dir / "repo-a")


def test_box_skips_box_false_entries(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    (projects_dir / "repo-a").mkdir(parents=True)
    (projects_dir / "repo-b").mkdir(parents=True)

    repo_list = [
        RepoListEntry(repo="org/repo-a", box=True),
        RepoListEntry(repo="org/repo-b", box=False),
    ]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        make_github(),
        repo_list_fn=lambda: repo_list,
        projects_dir=str(projects_dir),
    )
    world = loop._build_world()
    assert [r.repo for r in world.repos] == ["org/repo-a"]


def test_unreadable_repo_list_reuses_the_last_one(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    (projects_dir / "repo-a").mkdir(parents=True)

    state = {"fail": False}

    def failing_or_success_repo_list():
        if state["fail"]:
            raise RuntimeError("API unavailable")
        return [RepoListEntry(repo="org/repo-a", box=True)]

    loop = make_loop(
        tmp_path,
        FakeWorker(),
        make_github(),
        repo_list_fn=failing_or_success_repo_list,
        projects_dir=str(projects_dir),
    )
    world1 = loop._build_world()
    assert [r.repo for r in world1.repos] == ["org/repo-a"]

    state["fail"] = True
    world2 = loop._build_world()
    assert [r.repo for r in world2.repos] == ["org/repo-a"]


def test_missing_clone_is_cloned_and_recorded(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    logs_dir = tmp_path / "logs"
    git_calls: list[list[str]] = []

    def recording_git_runner(args, cwd, env):
        git_calls.append(args)
        return (0, "")

    repo_list = [RepoListEntry(repo="org/new-repo", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        make_github(),
        repo_list_fn=lambda: repo_list,
        git_runner=recording_git_runner,
        projects_dir=str(projects_dir),
        logs_dir=str(logs_dir),
    )
    world = loop._build_world()
    assert [r.repo for r in world.repos] == ["org/new-repo"]

    expected_clone_args = [
        "git",
        "clone",
        "https://github.com/org/new-repo.git",
        str(projects_dir / "new-repo"),
    ]
    assert any(call == expected_clone_args for call in git_calls)

    box_repos_file = logs_dir / "box_repos.json"
    assert box_repos_file.is_file()
    assert json.loads(box_repos_file.read_text(encoding="utf-8")) == ["org/new-repo"]


def test_failed_clone_leaves_the_repo_out_this_tick(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    logs_dir = tmp_path / "logs"

    def failing_git_runner(args, cwd, env):
        if "clone" in args:
            return (1, "fatal: repository not found")
        return (0, "")

    repo_list = [RepoListEntry(repo="org/failing-repo", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        make_github(),
        repo_list_fn=lambda: repo_list,
        git_runner=failing_git_runner,
        projects_dir=str(projects_dir),
        logs_dir=str(logs_dir),
    )
    world = loop._build_world()
    assert [r.repo for r in world.repos] == []
    box_repos_file = logs_dir / "box_repos.json"
    if box_repos_file.is_file():
        assert "org/failing-repo" not in json.loads(box_repos_file.read_text(encoding="utf-8"))


def test_delisted_repo_is_built_not_accepting_new(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    logs_dir = tmp_path / "logs"
    (projects_dir / "delisted-repo").mkdir(parents=True)
    logs_dir.mkdir(parents=True)
    (logs_dir / "box_repos.json").write_text(json.dumps(["org/delisted-repo"]), encoding="utf-8")

    loop = make_loop(
        tmp_path,
        FakeWorker(),
        make_github(),
        repo_list_fn=list,
        projects_dir=str(projects_dir),
        logs_dir=str(logs_dir),
    )
    world = loop._build_world()
    assert len(world.repos) == 1
    assert world.repos[0].repo == "org/delisted-repo"
    assert world.repos[0].accepting_new is False


def test_box_paused_variable_sets_paused_by_developer_status(tmp_path: pathlib.Path) -> None:
    gh = make_github()
    gh.get_repo_variable.side_effect = lambda repo, name: "true" if name == "BOX_PAUSED" else None

    loop = make_loop(tmp_path, FakeWorker(), gh)
    loop.tick()

    gh.update_issue_body.assert_called_once()
    _, _, body = gh.update_issue_body.call_args[0]
    assert "State: paused_by_developer" in body


# ---------------------------------------------------------------------------
# Ticket 70: Durable fix attempts, surviving restart, quota not counted
# ---------------------------------------------------------------------------


def test_fix_attempt_count_survives_a_new_loop(tmp_path: pathlib.Path) -> None:
    ticket = make_ticket(3, status="in-progress")
    worker1 = FakeWorker()
    worker1.claims = {3: "box"}
    github = make_github()
    github.find_open_pr.return_value = 55
    github.list_check_runs.return_value = [("pytest", "failure")]

    loop1 = make_loop(tmp_path, worker1, github, tickets=[ticket])
    loop1._last_status_write = _NOW

    # Two ticks on first loop:
    loop1.tick()
    loop1.tick()
    assert len(worker1.fix_ci_calls) == 2

    # Second loop on the same logs_dir:
    worker2 = FakeWorker()
    worker2.claims = {3: "box"}
    loop2 = make_loop(tmp_path, worker2, github, tickets=[ticket])
    loop2._last_status_write = _NOW

    # Two more ticks:
    loop2.tick()
    loop2.tick()

    assert len(worker1.fix_ci_calls) + len(worker2.fix_ci_calls) == 3
    assert len(worker2.escalate_fixes_calls) == 1
    _entry, called_ticket, pr_number = worker2.escalate_fixes_calls[0]
    assert called_ticket.number == 3
    assert pr_number == 55


def test_quota_fix_run_does_not_count_as_an_attempt(tmp_path: pathlib.Path) -> None:
    ticket = make_ticket(3, status="in-progress")
    worker = FakeWorker()
    worker.claims = {3: "box"}
    github = make_github()
    github.find_open_pr.return_value = 55
    github.list_check_runs.return_value = [("pytest", "failure")]

    # First call returns quota, second returns success
    worker.fix_ci_result = FakeRunResult("quota")

    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW

    loop.tick()
    assert len(worker.fix_ci_calls) == 1

    # Second call returns success
    worker.fix_ci_result = FakeRunResult("success")
    # Reset quota pause record so the next tick does not wait on quota
    loop._write_pause_record(None, None, False)
    loop.tick()
    assert len(worker.fix_ci_calls) == 2

    # Assert ledger attempts is 1 after two fix runs, not 2
    ledger_path = tmp_path / "logs" / "fix_attempts.json"
    assert ledger_path.is_file()
    data = json.loads(ledger_path.read_text(encoding="utf-8"))
    pr_record = data.get("owner/repo#55")
    assert pr_record is not None
    assert pr_record["attempts"] == 1


def test_worker_records_its_commit_as_good_after_a_tick(tmp_path: pathlib.Path) -> None:
    worker = FakeWorker()
    gh = make_github()

    def git_runner(args, cwd, env):
        if "rev-parse" in args and "HEAD" in args:
            return (0, "abc1234\n")
        return (0, "")

    loop = make_loop(tmp_path, worker, gh, git_runner=git_runner)
    loop.tick()

    state_path = tmp_path / "logs" / "launcher_state.json"
    assert state_path.is_file()
    state_data = json.loads(state_path.read_text(encoding="utf-8"))
    assert state_data["good_commit"] == "abc1234"



# ---------------------------------------------------------------------------
# Ticket 77: the live step, last PR and starts on the status issue
# ---------------------------------------------------------------------------


class _StepWorker(FakeWorker):
    """A fix_ci that reports its step through the hook the loop installs,
    the way `LocalWorker.fix_ci` does (n comes from the real ledger file)."""

    def __init__(self, logs_dir: pathlib.Path) -> None:
        super().__init__()
        self.status_hook = None
        self._logs_dir = logs_dir

    def fix_ci(self, entry, ticket, pr_number):
        ledger = json.loads((self._logs_dir / box_worker._FIX_ATTEMPTS_FILENAME).read_text())
        attempts = ledger[f"{entry.repo}#{pr_number}"]["attempts"]
        assert self.status_hook is not None, "BoxLoop must install a status hook"
        self.status_hook(f"fixing CI ({attempts}/3)")
        return super().fix_ci(entry, ticket, pr_number)


def _bodies(github: MagicMock) -> list[str]:
    return [call.args[2] for call in github.update_issue_body.call_args_list]


def _red_pr_with_one_attempt(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / box_worker._FIX_ATTEMPTS_FILENAME).write_text(
        json.dumps({"owner/repo#55": {"attempts": 1, "escalated": False}})
    )
    ticket = make_ticket(3, status="in-progress")
    worker = _StepWorker(logs)
    worker.claims = {3: "box"}
    github = make_github()
    github.find_open_issue.return_value = 101
    github.find_open_pr.return_value = 55
    github.list_check_runs.return_value = [("pytest", "failure")]
    return worker, github, ticket


def test_status_issue_shows_fixing_ci_with_attempt_count_during_a_fix_run(tmp_path):
    worker, github, ticket = _red_pr_with_one_attempt(tmp_path)
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW

    loop.tick()

    assert len(worker.fix_ci_calls) == 1
    bodies = _bodies(github)
    during = next(b for b in bodies if "Step: fixing CI (2/3)\n" in b)
    assert "State: working\n" in during
    assert "Current: owner/repo #03\n" in during


def test_status_step_goes_back_to_none_after_the_run(tmp_path):
    worker, github, ticket = _red_pr_with_one_attempt(tmp_path)
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW
    loop.tick()
    github.update_issue_body.reset_mock()

    loop._write_status(loop._build_world())

    assert "Step: none\n" in _bodies(github)[0]


def test_a_failing_status_write_does_not_stop_the_run(tmp_path):
    worker, github, ticket = _red_pr_with_one_attempt(tmp_path)
    github.update_issue_body.side_effect = RuntimeError("boom")
    loop = make_loop(tmp_path, worker, github, tickets=[ticket])
    loop._last_status_write = _NOW

    loop.tick()

    assert len(worker.fix_ci_calls) == 1


def test_status_issue_shows_last_pr_starts_and_waiting_for_quota(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / box_worker._LEDGER_FILENAME).write_text(
        json.dumps(
            [
                {"repo": "owner/repo", "ticket": 1, "started_at": "2026-09-26T08:00:00+00:00"},
                {"repo": "owner/repo", "ticket": 2, "started_at": "2026-09-26T09:00:00+00:00"},
                {"repo": "owner/repo", "ticket": 3, "started_at": "2026-09-24T09:00:00+00:00"},
            ]
        )
    )
    (logs / "box_last_pr.json").write_text(
        json.dumps(
            {
                "repo": "owner/repo",
                "ticket": 2,
                "pr_number": 124,
                "opened_at": "2026-09-26T09:30:00+00:00",
            }
        )
    )
    (logs / box_worker._PAUSE_FILENAME).write_text(
        json.dumps(
            {
                "first_failure": "2026-09-26T11:00:00+00:00",
                "retry_at": "2026-09-26T15:00:00+00:00",
                "weekly_cap_alert_open": False,
            }
        )
    )
    worker = FakeWorker()
    github = make_github()
    github.find_open_issue.return_value = 101
    loop = make_loop(tmp_path, worker, github, tickets=[])

    loop.tick()

    body = _bodies(github)[0]
    assert "Last PR: owner/repo #02, PR #124, 2026-09-26 4:30 AM CDT\n" in body
    assert "Started (24h): owner/repo 2/10\n" in body
    assert "Step: waiting for quota\n" in body
    assert "Paused until: 2026-09-26 10:00 AM CDT\n" in body


# ---------------------------------------------------------------------------
# Ticket 78: Central time for logs, UTC for machine files
# ---------------------------------------------------------------------------


def test_box_log_lines_are_central(tmp_path, monkeypatch):
    import time

    fixed = datetime.datetime(2026, 7, 1, 20, 11, 5, tzinfo=datetime.UTC).timestamp()
    root = logging.getLogger()
    before = list(root.handlers)
    level = root.level
    monkeypatch.setattr(
        box_worker._CentralFormatter, "converter", staticmethod(lambda _secs: time.gmtime(fixed))
    )
    try:
        box_worker._configure_logging(str(tmp_path))
        logging.getLogger("ticket_engine.box_worker").warning("x")
        added = [h for h in root.handlers if h not in before]
        for h in added:
            h.flush()
        text = (tmp_path / "box-worker.log").read_text(encoding="utf-8")
    finally:
        for h in [h for h in root.handlers if h not in before]:
            root.removeHandler(h)
            h.close()
        root.setLevel(level)
    assert text.startswith("2026-07-01 3:11:05 PM CDT WARNING ticket_engine.box_worker: x")


def test_machine_files_stay_utc(tmp_path):
    worker = FakeWorker()
    worker.run_one_result = FakeRunResult("quota", reset_at=None)
    loop = make_loop(tmp_path, worker, make_github(), tickets=[make_ticket(4)])
    loop._last_status_write = _NOW

    loop.tick()

    logs = tmp_path / "logs"
    ledger = json.loads((logs / box_worker._LEDGER_FILENAME).read_text())
    pause = json.loads((logs / box_worker._PAUSE_FILENAME).read_text())
    assert ledger[0]["started_at"].endswith("+00:00")
    assert pause["first_failure"].endswith("+00:00")
    assert pause["retry_at"].endswith("+00:00")


# ---------------------------------------------------------------------------
# Ticket 80: the box updates its own engine
# ---------------------------------------------------------------------------

_OLD_SHA = "a" * 40
_NEW_SHA = "b" * 40


def _engine_runner(running: str, calls: list, fail_on: str | None = None):
    def runner(args, cwd, env):
        calls.append(list(args))
        if "rev-parse" in args and "HEAD" in args:
            return (0, running + "\n")
        if fail_on is not None and fail_on in args:
            return (1, "boom")
        return (0, "")

    return runner


def _make_update_loop(tmp_path, calls, exits, fail_on=None):
    gh = make_github()
    gh.get_default_branch_sha.return_value = _NEW_SHA
    loop = make_loop(
        tmp_path, FakeWorker(), gh, git_runner=_engine_runner(_OLD_SHA, calls, fail_on)
    )

    def record_exit(code):
        exits.append(code)
        raise SystemExit(code)

    loop._exit = record_exit
    loop._last_status_write = _NOW - datetime.timedelta(minutes=1)
    return loop, gh


def test_update_step_checks_out_reinstalls_and_exits_75(tmp_path):
    import sys

    calls: list[list[str]] = []
    exits: list[int] = []
    loop, gh = _make_update_loop(tmp_path, calls, exits)
    with pytest.raises(SystemExit):
        loop.tick()

    engine = str(pathlib.Path(ticket_engine.__file__).resolve().parents[2])
    updates = [c for c in calls if "rev-parse" not in c and "pull" not in c]
    assert updates == [
        ["git", "-C", engine, "fetch", "origin", "master"],
        ["git", "-C", engine, "checkout", "--detach", _NEW_SHA],
        [sys.executable, "-m", "pip", "install", "-e", engine],
    ]
    assert exits == [75]
    state = json.loads((tmp_path / "logs" / "launcher_state.json").read_text("utf-8"))
    assert state["current_commit"] == _NEW_SHA
    assert state["updated_at"]
    gh.get_default_branch_sha.assert_called_with("owner/engine", "master")


def test_failed_checkout_does_not_exit(tmp_path):
    calls: list[list[str]] = []
    exits: list[int] = []
    loop, _ = _make_update_loop(tmp_path, calls, exits, fail_on="--detach")
    loop.tick()

    assert exits == []
    assert not any(c[1:3] == ["-m", "pip"] for c in calls)
    state = json.loads((tmp_path / "logs" / "launcher_state.json").read_text("utf-8"))
    assert state["current_commit"] == _OLD_SHA


def test_rollback_record_raises_one_alert_naming_the_bad_commit(tmp_path):
    gh = make_github()
    loop = make_loop(tmp_path, FakeWorker(), gh)
    loop._last_status_write = _NOW - datetime.timedelta(minutes=1)
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    (logs / "rollback.json").write_text(
        json.dumps({"bad_commit": _NEW_SHA, "good_commit": _OLD_SHA, "at": _NOW.isoformat()}),
        encoding="utf-8",
    )

    created: list[tuple] = []

    def create_issue(repo, title, body, labels):
        created.append((title, body))
        return 200 + len(created)

    gh.create_issue.side_effect = create_issue
    gh.find_open_issue.side_effect = lambda repo, label, title: (
        300 if any(t == title for t, _ in created) else None
    )

    loop.tick()
    loop.tick()

    alerts = [c for c in created if c[0] == "Box alert: engine update rolled back"]
    assert len(alerts) == 1
    assert f"Commit: {_NEW_SHA}" in alerts[0][1]
    assert not (logs / "rollback.json").exists()
    assert (logs / "rollback.reported.json").exists()


# ---------------------------------------------------------------------------
# Ticket 61: Box checks each repo is ready
# ---------------------------------------------------------------------------


def test_repo_without_engine_config_is_not_ready_and_gets_no_claim(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    repo_dir = projects_dir / "repo-a"
    repo_dir.mkdir(parents=True)
    # No .ticket-engine.toml

    gh = make_github()
    gh.can_read_variables.return_value = True

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    ready_ticket = make_ticket(1, status="ready-for-agent")
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        tickets=[ready_ticket],
        repo_list_fn=lambda: repo_list,
        projects_dir=str(projects_dir),
    )
    loop._last_status_write = _NOW
    world = loop._build_world()
    assert len(world.repos) == 1
    assert world.repos[0].accepting_new is False
    assert world.not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.no_engine_config),)

    core = BoxCore()
    step = core.next_step(world)
    assert not isinstance(step, ClaimTicket)


def test_repo_the_token_cannot_reach_is_not_ready(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    repo_dir = projects_dir / "repo-a"
    repo_dir.mkdir(parents=True)
    (repo_dir / ".ticket-engine.toml").write_text("", encoding="utf-8")

    gh = make_github()
    gh.can_read_variables.return_value = False

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        projects_dir=str(projects_dir),
    )
    world = loop._build_world()
    assert len(world.repos) == 1
    assert world.repos[0].accepting_new is False
    assert world.not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.no_token_access),)


def test_failed_environment_makes_the_repo_not_ready(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_dir = tmp_path / "projects"
    repo_dir = projects_dir / "repo-a"
    repo_dir.mkdir(parents=True)
    (repo_dir / ".ticket-engine.toml").write_text("", encoding="utf-8")

    gh = make_github()
    gh.can_read_variables.return_value = True

    from ticket_engine.repo_env import EnvPaths, EnvResult

    paths = EnvPaths(
        root=tmp_path / "envs" / "repo-a",
        bin_dir=tmp_path / "envs" / "repo-a" / "bin",
        python=tmp_path / "envs" / "repo-a" / "bin" / "python",
    )
    monkeypatch.setattr(
        box_worker,
        "ensure_repo_env",
        lambda *args, **kwargs: EnvResult(ok=False, rebuilt=False, paths=paths, fingerprint="hex1"),
    )

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        projects_dir=str(projects_dir),
    )
    world = loop._build_world()
    assert len(world.repos) == 1
    assert world.repos[0].accepting_new is False
    assert world.not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.env_failed),)


def test_ready_repo_is_claimed_from_as_before(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_dir = tmp_path / "projects"
    repo_dir = projects_dir / "repo-a"
    repo_dir.mkdir(parents=True)
    (repo_dir / ".ticket-engine.toml").write_text("", encoding="utf-8")

    gh = make_github()
    gh.can_read_variables.return_value = True

    from ticket_engine.repo_env import EnvPaths, EnvResult

    paths = EnvPaths(
        root=tmp_path / "envs" / "repo-a",
        bin_dir=tmp_path / "envs" / "repo-a" / "bin",
        python=tmp_path / "envs" / "repo-a" / "bin" / "python",
    )
    monkeypatch.setattr(
        box_worker,
        "ensure_repo_env",
        lambda *args, **kwargs: EnvResult(ok=True, rebuilt=False, paths=paths, fingerprint="hex1"),
    )

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    ready_ticket = make_ticket(1, status="ready-for-agent")
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        tickets=[ready_ticket],
        repo_list_fn=lambda: repo_list,
        projects_dir=str(projects_dir),
    )
    loop._last_status_write = _NOW
    world = loop._build_world()
    assert len(world.repos) == 1
    assert world.repos[0].accepting_new is True
    assert world.not_ready == ()

    core = BoxCore()
    step = core.next_step(world)
    assert isinstance(step, ClaimTicket)
    assert step.repo == "org/repo-a"
    assert step.ticket.number == 1


def test_env_failure_is_retried_only_when_the_fingerprint_changes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_dir = tmp_path / "projects"
    repo_dir = projects_dir / "repo-a"
    repo_dir.mkdir(parents=True)
    (repo_dir / ".ticket-engine.toml").write_text("", encoding="utf-8")
    req_file = repo_dir / "requirements.txt"
    req_file.write_text("package-a==1.0.0\n", encoding="utf-8")

    gh = make_github()
    gh.can_read_variables.return_value = True

    from ticket_engine.repo_env import EnvPaths, EnvResult

    paths = EnvPaths(
        root=tmp_path / "envs" / "repo-a",
        bin_dir=tmp_path / "envs" / "repo-a" / "bin",
        python=tmp_path / "envs" / "repo-a" / "bin" / "python",
    )

    call_count = 0

    def fake_ensure_env(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return EnvResult(ok=False, rebuilt=False, paths=paths, fingerprint="fp")

    monkeypatch.setattr(box_worker, "ensure_repo_env", fake_ensure_env)

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        projects_dir=str(projects_dir),
    )

    # Tick 1: env check runs and fails
    world1 = loop._build_world()
    assert call_count == 1
    assert world1.not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.env_failed),)

    readiness_file = pathlib.Path(loop.config.logs_dir) / "box_readiness.json"
    assert readiness_file.is_file()
    readiness_data = json.loads(readiness_file.read_text(encoding="utf-8"))
    assert "org/repo-a" in readiness_data
    assert "env_failed_fingerprint" in readiness_data["org/repo-a"]

    # Tick 2: fingerprint has not changed -> ensure_repo_env is NOT called again
    world2 = loop._build_world()
    assert call_count == 1
    assert world2.not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.env_failed),)

    # Edit requirements.txt to change fingerprint
    req_file.write_text("package-a==2.0.0\n", encoding="utf-8")

    # Tick 3: fingerprint changed -> ensure_repo_env is called again
    world3 = loop._build_world()
    assert call_count == 2
    assert world3.not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.env_failed),)


def test_status_body_lists_not_ready_repos(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    repo_dir = projects_dir / "a"
    repo_dir.mkdir(parents=True)
    # No .ticket-engine.toml

    gh = make_github()
    gh.can_read_variables.return_value = True

    repo_list = [RepoListEntry(repo="o/a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        projects_dir=str(projects_dir),
    )
    loop.tick()

    gh.update_issue_body.assert_called_once()
    _, _, body = gh.update_issue_body.call_args[0]
    assert "Not ready: o/a (no_engine_config)" in body
    assert str(projects_dir) not in body
    assert "projects/a" not in body
    assert "projects\\a" not in body


# ---------------------------------------------------------------------------
# Ticket 62: Box runs each repo's baseline, and raises one alert per not-ready repo
# ---------------------------------------------------------------------------


def _setup_repo_with_fake_env(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    repo_name: str = "repo-a",
    toml_text: str = 'gate_commands = ["cmd-1", "cmd-2"]\n[test_env]\nFOO = "bar"\n',
) -> tuple[pathlib.Path, pathlib.Path]:
    from ticket_engine.repo_env import EnvPaths, EnvResult

    projects_dir = tmp_path / "projects"
    repo_dir = projects_dir / repo_name
    repo_dir.mkdir(parents=True)
    (repo_dir / ".ticket-engine.toml").write_text(toml_text, encoding="utf-8")

    paths = EnvPaths(
        root=tmp_path / "envs" / repo_name,
        bin_dir=tmp_path / "envs" / repo_name / "bin",
        python=tmp_path / "envs" / repo_name / "bin" / "python",
    )
    monkeypatch.setattr(
        box_worker,
        "ensure_repo_env",
        lambda *args, **kwargs: EnvResult(ok=True, rebuilt=False, paths=paths, fingerprint="fp1"),
    )
    return projects_dir, repo_dir


def test_baseline_runs_once_per_head_and_fingerprint(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_dir, repo_dir = _setup_repo_with_fake_env(tmp_path, monkeypatch)
    req_file = repo_dir / "requirements.txt"
    req_file.write_text("pkg==1.0\n", encoding="utf-8")

    gh = make_github()
    gh.can_read_variables.return_value = True

    calls: list[tuple[object, str, dict[str, str] | None, bool]] = []

    def fake_runner(args, cwd, env, shell, timeout):
        calls.append((args, cwd, env, shell))
        return 0, "ok"

    monkeypatch.setattr(box_worker, "default_command_runner", fake_runner)

    def fake_git(args, cwd, env):
        if "rev-parse" in args:
            return 0, "aaa111122223333444455556666777788889999\n"
        return 0, ""

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        git_runner=fake_git,
        projects_dir=str(projects_dir),
    )

    world1 = loop._build_world()
    assert len(calls) == 2
    assert calls[0][0] == "cmd-1"
    assert calls[1][0] == "cmd-2"
    assert calls[0][1] == str(repo_dir)
    assert calls[0][2] is not None
    assert calls[0][2]["FOO"] == "bar"
    assert str(tmp_path / "envs" / "repo-a") == calls[0][2]["VIRTUAL_ENV"]
    assert world1.not_ready == ()
    assert world1.repos[0].accepting_new is True

    readiness_file = pathlib.Path(loop.config.logs_dir) / "box_readiness.json"
    readiness = json.loads(readiness_file.read_text(encoding="utf-8"))
    assert readiness["org/repo-a"]["baseline"]["sha"] == "aaa111122223333444455556666777788889999"
    assert readiness["org/repo-a"]["baseline"]["passed"] is True

    # Same HEAD + same fingerprint: cached, nothing runs
    world2 = loop._build_world()
    assert len(calls) == 2
    assert world2.not_ready == ()
    assert world2.repos[0].accepting_new is True

    # Change dependency file -> fingerprint changes -> baseline reruns
    req_file.write_text("pkg==2.0\n", encoding="utf-8")
    world3 = loop._build_world()
    assert len(calls) == 4
    assert world3.not_ready == ()


def test_red_baseline_makes_the_repo_not_ready(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    projects_dir, _ = _setup_repo_with_fake_env(
        tmp_path,
        monkeypatch,
        toml_text='gate_commands = ["cmd-fail", "cmd-after"]\n',
    )
    gh = make_github()
    gh.can_read_variables.return_value = True

    seen_cmds: list[str] = []

    def fake_runner(args, cwd, env, shell, timeout):
        seen_cmds.append(str(args))
        if args == "cmd-fail":
            return 1, "boom"
        return 0, "ok"

    monkeypatch.setattr(box_worker, "default_command_runner", fake_runner)

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        git_runner=lambda args, cwd, env: (0, "deadbeef1234567890\n") if "rev-parse" in args else (0, ""),
        projects_dir=str(projects_dir),
    )

    with caplog.at_level(logging.WARNING, logger="ticket_engine.box_worker"):
        world = loop._build_world()

    assert seen_cmds == ["cmd-fail", "cmd-after"]
    assert world.repos[0].accepting_new is False
    assert world.not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.baseline_red),)
    assert "baseline red for org/repo-a at deadbee:" in caplog.text
    assert "FAIL (exit 1) cmd-fail" in caplog.text
    assert "boom" in caplog.text


def test_new_head_reruns_a_red_baseline_and_clears_it_when_green(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_dir, _ = _setup_repo_with_fake_env(
        tmp_path,
        monkeypatch,
        toml_text='gate_commands = ["pytest"]\n',
    )
    gh = make_github()
    gh.can_read_variables.return_value = True

    state = {"sha": "aaaa1111", "rc": 1}
    calls = 0

    def fake_runner(args, cwd, env, shell, timeout):
        nonlocal calls
        calls += 1
        return state["rc"], "output"

    monkeypatch.setattr(box_worker, "default_command_runner", fake_runner)

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        git_runner=lambda args, cwd, env: (0, state["sha"] + "\n") if "rev-parse" in args else (0, ""),
        projects_dir=str(projects_dir),
    )

    world1 = loop._build_world()
    assert calls == 1
    assert world1.not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.baseline_red),)

    # Same HEAD -> cached red, does not rerun
    world2 = loop._build_world()
    assert calls == 1
    assert world2.not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.baseline_red),)

    # New HEAD + green -> reruns and clears not_ready
    state["sha"] = "bbbb2222"
    state["rc"] = 0
    world3 = loop._build_world()
    assert calls == 2
    assert world3.not_ready == ()
    assert world3.repos[0].accepting_new is True


def test_baseline_output_never_reaches_a_github_request_body(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = "FAKE_BASELINE_SECRET_OUTPUT_12345"
    projects_dir, _ = _setup_repo_with_fake_env(
        tmp_path,
        monkeypatch,
        toml_text='gate_commands = ["pytest"]\n',
    )
    gh = make_github()
    gh.can_read_variables.return_value = True
    ran = False

    def fake_runner(args, cwd, env, shell, timeout):
        nonlocal ran
        ran = True
        return 1, marker

    monkeypatch.setattr(box_worker, "default_command_runner", fake_runner)

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        git_runner=lambda args, cwd, env: (0, "abc1234\n") if "rev-parse" in args else (0, ""),
        projects_dir=str(projects_dir),
    )
    loop.tick()

    assert ran is True
    assert loop._not_ready == (NotReady(repo="org/repo-a", reason=NotReadyReason.baseline_red),)
    for call in gh.mock_calls:
        assert marker not in repr(call)


def test_local_config_reads_baseline_timeout(tmp_path: pathlib.Path) -> None:
    from ticket_engine.local_config import load_local_config

    assert LocalWorkerConfig().baseline_timeout_minutes == 30
    config_file = tmp_path / "local.toml"
    config_file.write_text("baseline_timeout_minutes = 45\n", encoding="utf-8")
    assert load_local_config(config_file).baseline_timeout_minutes == 45


def test_not_ready_repo_opens_one_alert_across_ticks(tmp_path: pathlib.Path) -> None:
    projects_dir = tmp_path / "projects"
    (projects_dir / "repo-a").mkdir(parents=True)
    # Missing .ticket-engine.toml -> not ready

    open_issues: dict[str, int] = {}
    created: list[tuple[str, str, str, list[str]]] = []

    gh = make_github()
    gh.can_read_variables.return_value = True

    def fake_find_open_issue(repo, label, title):
        return open_issues.get(title)

    def fake_create_issue(repo, title, body, labels):
        num = len(open_issues) + 200
        open_issues[title] = num
        created.append((repo, title, body, labels))
        return num

    gh.find_open_issue.side_effect = fake_find_open_issue
    gh.create_issue.side_effect = fake_create_issue

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        projects_dir=str(projects_dir),
    )

    loop.tick()
    repo_alerts = [c for c in created if c[1] == "Box alert: org/repo-a not ready"]
    assert len(repo_alerts) == 1
    assert repo_alerts[0][3] == ["engine:box-alert"]
    assert "Reason: no_engine_config" in repo_alerts[0][2]

    # Advance past status_interval_minutes and tick again -> still only one alert opened
    loop._clock["now"] = _NOW + datetime.timedelta(minutes=31)
    loop.tick()
    repo_alerts = [c for c in created if c[1] == "Box alert: org/repo-a not ready"]
    assert len(repo_alerts) == 1


def test_alert_closes_when_the_repo_becomes_ready(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ticket_engine.repo_env import EnvPaths, EnvResult

    projects_dir = tmp_path / "projects"
    repo_dir = projects_dir / "repo-a"
    repo_dir.mkdir(parents=True)
    # Tick 1: missing .ticket-engine.toml -> opens alert

    open_issues: dict[str, int] = {}
    closed: list[tuple[str, int]] = []

    gh = make_github()
    gh.can_read_variables.return_value = True

    def fake_find_open_issue(repo, label, title):
        return open_issues.get(title)

    def fake_create_issue(repo, title, body, labels):
        num = len(open_issues) + 200
        open_issues[title] = num
        return num

    def fake_close_issue(repo, number):
        closed.append((repo, number))
        for k, v in list(open_issues.items()):
            if v == number:
                del open_issues[k]

    gh.find_open_issue.side_effect = fake_find_open_issue
    gh.create_issue.side_effect = fake_create_issue
    gh.close_issue.side_effect = fake_close_issue

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        git_runner=lambda args, cwd, env: (0, "abc1234\n") if "rev-parse" in args else (0, ""),
        projects_dir=str(projects_dir),
    )

    loop.tick()
    assert "Box alert: org/repo-a not ready" in open_issues
    alert_num = open_issues["Box alert: org/repo-a not ready"]

    # Now make the repo ready
    (repo_dir / ".ticket-engine.toml").write_text('gate_commands = ["pytest"]\n', encoding="utf-8")
    paths = EnvPaths(
        root=tmp_path / "envs" / "repo-a",
        bin_dir=tmp_path / "envs" / "repo-a" / "bin",
        python=tmp_path / "envs" / "repo-a" / "bin" / "python",
    )
    monkeypatch.setattr(
        box_worker,
        "ensure_repo_env",
        lambda *args, **kwargs: EnvResult(ok=True, rebuilt=False, paths=paths, fingerprint="fp1"),
    )
    monkeypatch.setattr(
        box_worker,
        "default_command_runner",
        lambda args, cwd, env, shell, timeout: (0, "ok"),
    )

    loop._clock["now"] = _NOW + datetime.timedelta(minutes=31)
    loop.tick()
    assert ("owner/engine", alert_num) in closed
    assert "Box alert: org/repo-a not ready" not in open_issues


def test_baseline_commands_run_with_the_configured_timeout(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every baseline gate command gets baseline_timeout_minutes, in seconds."""
    projects_dir, _ = _setup_repo_with_fake_env(tmp_path, monkeypatch)
    gh = make_github()
    gh.can_read_variables.return_value = True

    timeouts: list[tuple[str, object]] = []

    def fake_runner(args, cwd, env, shell, timeout):
        timeouts.append((str(args), timeout))
        return 0, "ok"

    monkeypatch.setattr(box_worker, "default_command_runner", fake_runner)

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        git_runner=lambda args, cwd, env: (0, "abc1234\n") if "rev-parse" in args else (0, ""),
        projects_dir=str(projects_dir),
        baseline_timeout_minutes=2,
    )
    loop._build_world()

    assert timeouts == [("cmd-1", 120), ("cmd-2", 120)]


def test_baseline_command_that_times_out_is_red(tmp_path: pathlib.Path) -> None:
    """The real runner stops a command at its timeout and reports a non-zero exit,
    which run_gate counts as red."""
    import sys
    import time

    from ticket_engine.gate import format_gate_report, run_gate
    from ticket_engine.repo_env import default_command_runner

    def runner(args, cwd, env, shell):
        return default_command_runner(args, cwd, env, shell, timeout=0.5)

    started = time.monotonic()
    result = run_gate(
        [f'"{sys.executable}" -c "import time; time.sleep(30)"'],
        str(tmp_path),
        None,
        run=runner,
    )
    assert result.passed is False
    assert "timed out after 0.5s" in format_gate_report(result)
    assert time.monotonic() - started < 10


def test_unreadable_head_skips_the_baseline_and_says_so(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed `git rev-parse HEAD` runs no baseline and is logged, not passed over silently."""
    projects_dir, _ = _setup_repo_with_fake_env(tmp_path, monkeypatch)
    gh = make_github()
    gh.can_read_variables.return_value = True

    ran: list[object] = []

    def fake_runner(args, cwd, env, shell, timeout):
        ran.append(args)
        return 0, "ok"

    monkeypatch.setattr(box_worker, "default_command_runner", fake_runner)

    repo_list = [RepoListEntry(repo="org/repo-a", box=True)]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        repo_list_fn=lambda: repo_list,
        git_runner=lambda args, cwd, env: (128, "fatal: not a git repository")
        if "rev-parse" in args
        else (0, ""),
        projects_dir=str(projects_dir),
    )
    with caplog.at_level(logging.WARNING, logger="ticket_engine.box_worker"):
        loop._build_world()

    assert ran == []
    assert any(
        "could not read HEAD for org/repo-a" in r.getMessage() and "baseline not run" in r.getMessage()
        for r in caplog.records
    )


def _prune_git_runner(ticket_files: dict[str, str]):
    """Fake git runner serving default-branch ticket files for prune tests."""
    def runner(args, cwd=None, env=None):
        if args[:3] == ["git", "ls-tree", "-r"]:
            return 0, "\n".join(ticket_files.keys())
        if len(args) >= 3 and args[:2] == ["git", "show"]:
            spec = args[2]
            _, _, rel_path = spec.partition(":")
            if rel_path in ticket_files:
                return 0, ticket_files[rel_path]
            return 128, "not found"
        return 0, ""

    return runner


def test_box_prune_deletes_a_resolved_claim_and_closes_its_escalation_issue(
    tmp_path: pathlib.Path,
) -> None:
    ticket_path = ".scratch/effort-a/issues/05-done.md"
    ticket_md = (
        "# 5: Done ticket\n\n"
        "**Status:** done\n\n"
        "**Blocked by:** None\n\n"
        "## Acceptance criteria\n\n- [x] ok (by hand)\n"
    )
    gh = make_github()
    gh.list_claim_branches.return_value = ["claim/effort-a/05"]
    gh.list_open_issues.return_value = [
        {"number": 77, "title": "Escalation: effort-a-05 done"}
    ]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        git_runner=_prune_git_runner({ticket_path: ticket_md}),
        pruned=False,
    )
    loop._last_status_write = _NOW

    loop.tick()

    gh.comment_on_issue.assert_called_once()
    assert gh.comment_on_issue.call_args.args[:2] == ("owner/repo", 77)
    gh.close_issue.assert_called_once_with("owner/repo", 77)
    gh.delete_branch.assert_called_once_with("owner/repo", "claim/effort-a/05")
    for call in gh.create_issue.call_args_list:
        assert "prune" not in str(call).lower()
    for call in gh.update_issue_body.call_args_list:
        body = str(call.args[2] if len(call.args) > 2 else call)
        assert "deleted" not in body.lower() and "kept" not in body.lower()


def test_box_prune_time_survives_a_restart(tmp_path: pathlib.Path) -> None:
    ticket_path = ".scratch/effort-a/issues/05-done.md"
    ticket_md = (
        "# 5: Done ticket\n\n"
        "**Status:** done\n\n"
        "**Blocked by:** None\n\n"
        "## Acceptance criteria\n\n- [x] ok (by hand)\n"
    )
    gh1 = make_github()
    gh1.list_claim_branches.return_value = ["claim/effort-a/05"]
    loop1 = make_loop(
        tmp_path,
        FakeWorker(),
        gh1,
        now=_NOW,
        git_runner=_prune_git_runner({ticket_path: ticket_md}),
        pruned=False,
    )
    loop1._last_status_write = _NOW
    loop1.tick()
    gh1.delete_branch.assert_called_once_with("owner/repo", "claim/effort-a/05")

    gh2 = make_github()
    gh2.list_claim_branches.return_value = ["claim/effort-a/05"]
    loop2 = make_loop(
        tmp_path,
        FakeWorker(),
        gh2,
        now=_NOW + datetime.timedelta(hours=2),
        git_runner=_prune_git_runner({ticket_path: ticket_md}),
        pruned=False,
    )
    loop2._last_status_write = _NOW + datetime.timedelta(hours=2)
    loop2.tick()
    gh2.delete_branch.assert_not_called()


def test_box_prune_never_touches_an_escalated_ticket(tmp_path: pathlib.Path) -> None:
    ticket_path = ".scratch/effort-a/issues/06-blocked.md"
    ticket_md = (
        "# 6: Blocked ticket\n\n"
        "**Status:** blocked\n\n"
        "**Blocked by:** None\n\n"
        "## Acceptance criteria\n\n- [ ] fix (by hand)\n"
    )
    gh = make_github()
    gh.list_claim_branches.return_value = ["claim/effort-a/06"]
    gh.list_branches.return_value = ["ticket/effort-a-06-blocked"]
    gh.list_open_issues.return_value = [
        {"number": 88, "title": "Escalation: effort-a-06 blocked"}
    ]
    loop = make_loop(
        tmp_path,
        FakeWorker(),
        gh,
        git_runner=_prune_git_runner({ticket_path: ticket_md}),
        pruned=False,
    )
    loop._last_status_write = _NOW

    loop.tick()

    gh.delete_branch.assert_not_called()
    gh.close_issue.assert_not_called()
    gh.comment_on_issue.assert_not_called()


def test_closing_the_breaker_alert_resumes_the_repo(tmp_path: pathlib.Path) -> None:
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    paused_at = (_NOW - datetime.timedelta(hours=1)).isoformat()
    (logs_dir / "circuit_breaker.json").write_text(
        json.dumps({"owner/repo": {"paused_at": paused_at, "resumed_at": None}}),
        encoding="utf-8",
    )

    gh1 = make_github()
    gh1.find_open_issue.return_value = None
    worker1 = FakeWorker()
    t = make_ticket(1, status="ready-for-agent")
    loop1 = make_loop(tmp_path, worker1, gh1, tickets=[t], now=_NOW)
    loop1._last_status_write = _NOW

    loop1.tick()

    saved = json.loads((logs_dir / "circuit_breaker.json").read_text(encoding="utf-8"))
    assert saved["owner/repo"]["paused_at"] is None
    assert saved["owner/repo"]["resumed_at"] is not None
    assert worker1.run_one_calls == []

    later = _NOW + datetime.timedelta(minutes=5)
    gh2 = make_github()
    worker2 = FakeWorker()
    loop2 = make_loop(tmp_path, worker2, gh2, tickets=[t], now=later)
    loop2._last_status_write = later

    loop2.tick()

    assert len(worker2.run_one_calls) == 1
    assert worker2.run_one_calls[0][1].number == 1


def test_box_never_writes_to_a_stale_claim(tmp_path: pathlib.Path) -> None:
    gh = make_github()
    gh.list_claim_branches.return_value = ["claim/effort-a/01"]
    gh.list_branches.return_value = ["ticket/effort-a-01-t"]
    gh.get_branch_head_time.return_value = _NOW - datetime.timedelta(hours=10)
    t1 = make_ticket(1, status="ready-for-agent")
    worker = FakeWorker()
    worker.claims = {1: ""}
    loop = make_loop(tmp_path, worker, gh, tickets=[t1], now=_NOW)

    loop.tick()

    gh.delete_branch.assert_not_called()
    gh.commit_file_change.assert_not_called()
    gh.close_issue.assert_not_called()
    gh.update_issue_body.assert_called_once()
    body = gh.update_issue_body.call_args.args[2]
    assert "Needs you (stale claims): owner/repo #01 since " in body
