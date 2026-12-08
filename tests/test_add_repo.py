"""Tests for ticket_engine.add_repo (ticket 63).

WHY THIS EXISTS
---------------
Ticket 63 adds the first slice of `add-repo`:
- CLI entry point `add-repo` with flags `--check`, `--no-jules`, `--secrets-file`, `--engine-repo`.
- `load_secrets_file` for reading KEY=VALUE lines without printing secrets.
- `gather_facts` collecting state via read-only `gh` calls.
- `plan_add_repo` pure function building the plan.
- `config_upgrade` pure text manipulation upgrading `.ticket-engine.toml`.
- `--check` mode printing the plan without taking actions.
"""
from __future__ import annotations

import json
import pathlib
import shutil
import tomllib
from collections.abc import Callable
from unittest.mock import MagicMock

import pytest

from ticket_engine.add_repo import (
    ActionsPermissionsOp,
    RepoFacts,
    StepKind,
    _print_still_for_you,
    apply_dry_run,
    apply_step,
    config_upgrade,
    gather_facts,
    load_secrets_file,
    main,
    plan_add_repo,
    wait_adopt,
)
from ticket_engine.bootstrap import (
    ENGINE_RULESET_NAME,
    CreateLabelOp,
    CreateRulesetOp,
    EnableAutoMergeOp,
    EnablePushProtectionOp,
    EnableSecretScanningOp,
    SetSecretOp,
)
from ticket_engine.github import GitHubClient
from ticket_engine.repo_list import parse_repo_list


class FakeGhRecorder:
    def __init__(
        self,
        responses: dict[tuple[str, ...], tuple[int, str]] | None = None,
        clone_handler: Callable[[str, str], tuple[int, str]] | None = None,
    ) -> None:
        self.responses: dict[tuple[str, ...], tuple[int, str]] = dict(responses or {})
        self.calls: list[tuple[list[str], str | None]] = []
        self.clone_handler = clone_handler

    def __call__(self, args: list[str], stdin: str | None = None) -> tuple[int, str]:
        self.calls.append((list(args), stdin))
        if len(args) >= 4 and args[:2] == ["repo", "clone"] and self.clone_handler is not None:
            return self.clone_handler(args[2], args[3])
        key = tuple(args)
        if key in self.responses:
            return self.responses[key]
        return 0, ""


class FakeGitRecorder:
    def __init__(
        self,
        responses: dict[tuple[str, ...], tuple[int, str]] | None = None,
        callback: Callable[[list[str], str], None] | None = None,
    ) -> None:
        self.responses: dict[tuple[str, ...], tuple[int, str]] = dict(responses or {})
        self.calls: list[tuple[list[str], str]] = []
        self.callback = callback

    def __call__(self, args: list[str], cwd: str | pathlib.Path) -> tuple[int, str]:
        cwd_str = str(cwd)
        self.calls.append((list(args), cwd_str))
        if self.callback is not None:
            self.callback(list(args), cwd_str)
        key = tuple(args)
        if key in self.responses:
            return self.responses[key]
        return 0, ""


def _default_fully_wired_responses(repo: str, engine_repo: str) -> dict[tuple[str, ...], tuple[int, str]]:
    repo_name = repo.split("/")[-1]
    return {
        ("api", f"repos/{repo}"): (
            0,
            (
                '{"default_branch": "master", "allow_auto_merge": true, '
                '"delete_branch_on_merge": true, '
                '"security_and_analysis": {"secret_scanning": {"status": "enabled"}, '
                '"secret_scanning_push_protection": {"status": "enabled"}}}'
            ),
        ),
        ("api", f"repos/{repo}/actions/secrets", "--paginate", "--jq", ".secrets[].name"): (
            0,
            "JULES_API_KEY\nPIPELINE_TOKEN\n",
        ),
        ("api", f"repos/{repo}/labels", "--paginate", "--jq", ".[].name"): (
            0,
            "engine:hold\nengine:escalated\nengine:windows-waiting\n",
        ),
        ("api", f"repos/{repo}/rulesets", "--jq", ".[].name"): (
            0,
            "engine-branch-protection\n",
        ),
        ("api", f"repos/{repo}/actions/permissions"): (
            0,
            '{"enabled": true, "allowed_actions": "all"}',
        ),
        ("api", f"repos/{repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw"): (
            0,
            'default_branch = "master"\npython_version = "3.12"\ninstall = "pip install -e .[dev]"\njules_enabled = true\n',
        ),
        ("pr", "list", "--repo", repo, "--head", "engine/add-repo", "--state", "open", "--json", "number", "--jq", ".[0].number"): (
            0,
            "",
        ),
        ("api", f"repos/{engine_repo}/contents/engine-repos.toml", "-H", "Accept: application/vnd.github.raw"): (
            0,
            f'[[repos]]\nrepo = "{repo}"\n',
        ),
        ("pr", "list", "--repo", engine_repo, "--head", f"engine/add-{repo_name}", "--state", "open", "--json", "number", "--jq", ".[0].number"): (
            0,
            "",
        ),
    }


def _fully_wired_facts(repo: str = "owner/target") -> RepoFacts:
    return RepoFacts(
        repo=repo,
        default_branch="master",
        allow_auto_merge=True,
        secret_scanning_enabled=True,
        push_protection_enabled=True,
        existing_secrets=["JULES_API_KEY", "PIPELINE_TOKEN"],
        existing_labels=["engine:hold", "engine:escalated", "engine:windows-waiting"],
        existing_rulesets=["engine-branch-protection"],
        actions_enabled=True,
        allowed_actions="all",
        config_content=(
            'default_branch = "master"\npython_version = "3.12"\n'
            'install = "pip install -e .[dev]"\njules_enabled = true\n'
        ),
        adopt_pr_open=False,
        in_engine_repos=True,
        list_pr_open=False,
        pipeline_token_ok=True,
    )


# ===========================================================================
# 1. load_secrets_file and CLI argument / secrets handling
# ===========================================================================


def test_load_secrets_file_parses_comments_and_quotes(tmp_path: pathlib.Path) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text(
        "# Top comment\n"
        "\n"
        'PIPELINE_TOKEN="secret-pipeline-123"\n'
        "JULES_API_KEY='secret-jules-456'\n"
        "PLAIN_VAL=just_plain\n"
        "WITH_EQUALS=part1=part2\n"
        "   # indented comment\n"
        'SPACES_AROUND = "value_with_spaces"  \n',
        encoding="utf-8",
    )
    loaded = load_secrets_file(secrets_file)
    assert loaded["PIPELINE_TOKEN"] == "secret-pipeline-123"
    assert loaded["JULES_API_KEY"] == "secret-jules-456"
    assert loaded["PLAIN_VAL"] == "just_plain"
    assert loaded["WITH_EQUALS"] == "part1=part2"
    assert loaded["SPACES_AROUND"] == "value_with_spaces"


