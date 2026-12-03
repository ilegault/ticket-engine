"""Thin GitHub REST API adapter.

WHY THIS EXISTS
---------------
Phase 1 Spec §Implementation Decisions (Adapters) and Ticket 06 Acceptance Criteria 1 & 7
mandate that:
1. The GitHub adapter creates a claim branch `claim/<effort>/<NN>` via the Git refs API.
2. An already-exists response (HTTP 422) means "claimed" and the ticket is skipped.
3. This adapter isolates all GitHub REST I/O using Python standard library
   `urllib.request`. It keeps cores pure and is fully fakeable in tests.
4. Auto-merge goes through GitHub's native auto-merge (GraphQL
   `enablePullRequestAutoMerge`), not an immediate REST merge. The integrity gate is
   itself a required check and is still running when it decides, so an immediate
   merge is always refused ("required checks pending") and nothing ever retried it:
   every green PR waited for a human. Native auto-merge lets GitHub merge the moment
   every required check is green.
"""
from __future__ import annotations

import base64
import datetime
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

INTEGRITY_COMMENT_MARKER = "<!-- ticket-engine-integrity-gate -->"
_GRAPHQL_MERGE_METHODS = {"merge": "MERGE", "squash": "SQUASH", "rebase": "REBASE"}


class GitHubClient:
    """Client for interacting with GitHub REST API."""

    def __init__(self, token: str, base_url: str = "https://api.github.com"):
        self.token = token
        self.base_url = base_url.rstrip("/")

    def _request(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        *,
        expected_codes: tuple[int, ...] = (),
    ) -> Any:
        """Call GitHub. `expected_codes` are answers the caller treats as normal.

        An HTTPError with an expected code is logged at DEBUG and re-raised; any
        other HTTPError is logged at ERROR with GitHub's body and re-raised.
        """
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "ticket-engine",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req) as resp:
                resp_bytes = resp.read()
                if not resp_bytes:
                    return None
                return json.loads(resp_bytes.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in expected_codes:
                logger.debug(
                    "GitHub API %s %s returned expected %s", method, endpoint, exc.code
                )
                raise
            err_body = exc.read().decode("utf-8", errors="replace")
            logger.error("GitHub API HTTPError %s %s: %s", exc.code, exc.reason, err_body)
            raise

    def create_claim_branch(
        self, repo: str, effort: str, ticket_number: int, sha: str
    ) -> bool:
        """Create a claim branch `claim/<effort>/<NN>` via Git refs API.

        Returns True if the branch was created successfully.
        Returns False if the branch already exists (HTTP 422), meaning claimed.
        """
        ref_name = f"refs/heads/claim/{effort}/{ticket_number:02d}"
        endpoint = f"/repos/{repo}/git/refs"
        payload = {
            "ref": ref_name,
            "sha": sha,
        }

        try:
            self._request("POST", endpoint, payload, expected_codes=(422,))
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 422:
                # Reference already exists -> already claimed
                logger.info("Claim branch %s already exists for repo %s", ref_name, repo)
                return False
            raise

    def get_default_branch_sha(self, repo: str, default_branch: str = "master") -> str:
        """Fetch the latest commit SHA of the default branch."""
        endpoint = f"/repos/{repo}/git/ref/heads/{default_branch}"
        data = self._request("GET", endpoint)
        if isinstance(data, dict) and "object" in data and "sha" in data["object"]:
            return str(data["object"]["sha"])
        msg = f"Failed to resolve SHA for branch '{default_branch}' on repo '{repo}'"
        raise ValueError(msg)

    def get_branch_head_time(
        self, repo: str, branch: str
    ) -> datetime.datetime | None:
        """Fetch the commit committer date of a branch's head commit.

        Returns None if branch is not found (HTTP 404).
        """
        endpoint = f"/repos/{repo}/branches/{branch.lstrip('/')}"
        try:
            data = self._request("GET", endpoint, expected_codes=(404,))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

        if not isinstance(data, dict):
            return None

        commit_obj = data.get("commit")
        if not isinstance(commit_obj, dict):
            return None

        raw_date = None
        inner_commit = commit_obj.get("commit")
        if isinstance(inner_commit, dict):
            committer = inner_commit.get("committer")
            if isinstance(committer, dict):
                raw_date = committer.get("date")

        if not raw_date:
            committer = commit_obj.get("committer")
            if isinstance(committer, dict):
                raw_date = committer.get("date")

        if not raw_date or not isinstance(raw_date, str):
            return None

        try:
            dt = datetime.datetime.fromisoformat(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.UTC)
            return dt
        except ValueError:
            return None

    def get_repo_variable(self, repo: str, name: str) -> str | None:
        """Fetch an Actions variable from the repo, returning None if not found."""
        endpoint = f"/repos/{repo}/actions/variables/{name}"
        try:
            data = self._request("GET", endpoint, expected_codes=(404,))
            if isinstance(data, dict):
                return data.get("value")
            return None
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def can_read_variables(self, repo: str) -> bool:
        """Check whether the token can read Actions variables on the repo."""
        endpoint = f"/repos/{repo}/actions/variables"
        try:
            self._request("GET", endpoint, expected_codes=(403, 404))
            return True
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404):
                return False
            raise

    def list_branches(self, repo: str, prefix: str) -> list[str]:
        """List branch names matching `prefix` via Git matching-refs API."""
        endpoint = f"/repos/{repo}/git/matching-refs/heads/{prefix}"
        try:
            refs = self._request("GET", endpoint, expected_codes=(404,))
            if isinstance(refs, list):
                result = []
                for item in refs:
                    if isinstance(item, dict) and "ref" in item:
                        ref_str = str(item["ref"]).removeprefix("refs/heads/")
                        result.append(ref_str)
                return result
            return []
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return []
            raise

    def list_claim_branches(self, repo: str) -> list[str]:
        """List active claim branch names for the repo."""
        return self.list_branches(repo, "claim/")

    def list_open_pulls(self, repo: str) -> list[tuple[int, str]]:
        """List `(number, head_ref)` for every open pull request."""
        prs = self._request("GET", f"/repos/{repo}/pulls?state=open&per_page=100")
        result: list[tuple[int, str]] = []
        if isinstance(prs, list):
            for item in prs:
                if (
                    isinstance(item, dict)
                    and "number" in item
                    and isinstance(item.get("head"), dict)
                    and "ref" in item["head"]
                ):
                    result.append((int(item["number"]), str(item["head"]["ref"])))
        return result

    def list_open_pr_head_refs(self, repo: str) -> list[str]:
        """List the head branch name of every open pull request."""
        prs = self._request("GET", f"/repos/{repo}/pulls?state=open&per_page=100")
        result: list[str] = []
        if isinstance(prs, list):
            for item in prs:
                if isinstance(item, dict) and isinstance(item.get("head"), dict):
                    result.append(str(item["head"]["ref"]))
        return result

    def comment_on_issue(self, repo: str, number: int, body: str) -> dict[str, Any]:
        """Post a comment on an issue or pull request."""
        endpoint = f"/repos/{repo}/issues/{number}/comments"
        return self._request("POST", endpoint, {"body": body})

    def post_or_update_pr_comment(
        self, repo: str, pr_number: int, body: str
    ) -> dict[str, Any]:
        """Post a new comment or update existing integrity gate comment on PR."""
        marked_body = (
            f"{INTEGRITY_COMMENT_MARKER}\n{body}"
            if INTEGRITY_COMMENT_MARKER not in body
            else body
        )

        endpoint = f"/repos/{repo}/issues/{pr_number}/comments"
        comments = self._request("GET", endpoint) or []

        existing_comment_id: int | None = None
        for c in comments:
            if isinstance(c, dict) and INTEGRITY_COMMENT_MARKER in c.get("body", ""):
                existing_comment_id = c.get("id")
                break

        if existing_comment_id is not None:
            patch_endpoint = f"/repos/{repo}/issues/comments/{existing_comment_id}"
            return self._request("PATCH", patch_endpoint, {"body": marked_body})
        else:
            return self._request("POST", endpoint, {"body": marked_body})

    def set_commit_status(
        self,
        repo: str,
        sha: str,
        state: str,
        description: str,
        context: str = "ticket-engine/integrity-gate",
    ) -> dict[str, Any]:
        """Set commit status on a specific commit SHA."""
        endpoint = f"/repos/{repo}/statuses/{sha}"
        payload = {
            "state": state,
            "description": description[:140],
            "context": context,
        }
        return self._request("POST", endpoint, payload)

    def get_file_contents(
        self, repo: str, path: str, ref: str | None = None
    ) -> dict[str, Any]:
        """Fetch content and SHA of a file in the repository."""
        endpoint = f"/repos/{repo}/contents/{path.lstrip('/')}"
        if ref:
            endpoint += f"?ref={ref}"
        data = self._request("GET", endpoint)
        if isinstance(data, dict):
            raw_content = data.get("content", "")
            encoding = data.get("encoding", "")
            if encoding == "base64" and raw_content:
                # Remove newlines before decoding
                clean_b64 = raw_content.replace("\n", "").replace("\r", "")
                decoded = base64.b64decode(clean_b64).decode("utf-8")
            else:
                decoded = raw_content
            return {
                "content": decoded,
                "sha": data.get("sha", ""),
            }
        return {"content": "", "sha": ""}

    def commit_file_change(
        self,
        repo: str,
        path: str,
        content: str,
        message: str,
        branch: str,
        sha: str | None = None,
    ) -> dict[str, Any]:
        """Commit an updated or new file to a branch via Contents API."""
        endpoint = f"/repos/{repo}/contents/{path.lstrip('/')}"
        encoded_content = base64.b64encode(content.encode("utf-8")).decode("ascii")
        payload: dict[str, Any] = {
            "message": message,
            "content": encoded_content,
            "branch": branch,
        }
        if sha:
            payload["sha"] = sha
        return self._request("PUT", endpoint, payload)

    def convert_pr_to_draft(self, repo: str, pr_number: int) -> dict[str, Any]:
        """Convert an existing pull request to a draft PR."""
        endpoint = f"/repos/{repo}/pulls/{pr_number}"
        return self._request("PATCH", endpoint, {"draft": True})

    def close_pull(self, repo: str, number: int) -> dict[str, Any]:
        """Close a pull request via `PATCH` with `state: closed`."""
        endpoint = f"/repos/{repo}/pulls/{number}"
        return self._request("PATCH", endpoint, {"state": "closed"})

    def merge_pull_request(
        self, repo: str, pr_number: int, merge_method: str = "merge"
    ) -> dict[str, Any] | None:
        """Merge a pull request. Returns None (logged, not raised) if GitHub
        refuses the merge, e.g. required checks not all reported yet, or a
        conflict. Callers should treat that as "leave it for a human", not a
        crash: the PR is simply left for a manual merge."""
        endpoint = f"/repos/{repo}/pulls/{pr_number}/merge"
        try:
            return self._request("PUT", endpoint, {"merge_method": merge_method})
        except urllib.error.HTTPError as exc:
            logger.warning(
                "Could not auto-merge PR #%s on %s (%s): %s",
                pr_number, repo, exc.code, exc.reason,
            )
            return None

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any] | None:
        """Run a GraphQL call. Returns `data`, or None when GitHub reports errors."""
        res = self._request("POST", "/graphql", {"query": query, "variables": variables})
        if not isinstance(res, dict):
            return None
        if res.get("errors"):
            messages = "; ".join(str(e.get("message", e)) for e in res["errors"])
            logger.warning("GitHub GraphQL refused: %s", messages)
            return None
        data = res.get("data")
        return data if isinstance(data, dict) else None

    def _pull_request_node_id(self, repo: str, pr_number: int) -> str:
        pr = self._request("GET", f"/repos/{repo}/pulls/{pr_number}")
        node_id = pr.get("node_id") if isinstance(pr, dict) else None
        if not node_id:
            msg = f"PR #{pr_number} on {repo} has no node_id"
            raise ValueError(msg)
        return str(node_id)

    def enable_auto_merge(
        self, repo: str, pr_number: int, merge_method: str = "merge"
    ) -> bool:
        """Queue a PR to merge automatically once all required checks pass.

        Returns False (logged) when GitHub refuses, e.g. auto-merge is not allowed on
        the repo, or the PR is already mergeable right now ("clean status").
        """
        method = _GRAPHQL_MERGE_METHODS.get(merge_method.strip().lower())
        if method is None:
            msg = f"Unknown merge_method {merge_method!r}; expected merge, squash or rebase"
            raise ValueError(msg)
        node_id = self._pull_request_node_id(repo, pr_number)
        data = self._graphql(
            "mutation($id: ID!, $method: PullRequestMergeMethod!) {"
            " enablePullRequestAutoMerge(input: {pullRequestId: $id, mergeMethod: $method})"
            " { pullRequest { number } } }",
            {"id": node_id, "method": method},
        )
        if data is None:
            logger.warning("Could not enable auto-merge on PR #%s (%s)", pr_number, repo)
            return False
        logger.info("Auto-merge enabled on PR #%s (%s)", pr_number, repo)
        return True

    def disable_auto_merge(self, repo: str, pr_number: int) -> bool:
        """Cancel a queued auto-merge. Returns False if none was queued (not an error)."""
        node_id = self._pull_request_node_id(repo, pr_number)
        data = self._graphql(
            "mutation($id: ID!) {"
            " disablePullRequestAutoMerge(input: {pullRequestId: $id})"
            " { pullRequest { number } } }",
            {"id": node_id},
        )
        return data is not None

    def add_issue_labels(
        self, repo: str, issue_number: int, labels: list[str]
    ) -> list[str]:
        """Add labels to an issue or pull request."""
        endpoint = f"/repos/{repo}/issues/{issue_number}/labels"
        res = self._request("POST", endpoint, {"labels": labels})
        if isinstance(res, list):
            return [str(item.get("name", "")) for item in res if isinstance(item, dict)]
        return labels

    def remove_issue_label(self, repo: str, issue_number: int, label: str) -> bool:
        """Remove one label from an issue or PR. False when it was not there (404)."""
        endpoint = f"/repos/{repo}/issues/{issue_number}/labels/{urllib.parse.quote(label, safe='')}"
        try:
            self._request("DELETE", endpoint, expected_codes=(404,))
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise

    def delete_branch(self, repo: str, branch: str) -> bool:
        """Delete a branch/ref via Git refs API."""
        if branch.startswith("refs/"):
            ref_path = branch.removeprefix("refs/")
        elif branch.startswith(("heads/", "claim/")):
            ref_path = branch if branch.startswith("heads/") else f"heads/{branch}"
        else:
            ref_path = f"heads/{branch}"

        endpoint = f"/repos/{repo}/git/refs/{ref_path}"
        try:
            self._request("DELETE", endpoint, expected_codes=(404,))
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise

    def set_repo_variable(self, repo: str, name: str, value: str) -> bool:
        """Set or update an Actions repository variable."""
        patch_endpoint = f"/repos/{repo}/actions/variables/{name}"
        try:
            self._request(
                "PATCH",
                patch_endpoint,
                {"name": name, "value": value},
                expected_codes=(404,),
            )
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                post_endpoint = f"/repos/{repo}/actions/variables"
                self._request("POST", post_endpoint, {"name": name, "value": value})
                return True
            raise

    def list_issues(
        self,
        repo: str,
        state: str = "open",
        labels: str | list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """List issues for a repository, optionally filtered by state and labels."""
        endpoint = f"/repos/{repo}/issues?state={state}"
        if labels:
            if isinstance(labels, (list, tuple)):
                label_str = ",".join(labels)
            else:
                label_str = str(labels)
            endpoint += f"&labels={urllib.parse.quote(label_str, safe=',')}"
        try:
            res = self._request("GET", endpoint, expected_codes=(404,))
            return res if isinstance(res, list) else []
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return []
            raise

    def create_issue(
        self, repo: str, title: str, body: str, labels: list[str]
    ) -> int:
        """Create an issue via REST `POST /repos/{repo}/issues`.

        Returns the created issue's number. Ticket 26: this is how an
        escalation issue is opened in a ticket's target repo (§Escalation
        issues); the title and body always come from
        `box_status.render_escalation_issue`, never from free text.
        """
        endpoint = f"/repos/{repo}/issues"
        payload = {"title": title, "body": body, "labels": labels}
        res = self._request("POST", endpoint, payload)
        if isinstance(res, dict) and "number" in res:
            return int(res["number"])
        msg = f"create_issue on {repo} returned no issue number: {res!r}"
        raise ValueError(msg)

    def find_open_issue(self, repo: str, label: str, title: str) -> int | None:
        """The number of the open issue carrying `label` whose title exactly
        matches `title`, or `None`. Used to keep at most one escalation issue
        open per ticket (ticket 26)."""
        for item in self.list_issues(repo, state="open", labels=label):
            if isinstance(item, dict) and item.get("title") == title:
                return int(item["number"])
        return None

    def close_issue(self, repo: str, number: int) -> dict[str, Any]:
        """Close an issue via `PATCH` with `state: closed`."""
        endpoint = f"/repos/{repo}/issues/{number}"
        return self._request("PATCH", endpoint, {"state": "closed"})

    def update_issue_body(self, repo: str, number: int, body: str) -> dict[str, Any]:
        """Rewrite an issue's body via `PATCH`.

        Ticket 31 (§Box status issue and alerts): the box rewrites the pinned
        box status issue's body every `status_interval_minutes`, always from
        `box_status.render_box_status`.
        """
        endpoint = f"/repos/{repo}/issues/{number}"
        return self._request("PATCH", endpoint, {"body": body})

    def _issue_node_id(self, repo: str, number: int) -> str:
        issue = self._request("GET", f"/repos/{repo}/issues/{number}")
        node_id = issue.get("node_id") if isinstance(issue, dict) else None
        if not node_id:
            msg = f"Issue #{number} on {repo} has no node_id"
            raise ValueError(msg)
        return str(node_id)

    def lock_issue(self, repo: str, number: int) -> bool:
        """Lock an issue so only collaborators can comment (`PUT .../lock`).

        Ticket 31: the box status issue is locked once created, so nobody
        else can post into the box's public heartbeat (spec user story 64).
        """
        endpoint = f"/repos/{repo}/issues/{number}/lock"
        try:
            self._request("PUT", endpoint, {"lock_reason": "resolved"})
            return True
        except urllib.error.HTTPError as exc:
            logger.warning("Could not lock issue #%s on %s: %s", number, repo, exc)
            return False

    def pin_issue(self, repo: str, number: int) -> bool:
        """Pin an issue via the GraphQL `pinIssue` mutation.

        Ticket 31: the box status issue is pinned once created, for at-a-glance
        visibility (spec user story 34).
        """
        node_id = self._issue_node_id(repo, number)
        data = self._graphql(
            "mutation($id: ID!) { pinIssue(input: {issueId: $id}) { issue { id } } }",
            {"id": node_id},
        )
        if data is None:
            logger.warning("Could not pin issue #%s on %s", number, repo)
            return False
        return True

    def list_open_issues(self, repo: str, label: str) -> list[dict[str, Any]]:
        """List open issues carrying `label`. Ticket 26: each dispatch run uses
        this to find escalation issues to close once their ticket is resolved."""
        return self.list_issues(repo, state="open", labels=label)

    def create_pull_request(
        self,
        repo: str,
        head: str,
        base: str,
        title: str,
        body: str,
        draft: bool = False,
    ) -> int:
        """Open a pull request via `POST /repos/{repo}/pulls`.

        Ticket 29 (spec §Local worker orchestration): the box opens its PR this
        way once the worktree's ticket file reads `Status: done`. Returns the
        created PR's number.
        """
        endpoint = f"/repos/{repo}/pulls"
        payload = {"title": title, "head": head, "base": base, "body": body, "draft": draft}
        res = self._request("POST", endpoint, payload)
        if isinstance(res, dict) and "number" in res:
            return int(res["number"])
        msg = f"create_pull_request on {repo} returned no PR number: {res!r}"
        raise ValueError(msg)

    def list_check_runs(self, repo: str, ref: str) -> list[tuple[str, str]]:
        """List `(name, conclusion)` pairs for every check run on `ref`.

        Ticket 30 AC1: the box reads this before deciding which failing checks
        to name in its CI-fix prompt. `ref` may be a branch name, tag, or SHA;
        GitHub's `commits/{ref}/check-runs` endpoint accepts any of them.
        """
        endpoint = f"/repos/{repo}/commits/{ref}/check-runs"
        data = self._request("GET", endpoint)
        if not isinstance(data, dict):
            return []
        runs = data.get("check_runs")
        if not isinstance(runs, list):
            return []
        return [
            (str(item.get("name", "")), str(item.get("conclusion", "")))
            for item in runs
            if isinstance(item, dict)
        ]

    def list_failed_check_runs(self, repo: str, ref: str) -> list[tuple[str, int]]:
        """`(name, id)` for each check run on `ref` whose conclusion is `failure`.

        Ticket 71: same endpoint as `list_check_runs`. A GitHub Actions check run's
        id is its job id, which `get_job_log_tail` takes.
        """
        endpoint = f"/repos/{repo}/commits/{ref}/check-runs"
        data = self._request("GET", endpoint)
        if not isinstance(data, dict):
            return []
        runs = data.get("check_runs")
        if not isinstance(runs, list):
            return []
        return [
            (str(item.get("name", "")), int(item["id"]))
            for item in runs
            if isinstance(item, dict)
            and item.get("conclusion") == "failure"
            and "id" in item
        ]

    def get_job_log_tail(self, repo: str, job_id: int, max_chars: int = 4000) -> str:
        """The last `max_chars` characters of a job's plain-text log, or `""`.

        Ticket 71: `GET /repos/{repo}/actions/jobs/{job_id}/logs` answers with a
        redirect to a plain-text log, which `urllib` follows. Any HTTP or network
        error returns `""` (logged by status only, never the body: ADR 0002), so a
        missing log degrades the fix prompt rather than stopping the fix run.
        """
        url = f"{self.base_url}/repos/{repo}/actions/jobs/{job_id}/logs"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "ticket-engine",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            logger.warning("Job log for %s job %s unavailable: HTTP %s", repo, job_id, exc.code)
            return ""
        except (urllib.error.URLError, OSError) as exc:
            logger.warning(
                "Job log for %s job %s unavailable: %s", repo, job_id, type(exc).__name__
            )
            return ""
        return text[-max_chars:] if max_chars > 0 else ""

    def find_open_pr(self, repo: str, head_branch: str) -> int | None:
        """The number of the open PR for `head_branch`, or `None`.

        Ticket 29: lets the box avoid opening a second PR for a ticket branch
        it (or a prior run) already opened one for.
        """
        owner = repo.split("/", 1)[0]
        endpoint = f"/repos/{repo}/pulls?state=open&head={urllib.parse.quote(owner)}:{urllib.parse.quote(head_branch)}"
        try:
            res = self._request("GET", endpoint, expected_codes=(404,))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        if isinstance(res, list):
            for item in res:
                if isinstance(item, dict) and "number" in item:
                    return int(item["number"])
        return None


