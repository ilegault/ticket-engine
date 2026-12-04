"""The add-repo command: reads a repo's state, plans the wiring, and carries it out.

WHY THIS EXISTS
---------------
ADR 0009 rule 1: `add-repo owner/name` is an engine console command run on the
developer's PC. It acts through the developer's own `gh` login (repo admin), so it
needs no new token. It is idempotent: it applies only what is missing, and
`--check` prints what it would do and changes nothing. `--no-jules` marks a repo
whose suite cannot pass on Linux.

ADR 0009 rule 2: Applies settings, labels, secrets from secrets.env, and permission
to use the engine's workflows (ticket 64).

ADR 0009 rules 2–4: Opens the adopt PR (or upgrade PR) and the repo-list PR (ticket 65).
Merging the repo-list PR turns the repo on.

ADR 0002 rule 3: Secrets live in one `secrets.env` outside every repo on the
developer's machine. Secret values are never printed, logged, or passed in
command arguments; they reach `gh` only on stdin.

AGENTS.md §3: Three pure cores; decisions live in pure functions (`plan_add_repo`,
`config_upgrade`). Adapters gather facts and run commands.
"""
from __future__ import annotations

import argparse
import json
import logging
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum

from ticket_engine.bootstrap import (
    _GATE_CHECK_CONTEXT,
    _INTEGRITY_CHECK_CONTEXT,
    ENGINE_RULESET_NAME,
    CreateLabelOp,
    CreateRulesetOp,
    EnableAutoMergeOp,
    EnablePushProtectionOp,
    EnableSecretScanningOp,
    GitHubSetupInput,
    SetSecretOp,
    github_setup,
    run_adopt,
)
from ticket_engine.cli import run_dispatch_dry_run
from ticket_engine.github import GitHubClient
from ticket_engine.repo_list import RepoListError, parse_repo_list

logger = logging.getLogger(__name__)

GhRunner = Callable[[list[str], str | None], tuple[int, str]]
GitRunner = Callable[[list[str], str | pathlib.Path], tuple[int, str]]