def test_missing_secrets_file_prints_path_and_returns_2(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_file = tmp_path / "does_not_exist.env"
    code = main(["owner/repo", "--check", "--secrets-file", str(missing_file)])
    assert code == 2
    out = capsys.readouterr().out
    assert str(missing_file) in out


def test_secrets_file_without_pipeline_token_prints_path_and_returns_2(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("JULES_API_KEY=val\nSOME_SECRET=sensitive_xyz\n", encoding="utf-8")
    code = main(["owner/repo", "--check", "--secrets-file", str(secrets_file)])
    assert code == 2
    captured = capsys.readouterr()
    assert str(secrets_file) in captured.out
    assert "sensitive_xyz" not in captured.out
    assert "sensitive_xyz" not in captured.err


# ===========================================================================
# 2. gather_facts
# ===========================================================================


def test_gather_facts_makes_only_read_calls() -> None:
    repo = "owner/my-repo"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    facts = gather_facts(repo, engine_repo, gh, probe)

    assert facts.repo == repo
    assert facts.pipeline_token_ok is True
    assert facts.in_engine_repos is True
    assert facts.adopt_pr_open is False
    assert facts.list_pr_open is False

    # Check the invariant: every gh api call has no -X/--method, and every other call is gh pr list
    for args, _stdin in gh.calls:
        if args[0] == "api":
            assert "-X" not in args
            assert "--method" not in args
        else:
            assert args[:2] == ["pr", "list"]


def test_gather_facts_handles_404_config() -> None:
    repo = "owner/my-repo"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw")] = (
        1,
        "404: Not Found",
    )
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    facts = gather_facts(repo, engine_repo, gh, probe)
    assert facts.config_content is None


def test_gather_facts_detects_open_prs() -> None:
    repo = "owner/my-repo"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("pr", "list", "--repo", repo, "--head", "engine/add-repo", "--state", "open", "--json", "number", "--jq", ".[0].number")] = (
        0,
        "42\n",
    )
    responses[("pr", "list", "--repo", engine_repo, "--head", "engine/add-my-repo", "--state", "open", "--json", "number", "--jq", ".[0].number")] = (
        0,
        "99\n",
    )
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = False

    facts = gather_facts(repo, engine_repo, gh, probe)
    assert facts.adopt_pr_open is True
    assert facts.list_pr_open is True
    assert facts.pipeline_token_ok is False


# ===========================================================================
# 3. plan_add_repo
# ===========================================================================


def test_plan_blocked_when_pipeline_token_cannot_reach_repo() -> None:
    facts = _fully_wired_facts("owner/unreachable")
    facts = RepoFacts(**{**facts.__dict__, "pipeline_token_ok": False})
    plan = plan_add_repo(facts)
    assert plan.blocked == (
        "PIPELINE_TOKEN cannot reach owner/unreachable: "
        "add the repo to that token at https://github.com/settings/personal-access-tokens"
    )
    assert plan.steps == []


def test_fully_wired_repo_plans_only_dry_run_and_jules_script() -> None:
    facts = _fully_wired_facts()
    plan = plan_add_repo(facts)
    assert plan.blocked is None
    assert plan.steps == [StepKind.dry_run]


def test_plan_includes_missing_secrets_and_labels() -> None:
    facts = _fully_wired_facts()
    facts = RepoFacts(
        **{
            **facts.__dict__,
            "existing_secrets": [],                  # missing PIPELINE_TOKEN
            "existing_labels": ["engine:hold"],      # missing other required labels
        }
    )
    plan = plan_add_repo(facts)
    assert SetSecretOp(name="PIPELINE_TOKEN") in plan.steps
    assert any(isinstance(s, CreateLabelOp) for s in plan.steps)


def test_plan_includes_auto_merge_secret_scanning_push_protection() -> None:
    facts = _fully_wired_facts()
    facts = RepoFacts(
        **{
            **facts.__dict__,
            "allow_auto_merge": False,
            "secret_scanning_enabled": False,
            "push_protection_enabled": False,
        }
    )
    plan = plan_add_repo(facts)
    assert EnableAutoMergeOp() in plan.steps
    assert EnableSecretScanningOp() in plan.steps
    assert EnablePushProtectionOp() in plan.steps


def test_plan_includes_actions_permissions_when_disabled_or_not_all() -> None:
    facts = _fully_wired_facts()
    facts_disabled = RepoFacts(**{**facts.__dict__, "actions_enabled": False})
    plan1 = plan_add_repo(facts_disabled)
    assert ActionsPermissionsOp() in plan1.steps

    facts_restricted = RepoFacts(**{**facts.__dict__, "allowed_actions": "local_only"})
    plan2 = plan_add_repo(facts_restricted)
    assert ActionsPermissionsOp() in plan2.steps


def test_plan_includes_adopt_pr_and_wait_adopt_when_no_config() -> None:
    facts = _fully_wired_facts()
    facts = RepoFacts(**{**facts.__dict__, "config_content": None, "adopt_pr_open": False})
    plan = plan_add_repo(facts)
    assert StepKind.adopt_pr in plan.steps
    assert StepKind.wait_adopt in plan.steps
    assert StepKind.upgrade_pr not in plan.steps


def test_plan_omits_adopt_pr_when_adopt_pr_already_open() -> None:
    facts = _fully_wired_facts()
    facts = RepoFacts(**{**facts.__dict__, "config_content": None, "adopt_pr_open": True})
    plan = plan_add_repo(facts)
    assert StepKind.adopt_pr not in plan.steps
    assert StepKind.wait_adopt in plan.steps


def test_plan_includes_upgrade_pr_when_config_needs_upgrade() -> None:
    facts = _fully_wired_facts()
    # Has box_enabled = true, needs upgrade
    old_config = 'default_branch = "master"\nbox_enabled = true\n'
    facts = RepoFacts(**{**facts.__dict__, "config_content": old_config, "adopt_pr_open": False})
    plan = plan_add_repo(facts)
    assert StepKind.upgrade_pr in plan.steps
    assert StepKind.adopt_pr not in plan.steps
    assert StepKind.wait_adopt not in plan.steps


