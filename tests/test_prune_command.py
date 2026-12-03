"""Tests for engine-prune CLI adapter (ticket 115).

WHY THIS EXISTS
---------------
Ticket 115 requires `engine-prune` to gather GitHub and default-branch git state
through injectable adapters, pass it to the pure `prune` core, and only act on
GitHub when `--apply` is given, keeping going and exiting 1 if any action fails.
"""
from __future__ import annotations

import pathlib
import urllib.error
from typing import Any

from ticket_engine.prune_command import main


def _done_ticket_md(number: int = 1, title: str = "Done thing") -> str:
    return (
        f"# {number:02d}: {title}\n\n"
        "**Status:** done\n"
        "**Runner:** any\n"
        "**Blocked by:** None\n\n"
        "## Acceptance criteria\n"
        "- [x] Done\n"
    )


def _ready_ticket_md(number: int = 1, title: str = "Ready thing") -> str:
    return (
        f"# {number:02d}: {title}\n\n"
        "**Status:** ready-for-agent\n"
        "**Runner:** any\n"
        "**Blocked by:** None\n\n"
        "## Acceptance criteria\n"
        "- [ ] Not done\n"
    )


class _FakeGitHub:
    def __init__(
        self,
        *,
        claim_branches: list[str] | None = None,
        ticket_branches: list[str] | None = None,
        open_pulls: list[tuple[int, str]] | None = None,
        escalation_issues: list[dict[str, Any]] | None = None,
        fail_first_delete: bool = False,
    ) -> None:
        self.claim_branches = claim_branches or []
        self.ticket_branches = ticket_branches or []
        self.open_pulls = open_pulls or []
        self.escalation_issues = escalation_issues or []
        self.fail_first_delete = fail_first_delete
        self.calls: list[tuple[Any, ...]] = []
        self._delete_count = 0

    def list_claim_branches(self, repo: str) -> list[str]:
        return list(self.claim_branches)

    def list_branches(self, repo: str, prefix: str) -> list[str]:
        if prefix == "ticket/":
            return list(self.ticket_branches)
        if prefix == "claim/":
            return list(self.claim_branches)
        return []

    def list_open_pulls(self, repo: str) -> list[tuple[int, str]]:
        return list(self.open_pulls)

    def list_open_issues(self, repo: str, label: str) -> list[dict[str, Any]]:
        if label == "escalation":
            return list(self.escalation_issues)
        return []

    def comment_on_issue(self, repo: str, number: int, body: str) -> dict[str, Any]:
        self.calls.append(("comment_on_issue", repo, number, body))
        return {"id": 1}

    def close_issue(self, repo: str, number: int) -> dict[str, Any]:
        self.calls.append(("close_issue", repo, number))
        return {"state": "closed"}

    def close_pull(self, repo: str, number: int) -> dict[str, Any]:
        self.calls.append(("close_pull", repo, number))
        return {"state": "closed"}

    def delete_branch(self, repo: str, branch: str) -> bool:
        self.calls.append(("delete_branch", repo, branch))
        self._delete_count += 1
        if self.fail_first_delete and self._delete_count == 1:
            raise urllib.error.HTTPError(
                url="https://api.github.com/repos/owner/repo/git/refs/heads/x",
                code=422,
                msg="Unprocessable Entity",
                hdrs={},
                fp=None,
            )
        return True


def _make_git_runner(
    *,
    remote_url: str = "https://github.com/owner/repo.git",
    tree_files: list[str] | None = None,
    file_contents: dict[str, str] | None = None,
):
    files = tree_files or []
    contents = file_contents or {}

    def runner(
        args: list[str],
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, str]:
        if args[:3] == ["git", "fetch", "--prune"]:
            return 0, ""
        if args[:4] == ["git", "remote", "get-url", "origin"]:
            return 0, remote_url + "\n"
        if args[:4] == ["git", "ls-tree", "-r", "--name-only"]:
            return 0, "\n".join(files) + ("\n" if files else "")
        if len(args) >= 3 and args[:2] == ["git", "show"]:
            spec = args[2]
            rel_path = spec.split(":", 1)[1] if ":" in spec else spec
            if rel_path in contents:
                return 0, contents[rel_path]
            return 128, "fatal: path not found"
        if args == ["git", "worktree", "list", "--porcelain"]:
            return 0, ""
        if args[:2] == ["git", "for-each-ref"]:
            return 0, ""
        raise AssertionError(f"Unexpected git command: {args}")

    return runner


def _resolved_world(tmp_path: pathlib.Path, *, fail_first_delete: bool = False):
    rel_path = ".scratch/e/issues/01-done-thing.md"
    git = _make_git_runner(
        tree_files=[rel_path],
        file_contents={rel_path: _done_ticket_md(1, "Done thing")},
    )
    gh = _FakeGitHub(
        claim_branches=["claim/e/01"],
        ticket_branches=["ticket/e-01-done-thing"],
        escalation_issues=[{"number": 42, "title": "Escalation: e-01 done-thing"}],
        fail_first_delete=fail_first_delete,
    )
    return str(tmp_path), git, gh


