"""The box-worker loop: runs the box unattended, tick, act, sleep.

WHY THIS EXISTS
---------------
Ticket 31 (spec §The box loop, §Box status issue and alerts, ADR 0006, ADR 0007
rules 4 and 5) wires the already-built pure `BoxCore` (ticket 22) and
`box_status` renderer (ticket 20) to the real world, the same way
`live_dispatch.py` wires `DispatchCore` for the dispatcher. `BoxLoop.tick()`
builds a `BoxWorld` snapshot from GitHub and the box's local files, asks
`BoxCore.next_step` which step to take, and carries that step out through
`LocalWorker`. `box-worker --once` runs a single tick and exits (used by
tests and by a practice run); with no flag it loops forever.

The box may keep local state the dispatcher never does (AGENTS.md §3
invariant 2 is about the dispatcher, which stays a stateless GitHub Action).
Losing either local file only resets it — the box re-reads its claims, PRs
and CI from GitHub on the very next tick:

- a start ledger (`box_ledger.json`), which counts starts per repo in the
  last 24 hours against `RepoConfig.daily_cap`;
- a quota-pause record (`box_pause.json`): the first quota failure time, the
  next retry time, and whether the weekly-cap alert is already open. This is
  `BoxCore`'s own timeline (`after_quota_error`/`after_success`); the loop
  only persists it across restarts.
- a fix-attempt ledger (`fix_attempts.json`), which counts fix attempts per
  PR and records whether the PR was escalated (Ticket 70, ADR 0011).

`BoxCore` was built (ticket 22) before login state existed anywhere in the
spec's seams, so it has no rule for an `auth` outcome. Rather than reopen a
already-merged pure core for one alert kind, the loop owns login-expired
pacing itself, in memory only (an expired login is the developer's problem to
fix by hand — there is nothing useful to persist about it across a restart):
on `auth` it raises the `login_expired` alert once and pauses every repo for
an hour before trying again, the same shape as `BoxCore`'s quota Wait but
outside the pure core.

Everything the box posts publicly — the pinned status issue and every
alert — goes through `box_status`'s fixed-template renderers (ADR 0007 rule
4). The box's own logs (including any `agy` output) go only to a rotating
file under `LocalWorkerConfig.logs_dir`, never to a GitHub request body.

Operating the box (follow-ups from its first real setup). The box runs as a
windowless scheduled task, so its log file is the only place anything it does
can be seen:

- every tick logs one INFO line naming the step it took (`tick: write
  status`, `tick: wait until …`, `tick: claim owner/repo #09`), so a healthy
  idle box is distinguishable from a stuck one;
- a tick that raises is logged with its traceback (`tick failed`) and then
  re-raised, so the task's restart-on-failure still sees the crash;
- a failed `git pull` of a target clone is logged as a warning rather than
  silently ignored (the tick carries on with the tickets already on disk;
  claims and PRs come from GitHub, so a stale clone cannot double-claim);
- a claim or resume whose `run_one` returns False (refused, or the worktree
  could not be made) waits one poll interval before the next tick, because
  `BoxCore` would otherwise pick the same step again at once (ticket 47);
- every git call has `LocalWorkerConfig.git_timeout_seconds` as its upper
  bound, because a git credential prompt nobody can see would otherwise hang
  the loop forever;
- the GitHub token is `LocalWorkerConfig.github_token`, falling back to the
  `PIPELINE_TOKEN` environment variable. Environment variables do not
  reliably reach a scheduled task, so the config file is the primary home;
- Ticket 57 (ADR 0009 rule 7): the box's config must not list repos, and a
  missing, unreadable or repos-containing config makes box-worker refuse to
  start immediately with exit code 2;
- Ticket 60 (ADR 0010 rule 2): `build_loop` wires `LocalWorker`'s `env_for` to
  each repo's virtual environment under `config.envs_dir`;
- Ticket 70 (ADR 0011 rule 1): fix attempts are counted in `fix_attempts.json`;
  `_do_fix_ci` increments before running `fix_ci` and decrements if quota;
  `EscalateFixes` calls `LocalWorker.escalate_fixes` and marks the PR
  `escalated`.
- Ticket 80 (ADR 0012): between runs the box compares the engine's default
  branch head with the commit it runs. When they differ (and the head is not a
  commit the launcher rolled back) `UpdateEngine` fetches, checks out the new
  commit, reinstalls, records it in `launcher_state.json` and exits 75 so the
  launcher starts the box on the new code. A `rollback.json` the launcher left
  behind is reported once as a box alert and renamed `rollback.reported.json`.
- Ticket 61 (ADR 0010 rules 2, 4, 5; ADR 0009 rule 6): `BoxLoop._build_world`
  checks readiness (clone, token, engine config, environment) for each repo
  accepting new work, builds not-ready repos with `accepting_new=False`,
  caches failed environment fingerprints in `box_readiness.json`, and publishes
  not-ready repos with their reason code on the box status issue.
- Ticket 62 (ADR 0010 rules 4 and 5; ADR 0007 rules 4 and 5): `BoxLoop._build_world`
  runs the repo's `gate_commands` (the baseline) on `HEAD` inside its repo
  environment when `(HEAD, env fingerprint)` changes, caching the result in
  `box_readiness.json`, and `_write_status` manages one `engine:box-alert`
  issue per not-ready repo, closing it when the repo becomes ready.
- Ticket 120 (ADR 0016 rule 2): `BoxLoop._do_prune` runs `gather_prune_world`,
  `plan_prune`, and `apply_plan` once every 24 hours per repo, logging the
  summary and any failures locally and recording the timestamp in
  `prune_ledger.json`.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import logging
import logging.handlers
import os
import pathlib
import re
import sys
import time
import urllib.error
from collections.abc import Callable

import ticket_engine
from ticket_engine.agy import AgyDriver
from ticket_engine.box_core import (
    BoxCore,
    BoxPR,
    BoxRepo,
    BoxWorld,
    ClaimTicket,
    CloseAlert,
    EscalateFixes,
    FixCI,
    PauseRepo,
    PruneRepo,
    RaiseAlert,
    RepoFacts,
    ResumeClaim,
    ResumeRepo,
    UpdateEngine,
    Wait,
    WriteStatus,
    repo_readiness,
    stale_claims,
)
from ticket_engine.box_status import (
    AlertKind,
    BoxState,
    BoxStatus,
    LastPR,
    NotReady,
    NotReadyReason,
    TicketRef,
    render_box_alert,
    render_box_status,
    render_repo_not_ready_alert,
)
from ticket_engine.config import RepoConfig, load_repo_config
from ticket_engine.display_time import format_display
from ticket_engine.gate import format_gate_report, run_gate
from ticket_engine.github import GitHubClient
from ticket_engine.local_config import (
    BoxConfigError,
    LocalRepoEntry,
    LocalWorkerConfig,
    _default_logs_dir,
    load_box_config,
)
from ticket_engine.local_worker import (
    FIX_ATTEMPTS_FILENAME,
    LAST_PR_FILENAME,
    LocalWorker,
    _load_tickets_from_path,
)
from ticket_engine.parser import Ticket
from ticket_engine.prune import OpenPull, plan_prune, render_prune_plan
from ticket_engine.prune_command import apply_plan, gather_prune_world
from ticket_engine.repo_env import (
    default_command_runner,
    ensure_repo_env,
    env_fingerprint,
    env_paths,
    env_vars,
)
from ticket_engine.repo_list import RepoListEntry, fetch_repo_list
from ticket_engine.sonnet import SonnetDriver

logger = logging.getLogger(__name__)

_LEDGER_FILENAME = "box_ledger.json"
_PAUSE_FILENAME = "box_pause.json"
_BOX_REPOS_FILENAME = "box_repos.json"
_FIX_ATTEMPTS_FILENAME = FIX_ATTEMPTS_FILENAME
_PRUNE_LEDGER_FILENAME = "prune_ledger.json"
_CIRCUIT_BREAKER_FILENAME = "circuit_breaker.json"
_READINESS_FILENAME = "box_readiness.json"
_LEDGER_WINDOW_HOURS = 24
_AUTH_RETRY_HOURS = 1
_LAUNCHER_STATE_FILENAME = "launcher_state.json"
_ROLLBACK_FILENAME = "rollback.json"
_ROLLBACK_REPORTED_FILENAME = "rollback.reported.json"
_ENGINE_UPDATED_EXIT_CODE = 75
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")

GitRunner = Callable[[list[str], str | None, dict[str, str] | None], tuple[int, str]]


def _is_truthy(value: str | None) -> bool:
    """Return True if value represents a truthy string (not '0', 'false', 'no', '')."""
    if not value:
        return False
    return value.strip().lower() not in ("0", "false", "no", "")


class BoxLoop:
    """Ticks the box: builds `BoxWorld`, asks `BoxCore`, carries out the step."""

    def __init__(
        self,
        config: LocalWorkerConfig,
        worker: LocalWorker,
        github_client: GitHubClient,
        box_core: BoxCore | None = None,
        git_runner: GitRunner | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        now_fn: Callable[[], datetime.datetime] | None = None,
        ticket_loader: Callable[[LocalRepoEntry], list[Ticket]] | None = None,
        repo_list_fn: Callable[[], list[RepoListEntry]] | None = None,
        exit_fn: Callable[[int], None] | None = None,
    ) -> None:
        self.config = config
        self.worker = worker
        self.github_client = github_client
        self.box_core = box_core if box_core is not None else BoxCore()
        self._repo_list_fn = repo_list_fn
        self._exit: Callable[[int], None] = exit_fn if exit_fn is not None else sys.exit
        self._last_repo_list: list[RepoListEntry] = []
        # The default runner looks `_default_git_runner` up at call time and
        # always passes the configured timeout.
        self._git_runner: GitRunner = (
            git_runner
            if git_runner is not None
            else lambda args, cwd, env: _default_git_runner(
                args, cwd, env, timeout=self.config.git_timeout_seconds
            )
        )
        self._sleep = sleep_fn if sleep_fn is not None else time.sleep
        self._now = now_fn if now_fn is not None else _utcnow
        self._ticket_loader = (
            ticket_loader if ticket_loader is not None else self._default_ticket_loader
        )
        self._last_status_write: datetime.datetime | None = None
        self._auth_first_failure: datetime.datetime | None = None
        self._auth_retry_at: datetime.datetime | None = None
        self._recorded_good_commit: bool = False
        # Ticket 77: what the worker reports it is doing, shown as the status
        # issue's `Step` line. The worker calls the hook while agy runs, so the
        # issue is rewritten then, not only between ticks.
        self._step: str = "none"
        self._last_world: BoxWorld | None = None
        self.worker.status_hook = self._on_step
        self._not_ready: tuple[NotReady, ...] = ()
        self._not_ready_since: dict[str, datetime.datetime] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def tick(self) -> None:
        """Build the world, decide one step, and carry it out.

        Logs one line naming the step, and logs any exception before letting
        it propagate (see the module docstring).
        """
        try:
            self._tick()
            if not self._recorded_good_commit:
                self._record_good_commit()
        except Exception:
            logger.exception("tick failed")
            raise
        finally:
            self._step = "none"

    def _tick(self) -> None:
        world = self._build_world()
        self._last_world = world
        self._report_rollback(world)

        if self._auth_retry_at is not None and world.now < self._auth_retry_at:
            step = self.box_core.next_step(world)
            if isinstance(step, WriteStatus):
                logger.info("tick: %s", _describe_step(step))
                self._carry_out(step, world)
            else:
                logger.info("tick: %s", _describe_step(Wait(until=self._auth_retry_at)))
                self._sleep(max((self._auth_retry_at - world.now).total_seconds(), 0.0))
            return

        step = self.box_core.next_step(world)
        logger.info("tick: %s", _describe_step(step))
        self._carry_out(step, world)

    def run_forever(self) -> None:
        """Tick forever. `main`'s `--once` flag is the only way to stop early."""
        while True:
            self.tick()

    def _engine_checkout(self) -> pathlib.Path:
        return pathlib.Path(ticket_engine.__file__).resolve().parents[2]

    def _running_commit(self) -> str:
        """The commit of the engine checkout, or "" when git cannot say."""
        engine_checkout = self._engine_checkout()
        rc, out = self._git_runner(
            ["git", "-C", str(engine_checkout), "rev-parse", "HEAD"],
            str(engine_checkout),
            None,
        )
        if rc != 0:
            logger.debug("git rev-parse HEAD failed (exit %d): %s", rc, out.strip())
            return ""
        return out.strip()

    def _launcher_state_path(self) -> pathlib.Path:
        return pathlib.Path(self.config.logs_dir) / _LAUNCHER_STATE_FILENAME

    def _read_launcher_state(self) -> dict[str, object]:
        state_path = self._launcher_state_path()
        if not state_path.is_file():
            return {}
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read launcher_state.json %s: %s", state_path, exc)
            return {}
        return loaded if isinstance(loaded, dict) else {}

    def _update_launcher_state(self, **fields: object) -> None:
        state_path = self._launcher_state_path()
        state_data = self._read_launcher_state()
        state_data.update(fields)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state_data, indent=2), encoding="utf-8")

    def _record_good_commit(self) -> None:
        """Record the engine checkout commit as good and current in launcher_state.json."""
        world = self._last_world
        commit = world.running_commit if world is not None else self._running_commit()
        if not commit:
            return
        self._update_launcher_state(good_commit=commit, current_commit=commit)
        self._recorded_good_commit = True

    def _engine_head(self) -> str:
        """The engine default branch's head commit, or "" when GitHub cannot say."""
        try:
            head = self.github_client.get_default_branch_sha(self.config.engine_repo, "master")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not read the engine head: %s", exc)
            return ""
        return head if isinstance(head, str) else ""

    # ------------------------------------------------------------------
    # World building
    # ------------------------------------------------------------------

    def _box_repos_path(self) -> pathlib.Path:
        return pathlib.Path(self.config.logs_dir) / _BOX_REPOS_FILENAME

    def _read_box_repos(self) -> list[str]:
        path = self._box_repos_path()
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [str(item) for item in data]
            return []
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read box repos %s: %s", path, exc)
            return []

    def _record_cloned_repo(self, repo: str) -> None:
        repos = self._read_box_repos()
        if repo not in repos:
            repos.append(repo)
        path = self._box_repos_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(repos), encoding="utf-8")

    def _readiness_path(self) -> pathlib.Path:
        return pathlib.Path(self.config.logs_dir) / _READINESS_FILENAME

    def _read_readiness(self) -> dict[str, dict[str, object]]:
        path = self._readiness_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read box readiness %s: %s", path, exc)
            return {}

    def _get_baseline(self, repo: str) -> dict[str, object] | None:
        data = self._read_readiness()
        repo_data = data.get(repo)
        if isinstance(repo_data, dict):
            baseline = repo_data.get("baseline")
            if isinstance(baseline, dict):
                return baseline
        return None

    def _record_baseline(
        self, repo: str, sha: str, fingerprint: str, passed: bool
    ) -> None:
        data = self._read_readiness()
        repo_data = data.setdefault(repo, {})
        repo_data["baseline"] = {
            "sha": sha,
            "fingerprint": fingerprint,
            "passed": passed,
        }
        path = self._readiness_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def _check_baseline(
        self,
        entry: LocalRepoEntry,
        repo_config: RepoConfig,
        paths: object,
        fingerprint: str,
    ) -> bool | None:
        rc, head_out = self._git_runner(
            ["git", "-C", entry.path, "rev-parse", "HEAD"], entry.path, None
        )
        sha = head_out.strip() if rc == 0 else ""
        if not sha:
            logger.warning(
                "could not read HEAD for %s (git exit %s); baseline not run", entry.repo, rc
            )
            return None

        cached = self._get_baseline(entry.repo)
        if (
            cached is not None
            and cached.get("sha") == sha
            and cached.get("fingerprint") == fingerprint
            and isinstance(cached.get("passed"), bool)
        ):
            return cached["passed"]

        cmd_env = {**env_vars(paths, os.environ.get("PATH", "")), **repo_config.test_env}
        timeout_seconds = self.config.baseline_timeout_minutes * 60

        def _baseline_runner(
            args: list[str] | str,
            cwd: str,
            env: dict[str, str] | None,
            shell: bool,
        ) -> tuple[int, str]:
            # Looked up at call time so tests can replace the module's runner;
            # the timeout is always passed, fake or real.
            return default_command_runner(args, cwd, env, shell, timeout=timeout_seconds)

        result = run_gate(
            repo_config.gate_commands, entry.path, cmd_env, run=_baseline_runner
        )
        self._record_baseline(entry.repo, sha, fingerprint, result.passed)
        if not result.passed:
            logger.warning(
                "baseline red for %s at %s:\n%s",
                entry.repo,
                sha[:7],
                format_gate_report(result)[-4000:],
            )
        return result.passed

    def _get_env_failed_fingerprint(self, repo: str) -> str | None:
        data = self._read_readiness()
        repo_data = data.get(repo)
        if isinstance(repo_data, dict):
            fp = repo_data.get("env_failed_fingerprint")
            return str(fp) if fp is not None else None
        return None

    def _record_env_failed(self, repo: str, fingerprint: str) -> None:
        data = self._read_readiness()
        repo_data = data.setdefault(repo, {})
        repo_data["env_failed_fingerprint"] = fingerprint
        path = self._readiness_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def _clear_env_failed(self, repo: str) -> None:
        data = self._read_readiness()
        if repo in data and "env_failed_fingerprint" in data[repo]:
            del data[repo]["env_failed_fingerprint"]
            if not data[repo]:
                del data[repo]
            path = self._readiness_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")

    def _current_entries(self) -> list[LocalRepoEntry]:
        if self._repo_list_fn is None:
            return list(self.config.repos)

        try:
            raw_entries = self._repo_list_fn()
            self._last_repo_list = raw_entries
        except Exception as exc:  # noqa: BLE001
            logger.warning("repo list unreadable: %s", exc)
            raw_entries = self._last_repo_list

        entries: list[LocalRepoEntry] = []
        active_box_repos: set[str] = set()

        for entry in raw_entries:
            if entry.box:
                active_box_repos.add(entry.repo)
                name = entry.repo.partition("/")[2] if "/" in entry.repo else entry.repo
                path = str(pathlib.Path(self.config.projects_dir) / name)
                entries.append(
                    LocalRepoEntry(path=path, repo=entry.repo, accepting_new=True)
                )

        box_repos = self._read_box_repos()
        seen = set(active_box_repos)
        for repo_name in box_repos:
            if repo_name not in seen:
                seen.add(repo_name)
                name = repo_name.partition("/")[2] if "/" in repo_name else repo_name
                path = str(pathlib.Path(self.config.projects_dir) / name)
                if pathlib.Path(path).is_dir():
                    entries.append(
                        LocalRepoEntry(path=path, repo=repo_name, accepting_new=False)
                    )

        return entries

    def _build_world(self) -> BoxWorld:
        now = self._now()
        cb_state = self._read_circuit_breaker()
        engine_owner = self.config.engine_repo.split("/")[0]
        repos: list[BoxRepo] = []
        not_ready_list: list[NotReady] = []
        for entry in self._current_entries():
            cloned = True
            if self._repo_list_fn is not None and not pathlib.Path(entry.path).is_dir():
                rc, out = self._git_runner(
                    ["git", "clone", f"https://github.com/{entry.repo}.git", entry.path],
                    None,
                    None,
                )
                if rc != 0:
                    logger.warning(
                        "git clone failed for %s (exit %d): %s",
                        entry.repo,
                        rc,
                        out.strip(),
                    )
                    cloned = False
                    if entry.accepting_new:
                        facts = RepoFacts(
                            cloned=False,
                            token_ok=False,
                            has_engine_config=False,
                            env_ok=False,
                        )
                        reason = repo_readiness(facts)
                        if reason is not None:
                            not_ready_list.append(NotReady(repo=entry.repo, reason=reason))
                    continue
                self._record_cloned_repo(entry.repo)

            rc, out = self._git_runner(
                ["git", "-C", entry.path, "pull", "--ff-only"], entry.path, None
            )
            if rc != 0:
                logger.warning(
                    "git pull failed in %s (exit %d): %s", entry.path, rc, out.strip()
                )
            tickets = self._ticket_loader(entry)
            repo_path = pathlib.Path(entry.path)
            repo_config = load_repo_config(repo_path) if repo_path.is_dir() else RepoConfig()

            accepting_new = entry.accepting_new
            if self._repo_list_fn is not None and entry.accepting_new:
                token_ok = self.github_client.can_read_variables(entry.repo)
                has_engine_config = (repo_path / ".ticket-engine.toml").is_file()
                env_ok = False
                baseline_passed: bool | None = None
                if cloned and token_ok and has_engine_config:
                    fp = env_fingerprint(
                        repo_path, repo_config.python_version, repo_config.install
                    )
                    if self._get_env_failed_fingerprint(entry.repo) == fp:
                        env_ok = False
                    else:
                        env_res = ensure_repo_env(
                            entry.repo,
                            repo_path,
                            repo_config,
                            self.config.envs_dir,
                            default_command_runner,
                            os.name == "nt",
                        )
                        if env_res.ok:
                            env_ok = True
                            self._clear_env_failed(entry.repo)
                            baseline_passed = self._check_baseline(
                                entry, repo_config, env_res.paths, fp
                            )
                        else:
                            env_ok = False
                            self._record_env_failed(entry.repo, fp)

                facts = RepoFacts(
                    cloned=cloned,
                    token_ok=token_ok,
                    has_engine_config=has_engine_config,
                    env_ok=env_ok,
                    baseline_passed=baseline_passed,
                )
                reason = repo_readiness(facts)
                if reason is not None:
                    not_ready_list.append(NotReady(repo=entry.repo, reason=reason))
                    accepting_new = False

            paused_var = self.github_client.get_repo_variable(entry.repo, "TICKET_ENGINE_PAUSED")
            paused = _is_truthy(paused_var)

            claims = self.worker.list_box_claims(entry, tickets)
            open_prs = self._collect_open_prs(entry, tickets, claims)
            repo_open_pulls = self._collect_repo_open_pulls(entry.repo)
            claim_activity = self._collect_claim_activity(entry.repo, tickets, claims)

            repo_cb = cb_state.get(entry.repo, {})
            breaker_paused = _parse_iso(repo_cb.get("paused_at")) is not None
            breaker_resumed_at = _parse_iso(repo_cb.get("resumed_at"))
            breaker_alert_open = False
            if breaker_paused:
                alert_title, _ = render_box_alert(
                    AlertKind.repo_paused, engine_owner, now, repo=entry.repo
                )
                breaker_alert_open = (
                    self.github_client.find_open_issue(
                        self.config.engine_repo, "engine:box-alert", alert_title
                    )
                    is not None
                )

            cutoff = now - datetime.timedelta(
                hours=repo_config.circuit_breaker_window_hours
            )
            raw_issues = self.github_client.list_issues(
                entry.repo, state="all", labels="escalation"
            )
            escalation_times: list[datetime.datetime] = []
            if isinstance(raw_issues, list):
                for item in raw_issues:
                    if isinstance(item, dict):
                        dt = _parse_iso(item.get("created_at"))
                        if dt is not None and cutoff <= dt <= now:
                            escalation_times.append(dt)

            repos.append(
                BoxRepo(
                    repo=entry.repo,
                    tickets=tickets,
                    config=repo_config,
                    paused=paused,
                    claims=claims,
                    open_prs=open_prs,
                    accepting_new=accepting_new,
                    escalation_times=tuple(escalation_times),
                    breaker_paused=breaker_paused,
                    breaker_alert_open=breaker_alert_open,
                    breaker_resumed_at=breaker_resumed_at,
                    claim_activity=claim_activity,
                    open_pulls=repo_open_pulls,
                )
            )

        self._not_ready = tuple(not_ready_list)

        developer_paused_var = self.github_client.get_repo_variable(
            self.config.engine_repo, "BOX_PAUSED"
        )
        developer_paused = _is_truthy(developer_paused_var)

        ledger = self._read_ledger()
        starts_24h = _starts_in_last_24h(ledger, now)
        pause_record = self._read_pause_record()

        return BoxWorld(
            repos=repos,
            starts_24h=starts_24h,
            concurrency=self.config.concurrency,
            quota_first_failure=pause_record["first_failure"],
            quota_retry_at=pause_record["retry_at"],
            weekly_cap_alert_open=pause_record["weekly_cap_alert_open"],
            last_status_write=self._last_status_write,
            status_interval_minutes=self.config.status_interval_minutes,
            poll_interval_minutes=self.config.poll_interval_minutes,
            weekly_cap_after_hours=self.config.weekly_cap_after_hours,
            weekly_cap_backoff_hours=self.config.weekly_cap_backoff_hours,
            now=now,
            developer_paused=developer_paused,
            engine_head=self._engine_head(),
            running_commit=self._running_commit(),
            bad_commit=str(self._read_launcher_state().get("bad_commit", "")),
            not_ready=self._not_ready,
            last_prune=self._read_prune_ledger(),
        )

    def _collect_open_prs(
        self,
        entry: LocalRepoEntry,
        tickets: list[Ticket],
        claims: dict[int, str],
    ) -> list[BoxPR]:
        prs: list[BoxPR] = []
        tickets_by_number = {t.number: t for t in tickets}
        fix_attempts_ledger = self._read_fix_attempts()
        for number, claimant in claims.items():
            if claimant != "box":
                continue
            ticket = tickets_by_number.get(number)
            if ticket is None:
                continue
            effort = ticket.effort or "phase-1"
            ticket_branch = f"ticket/{effort}-{ticket.number:02d}-{ticket.slug}"
            pr_number = self.github_client.find_open_pr(entry.repo, ticket_branch)
            if pr_number is None:
                continue
            checks = self.github_client.list_check_runs(entry.repo, ticket_branch)
            ci_failed = any(conclusion == "failure" for _, conclusion in checks)
            key = f"{entry.repo}#{pr_number}"
            entry_data = fix_attempts_ledger.get(key, {})
            fix_attempts = int(entry_data.get("attempts", 0))
            escalated = bool(entry_data.get("escalated", False))
            prs.append(
                BoxPR(
                    ticket_number=number,
                    pr_number=pr_number,
                    ci_failed=ci_failed,
                    fix_attempts=fix_attempts,
                    escalated=escalated,
                )
            )
        return prs

    def _collect_repo_open_pulls(self, repo: str) -> tuple[OpenPull, ...]:
        raw = self.github_client.list_open_pulls(repo)
        if not isinstance(raw, list):
            return ()
        return tuple(OpenPull(number=int(num), head=str(head)) for num, head in raw)

    def _collect_claim_activity(
        self,
        repo: str,
        tickets: list[Ticket],
        claims: dict[int, str],
    ) -> dict[int, datetime.datetime]:
        if not any(claimant != "box" for claimant in claims.values()):
            return {}
        tickets_by_number = {t.number: t for t in tickets}
        raw_ticket_branches = self.github_client.list_branches(repo, "ticket/")
        ticket_branches = (
            list(raw_ticket_branches) if isinstance(raw_ticket_branches, list) else []
        )
        claim_branches: list[str] | None = None
        activity: dict[int, datetime.datetime] = {}
        for number, claimant in claims.items():
            if claimant == "box":
                continue
            ticket = tickets_by_number.get(number)
            claim_branch: str | None = None
            prefix: str | None = None
            if ticket is not None:
                effort = ticket.effort or "phase-1"
                prefix = f"ticket/{effort}-{number:02d}-"
                claim_branch = f"claim/{effort}/{number:02d}"
            else:
                if claim_branches is None:
                    raw_claims = self.github_client.list_claim_branches(repo)
                    claim_branches = (
                        list(raw_claims) if isinstance(raw_claims, list) else []
                    )
                for branch in claim_branches:
                    m = re.match(r"^claim/([\w.-]+)/(\d+)$", branch)
                    if m and int(m.group(2)) == number:
                        claim_branch = branch
                        prefix = f"ticket/{m.group(1)}-{number:02d}-"
                        break
            ticket_branch = (
                next((b for b in ticket_branches if b.startswith(prefix)), None)
                if prefix
                else None
            )
            dt = (
                self.github_client.get_branch_head_time(repo, ticket_branch)
                if ticket_branch
                else None
            )
            if not isinstance(dt, datetime.datetime) and claim_branch:
                dt = self.github_client.get_branch_head_time(repo, claim_branch)
            if isinstance(dt, datetime.datetime):
                activity[number] = dt
        return activity

    def _default_ticket_loader(self, entry: LocalRepoEntry) -> list[Ticket]:
        return _load_tickets_from_path(pathlib.Path(entry.path))

    # ------------------------------------------------------------------
    # Carrying out a step
    # ------------------------------------------------------------------

    def _carry_out(self, step: object, world: BoxWorld) -> None:
        if isinstance(step, WriteStatus):
            self._write_status(world)
        elif isinstance(step, Wait):
            self._sleep(max((step.until - world.now).total_seconds(), 0.0))
        elif isinstance(step, UpdateEngine):
            self._do_update_engine(step)
        elif isinstance(step, PruneRepo):
            self._do_prune(world, step)
        elif isinstance(step, PauseRepo):
            self._do_pause_repo(world, step)
        elif isinstance(step, ResumeRepo):
            self._do_resume_repo(world, step)
        elif isinstance(step, FixCI):
            self._do_fix_ci(world, step)
        elif isinstance(step, EscalateFixes):
            self._do_escalate_fixes(world, step)
        elif isinstance(step, ResumeClaim):
            self._do_resume(world, step)
        elif isinstance(step, ClaimTicket):
            self._do_claim(world, step)
        elif isinstance(step, RaiseAlert):
            self._raise_alert(step.kind, world.now)
        elif isinstance(step, CloseAlert):
            self._close_alert(step.kind)
        else:
            msg = f"Unknown box step: {step!r}"
            raise TypeError(msg)

    def _do_update_engine(self, step: UpdateEngine) -> None:
        """Check out the new engine commit, reinstall, and exit 75 for the launcher."""
        engine = str(self._engine_checkout())
        commands = [
            ["git", "-C", engine, "fetch", "origin", "master"],
            ["git", "-C", engine, "checkout", "--detach", step.commit],
            [sys.executable, "-m", "pip", "install", "-e", engine],
        ]
        for command in commands:
            rc, out = self._git_runner(command, engine, None)
            if rc != 0:
                logger.warning(
                    "engine update to %s failed at %r (exit %d): %s",
                    step.commit,
                    command[:5],
                    rc,
                    out.strip(),
                )
                return
        self._update_launcher_state(
            current_commit=step.commit, updated_at=self._now().isoformat()
        )
        logger.info("engine updated to %s; exiting %d", step.commit, _ENGINE_UPDATED_EXIT_CODE)
        self._exit(_ENGINE_UPDATED_EXIT_CODE)

    def _do_prune(self, world: BoxWorld, step: PruneRepo) -> None:
        """Prune resolved leftovers for `step.repo` and record the prune time locally."""
        self._on_step(f"pruning {step.repo}")
        entry = self._entry_for(step.repo)
        default_branch = next(
            (r.config.default_branch for r in world.repos if r.repo == step.repo),
            load_repo_config(pathlib.Path(entry.path)).default_branch,
        )

        def prune_git_runner(
            args: list[str],
            cwd: str | None = None,
            env: dict[str, str] | None = None,
            timeout: float | None = None,
        ) -> tuple[int, str]:
            return self._git_runner(args, cwd, env)

        try:
            prune_world = gather_prune_world(
                entry.path,
                step.repo,
                default_branch,
                self.github_client,
                prune_git_runner,
                remote_only=False,
            )
            plan = plan_prune(prune_world)
            failures = apply_plan(
                plan,
                step.repo,
                self.github_client,
                git_runner=prune_git_runner,
                repo_path=entry.path,
            )
            logger.info(
                "Prune %s:\n%s",
                step.repo,
                render_prune_plan(plan, applied=True).rstrip(),
            )
            for line in failures:
                logger.error("Prune %s: %s", step.repo, line)
        except urllib.error.HTTPError as exc:
            logger.error("Prune %s failed: HTTP %d", step.repo, exc.code)
        except (urllib.error.URLError, OSError, ValueError, RuntimeError) as exc:
            logger.error("Prune %s failed: %s", step.repo, type(exc).__name__)
        finally:
            self._record_prune(step.repo, world.now)

    def _report_rollback(self, world: BoxWorld) -> None:
        """Raise one alert for a rollback the launcher recorded, then mark it reported."""
        path = pathlib.Path(self.config.logs_dir) / _ROLLBACK_FILENAME
        if not path.is_file():
            return
        bad_commit = world.bad_commit
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict) and record.get("bad_commit"):
                bad_commit = str(record["bad_commit"])
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read rollback record %s: %s", path, exc)
        try:
            self._raise_alert(AlertKind.engine_rolled_back, world.now, commit=bad_commit or None)
            path.replace(path.with_name(_ROLLBACK_REPORTED_FILENAME))
        except ValueError as exc:
            logger.warning("Rollback record %s not reportable: %s", path, exc)

    def _entry_for(self, repo: str) -> LocalRepoEntry:
        for entry in self._current_entries():
            if entry.repo == repo:
                return entry
        msg = f"No configured local repo entry for {repo!r}"
        raise ValueError(msg)

    def _ticket_for(self, world: BoxWorld, repo: str, ticket_number: int) -> Ticket:
        for box_repo in world.repos:
            if box_repo.repo == repo:
                for ticket in box_repo.tickets:
                    if ticket.number == ticket_number:
                        return ticket
        msg = f"Ticket {ticket_number:02d} not found in {repo!r}"
        raise ValueError(msg)

    def _do_claim(self, world: BoxWorld, step: ClaimTicket) -> None:
        entry = self._entry_for(step.repo)
        result = self.worker.run_one(entry, step.ticket, box_mode=True)
        self._append_ledger(step.repo, step.ticket.number, world.now)
        if result is False:
            self._wait_after_no_op(world, _describe_step(step))
            return
        self._handle_run_result(result, world)

    def _do_resume(self, world: BoxWorld, step: ResumeClaim) -> None:
        entry = self._entry_for(step.repo)
        ticket = self._ticket_for(world, step.repo, step.ticket_number)
        result = self.worker.run_one(entry, ticket, box_mode=True)
        if result is False:
            self._wait_after_no_op(world, _describe_step(step))
            return
        self._handle_run_result(result, world)

    def _wait_after_no_op(self, world: BoxWorld, what: str) -> None:
        """`run_one` returned False: the claim was refused or the ticket could
        not be started, and `LocalWorker` has logged why. `BoxCore` would pick
        the same step again on the very next tick, so wait one poll interval
        rather than spin against the GitHub API (ticket 47)."""
        logger.warning(
            "%s did nothing; waiting %d minutes before the next tick",
            what,
            world.poll_interval_minutes,
        )
        self._sleep(world.poll_interval_minutes * 60)

    def _do_fix_ci(self, world: BoxWorld, step: FixCI) -> None:
        entry = self._entry_for(step.repo)
        ticket = self._ticket_for(world, step.repo, step.ticket_number)
        self._record_fix_attempt(step.repo, step.pr_number, delta=1)
        result = self.worker.fix_ci(entry, ticket, step.pr_number)
        if getattr(result, "outcome", None) == "quota":
            self._record_fix_attempt(step.repo, step.pr_number, delta=-1)
        self._handle_run_result(result, world)

    def _do_escalate_fixes(self, world: BoxWorld, step: EscalateFixes) -> None:
        entry = self._entry_for(step.repo)
        ticket = self._ticket_for(world, step.repo, step.ticket_number)
        self.worker.escalate_fixes(entry, ticket, step.pr_number)
        self._mark_pr_escalated(step.repo, step.pr_number)

    def _handle_run_result(self, result: object, world: BoxWorld) -> None:
        """React to the outcome of a `run_one`/`fix_ci` call.

        `None` means the ticket's claim was lost or it was escalated inside
        `LocalWorker` already — nothing further for the loop to do. Anything
        else is an `AgyResult`-shaped object: `success` clears any quota
        pause and the login-expired alert; `outcome == "quota"` hands off to
        `BoxCore.after_quota_error`; `outcome == "auth"` raises the
        login-expired alert and pauses an hour (see the module docstring).
        Any other non-success outcome (`waiting`, `timeout`, `failed`) was
        already resumed or escalated inside `LocalWorker` — box_mode only
        ever returns those once they are final.
        """
        if result is None:
            return

        if getattr(result, "success", False):
            first_failure, retry_at, steps = BoxCore.after_success(world)
            self._write_pause_record(first_failure, retry_at, False)
            for s in steps:
                self._carry_out(s, world)
            self._clear_auth_alert()
            return

        outcome = getattr(result, "outcome", None)
        if outcome == "quota":
            first_failure, retry_at, steps = BoxCore.after_quota_error(
                world, reset_at=getattr(result, "reset_at", None)
            )
            weekly_cap_open = world.weekly_cap_alert_open or any(
                isinstance(s, RaiseAlert) for s in steps
            )
            self._write_pause_record(first_failure, retry_at, weekly_cap_open)
            for s in steps:
                self._carry_out(s, world)
            return

        if outcome == "auth":
            self._raise_login_expired(world.now)
            return

    # ------------------------------------------------------------------
    # Status issue
    # ------------------------------------------------------------------

    def _write_status(self, world: BoxWorld) -> None:
        repo = self.config.engine_repo
        label = "engine:box-status"
        issue_number = self.github_client.find_open_issue(repo, label, "Box status")
        if issue_number is None:
            issue_number = self.github_client.create_issue(repo, "Box status", "", [label])
            self.github_client.lock_issue(repo, issue_number)
            self.github_client.pin_issue(repo, issue_number)

        status = self._current_box_status(world)
        self.github_client.update_issue_body(repo, issue_number, render_box_status(status))
        self._last_status_write = world.now

        if self._repo_list_fn is not None:
            owner = repo.split("/")[0]
            not_ready_list = world.not_ready if world.not_ready else getattr(self, "_not_ready", ())
            not_ready_by_repo = {nr.repo: nr.reason for nr in not_ready_list}
            repos_in_tick = dict.fromkeys(
                [nr.repo for nr in not_ready_list] + [r.repo for r in world.repos]
            )
            for target_repo in repos_in_tick:
                if target_repo in not_ready_by_repo:
                    since = self._not_ready_since.setdefault(target_repo, world.now)
                    title, body = render_repo_not_ready_alert(
                        target_repo, not_ready_by_repo[target_repo], owner, since
                    )
                    if self.github_client.find_open_issue(repo, "engine:box-alert", title) is None:
                        self.github_client.create_issue(repo, title, body, ["engine:box-alert"])
                else:
                    self._not_ready_since.pop(target_repo, None)
                    title, _ = render_repo_not_ready_alert(
                        target_repo, NotReadyReason.baseline_red, owner, world.now
                    )
                    existing = self.github_client.find_open_issue(repo, "engine:box-alert", title)
                    if existing is not None:
                        self.github_client.close_issue(repo, existing)

    def _on_step(self, step: str) -> None:
        """The worker's status hook: remember the step and rewrite the issue now.

        A failed write is logged and the run goes on; a status line is never worth
        stopping a ticket for.
        """
        self._step = step
        world = self._last_world
        if world is None:
            return
        try:
            self._write_status(dataclasses.replace(world, now=self._now()))
        except Exception:
            logger.exception("Could not write the box status for step %r", step)

    def _read_last_pr(self) -> LastPR | None:
        path = pathlib.Path(self.config.logs_dir) / LAST_PR_FILENAME
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            opened_at = _parse_iso(data["opened_at"])
            if opened_at is None:
                return None
            return LastPR(
                ref=TicketRef(repo=str(data["repo"]), number=int(data["ticket"])),
                pr_number=int(data["pr_number"]),
                opened_at=opened_at,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Failed to read last PR record %s: %s", path, exc)
            return None

    def _current_box_status(self, world: BoxWorld) -> BoxStatus:
        launcher = self._read_launcher_state()
        engine_commit = str(launcher.get("current_commit", ""))
        extras = {
            "step": self._step,
            "engine_commit": engine_commit if _COMMIT_SHA_RE.match(engine_commit) else "",
            "engine_updated_at": _parse_iso(launcher.get("updated_at")),
            "last_pr": self._read_last_pr(),
            "starts": tuple(
                (repo.repo, world.starts_24h.get(repo.repo, 0), repo.config.daily_cap)
                for repo in world.repos
            ),
            "stale_claims": tuple(
                c
                for repo in world.repos
                for c in stale_claims(
                    [repo], world.now, repo.config.box_stale_claim_hours
                )
            ),
            "breaker_paused": tuple(
                repo.repo for repo in world.repos if repo.breaker_paused
            ),
        }
        current: TicketRef | None = None
        for repo in world.repos:
            tickets_by_number = {t.number: t for t in repo.tickets}
            box_numbers = sorted(
                num for num, claimant in repo.claims.items() if claimant == "box"
            )
            for number in box_numbers:
                ticket = tickets_by_number.get(number)
                if ticket is None or not ticket.is_done():
                    current = TicketRef(repo=repo.repo, number=number)
                    break
            if current is not None:
                break

        not_ready = world.not_ready if world.not_ready else getattr(self, "_not_ready", ())
        extras["not_ready"] = not_ready

        if self._auth_first_failure is not None:
            return BoxStatus(checked_in_at=world.now, state=BoxState.login_expired, **extras)

        if world.developer_paused:
            return BoxStatus(
                checked_in_at=world.now,
                state=BoxState.paused_by_developer,
                current=current,
                **extras,
            )

        if world.quota_retry_at is not None and world.now < world.quota_retry_at:
            state = (
                BoxState.paused_weekly_cap
                if world.weekly_cap_alert_open
                else BoxState.paused_quota
            )
            extras["step"] = "waiting for quota"
            return BoxStatus(
                checked_in_at=world.now,
                state=state,
                current=current,
                paused_until=world.quota_retry_at,
                **extras,
            )

        state = BoxState.working if current is not None else BoxState.idle
        return BoxStatus(checked_in_at=world.now, state=state, current=current, **extras)

    # ------------------------------------------------------------------
    # Alerts
    # ------------------------------------------------------------------

    def _raise_alert(
        self, kind: AlertKind, since: datetime.datetime, commit: str | None = None
    ) -> None:
        repo = self.config.engine_repo
        owner = repo.split("/")[0]
        title, body = render_box_alert(kind, owner, since, commit=commit)
        if self.github_client.find_open_issue(repo, "engine:box-alert", title) is None:
            self.github_client.create_issue(repo, title, body, ["engine:box-alert"])

    def _close_alert(self, kind: AlertKind) -> None:
        repo = self.config.engine_repo
        owner = repo.split("/")[0]
        title, _ = render_box_alert(kind, owner, self._now())
        existing = self.github_client.find_open_issue(repo, "engine:box-alert", title)
        if existing is not None:
            self.github_client.close_issue(repo, existing)

    def _raise_login_expired(self, now: datetime.datetime) -> None:
        if self._auth_first_failure is None:
            self._auth_first_failure = now
        self._auth_retry_at = now + datetime.timedelta(hours=_AUTH_RETRY_HOURS)
        self._raise_alert(AlertKind.login_expired, self._auth_first_failure)

    def _clear_auth_alert(self) -> None:
        if self._auth_first_failure is not None:
            self._close_alert(AlertKind.login_expired)
            self._auth_first_failure = None
            self._auth_retry_at = None

    # ------------------------------------------------------------------
    # Local state: ledger and quota-pause record
    # ------------------------------------------------------------------

    def _ledger_path(self) -> pathlib.Path:
        return pathlib.Path(self.config.logs_dir) / _LEDGER_FILENAME

    def _pause_path(self) -> pathlib.Path:
        return pathlib.Path(self.config.logs_dir) / _PAUSE_FILENAME

    def _read_ledger(self) -> list[dict[str, str]]:
        path = self._ledger_path()
        if not path.is_file():
            return []
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read box ledger %s: %s", path, exc)
            return []

    def _append_ledger(self, repo: str, ticket_number: int, started_at: datetime.datetime) -> None:
        path = self._ledger_path()
        ledger = self._read_ledger()
        ledger.append(
            {
                "repo": repo,
                "ticket": ticket_number,
                "started_at": started_at.astimezone(datetime.UTC).isoformat(),
            }
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(ledger), encoding="utf-8")

    def _read_pause_record(self) -> dict[str, object]:
        path = self._pause_path()
        default: dict[str, object] = {
            "first_failure": None,
            "retry_at": None,
            "weekly_cap_alert_open": False,
        }
        if not path.is_file():
            return default
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read box pause record %s: %s", path, exc)
            return default
        return {
            "first_failure": _parse_iso(data.get("first_failure")),
            "retry_at": _parse_iso(data.get("retry_at")),
            "weekly_cap_alert_open": bool(data.get("weekly_cap_alert_open", False)),
        }

    def _write_pause_record(
        self,
        first_failure: datetime.datetime | None,
        retry_at: datetime.datetime | None,
        weekly_cap_alert_open: bool,
    ) -> None:
        path = self._pause_path()
        data = {
            "first_failure": first_failure.astimezone(datetime.UTC).isoformat()
            if first_failure is not None
            else None,
            "retry_at": retry_at.astimezone(datetime.UTC).isoformat()
            if retry_at is not None
            else None,
            "weekly_cap_alert_open": weekly_cap_alert_open,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def _fix_attempts_path(self) -> pathlib.Path:
        return pathlib.Path(self.config.logs_dir) / _FIX_ATTEMPTS_FILENAME

    def _read_fix_attempts(self) -> dict[str, dict[str, object]]:
        path = self._fix_attempts_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read fix attempts ledger %s: %s", path, exc)
            return {}

    def _write_fix_attempts(self, data: dict[str, dict[str, object]]) -> None:
        path = self._fix_attempts_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def _record_fix_attempt(self, repo: str, pr_number: int, delta: int = 1) -> None:
        data = self._read_fix_attempts()
        key = f"{repo}#{pr_number}"
        current = data.get(key, {})
        attempts = max(0, int(current.get("attempts", 0)) + delta)
        escalated = bool(current.get("escalated", False))
        data[key] = {"attempts": attempts, "escalated": escalated}
        self._write_fix_attempts(data)

    def _mark_pr_escalated(self, repo: str, pr_number: int) -> None:
        data = self._read_fix_attempts()
        key = f"{repo}#{pr_number}"
        current = data.get(key, {})
        attempts = int(current.get("attempts", 0))
        data[key] = {"attempts": attempts, "escalated": True}
        self._write_fix_attempts(data)

    def _prune_ledger_path(self) -> pathlib.Path:
        return pathlib.Path(self.config.logs_dir) / _PRUNE_LEDGER_FILENAME

    def _read_prune_ledger(self) -> dict[str, datetime.datetime]:
        path = self._prune_ledger_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read prune ledger %s: %s", path, exc)
            return {}
        if not isinstance(data, dict):
            return {}
        result: dict[str, datetime.datetime] = {}
        for repo, raw_ts in data.items():
            if isinstance(repo, str):
                dt = _parse_iso(raw_ts)
                if dt is not None:
                    result[repo] = dt
        return result

    def _record_prune(self, repo: str, pruned_at: datetime.datetime) -> None:
        path = self._prune_ledger_path()
        raw: dict[str, str] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = {
                        str(k): str(v) for k, v in loaded.items() if isinstance(k, str)
                    }
            except (OSError, json.JSONDecodeError):
                raw = {}
        raw[repo] = pruned_at.astimezone(datetime.UTC).isoformat()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw), encoding="utf-8")

    def _circuit_breaker_path(self) -> pathlib.Path:
        return pathlib.Path(self.config.logs_dir) / _CIRCUIT_BREAKER_FILENAME

    def _read_circuit_breaker(self) -> dict[str, dict[str, object]]:
        path = self._circuit_breaker_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read circuit breaker state %s: %s", path, exc)
            return {}

    def _write_circuit_breaker(self, data: dict[str, dict[str, object]]) -> None:
        path = self._circuit_breaker_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def _do_pause_repo(self, world: BoxWorld, step: PauseRepo) -> None:
        data = self._read_circuit_breaker()
        existing = data.get(step.repo, {})
        data[step.repo] = {
            "paused_at": world.now.astimezone(datetime.UTC).isoformat(),
            "resumed_at": existing.get("resumed_at"),
        }
        self._write_circuit_breaker(data)

        repo = self.config.engine_repo
        owner = repo.split("/")[0]
        title, body = render_box_alert(
            AlertKind.repo_paused, owner, world.now, repo=step.repo
        )
        if self.github_client.find_open_issue(repo, "engine:box-alert", title) is None:
            self.github_client.create_issue(repo, title, body, ["engine:box-alert"])

    def _do_resume_repo(self, world: BoxWorld, step: ResumeRepo) -> None:
        data = self._read_circuit_breaker()
        data[step.repo] = {
            "paused_at": None,
            "resumed_at": world.now.astimezone(datetime.UTC).isoformat(),
        }
        self._write_circuit_breaker(data)