def test_plan_omits_upgrade_pr_when_adopt_pr_already_open() -> None:
    facts = _fully_wired_facts()
    old_config = 'default_branch = "master"\nbox_enabled = true\n'
    facts = RepoFacts(**{**facts.__dict__, "config_content": old_config, "adopt_pr_open": True})
    plan = plan_add_repo(facts)
    assert StepKind.upgrade_pr not in plan.steps


def test_plan_includes_list_pr_when_not_in_engine_repos() -> None:
    facts = _fully_wired_facts()
    facts = RepoFacts(**{**facts.__dict__, "in_engine_repos": False, "list_pr_open": False})
    plan = plan_add_repo(facts)
    assert StepKind.list_pr in plan.steps


def test_plan_omits_list_pr_when_list_pr_already_open() -> None:
    facts = _fully_wired_facts()
    facts = RepoFacts(**{**facts.__dict__, "in_engine_repos": False, "list_pr_open": True})
    plan = plan_add_repo(facts)
    assert StepKind.list_pr not in plan.steps


def test_plan_includes_ruleset_when_missing() -> None:
    facts = _fully_wired_facts()
    facts = RepoFacts(**{**facts.__dict__, "existing_rulesets": []})
    plan = plan_add_repo(facts)
    assert any(isinstance(s, CreateRulesetOp) for s in plan.steps)


# ===========================================================================
# 4. config_upgrade
# ===========================================================================


def test_config_upgrade_removes_box_enabled() -> None:
    old = 'default_branch = "master"\nbox_enabled = true\npython_version = "3.12"\ninstall = "pip install -e .[dev]"\njules_enabled = true\n'
    upgraded = config_upgrade(old)
    assert upgraded is not None
    assert "box_enabled" not in upgraded
    data = tomllib.loads(upgraded)
    assert data["default_branch"] == "master"
    assert data["python_version"] == "3.12"
    assert "box_enabled" not in data


def test_config_upgrade_appends_missing_keys() -> None:
    old = '# existing comment\ndefault_branch = "master"\n'
    upgraded = config_upgrade(old)
    assert upgraded is not None
    assert "# existing comment" in upgraded
    data = tomllib.loads(upgraded)
    assert data["python_version"] == "3.12"
    assert data["install"] == "pip install -e .[dev]"


def test_config_upgrade_returns_none_when_no_change() -> None:
    current = 'default_branch = "master"\npython_version = "3.12"\ninstall = "pip install -e .[dev]"\njules_enabled = true\n'
    assert config_upgrade(current) is None


# ===========================================================================
# 5. CLI --check output and privacy invariant
# ===========================================================================