def test_prune_without_apply_changes_nothing(tmp_path, capsys):
    repo_dir, git, gh = _resolved_world(tmp_path)

    rc = main([repo_dir], github_client=gh, git_runner=git)

    assert rc == 0
    out = capsys.readouterr().out
    assert "engine-prune dry run: nothing was changed" in out
    assert "close issue #42 (e/01)" in out
    assert "delete branch ticket/e-01-done-thing (e/01)" in out
    assert "delete branch claim/e/01 (e/01)" in out
    assert gh.calls == []


def test_prune_with_apply_makes_exactly_the_planned_calls(tmp_path, capsys):
    repo_dir, git, gh = _resolved_world(tmp_path)

    rc = main([repo_dir, "--apply"], github_client=gh, git_runner=git)

    assert rc == 0
    out = capsys.readouterr().out
    assert "engine-prune applied" in out
    assert [c[0] for c in gh.calls] == [
        "comment_on_issue",
        "close_issue",
        "delete_branch",
        "delete_branch",
    ]
    assert gh.calls[0][1:3] == ("owner/repo", 42)
    assert gh.calls[1] == ("close_issue", "owner/repo", 42)
    assert gh.calls[2] == ("delete_branch", "owner/repo", "ticket/e-01-done-thing")
    assert gh.calls[3] == ("delete_branch", "owner/repo", "claim/e/01")


def test_failed_prune_action_is_reported_and_the_rest_still_run(tmp_path, capsys):
    repo_dir, git, gh = _resolved_world(tmp_path, fail_first_delete=True)

    rc = main([repo_dir, "--apply"], github_client=gh, git_runner=git)

    assert rc == 1
    out = capsys.readouterr().out
    assert ("delete_branch", "owner/repo", "claim/e/01") in gh.calls
    assert "failed:" in out
    assert "ticket/e-01-done-thing" in out
    assert "HTTP 422" in out


def test_prune_reads_tickets_from_the_default_branch_not_the_checkout(tmp_path, capsys):
    rel_path = ".scratch/e/issues/01-thing.md"
    ticket_file = tmp_path / rel_path
    ticket_file.parent.mkdir(parents=True)
    ticket_file.write_text(_ready_ticket_md(1, "Thing"), encoding="utf-8")

    git = _make_git_runner(
        tree_files=[rel_path],
        file_contents={rel_path: _done_ticket_md(1, "Thing")},
    )
    gh = _FakeGitHub(claim_branches=["claim/e/01"])

    rc = main([str(tmp_path)], github_client=gh, git_runner=git)

    assert rc == 0
    out = capsys.readouterr().out
    assert "delete branch claim/e/01 (e/01)" in out


def test_prune_token_falls_back_in_order_and_fails_loudly(tmp_path, monkeypatch, capsys):
    repo_dir, git, gh = _resolved_world(tmp_path)
    seen_tokens: list[str] = []

    def fake_client_cls(token: str):
        seen_tokens.append(token)
        return gh

    monkeypatch.setattr("ticket_engine.prune_command.GitHubClient", fake_client_cls)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("PIPELINE_TOKEN", raising=False)

    monkeypatch.setenv("PIPELINE_TOKEN", "pipe_tok")
    rc = main([repo_dir], git_runner=git, token_fn=lambda: "gho_x")
    assert rc == 0
    assert seen_tokens[-1] == "pipe_tok"

    monkeypatch.delenv("PIPELINE_TOKEN", raising=False)
    rc = main([repo_dir], git_runner=git, token_fn=lambda: "gho_x")
    assert rc == 0
    assert seen_tokens[-1] == "gho_x"

    rc = main([repo_dir], git_runner=git, token_fn=lambda: "")
    assert rc == 2
    err = capsys.readouterr().err
    assert (
        "engine-prune needs a GitHub token: pass --token, set GITHUB_TOKEN or PIPELINE_TOKEN, or log in with gh"
        in err
    )