# ------------------------------------------------------------------
# Module-level helpers
# ------------------------------------------------------------------

def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _parse_iso(value: object) -> datetime.datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=datetime.UTC)


def _starts_in_last_24h(
    ledger: list[dict[str, str]], now: datetime.datetime
) -> dict[str, int]:
    counts: dict[str, int] = {}
    cutoff = now - datetime.timedelta(hours=_LEDGER_WINDOW_HOURS)
    for record in ledger:
        started_at = _parse_iso(record.get("started_at"))
        if started_at is None or started_at < cutoff:
            continue
        repo = str(record.get("repo", ""))
        counts[repo] = counts.get(repo, 0) + 1
    return counts


def _default_git_runner(
    args: list[str],
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> tuple[int, str]:
    """Run one git command. A timeout is reported as a non-zero result.

    On timeout the child is killed and (124, "... timed out after Ns") is
    returned, so the caller's ordinary failure handling covers it.
    """
    import subprocess

    merged_env = {**os.environ, **env} if env else None
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, cwd=cwd, env=merged_env,
            check=False, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, f"git command timed out after {timeout}s"
    return result.returncode, result.stdout or result.stderr


def _describe_step(step: object) -> str:
    """One short, fixed-shape phrase for a step, for the per-tick log line."""
    if isinstance(step, WriteStatus):
        return "write status"
    if isinstance(step, Wait):
        return "wait until " + format_display(step.until)
    if isinstance(step, ClaimTicket):
        return f"claim {step.repo} #{step.ticket.number:02d}"
    if isinstance(step, ResumeClaim):
        return f"resume {step.repo} #{step.ticket_number:02d}"
    if isinstance(step, UpdateEngine):
        return f"update engine to {step.commit[:7]}"
    if isinstance(step, PruneRepo):
        return f"prune {step.repo}"
    if isinstance(step, FixCI):
        return f"fix CI {step.repo} #{step.ticket_number:02d} (PR {step.pr_number})"
    if isinstance(step, EscalateFixes):
        return f"escalate fixes {step.repo} #{step.ticket_number:02d} (PR {step.pr_number})"
    if isinstance(step, RaiseAlert):
        return f"raise alert {step.kind.value}"
    if isinstance(step, CloseAlert):
        return f"close alert {step.kind.value}"
    return type(step).__name__


class _CentralFormatter(logging.Formatter):
    """Log formatter whose `asctime` is Central time with its zone (ticket 78)."""

    converter = time.gmtime  # type: ignore[assignment]

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        utc = datetime.datetime(*self.converter(record.created)[:6], tzinfo=datetime.UTC)
        return format_display(utc, seconds=True)


def _configure_logging(logs_dir: str) -> None:
    """Route every log record to a rotating file under `logs_dir`, never stdout.

    ADR 0007 rule 4: nothing the box does — including raw `agy` output — is
    ever printed. `RotatingFileHandler` keeps the box's full logs local so the
    developer can read them over remote desktop without anything reaching a
    public log.
    """
    path = pathlib.Path(logs_dir)
    path.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        path / "box-worker.log", maxBytes=10_000_000, backupCount=5, encoding="utf-8"
    )
    handler.setFormatter(
        _CentralFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def build_loop(config: LocalWorkerConfig) -> BoxLoop:
    # The config file's token first; PIPELINE_TOKEN only as a fallback. The
    # resolved token is written back into the config so the worker's pushes
    # (which read config.github_token) use the same one as the API client.
    token = config.github_token or os.environ.get("PIPELINE_TOKEN", "")
    config = dataclasses.replace(config, github_token=token)
    github_client = GitHubClient(token=token)
    agy_driver = AgyDriver(
        print_timeout=config.print_timeout,
        quota_error_patterns=config.quota_error_patterns,
        auth_error_patterns=config.auth_error_patterns,
    )
    sonnet_driver = (
        SonnetDriver(timeout_seconds=config.sonnet_timeout_seconds)
        if config.sonnet_enabled
        else None
    )
    worker = LocalWorker(
        config=config,
        github_client=github_client,
        agy_driver=agy_driver,
        sonnet_driver=sonnet_driver,
        env_for=lambda entry: env_vars(
            env_paths(config.envs_dir, entry.repo, os.name == "nt"),
            os.environ.get("PATH", ""),
        ),
    )
    return BoxLoop(
        config=config,
        worker=worker,
        github_client=github_client,
        repo_list_fn=lambda: fetch_repo_list(github_client, config.engine_repo),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="box-worker",
        description="Run the box unattended: tick, act, sleep.",
    )
    parser.add_argument(
        "--config", default=None, metavar="PATH",
        help="Path to local worker config TOML (default: ~/.ticket-engine-local.toml)",
    )
    parser.add_argument(
        "--once", action="store_true", help="Run a single tick, then exit."
    )
    args = parser.parse_args(argv)

    try:
        local_cfg = load_box_config(args.config)
    except BoxConfigError as exc:
        _configure_logging(_default_logs_dir())
        logger.error("box-worker refuses to start: %s", exc)
        return 2

    _configure_logging(local_cfg.logs_dir)

    loop = build_loop(local_cfg)

    if args.once:
        loop.tick()
        return 0

    loop.run_forever()
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