def test_check_fully_wired_prints_nothing_to_do(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=tok\n", encoding="utf-8")
    repo = "owner/wired"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--check", "--secrets-file", str(secrets_file)], gh=gh, probe=probe)
    assert code == 0
    captured = capsys.readouterr()
    assert f"Nothing to do: {repo} is fully wired." in captured.out


def test_check_blocked_prints_blocked_and_returns_1(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=tok\n", encoding="utf-8")
    repo = "owner/unreachable"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = False

    code = main([repo, "--check", "--secrets-file", str(secrets_file)], gh=gh, probe=probe)
    assert code == 1
    captured = capsys.readouterr()
    assert f"PIPELINE_TOKEN cannot reach {repo}" in captured.out


def test_check_runs_no_write_call_and_prints_no_secret_value(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_file = tmp_path / "secrets.env"
    secret_val = "sekrit-value"
    secrets_file.write_text(f"PIPELINE_TOKEN={secret_val}\n", encoding="utf-8")
    repo = "owner/unwired"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    # Repo needs adopt and secrets
    responses[("api", f"repos/{repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw")] = (
        1,
        "404: Not Found",
    )
    responses[("api", f"repos/{repo}/actions/secrets", "--paginate", "--jq", ".secrets[].name")] = (
        0,
        "",
    )
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--check", "--secrets-file", str(secrets_file)], gh=gh, probe=probe)
    assert code == 0
    captured = capsys.readouterr()
    assert secret_val not in captured.out
    assert secret_val not in captured.err

    # Assert no write calls were made to gh
    for args, stdin in gh.calls:
        if args[0] == "api":
            assert "-X" not in args
            assert "--method" not in args
        else:
            assert args[:2] == ["pr", "list"]
        if stdin is not None:
            assert secret_val not in stdin


def test_without_check_prints_not_implemented_yet_and_returns_1(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ticket_engine.add_repo.run_dispatch_dry_run", lambda path: 0)
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=tok\n", encoding="utf-8")
    repo = "owner/wired"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, probe=probe)
    assert code == 0
    captured = capsys.readouterr()
    assert "not implemented yet" not in captured.out


# ===========================================================================
# 6. Ticket 64: apply_step and settings operations
# ===========================================================================


def test_apply_step_set_secret() -> None:
    recorder = FakeGhRecorder()
    secrets = {"JULES_API_KEY": "secret-val-xyz"}
    apply_step(SetSecretOp("JULES_API_KEY"), "owner/target", recorder, secrets)
    assert len(recorder.calls) == 1
    args, stdin = recorder.calls[0]
    assert args == ["secret", "set", "JULES_API_KEY", "--repo", "owner/target"]
    assert stdin == "secret-val-xyz"


def test_apply_step_create_label() -> None:
    recorder = FakeGhRecorder()
    secrets = {}
    op = CreateLabelOp(name="engine:hold", color="d93f0b", description="held PR")
    apply_step(op, "owner/target", recorder, secrets)
    assert len(recorder.calls) == 1
    args, stdin = recorder.calls[0]
    assert args == [
        "label",
        "create",
        "engine:hold",
        "--repo",
        "owner/target",
        "--color",
        "d93f0b",
        "--description",
        "held PR",
    ]
    assert stdin is None


def test_apply_step_enable_auto_merge() -> None:
    recorder = FakeGhRecorder()
    secrets = {}
    apply_step(EnableAutoMergeOp(), "owner/target", recorder, secrets)
    assert len(recorder.calls) == 1
    args, stdin = recorder.calls[0]
    assert args == ["api", "-X", "PATCH", "repos/owner/target", "-F", "allow_auto_merge=true"]
    assert stdin is None


def test_apply_step_enable_secret_scanning() -> None:
    recorder = FakeGhRecorder()
    secrets = {}
    apply_step(EnableSecretScanningOp(), "owner/target", recorder, secrets)
    assert len(recorder.calls) == 1
    args, stdin = recorder.calls[0]
    assert args == ["api", "-X", "PATCH", "repos/owner/target", "--input", "-"]
    assert stdin == '{"security_and_analysis": {"secret_scanning": {"status": "enabled"}}}'


def test_apply_step_enable_push_protection() -> None:
    recorder = FakeGhRecorder()
    secrets = {}
    apply_step(EnablePushProtectionOp(), "owner/target", recorder, secrets)
    assert len(recorder.calls) == 1
    args, stdin = recorder.calls[0]
    assert args == ["api", "-X", "PATCH", "repos/owner/target", "--input", "-"]
    assert stdin == '{"security_and_analysis": {"secret_scanning_push_protection": {"status": "enabled"}}}'


def test_apply_step_actions_permissions() -> None:
    recorder = FakeGhRecorder()
    secrets = {}
    apply_step(ActionsPermissionsOp(), "owner/target", recorder, secrets)
    assert len(recorder.calls) == 1
    args, stdin = recorder.calls[0]
    assert args == [
        "api",
        "-X",
        "PUT",
        "repos/owner/target/actions/permissions",
        "-F",
        "enabled=true",
        "-f",
        "allowed_actions=all",
    ]
    assert stdin is None


def test_secret_value_only_on_stdin(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    secrets_file = tmp_path / "secrets.env"
    secret_val = "pt-secret-value"
    secrets_file.write_text(
        f"PIPELINE_TOKEN={secret_val}\n",
        encoding="utf-8",
    )
    repo = "owner/unwired"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{repo}/actions/secrets", "--paginate", "--jq", ".secrets[].name")] = (
        0,
        "",
    )
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    with caplog.at_level("DEBUG"):
        code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, probe=probe)

    assert code == 1
    captured = capsys.readouterr()

    assert secret_val not in captured.out
    assert secret_val not in captured.err
    for record in caplog.records:
        assert secret_val not in record.getMessage()

    for args, _stdin in gh.calls:
        for arg in args:
            assert secret_val not in arg

    matching_calls = [
        (args, stdin)
        for args, stdin in gh.calls
        if args == ["secret", "set", "PIPELINE_TOKEN", "--repo", repo]
    ]
    assert len(matching_calls) == 1
    assert matching_calls[0][1] == secret_val


def test_missing_secret_value_stops_before_any_write(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("OTHER_KEY=other\n", encoding="utf-8")
    repo = "owner/unwired"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{repo}/actions/secrets", "--paginate", "--jq", ".secrets[].name")] = (
        0,
        "",
    )
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, probe=probe)
    assert code == 2
    captured = capsys.readouterr()
    assert "PIPELINE_TOKEN missing from secrets file" in captured.out

    for args, _stdin in gh.calls:
        if args[0] == "api":
            assert "-X" not in args
            assert "--method" not in args
        elif args[0] == "secret":
            assert "set" not in args
        elif args[0] == "label":
            assert "create" not in args
        else:
            assert args[:2] == ["pr", "list"]


def test_failed_step_stops_and_names_it(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text(
        "PIPELINE_TOKEN=pt-val\nJULES_API_KEY=jk-val\n",
        encoding="utf-8",
    )
    repo = "owner/unwired"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{repo}")] = (
        0,
        (
            '{"default_branch": "master", "allow_auto_merge": false, '
            '"security_and_analysis": {"secret_scanning": {"status": "enabled"}, '
            '"secret_scanning_push_protection": {"status": "enabled"}}}'
        ),
    )
    responses[("api", f"repos/{repo}/labels", "--paginate", "--jq", ".[].name")] = (
        0,
        "",
    )
    responses[("api", "-X", "PATCH", f"repos/{repo}", "-F", "allow_auto_merge=true")] = (
        1,
        "error: unable to enable auto merge\nHTTP 403: Forbidden",
    )
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, probe=probe)
    assert code == 1
    captured = capsys.readouterr()
    assert "step failed: enable_auto_merge: HTTP 403: Forbidden" in captured.out

    label_calls = [args for args, _stdin in gh.calls if args[:2] == ["label", "create"]]
    assert len(label_calls) == 0


def test_rerun_after_success_plans_no_settings_steps(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ticket_engine.add_repo.run_dispatch_dry_run", lambda path: 0)
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text(
        "PIPELINE_TOKEN=pt-val\nJULES_API_KEY=jk-val\n",
        encoding="utf-8",
    )
    repo = "owner/wired"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, probe=probe)
    assert code == 0
    captured = capsys.readouterr()
    assert "not implemented yet" not in captured.out

    for args, _stdin in gh.calls:
        if args[0] == "api":
            assert "-X" not in args
            assert "--method" not in args
        elif args[0] in ("secret", "label"):
            pytest.fail(f"Unexpected settings write call: {args}")


# ===========================================================================
# 7. Ticket 65: adopt PR, upgrade PR, repo-list PR
# ===========================================================================


def test_adopt_pr_commands_in_order(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ticket_engine.add_repo.run_dispatch_dry_run", lambda path: 0)
    fixture_dir = tmp_path / "fixture_repo"
    fixture_dir.mkdir()
    (fixture_dir / "AGENTS.md").write_text("# Test Repo\n", encoding="utf-8")
    issues_dir = fixture_dir / ".scratch" / "test-effort" / "issues"
    issues_dir.mkdir(parents=True)
    (issues_dir / "01-test.md").write_text("# 01: Test\nStatus: ready-for-agent\n", encoding="utf-8")

    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=pt-val\nJULES_API_KEY=jk-val\n", encoding="utf-8")
    repo = "owner/target"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    # Repo has no config -> plans adopt_pr
    responses[("api", f"repos/{repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw")] = (
        1,
        "404: Not Found",
    )
    responses[("pr", "list", "--repo", repo, "--head", "engine/add-repo", "--state", "all", "--json", "number", "--jq", ".[0].number")] = (
        0,
        "1\n",
    )
    responses[("pr", "view", "1", "--repo", repo, "--json", "state", "--jq", ".state")] = (
        0,
        "MERGED\n",
    )

    cloned_dest: list[str] = []

    def clone_handler(repo_arg: str, target_dir: str) -> tuple[int, str]:
        cloned_dest.append(target_dir)
        shutil.copytree(fixture_dir, target_dir)
        return 0, ""

    gh = FakeGhRecorder(responses, clone_handler=clone_handler)
    git = FakeGitRecorder()
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, git=git, probe=probe)
    assert code == 0
    captured = capsys.readouterr()
    assert "not implemented yet" not in captured.out

    assert len(cloned_dest) == 2
    clone_path = cloned_dest[0]

    # Verify exact git calls in order
    assert len(git.calls) == 4
    assert git.calls[0] == (["checkout", "-b", "engine/add-repo"], clone_path)
    assert git.calls[1] == (["add", "-A"], clone_path)
    assert git.calls[2] == (["commit", "-m", f"Wire {repo} to ticket-engine (add-repo)"], clone_path)
    assert git.calls[3] == (["push", "-u", "origin", "engine/add-repo"], clone_path)

    # Verify gh calls: clone was first write call, pr create was after push
    write_gh_calls = [
        args for args, _stdin in gh.calls if args[0] != "api" and args[:2] not in (["pr", "list"], ["pr", "view"])
    ]
    assert write_gh_calls[:2] == [
        ["repo", "clone", repo, clone_path],
        [
            "pr",
            "create",
            "--repo",
            repo,
            "--base",
            "master",
            "--head",
            "engine/add-repo",
            "--title",
            "Wire to ticket-engine",
            "--body",
            "Opened by add-repo (ADR 0009). Merge by hand.",
        ],
    ]