def test_prune_apply_never_forces_a_worktree_removal(tmp_path, capsys):
    rel_path = ".scratch/e/issues/01-done-thing.md"
    wt_path = str(tmp_path / ".worktrees" / "ticket-e-01-done-thing")
    missing_path = str(tmp_path / ".worktrees" / "ticket-e-99-gone")
    branch = "ticket/e-01-done-thing"
    porcelain = (
        f"worktree {tmp_path}\n"
        "HEAD 1111111\n"
        "branch refs/heads/master\n\n"
        f"worktree {wt_path}\n"
        "HEAD 2222222\n"
        f"branch refs/heads/{branch}\n\n"
        f"worktree {missing_path}\n"
        "HEAD 3333333\n"
        "branch refs/heads/ticket/e-99-gone\n"
        "prunable gitdir file points to non-existent location\n"
    )
    recorded_calls: list[list[str]] = []

    def git_runner(
        args: list[str],
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, str]:
        recorded_calls.append(list(args))
        if args[:3] == ["git", "fetch", "--prune"]:
            return 0, ""
        if args[:4] == ["git", "remote", "get-url", "origin"]:
            return 0, "https://github.com/owner/repo.git\n"
        if args[:4] == ["git", "ls-tree", "-r", "--name-only"]:
            return 0, rel_path + "\n"
        if len(args) >= 3 and args[:2] == ["git", "show"]:
            return 0, _done_ticket_md(1, "Done thing")
        if args == ["git", "worktree", "list", "--porcelain"]:
            return 0, porcelain
        if args == ["git", "-C", wt_path, "status", "--porcelain"]:
            return 0, ""
        if args[:3] == ["git", "rev-list", "--count"]:
            return 0, "0\n"
        if args[:2] == ["git", "for-each-ref"]:
            return 0, branch + "\n"
        if args == ["git", "worktree", "remove", wt_path]:
            return 0, ""
        if args == ["git", "branch", "-D", branch]:
            return 0, ""
        if args == ["git", "worktree", "prune"]:
            return 0, ""
        raise AssertionError(f"Unexpected git command: {args}")

    gh = _FakeGitHub()
    rc = main([str(tmp_path), "--apply"], github_client=gh, git_runner=git_runner)

    assert rc == 0
    out = capsys.readouterr().out
    assert "engine-prune applied" in out
    assert f"remove worktree {wt_path} (e/01)" in out
    assert f"delete local branch {branch} (e/01)" in out
    assert "forget missing worktrees" in out

    apply_calls = [
        c
        for c in recorded_calls
        if c[:3] in (["git", "worktree", "remove"], ["git", "branch", "-D"], ["git", "worktree", "prune"])
    ]
    assert apply_calls == [
        ["git", "worktree", "remove", wt_path],
        ["git", "branch", "-D", branch],
        ["git", "worktree", "prune"],
    ]
    for call in apply_calls:
        assert "--force" not in call
        assert "-f" not in call


def test_remote_only_never_runs_a_local_git_change(tmp_path, capsys):
    rel_path = ".scratch/e/issues/01-done-thing.md"
    recorded_calls: list[list[str]] = []

    def git_runner(
        args: list[str],
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, str]:
        recorded_calls.append(list(args))
        if args[:3] == ["git", "fetch", "--prune"]:
            return 0, ""
        if args[:4] == ["git", "remote", "get-url", "origin"]:
            return 0, "https://github.com/owner/repo.git\n"
        if args[:4] == ["git", "ls-tree", "-r", "--name-only"]:
            return 0, rel_path + "\n"
        if len(args) >= 3 and args[:2] == ["git", "show"]:
            return 0, _done_ticket_md(1, "Done thing")
        raise AssertionError(f"Unexpected git command: {args}")

    gh = _FakeGitHub(claim_branches=["claim/e/01"])
    rc = main([str(tmp_path), "--remote-only", "--apply"], github_client=gh, git_runner=git_runner)

    assert rc == 0
    assert ("delete_branch", "owner/repo", "claim/e/01") in gh.calls
    assert not any("worktree" in c or c[:3] == ["git", "branch", "-D"] for c in recorded_calls)


def test_release_flag_is_validated_and_dry_run_by_default(tmp_path, capsys):
    rc_bad = main([str(tmp_path), "--release", "61"], github_client=_FakeGitHub())
    err_bad = capsys.readouterr().err
    assert rc_bad == 2
    assert "--release takes <effort>/<NN>, e.g. add-repo/61" in err_bad

    rel_path = ".scratch/add-repo/issues/61-box-checks.md"
    git = _make_git_runner(
        tree_files=[rel_path],
        file_contents={rel_path: _ready_ticket_md(61, "Box checks")},
    )
    gh_dry = _FakeGitHub(
        claim_branches=["claim/add-repo/61"],
        ticket_branches=["ticket/add-repo-61-box-checks"],
        open_pulls=[(44, "ticket/add-repo-61-box-checks")],
        escalation_issues=[{"number": 10, "title": "Escalation: add-repo-61 box-checks"}],
    )
    rc_dry = main([str(tmp_path), "--release", "add-repo/61"], github_client=gh_dry, git_runner=git)
    out_dry = capsys.readouterr().out
    assert rc_dry == 0
    assert gh_dry.calls == []
    assert "close PR #44 (add-repo/61)" in out_dry

    gh_apply = _FakeGitHub(
        claim_branches=["claim/add-repo/61"],
        ticket_branches=["ticket/add-repo-61-box-checks"],
        open_pulls=[(44, "ticket/add-repo-61-box-checks")],
        escalation_issues=[{"number": 10, "title": "Escalation: add-repo-61 box-checks"}],
    )
    rc_apply = main(
        [str(tmp_path), "--release", "add-repo/61", "--apply"],
        github_client=gh_apply,
        git_runner=git,
    )
    assert rc_apply == 0
    expected_comment = (
        "Released by the developer with engine-prune --release: "
        "the claim and ticket branch were deleted so the ticket can be claimed again."
    )
    comment_idx = gh_apply.calls.index(("comment_on_issue", "owner/repo", 44, expected_comment))
    close_pr_idx = gh_apply.calls.index(("close_pull", "owner/repo", 44))
    delete_head_idx = gh_apply.calls.index(
        ("delete_branch", "owner/repo", "ticket/add-repo-61-box-checks")
    )
    assert comment_idx < close_pr_idx < delete_head_idx