def default_gh_runner(args: list[str], stdin: str | None = None) -> tuple[int, str]:
    """Execute a gh CLI command and return (returncode, output)."""
    res = subprocess.run(
        ["gh", *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    output = res.stdout if res.returncode == 0 else (res.stderr or res.stdout)
    return res.returncode, output


def default_git_runner(args: list[str], cwd: str | pathlib.Path) -> tuple[int, str]:
    """Execute a git CLI command and return (returncode, output)."""
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    output = res.stdout if res.returncode == 0 else (res.stderr or res.stdout)
    return res.returncode, output


def load_secrets_file(path: pathlib.Path | str) -> dict[str, str]:
    """Read KEY=VALUE lines, ignoring blank lines and # comments, stripping surrounding quotes."""
    p = pathlib.Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Secrets file not found: {p}")

    secrets: dict[str, str] = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'"))):
            val = val[1:-1]
        secrets[key] = val

    return secrets


@dataclass
class RepoFacts:
    """Facts gathered from GitHub about the target repo and engine repo."""

    repo: str
    default_branch: str
    allow_auto_merge: bool
    secret_scanning_enabled: bool
    push_protection_enabled: bool
    existing_secrets: list[str]
    existing_labels: list[str]
    existing_rulesets: list[str]
    actions_enabled: bool
    allowed_actions: str
    config_content: str | None
    adopt_pr_open: bool
    in_engine_repos: bool
    list_pr_open: bool
    pipeline_token_ok: bool
    adopt_pr_number: int | None = None
    list_pr_number: int | None = None
    workflow_files: list[str] = field(default_factory=list)


def gather_facts(
    repo: str,
    engine_repo: str,
    gh: GhRunner,
    probe: GitHubClient,
) -> RepoFacts:
    """Gather current repo state using read-only gh calls and the PIPELINE_TOKEN probe."""
    repo = repo.strip()
    engine_repo = engine_repo.strip()
    repo_name = repo.split("/")[-1]

    # 1. Repo info: default_branch, allow_auto_merge, secret scanning
    _code, out = gh(["api", f"repos/{repo}"])
    repo_data = json.loads(out)
    default_branch = repo_data.get("default_branch", "master")
    allow_auto_merge = bool(repo_data.get("allow_auto_merge", False))
    sec_analysis = repo_data.get("security_and_analysis") or {}
    secret_scanning_status = (sec_analysis.get("secret_scanning") or {}).get("status", "")
    push_protection_status = (sec_analysis.get("secret_scanning_push_protection") or {}).get("status", "")
    secret_scanning_enabled = secret_scanning_status == "enabled"
    push_protection_enabled = push_protection_status == "enabled"

    # 2. Existing secrets
    _code, out = gh(["api", f"repos/{repo}/actions/secrets", "--paginate", "--jq", ".secrets[].name"])
    existing_secrets = [line.strip() for line in out.splitlines() if line.strip()]

    # 3. Existing labels
    _code, out = gh(["api", f"repos/{repo}/labels", "--paginate", "--jq", ".[].name"])
    existing_labels = [line.strip() for line in out.splitlines() if line.strip()]

    # 4. Existing rulesets
    _code, out = gh(["api", f"repos/{repo}/rulesets", "--jq", ".[].name"])
    existing_rulesets = [line.strip() for line in out.splitlines() if line.strip()]

    # 5. Actions permissions
    _code, out = gh(["api", f"repos/{repo}/actions/permissions"])
    perm_data = json.loads(out)
    actions_enabled = bool(perm_data.get("enabled", False))
    allowed_actions = str(perm_data.get("allowed_actions", ""))

    # 6. Config content
    code, out = gh(["api", f"repos/{repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw"])
    if code != 0 and "404" in out:
        config_content = None
    else:
        config_content = out

    # 7. Open adopt PR
    _code, out = gh(
        ["pr", "list", "--repo", repo, "--head", "engine/add-repo", "--state", "open", "--json", "number", "--jq", ".[0].number"]
    )
    adopt_str = out.strip()
    adopt_pr_open = bool(adopt_str and adopt_str != "null")
    adopt_pr_number = int(adopt_str) if adopt_pr_open and adopt_str.isdigit() else None

    # 8. engine-repos.toml
    _code, out = gh(["api", f"repos/{engine_repo}/contents/engine-repos.toml", "-H", "Accept: application/vnd.github.raw"])
    engine_repos_entries = parse_repo_list(out)
    in_engine_repos = any(e.repo == repo for e in engine_repos_entries)

    # 9. Open list PR
    _code, out = gh(
        [
            "pr",
            "list",
            "--repo",
            engine_repo,
            "--head",
            f"engine/add-{repo_name}",
            "--state",
            "open",
            "--json",
            "number",
            "--jq",
            ".[0].number",
        ]
    )
    list_str = out.strip()
    list_pr_open = bool(list_str and list_str != "null")
    list_pr_number = int(list_str) if list_pr_open and list_str.isdigit() else None

    # Token probe
    pipeline_token_ok = probe.can_read_variables(repo)

    # 10. Workflow files
    code, out = gh(["api", f"repos/{repo}/contents/.github/workflows", "--jq", ".[].name"])
    if code != 0:
        workflow_files: list[str] = []
    else:
        workflow_files = [line.strip() for line in out.splitlines() if line.strip()]

    return RepoFacts(
        repo=repo,
        default_branch=default_branch,
        allow_auto_merge=allow_auto_merge,
        secret_scanning_enabled=secret_scanning_enabled,
        push_protection_enabled=push_protection_enabled,
        existing_secrets=existing_secrets,
        existing_labels=existing_labels,
        existing_rulesets=existing_rulesets,
        actions_enabled=actions_enabled,
        allowed_actions=allowed_actions,
        config_content=config_content,
        adopt_pr_open=adopt_pr_open,
        in_engine_repos=in_engine_repos,
        list_pr_open=list_pr_open,
        pipeline_token_ok=pipeline_token_ok,
        adopt_pr_number=adopt_pr_number,
        list_pr_number=list_pr_number,
        workflow_files=workflow_files,
    )


@dataclass(frozen=True)
class ActionsPermissionsOp:
    pass


class StepKind(str, Enum):
    adopt_pr = "adopt_pr"
    upgrade_pr = "upgrade_pr"
    list_pr = "list_pr"
    wait_adopt = "wait_adopt"
    dry_run = "dry_run"
    jules_script = "jules_script"


Step = (
    SetSecretOp
    | CreateLabelOp
    | EnableAutoMergeOp
    | EnableSecretScanningOp
    | EnablePushProtectionOp
    | ActionsPermissionsOp
    | CreateRulesetOp
    | StepKind
)


@dataclass(frozen=True)
class AddRepoPlan:
    blocked: str | None
    steps: list[Step]


def config_upgrade(text: str, no_jules: bool) -> str | None:
    """Pure text edit upgrading .ticket-engine.toml. Returns None if no changes needed."""
    try:
        parsed = tomllib.loads(text)
    except Exception as exc:
        raise ValueError(f"Invalid TOML: {exc}") from exc

    lines = text.splitlines(keepends=True)
    new_lines: list[str] = []
    has_jules_enabled_line = False

    for line in lines:
        if re.match(r"^\s*box_enabled\s*=", line):
            continue
        if re.match(r"^\s*jules_enabled\s*=", line):
            has_jules_enabled_line = True
            if no_jules:
                nl = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
                indent = re.match(r"^(\s*)", line).group(1)
                new_lines.append(f"{indent}jules_enabled = false{nl}")
            else:
                new_lines.append(line)
            continue
        new_lines.append(line)

    lines_to_append: list[str] = []
    if "python_version" not in parsed:
        lines_to_append.append('python_version = "3.12"')
    if "install" not in parsed:
        lines_to_append.append('install = "pip install -e .[dev]"')
    if "jules_enabled" not in parsed and not has_jules_enabled_line:
        lines_to_append.append("jules_enabled = false" if no_jules else "jules_enabled = true")

    result_text = "".join(new_lines)
    if lines_to_append:
        if result_text and not result_text.endswith("\n"):
            result_text += "\n"
        result_text += "\n".join(lines_to_append) + "\n"

    if result_text == text:
        return None

    tomllib.loads(result_text)
    return result_text


def plan_add_repo(facts: RepoFacts, no_jules: bool) -> AddRepoPlan:
    """Compute the AddRepoPlan from facts. Pure function."""
    if not facts.pipeline_token_ok:
        blocked = (
            f"PIPELINE_TOKEN cannot reach {facts.repo}: "
            f"add the repo to that token at https://github.com/settings/personal-access-tokens"
        )
        return AddRepoPlan(blocked=blocked, steps=[])

    steps: list[Step] = []

    # Config options
    python_version = "3.12"
    system_libraries: list[str] = []
    install = "pip install -e .[dev]"
    config_jules = True

    if facts.config_content is not None:
        try:
            cfg = tomllib.loads(facts.config_content)
            python_version = cfg.get("python_version", "3.12")
            system_libraries = cfg.get("system_libraries", [])
            install = cfg.get("install", "pip install -e .[dev]")
            config_jules = cfg.get("jules_enabled", True)
        except tomllib.TOMLDecodeError:
            logger.warning("Failed to parse config_content in plan_add_repo")

    # 1. github_setup ops except CreateRulesetOp
    setup_input = GitHubSetupInput(
        repo=facts.repo,
        default_branch=facts.default_branch,
        existing_secret_names=facts.existing_secrets,
        existing_label_names=facts.existing_labels,
        auto_merge_enabled=facts.allow_auto_merge,
        secret_scanning_enabled=facts.secret_scanning_enabled,
        push_protection_enabled=facts.push_protection_enabled,
        existing_ruleset_names=facts.existing_rulesets,
        python_version=python_version,
        system_libraries=system_libraries,
        install=install,
    )
    setup_res = github_setup(setup_input)
    for op in setup_res.operations:
        if not isinstance(op, CreateRulesetOp):
            steps.append(op)

    # 2. Actions permissions
    if not facts.actions_enabled or facts.allowed_actions != "all":
        steps.append(ActionsPermissionsOp())

    # 3. adopt_pr or upgrade_pr
    if facts.config_content is None:
        if not facts.adopt_pr_open:
            steps.append(StepKind.adopt_pr)
    else:
        if not facts.adopt_pr_open and config_upgrade(facts.config_content, no_jules) is not None:
            steps.append(StepKind.upgrade_pr)

    # 4. list_pr
    if not facts.in_engine_repos and not facts.list_pr_open:
        steps.append(StepKind.list_pr)

    # 5. wait_adopt
    if facts.config_content is None:
        steps.append(StepKind.wait_adopt)

    # 6. CreateRulesetOp
    if ENGINE_RULESET_NAME not in facts.existing_rulesets:
        steps.append(
            CreateRulesetOp(
                name=ENGINE_RULESET_NAME,
                default_branch=facts.default_branch,
                required_checks=(_INTEGRITY_CHECK_CONTEXT, _GATE_CHECK_CONTEXT),
            )
        )

    # 7. dry_run
    steps.append(StepKind.dry_run)

    # 8. jules_script
    if not no_jules and config_jules is not False:
        steps.append(StepKind.jules_script)

    return AddRepoPlan(blocked=None, steps=steps)


def step_kind(step: Step) -> str:
    """Return the step kind string name."""
    if isinstance(step, StepKind):
        return step.value
    if isinstance(step, SetSecretOp):
        return "set_secret"
    if isinstance(step, CreateLabelOp):
        return "create_label"
    if isinstance(step, EnableAutoMergeOp):
        return "enable_auto_merge"
    if isinstance(step, EnableSecretScanningOp):
        return "enable_secret_scanning"
    if isinstance(step, EnablePushProtectionOp):
        return "enable_push_protection"
    if isinstance(step, ActionsPermissionsOp):
        return "actions_permissions"
    if isinstance(step, CreateRulesetOp):
        return "create_ruleset"
    return str(step)


def format_step(step: Step) -> str:
    """Format step for CLI printing."""
    kind = step_kind(step)
    if isinstance(step, (SetSecretOp, CreateLabelOp, CreateRulesetOp)):
        return f"{kind}: {step.name}"
    return kind


SETTINGS_OPS = (
    SetSecretOp,
    CreateLabelOp,
    EnableAutoMergeOp,
    EnableSecretScanningOp,
    EnablePushProtectionOp,
    ActionsPermissionsOp,
    CreateRulesetOp,
)


class StepFailedError(RuntimeError):
    """Raised when a gh call in apply_step fails."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(f"step failed: {kind}: {message}")
        self.kind = kind
        self.message = message


StepFailed = StepFailedError


def apply_step(
    step: Step,
    repo: str,
    gh: GhRunner,
    secrets: dict[str, str],
) -> None:
    """Apply a settings step using an exact gh CLI call.

    Raises StepFailedError if gh returns a non-zero exit code.
    """
    args: list[str]
    stdin: str | None = None

    if isinstance(step, SetSecretOp):
        args = ["secret", "set", step.name, "--repo", repo]
        stdin = secrets[step.name]
    elif isinstance(step, CreateLabelOp):
        args = [
            "label",
            "create",
            step.name,
            "--repo",
            repo,
            "--color",
            step.color,
            "--description",
            step.description,
        ]
    elif isinstance(step, EnableAutoMergeOp):
        args = ["api", "-X", "PATCH", f"repos/{repo}", "-F", "allow_auto_merge=true"]
    elif isinstance(step, EnableSecretScanningOp):
        args = ["api", "-X", "PATCH", f"repos/{repo}", "--input", "-"]
        stdin = '{"security_and_analysis": {"secret_scanning": {"status": "enabled"}}}'
    elif isinstance(step, EnablePushProtectionOp):
        args = ["api", "-X", "PATCH", f"repos/{repo}", "--input", "-"]
        stdin = '{"security_and_analysis": {"secret_scanning_push_protection": {"status": "enabled"}}}'
    elif isinstance(step, ActionsPermissionsOp):
        args = [
            "api",
            "-X",
            "PUT",
            f"repos/{repo}/actions/permissions",
            "-F",
            "enabled=true",
            "-f",
            "allowed_actions=all",
        ]
    elif isinstance(step, CreateRulesetOp):
        args = ["api", "-X", "POST", f"repos/{repo}/rulesets", "--input", "-"]
        payload = {
            "name": step.name,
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
                            {"context": check} for check in step.required_checks
                        ],
                    },
                }
            ],
        }
        stdin = json.dumps(payload)
    else:
        raise TypeError(f"apply_step called with non-settings step: {step}")

    code, out = gh(args, stdin=stdin)
    if code != 0:
        lines = [line.strip() for line in out.strip().splitlines() if line.strip()]
        last_line = lines[-1] if lines else ""
        raise StepFailedError(step_kind(step), last_line)


def _last_line(out: str) -> str:
    lines = [line.strip() for line in out.strip().splitlines() if line.strip()]
    return lines[-1] if lines else ""


def apply_adopt_pr(
    repo: str,
    default_branch: str,
    gh: GhRunner,
    git: GitRunner,
    no_jules: bool,
) -> int:
    """Clone target repo, create engine/add-repo branch, run adopt, and open PR."""
    tmp_dir = tempfile.mkdtemp()
    try:
        name = repo.split("/")[-1]
        clone = pathlib.Path(tmp_dir) / name

        code, out = gh(["repo", "clone", repo, str(clone)])
        if code != 0:
            raise StepFailedError(StepKind.adopt_pr.value, _last_line(out))

        code, out = git(["checkout", "-b", "engine/add-repo"], clone)
        if code != 0:
            raise StepFailedError(StepKind.adopt_pr.value, _last_line(out))

        adopt_res = run_adopt(clone, engine_version="v1")

        cfg_file = clone / ".ticket-engine.toml"
        if cfg_file.is_file():
            old_cfg = cfg_file.read_text(encoding="utf-8")
            upgraded_cfg = config_upgrade(old_cfg, no_jules)
            if upgraded_cfg is not None:
                cfg_file.write_text(upgraded_cfg, encoding="utf-8")

        if adopt_res.pii_findings:
            for finding in adopt_res.pii_findings:
                print(finding.path)
            return 1

        code, out = git(["add", "-A"], clone)
        if code != 0:
            raise StepFailedError(StepKind.adopt_pr.value, _last_line(out))

        code, out = git(["commit", "-m", f"Wire {repo} to ticket-engine (add-repo)"], clone)
        if code != 0:
            raise StepFailedError(StepKind.adopt_pr.value, _last_line(out))

        code, out = git(["push", "-u", "origin", "engine/add-repo"], clone)
        if code != 0:
            raise StepFailedError(StepKind.adopt_pr.value, _last_line(out))

        code, out = gh([
            "pr",
            "create",
            "--repo",
            repo,
            "--base",
            default_branch,
            "--head",
            "engine/add-repo",
            "--title",
            "Wire to ticket-engine",
            "--body",
            "Opened by add-repo (ADR 0009). Merge by hand.",
        ])
        if code != 0:
            raise StepFailedError(StepKind.adopt_pr.value, _last_line(out))

        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def apply_upgrade_pr(
    repo: str,
    default_branch: str,
    gh: GhRunner,
    git: GitRunner,
    no_jules: bool,
) -> int:
    """Clone target repo, create engine/add-repo branch, upgrade config, and open PR."""
    tmp_dir = tempfile.mkdtemp()
    try:
        name = repo.split("/")[-1]
        clone = pathlib.Path(tmp_dir) / name

        code, out = gh(["repo", "clone", repo, str(clone)])
        if code != 0:
            raise StepFailedError(StepKind.upgrade_pr.value, _last_line(out))

        code, out = git(["checkout", "-b", "engine/add-repo"], clone)
        if code != 0:
            raise StepFailedError(StepKind.upgrade_pr.value, _last_line(out))

        cfg_file = clone / ".ticket-engine.toml"
        if cfg_file.is_file():
            old_cfg = cfg_file.read_text(encoding="utf-8")
            upgraded_cfg = config_upgrade(old_cfg, no_jules)
            if upgraded_cfg is not None:
                cfg_file.write_text(upgraded_cfg, encoding="utf-8")

        code, out = git(["add", ".ticket-engine.toml"], clone)
        if code != 0:
            raise StepFailedError(StepKind.upgrade_pr.value, _last_line(out))

        code, out = git(["commit", "-m", "Upgrade .ticket-engine.toml for add-repo (ADR 0009/0010)"], clone)
        if code != 0:
            raise StepFailedError(StepKind.upgrade_pr.value, _last_line(out))

        code, out = git(["push", "-u", "origin", "engine/add-repo"], clone)
        if code != 0:
            raise StepFailedError(StepKind.upgrade_pr.value, _last_line(out))

        code, out = gh([
            "pr",
            "create",
            "--repo",
            repo,
            "--base",
            default_branch,
            "--head",
            "engine/add-repo",
            "--title",
            "Upgrade ticket-engine config",
            "--body",
            "Opened by add-repo (ADR 0009). Merge by hand.",
        ])
        if code != 0:
            raise StepFailedError(StepKind.upgrade_pr.value, _last_line(out))

        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def apply_list_pr(
    repo: str,
    engine_repo: str,
    gh: GhRunner,
    git: GitRunner,
    no_box: bool,
) -> int:
    """Clone engine repo, create engine/add-{name} branch, append entry to engine-repos.toml, and open PR."""
    tmp_dir = tempfile.mkdtemp()
    try:
        name = repo.split("/")[-1]
        engine_name = engine_repo.split("/")[-1]
        clone = pathlib.Path(tmp_dir) / engine_name

        code, out = gh(["repo", "clone", engine_repo, str(clone)])
        if code != 0:
            raise StepFailedError(StepKind.list_pr.value, _last_line(out))

        code, out = git(["checkout", "-b", f"engine/add-{name}"], clone)
        if code != 0:
            raise StepFailedError(StepKind.list_pr.value, _last_line(out))

        list_file = clone / "engine-repos.toml"
        existing_text = list_file.read_text(encoding="utf-8") if list_file.is_file() else ""
        if no_box:
            entry = f'\n[[repos]]\nrepo = "{repo}"\nbox = false\n'
        else:
            entry = f'\n[[repos]]\nrepo = "{repo}"\n'

        new_text = existing_text + entry
        try:
            parse_repo_list(new_text)
        except RepoListError as exc:
            raise StepFailedError(StepKind.list_pr.value, str(exc)) from exc

        list_file.write_text(new_text, encoding="utf-8")

        code, out = git(["add", "engine-repos.toml"], clone)
        if code != 0:
            raise StepFailedError(StepKind.list_pr.value, _last_line(out))

        code, out = git(["commit", "-m", f"Add {repo} to the repo list"], clone)
        if code != 0:
            raise StepFailedError(StepKind.list_pr.value, _last_line(out))

        code, out = git(["push", "-u", "origin", f"engine/add-{name}"], clone)
        if code != 0:
            raise StepFailedError(StepKind.list_pr.value, _last_line(out))

        code, out = gh([
            "pr",
            "create",
            "--repo",
            engine_repo,
            "--base",
            "master",
            "--head",
            f"engine/add-{name}",
            "--title",
            f"Add {repo} to the repo list",
            "--body",
            "Opened by add-repo (ADR 0009). Merging this turns the repo on.",
        ])
        if code != 0:
            raise StepFailedError(StepKind.list_pr.value, _last_line(out))

        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def wait_adopt(
    repo: str,
    adopt_pr_number: int,
    gh: GhRunner,
    *,
    list_pr_number: int | None = None,
    engine_repo: str = "ilegault/ticket-engine",
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Wait for the adopt PR to be merged, polling every 60 seconds."""
    print(f"Merge the adopt PR: https://github.com/{repo}/pull/{adopt_pr_number}")
    if list_pr_number is not None:
        print(f"Merge the list PR: https://github.com/{engine_repo}/pull/{list_pr_number}")

    while True:
        code, out = gh(
            ["pr", "view", str(adopt_pr_number), "--repo", repo, "--json", "state", "--jq", ".state"]
        )
        if code != 0:
            raise StepFailedError(StepKind.wait_adopt.value, _last_line(out))

        state = out.strip().upper()
        if state == "MERGED":
            return 0
        if state == "CLOSED":
            print("adopt PR closed without merging")
            return 1

        try:
            sleep_fn(60)
        except KeyboardInterrupt:
            print(f"Stopped. Re-run add-repo {repo} to continue.")
            return 130


def apply_dry_run(repo: str, gh: GhRunner) -> int:
    """Clone the target repo into a temporary folder and run dispatch dry run."""
    tmp_dir = tempfile.mkdtemp()
    try:
        name = repo.split("/")[-1]
        clone = pathlib.Path(tmp_dir) / name

        code, out = gh(["repo", "clone", repo, str(clone)])
        if code != 0:
            raise StepFailedError(StepKind.dry_run.value, _last_line(out))

        dry_code = run_dispatch_dry_run(str(clone))
        if dry_code != 0:
            print("dispatcher dry run reported problems (see above)")
            return 1
        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _print_still_for_you(
    *,
    list_pr_number: int | None,
    engine_repo: str,
    no_box: bool,
) -> None:
    items: list[str] = []
    if list_pr_number is not None:
        items.append(f"merge the list PR: https://github.com/{engine_repo}/pull/{list_pr_number}")
    if not no_box:
        items.append("add the repo to the box's token (https://github.com/settings/personal-access-tokens)")

    if items:
        print("Still for you:")
        for item in items:
            print(f"- {item}")


def apply_jules_script(
    repo: str,
    config_content: str | None,
    *,
    no_jules: bool = False,
    no_box: bool = False,
    list_pr_number: int | None = None,
    engine_repo: str = "ilegault/ticket-engine",
) -> int:
    """No-op for StepKind.jules_script (ADR 0015); prints closing manual steps."""
    _print_still_for_you(
        list_pr_number=list_pr_number,
        engine_repo=engine_repo,
        no_box=no_box,
    )
    return 0


def _lookup_pr_number(gh: GhRunner, repo: str, head: str) -> int | None:
    code, out = gh(
        ["pr", "list", "--repo", repo, "--head", head, "--state", "all", "--json", "number", "--jq", ".[0].number"]
    )
    if code != 0:
        return None
    text = out.strip()
    return int(text) if text and text.isdigit() else None


def main(
    argv: list[str] | None = None,
    *,
    gh: GhRunner | None = None,
    probe: GitHubClient | None = None,
    git: GitRunner | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """CLI entry point for add-repo."""
    parser = argparse.ArgumentParser(
        prog="add-repo",
        description="Add a repository to ticket-engine or check its wiring state.",
    )
    parser.add_argument("repo", help="Target repo (owner/name)")
    parser.add_argument("--check", action="store_true", help="Print the plan and change nothing")
    parser.add_argument("--no-jules", action="store_true", help="Mark repo as not supported on Jules Linux")
    parser.add_argument("--no-box", action="store_true", help="Do not enable the box for this repo in engine-repos.toml")
    parser.add_argument(
        "--secrets-file",
        default=str(pathlib.Path.home() / "secrets.env"),
        help="Path to secrets.env file",
    )
    parser.add_argument(
        "--engine-repo",
        default="ilegault/ticket-engine",
        help="Engine repo identifier (default: ilegault/ticket-engine)",
    )

    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    secrets_path = pathlib.Path(args.secrets_file)
    try:
        secrets = load_secrets_file(secrets_path)
    except FileNotFoundError:
        print(f"Secrets file not found: {secrets_path}")
        return 2

    if "PIPELINE_TOKEN" not in secrets or not secrets["PIPELINE_TOKEN"]:
        print(f"PIPELINE_TOKEN missing from secrets file: {secrets_path}")
        return 2

    runner = gh if gh is not None else default_gh_runner
    git_runner = git if git is not None else default_git_runner
    client_probe = probe if probe is not None else GitHubClient(token=secrets["PIPELINE_TOKEN"])

    facts = gather_facts(args.repo, args.engine_repo, runner, client_probe)
    plan = plan_add_repo(facts, no_jules=args.no_jules)

    if args.check:
        if plan.blocked is not None:
            print(plan.blocked)
            return 1

        for wf in facts.workflow_files:
            if wf not in ("gate.yml", "integrity.yml", "dispatch.yml"):
                print(f"warning: workflow {wf} is not part of the gate; it can never be a required check")

        if all(isinstance(s, StepKind) and s in (StepKind.dry_run, StepKind.jules_script) for s in plan.steps):
            print(f"Nothing to do: {args.repo} is fully wired.")
            return 0

        for s in plan.steps:
            print(format_step(s))
        return 0

    if plan.blocked is not None:
        print(plan.blocked)
        return 1

    # Check that all secret values exist before making any write calls
    for step in plan.steps:
        if isinstance(step, SetSecretOp) and step.name not in secrets:
            print(f"secrets file has no {step.name}")
            return 2

    adopt_pr_number = facts.adopt_pr_number
    list_pr_number = facts.list_pr_number
    config_content = facts.config_content
    list_pr_created = False
    printed_summary = False
    repo_name = args.repo.split("/")[-1]

    for step in plan.steps:
        if isinstance(step, SETTINGS_OPS):
            try:
                apply_step(step, args.repo, runner, secrets)
            except StepFailedError as exc:
                print(f"step failed: {exc.kind}: {exc.message}")
                return 1
        elif step == StepKind.adopt_pr:
            try:
                code = apply_adopt_pr(
                    repo=args.repo,
                    default_branch=facts.default_branch,
                    gh=runner,
                    git=git_runner,
                    no_jules=args.no_jules,
                )
                if code != 0:
                    return code
            except StepFailedError as exc:
                print(f"step failed: {exc.kind}: {exc.message}")
                return 1
        elif step == StepKind.upgrade_pr:
            try:
                code = apply_upgrade_pr(
                    repo=args.repo,
                    default_branch=facts.default_branch,
                    gh=runner,
                    git=git_runner,
                    no_jules=args.no_jules,
                )
                if code != 0:
                    return code
            except StepFailedError as exc:
                print(f"step failed: {exc.kind}: {exc.message}")
                return 1
        elif step == StepKind.list_pr:
            try:
                code = apply_list_pr(
                    repo=args.repo,
                    engine_repo=args.engine_repo,
                    gh=runner,
                    git=git_runner,
                    no_box=args.no_box,
                )
                if code != 0:
                    return code
                list_pr_created = True
            except StepFailedError as exc:
                print(f"step failed: {exc.kind}: {exc.message}")
                return 1
        elif step == StepKind.wait_adopt:
            if adopt_pr_number is None:
                adopt_pr_number = _lookup_pr_number(runner, args.repo, "engine/add-repo")
            if adopt_pr_number is None:
                print("step failed: wait_adopt: adopt PR not found")
                return 1
            if list_pr_number is None and (facts.list_pr_open or list_pr_created):
                list_pr_number = _lookup_pr_number(runner, args.engine_repo, f"engine/add-{repo_name}")
            try:
                code = wait_adopt(
                    args.repo,
                    adopt_pr_number=adopt_pr_number,
                    gh=runner,
                    list_pr_number=list_pr_number,
                    engine_repo=args.engine_repo,
                    sleep_fn=sleep_fn,
                )
                if code != 0:
                    return code
            except StepFailedError as exc:
                print(f"step failed: {exc.kind}: {exc.message}")
                return 1
            if config_content is None:
                c_code, c_out = runner(
                    ["api", f"repos/{args.repo}/contents/.ticket-engine.toml", "-H", "Accept: application/vnd.github.raw"],
                    None,
                )
                if c_code == 0 and c_out:
                    config_content = c_out
        elif step == StepKind.dry_run:
            try:
                code = apply_dry_run(args.repo, gh=runner)
                if code != 0:
                    return code
            except StepFailedError as exc:
                print(f"step failed: {exc.kind}: {exc.message}")
                return 1
        elif step == StepKind.jules_script:
            if list_pr_number is None and (facts.list_pr_open or list_pr_created):
                list_pr_number = _lookup_pr_number(runner, args.engine_repo, f"engine/add-{repo_name}")
            apply_jules_script(
                repo=args.repo,
                config_content=config_content,
                no_jules=args.no_jules,
                no_box=args.no_box,
                list_pr_number=list_pr_number,
                engine_repo=args.engine_repo,
            )
            printed_summary = True

    if not printed_summary:
        if list_pr_number is None and (facts.list_pr_open or list_pr_created):
            list_pr_number = _lookup_pr_number(runner, args.engine_repo, f"engine/add-{repo_name}")
        _print_still_for_you(
            list_pr_number=list_pr_number,
            engine_repo=args.engine_repo,
            no_box=args.no_box,
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