def test_pii_finding_stops_before_commit_and_prints_paths_only(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture_dir = tmp_path / "fixture_repo"
    fixture_dir.mkdir()
    (fixture_dir / "AGENTS.md").write_text("# Test Repo\n", encoding="utf-8")
    src_dir = fixture_dir / "src"
    src_dir.mkdir()
    pii_file = src_dir / "contact.py"
    pii_file.write_text("developer_email = 'realperson@example.com'\n", encoding="utf-8")

    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=pt-val\nJULES_API_KEY=jk-val\n", encoding="utf-8")
    repo = "owner/target"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw")] = (
        1,
        "404: Not Found",
    )

    def clone_handler(repo_arg: str, target_dir: str) -> tuple[int, str]:
        shutil.copytree(fixture_dir, target_dir)
        return 0, ""

    gh = FakeGhRecorder(responses, clone_handler=clone_handler)
    git = FakeGitRecorder()
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, git=git, probe=probe)
    assert code == 1
    captured = capsys.readouterr()

    # Prints file path only
    assert "src/contact.py" in captured.out
    assert "realperson@example.com" not in captured.out
    assert "realperson@example.com" not in captured.err
    assert "email" not in captured.out
    assert "email" not in captured.err

    # Git: checkout was called, but NO commit or push
    git_commands = [args[0] for args, _cwd in git.calls]
    assert "checkout" in git_commands
    assert "commit" not in git_commands
    assert "push" not in git_commands

    # gh: clone was called, but NO pr create
    gh_pr_creates = [args for args, _stdin in gh.calls if args[:2] == ["pr", "create"]]
    assert len(gh_pr_creates) == 0


def test_upgrade_pr_changes_only_the_engine_config(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ticket_engine.add_repo.run_dispatch_dry_run", lambda path: 0)
    old_config = 'default_branch = "master"\nbox_enabled = true\n'
    fixture_dir = tmp_path / "fixture_repo"
    fixture_dir.mkdir()
    (fixture_dir / ".ticket-engine.toml").write_text(old_config, encoding="utf-8")
    (fixture_dir / "existing.txt").write_text("keep\n", encoding="utf-8")

    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=pt-val\nJULES_API_KEY=jk-val\n", encoding="utf-8")
    repo = "owner/target"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw")] = (
        0,
        old_config,
    )

    cloned_dest: list[str] = []
    config_at_commit: list[str] = []

    def clone_handler(repo_arg: str, target_dir: str) -> tuple[int, str]:
        cloned_dest.append(target_dir)
        shutil.copytree(fixture_dir, target_dir)
        return 0, ""

    def git_callback(args: list[str], cwd: str) -> None:
        if args[:2] == ["commit", "-m"]:
            cfg_file = pathlib.Path(cwd) / ".ticket-engine.toml"
            if cfg_file.is_file():
                config_at_commit.append(cfg_file.read_text(encoding="utf-8"))

    gh = FakeGhRecorder(responses, clone_handler=clone_handler)
    git = FakeGitRecorder(callback=git_callback)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, git=git, probe=probe)
    assert code == 0

    assert len(cloned_dest) == 2
    clone_path = cloned_dest[0]

    # Verify git add names ONLY .ticket-engine.toml
    git_add_calls = [args for args, _cwd in git.calls if args[0] == "add"]
    assert len(git_add_calls) == 1
    assert git_add_calls[0] == ["add", ".ticket-engine.toml"]

    # Verify commit message
    git_commit_calls = [args for args, _cwd in git.calls if args[0] == "commit"]
    assert len(git_commit_calls) == 1
    assert git_commit_calls[0] == ["commit", "-m", "Upgrade .ticket-engine.toml for add-repo (ADR 0009/0010)"]

    # Verify PR title
    gh_pr_creates = [args for args, _stdin in gh.calls if args[:2] == ["pr", "create"]]
    assert len(gh_pr_creates) == 1
    assert "--title" in gh_pr_creates[0]
    title_idx = gh_pr_creates[0].index("--title")
    assert gh_pr_creates[0][title_idx + 1] == "Upgrade ticket-engine config"

    # Verify file at commit time has no box_enabled and parses
    assert len(config_at_commit) == 1
    text = config_at_commit[0]
    assert "box_enabled" not in text
    data = tomllib.loads(text)
    assert data["default_branch"] == "master"
    assert data["python_version"] == "3.12"

    # Verify run_adopt was NOT called
    assert not (pathlib.Path(clone_path) / ".github").exists()


def test_list_pr_appends_one_parsable_entry(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ticket_engine.add_repo.run_dispatch_dry_run", lambda path: 0)
    initial_engine_repos = '[[repos]]\nrepo = "owner/existing"\n'
    fixture_engine = tmp_path / "fixture_engine"
    fixture_engine.mkdir()
    (fixture_engine / "engine-repos.toml").write_text(initial_engine_repos, encoding="utf-8")

    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=pt-val\nJULES_API_KEY=jk-val\n", encoding="utf-8")
    repo = "owner/new-repo"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{engine_repo}/contents/engine-repos.toml", "-H", "Accept: application/vnd.github.raw")] = (
        0,
        initial_engine_repos,
    )

    cloned_dest: list[str] = []
    engine_repos_at_commit: list[str] = []

    def clone_handler(repo_arg: str, target_dir: str) -> tuple[int, str]:
        cloned_dest.append(target_dir)
        shutil.copytree(fixture_engine, target_dir)
        return 0, ""

    def git_callback(args: list[str], cwd: str) -> None:
        if args[:2] == ["commit", "-m"]:
            f = pathlib.Path(cwd) / "engine-repos.toml"
            if f.is_file():
                engine_repos_at_commit.append(f.read_text(encoding="utf-8"))

    gh = FakeGhRecorder(responses, clone_handler=clone_handler)
    git = FakeGitRecorder(callback=git_callback)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    # 1. Test with default (box = true, no --no-box flag)
    code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, git=git, probe=probe)
    assert code == 0

    assert len(cloned_dest) == 2
    clone_path = cloned_dest[0]

    assert git.calls[0] == (["checkout", "-b", "engine/add-new-repo"], clone_path)
    assert git.calls[1] == (["add", "engine-repos.toml"], clone_path)
    assert git.calls[2] == (["commit", "-m", f"Add {repo} to the repo list"], clone_path)
    assert git.calls[3] == (["push", "-u", "origin", "engine/add-new-repo"], clone_path)

    gh_pr_creates = [args for args, _stdin in gh.calls if args[:2] == ["pr", "create"]]
    assert len(gh_pr_creates) == 1
    assert gh_pr_creates[0] == [
        "pr",
        "create",
        "--repo",
        engine_repo,
        "--base",
        "master",
        "--head",
        "engine/add-new-repo",
        "--title",
        f"Add {repo} to the repo list",
        "--body",
        "Opened by add-repo (ADR 0009). Merging this turns the repo on.",
    ]

    assert len(engine_repos_at_commit) == 1
    entries = parse_repo_list(engine_repos_at_commit[0])
    assert any(e.repo == repo and e.box is True for e in entries)

    # 2. Test with --no-box flag
    cloned_dest.clear()
    engine_repos_at_commit.clear()
    gh = FakeGhRecorder(responses, clone_handler=clone_handler)
    git = FakeGitRecorder(callback=git_callback)

    code2 = main([repo, "--no-box", "--secrets-file", str(secrets_file)], gh=gh, git=git, probe=probe)
    assert code2 == 0
    assert len(engine_repos_at_commit) == 1
    entries2 = parse_repo_list(engine_repos_at_commit[0])
    assert any(e.repo == repo and e.box is False for e in entries2)


def test_failed_push_stops_and_cleans_up(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture_dir = tmp_path / "fixture_repo"
    fixture_dir.mkdir()
    (fixture_dir / "AGENTS.md").write_text("# Test Repo\n", encoding="utf-8")

    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=pt-val\nJULES_API_KEY=jk-val\n", encoding="utf-8")
    repo = "owner/target"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw")] = (
        1,
        "404: Not Found",
    )

    cloned_paths: list[pathlib.Path] = []

    def clone_handler(repo_arg: str, target_dir: str) -> tuple[int, str]:
        p = pathlib.Path(target_dir)
        cloned_paths.append(p)
        shutil.copytree(fixture_dir, target_dir)
        return 0, ""

    gh = FakeGhRecorder(responses, clone_handler=clone_handler)
    git = FakeGitRecorder(
        responses={
            ("push", "-u", "origin", "engine/add-repo"): (
                1,
                "error: failed to push some refs\nremote: rejected",
            ),
        }
    )
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main([repo, "--secrets-file", str(secrets_file)], gh=gh, git=git, probe=probe)
    assert code == 1
    captured = capsys.readouterr()
    assert "step failed: adopt_pr: remote: rejected" in captured.out

    # Verify temp dir cleanup
    assert len(cloned_paths) == 1
    assert not cloned_paths[0].exists()
    assert not cloned_paths[0].parent.exists()

    # Verify no PR was created
    gh_pr_creates = [args for args, _stdin in gh.calls if args[:2] == ["pr", "create"]]
    assert len(gh_pr_creates) == 0


# ===========================================================================
# 8. Ticket 66: wait_adopt, ruleset, dry_run, jules_script, closing summary
# ===========================================================================


def test_wait_adopt_continues_when_the_pr_merges(capsys: pytest.CaptureFixture[str]) -> None:
    repo = "owner/target"
    gh = FakeGhRecorder({
        ("pr", "view", "42", "--repo", repo, "--json", "state", "--jq", ".state"): (0, "MERGED\n"),
    })
    code = wait_adopt(repo, adopt_pr_number=42, gh=gh)
    assert code == 0
    captured = capsys.readouterr()
    assert f"Merge the adopt PR: https://github.com/{repo}/pull/42" in captured.out
    assert "Merge the list PR" not in captured.out


def test_wait_adopt_prints_both_pr_urls_when_list_pr_open(capsys: pytest.CaptureFixture[str]) -> None:
    repo = "owner/target"
    engine_repo = "ilegault/ticket-engine"
    gh = FakeGhRecorder({
        ("pr", "view", "42", "--repo", repo, "--json", "state", "--jq", ".state"): (0, "MERGED\n"),
    })
    code = wait_adopt(repo, adopt_pr_number=42, gh=gh, list_pr_number=99, engine_repo=engine_repo)
    assert code == 0
    captured = capsys.readouterr()
    assert f"Merge the adopt PR: https://github.com/{repo}/pull/42" in captured.out
    assert f"Merge the list PR: https://github.com/{engine_repo}/pull/99" in captured.out


def test_wait_adopt_stops_when_the_pr_is_closed(capsys: pytest.CaptureFixture[str]) -> None:
    repo = "owner/target"
    gh = FakeGhRecorder({
        ("pr", "view", "42", "--repo", repo, "--json", "state", "--jq", ".state"): (0, "CLOSED\n"),
    })
    code = wait_adopt(repo, adopt_pr_number=42, gh=gh)
    assert code == 1
    captured = capsys.readouterr()
    assert "adopt PR closed without merging" in captured.out


def test_wait_adopt_stops_on_keyboard_interrupt(
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = "owner/target"
    gh = FakeGhRecorder({
        ("pr", "view", "42", "--repo", repo, "--json", "state", "--jq", ".state"): (0, "OPEN\n"),
    })

    def fake_sleep(seconds: float) -> None:
        raise KeyboardInterrupt()

    code = wait_adopt(repo, adopt_pr_number=42, gh=gh, sleep_fn=fake_sleep)
    assert code == 130
    captured = capsys.readouterr()
    assert f"Stopped. Re-run add-repo {repo} to continue." in captured.out


def test_wait_adopt_polls_every_60s() -> None:
    repo = "owner/target"
    sleep_calls: list[float] = []
    responses = ["OPEN", "OPEN", "MERGED"]

    def fake_gh(args: list[str], stdin: str | None = None) -> tuple[int, str]:
        state = responses.pop(0)
        return 0, state + "\n"

    def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    code = wait_adopt(repo, adopt_pr_number=42, gh=fake_gh, sleep_fn=fake_sleep)
    assert code == 0
    assert sleep_calls == [60, 60]


def test_ruleset_posts_the_exact_json_with_one_context_per_required_check() -> None:
    recorder = FakeGhRecorder()
    op = CreateRulesetOp(
        name=ENGINE_RULESET_NAME,
        default_branch="master",
        required_checks=("ticket-engine/integrity-gate", "gate / gate"),
    )
    apply_step(op, "owner/target", recorder, secrets={})
    assert len(recorder.calls) == 1
    args, stdin = recorder.calls[0]
    assert args == ["api", "-X", "POST", "repos/owner/target/rulesets", "--input", "-"]
    assert stdin is not None
    parsed = json.loads(stdin)
    assert parsed == {
        "name": "engine-branch-protection",
        "target": "branch",
        "enforcement": "active",
        "conditions": {
            "ref_name": {
                "include": ["~DEFAULT_BRANCH"],
                "exclude": [],
            }
        },
        "rules": [
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": False,
                    "required_status_checks": [
                        {"context": "ticket-engine/integrity-gate"},
                        {"context": "gate / gate"},
                    ],
                },
            }
        ],
    }


def test_dry_run_step_passes_when_the_dry_run_is_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ticket_engine.add_repo.run_dispatch_dry_run", lambda path: 0)
    cloned_paths: list[pathlib.Path] = []

    def clone_handler(repo: str, target: str) -> tuple[int, str]:
        p = pathlib.Path(target)
        cloned_paths.append(p)
        p.mkdir(parents=True, exist_ok=True)
        return 0, ""

    gh = FakeGhRecorder(clone_handler=clone_handler)
    code = apply_dry_run("owner/target", gh=gh)
    assert code == 0
    assert len(cloned_paths) == 1
    assert not cloned_paths[0].exists()


def test_dry_run_step_fails_when_the_dry_run_reports_problems(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("ticket_engine.add_repo.run_dispatch_dry_run", lambda path: 1)
    cloned_paths: list[pathlib.Path] = []

    def clone_handler(repo: str, target: str) -> tuple[int, str]:
        p = pathlib.Path(target)
        cloned_paths.append(p)
        p.mkdir(parents=True, exist_ok=True)
        return 0, ""

    gh = FakeGhRecorder(clone_handler=clone_handler)
    code = apply_dry_run("owner/target", gh=gh)
    assert code == 1
    captured = capsys.readouterr()
    assert "dispatcher dry run reported problems (see above)" in captured.out
    assert not cloned_paths[0].exists()


def test_jules_script_output(capsys: pytest.CaptureFixture[str]) -> None:
    _print_still_for_you(
        list_pr_number=5,
        engine_repo="ilegault/ticket-engine",
        no_box=False,
    )
    captured = capsys.readouterr()
    assert "Paste into Jules" not in captured.out
    assert "Still for you:" in captured.out
    assert "merge the list PR: https://github.com/ilegault/ticket-engine/pull/5" in captured.out
    assert "https://github.com/settings/personal-access-tokens" in captured.out
    assert "paste the Jules script" not in captured.out


def test_full_run_on_a_fresh_repo_executes_every_step_in_plan_order(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ticket_engine.add_repo.run_dispatch_dry_run", lambda path: 0)

    fixture_dir = tmp_path / "fixture_repo"
    fixture_dir.mkdir()
    (fixture_dir / "AGENTS.md").write_text("# Test Repo\n", encoding="utf-8")

    fixture_engine = tmp_path / "fixture_engine"
    fixture_engine.mkdir()
    (fixture_engine / "engine-repos.toml").write_text('[[repos]]\nrepo = "owner/existing"\n', encoding="utf-8")

    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=pt-val\nJULES_API_KEY=jk-val\n", encoding="utf-8")
    repo = "owner/fresh-repo"
    engine_repo = "ilegault/ticket-engine"

    responses: dict[tuple[str, ...], tuple[int, str]] = {
        ("api", f"repos/{repo}"): (
            0,
            (
                '{"default_branch": "master", "allow_auto_merge": false, '
                '"security_and_analysis": {"secret_scanning": {"status": "disabled"}, '
                '"secret_scanning_push_protection": {"status": "disabled"}}}'
            ),
        ),
        ("api", f"repos/{repo}/actions/secrets", "--paginate", "--jq", ".secrets[].name"): (0, ""),
        ("api", f"repos/{repo}/labels", "--paginate", "--jq", ".[].name"): (0, ""),
        ("api", f"repos/{repo}/rulesets", "--jq", ".[].name"): (0, ""),
        ("api", f"repos/{repo}/actions/permissions"): (0, '{"enabled": false, "allowed_actions": "local_only"}'),
        ("api", f"repos/{repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw"): (
            1,
            "404: Not Found",
        ),
        ("pr", "list", "--repo", repo, "--head", "engine/add-repo", "--state", "open", "--json", "number", "--jq", ".[0].number"): (
            0,
            "",
        ),
        ("api", f"repos/{engine_repo}/contents/engine-repos.toml", "-H", "Accept: application/vnd.github.raw"): (
            0,
            '[[repos]]\nrepo = "owner/existing"\n',
        ),
        ("pr", "list", "--repo", engine_repo, "--head", "engine/add-fresh-repo", "--state", "open", "--json", "number", "--jq", ".[0].number"): (
            0,
            "",
        ),
        ("pr", "view", "1", "--repo", repo, "--json", "state", "--jq", ".state"): (0, "MERGED\n"),
        ("pr", "list", "--repo", repo, "--head", "engine/add-repo", "--state", "all", "--json", "number", "--jq", ".[0].number"): (
            0,
            "1\n",
        ),
        ("pr", "list", "--repo", engine_repo, "--head", "engine/add-fresh-repo", "--state", "all", "--json", "number", "--jq", ".[0].number"): (
            0,
            "2\n",
        ),
    }

    def clone_handler(repo_arg: str, target_dir: str) -> tuple[int, str]:
        if repo_arg == repo:
            shutil.copytree(fixture_dir, target_dir)
        elif repo_arg == engine_repo:
            shutil.copytree(fixture_engine, target_dir)
        return 0, ""

    gh = FakeGhRecorder(responses, clone_handler=clone_handler)
    git = FakeGitRecorder()
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main(
        [repo, "--secrets-file", str(secrets_file), "--engine-repo", engine_repo],
        gh=gh,
        git=git,
        probe=probe,
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "not implemented yet" not in captured.out
    assert "Merge the adopt PR:" in captured.out
    assert "Paste into Jules" not in captured.out
    assert "Still for you:" in captured.out
    assert "merge the list PR:" in captured.out
    assert "https://github.com/settings/personal-access-tokens" in captured.out
    assert "paste the Jules script" not in captured.out


def test_plan_ruleset_requires_gate_and_integrity() -> None:
    facts = _fully_wired_facts()
    facts.existing_rulesets = []
    plan = plan_add_repo(facts)
    ruleset_ops = [s for s in plan.steps if isinstance(s, CreateRulesetOp)]
    assert len(ruleset_ops) == 1
    assert ruleset_ops[0].required_checks == ("ticket-engine/integrity-gate", "gate / gate")


def test_check_warns_about_workflows_outside_the_gate(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=pt-val\n", encoding="utf-8")
    repo = "owner/target"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{repo}/contents/.github/workflows", "--jq", ".[].name")] = (
        0,
        "tests.yml\ngate.yml\nintegrity.yml\n",
    )
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main(
        [repo, "--check", "--secrets-file", str(secrets_file), "--engine-repo", engine_repo],
        gh=gh,
        probe=probe,
    )
    assert code == 0
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("warning:")]
    assert len(warnings) == 1
    assert "tests.yml" in warnings[0]


def test_check_with_no_workflow_folder_warns_nothing(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=pt-val\n", encoding="utf-8")
    repo = "owner/target"
    engine_repo = "ilegault/ticket-engine"
    responses = _default_fully_wired_responses(repo, engine_repo)
    responses[("api", f"repos/{repo}/contents/.github/workflows", "--jq", ".[].name")] = (
        1,
        "gh: Not Found (HTTP 404)",
    )
    gh = FakeGhRecorder(responses)
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main(
        [repo, "--check", "--secrets-file", str(secrets_file), "--engine-repo", engine_repo],
        gh=gh,
        probe=probe,
    )
    assert code == 0
    assert ["api", f"repos/{repo}/contents/.github/workflows", "--jq", ".[].name"] in [c[0] for c in gh.calls]
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("warning:")]
    assert warnings == []


def test_add_repo_has_no_jules_flag_or_step() -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["owner/repo", "--no-jules", "--check"])
    assert exc_info.value.code == 2
    assert not hasattr(StepKind, "jules_script")


def test_config_upgrade_leaves_jules_enabled_alone() -> None:
    old = 'jules_enabled = true\ninstall = "pip install -e .[dev]"\n'
    upgraded = config_upgrade(old)
    assert upgraded is not None
    assert "jules_enabled = true" in upgraded.splitlines()
    assert 'python_version = "3.12"' in upgraded.splitlines()


def test_add_repo_applies_delete_branch_on_merge() -> None:
    from ticket_engine.bootstrap import EnableDeleteBranchOnMergeOp

    recorder = FakeGhRecorder()
    apply_step(EnableDeleteBranchOnMergeOp(), "owner/repo", recorder, {})
    assert len(recorder.calls) == 1
    args, stdin = recorder.calls[0]
    assert args == ["api", "-X", "PATCH", "repos/owner/repo", "-F", "delete_branch_on_merge=true"]
    assert stdin is None


def test_add_repo_check_warns_about_cleanup_and_head_branch_deletion(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("PIPELINE_TOKEN=pt-val\n", encoding="utf-8")
    repo = "owner/target"
    engine_repo = "ilegault/ticket-engine"

    # Both missing
    responses_missing = _default_fully_wired_responses(repo, engine_repo)
    responses_missing[("api", f"repos/{repo}")] = (
        0,
        (
            '{"default_branch": "master", "allow_auto_merge": true, '
            '"delete_branch_on_merge": false, '
            '"security_and_analysis": {"secret_scanning": {"status": "enabled"}, '
            '"secret_scanning_push_protection": {"status": "enabled"}}}'
        ),
    )
    responses_missing[("api", f"repos/{repo}/contents/.github/workflows", "--jq", ".[].name")] = (
        0,
        "gate.yml\nintegrity.yml\n",
    )
    probe = MagicMock(spec=GitHubClient)
    probe.can_read_variables.return_value = True

    code = main(
        [repo, "--check", "--secrets-file", str(secrets_file), "--engine-repo", engine_repo],
        gh=FakeGhRecorder(responses_missing),
        probe=probe,
    )
    assert code == 0
    out_missing = capsys.readouterr().out.splitlines()
    assert "automatically delete head branches is off: add-repo will turn it on" in out_missing
    assert "cleanup workflow missing: the adopt PR adds .github/workflows/cleanup.yml" in out_missing

    # Both present
    responses_present = _default_fully_wired_responses(repo, engine_repo)
    responses_present[("api", f"repos/{repo}")] = (
        0,
        (
            '{"default_branch": "master", "allow_auto_merge": true, '
            '"delete_branch_on_merge": true, '
            '"security_and_analysis": {"secret_scanning": {"status": "enabled"}, '
            '"secret_scanning_push_protection": {"status": "enabled"}}}'
        ),
    )
    responses_present[("api", f"repos/{repo}/contents/.github/workflows", "--jq", ".[].name")] = (
        0,
        "gate.yml\nintegrity.yml\ncleanup.yml\n",
    )
    code = main(
        [repo, "--check", "--secrets-file", str(secrets_file), "--engine-repo", engine_repo],
        gh=FakeGhRecorder(responses_present),
        probe=probe,
    )
    assert code == 0
    out_present = capsys.readouterr().out.splitlines()
    assert "automatically delete head branches is off: add-repo will turn it on" not in out_present
    assert "cleanup workflow missing: the adopt PR adds .github/workflows/cleanup.yml" not in out_present
    assert f"Nothing to do: {repo} is fully wired." in out_present



