# Spec: retire Jules, and clean up after resolved tickets

**Status:** ready-for-agent
**Binding:** ADR 0015 (Jules is removed, the box is the only dispatcher), ADR 0016 (only a resolved ticket is cleaned up), ADR 0002, ADR 0005, ADR 0007
**Glossary:** **Resolved**, **Prune**, **Release**, **Orphan claim** (new); **Claim**, **Stale claim**, **Circuit breaker**, **Paused**, **Dispatcher**, **Worker** **Auto-reply** (reworded); **Overflow**, **Handoff**, **Waiting session** (removed)

## Problem Statement

The developer switched Jules off after a Jules PR merged a ticket as `done` with
nothing implemented. Turning it off silently killed the GitHub Action dispatcher:
it only runs live when a Jules key is present, and otherwise falls back to a dry
run that changes nothing. Four jobs that had nothing to do with Jules died with it:
deleting a done ticket's claim, closing a resolved ticket's escalation issue,
releasing stale claims, and the circuit breaker. The box never did any of them, and
the parallel ticket skill creates claims but never removes them.

So the repos fill up with fragments. The engine repo alone has more than twenty
`claim/*` branches for tickets that are long `done`, plus a leftover ticket branch;
the developer's clone has dozens of local ticket branches and prunable worktrees, and
the box's clones collect the same. A leftover claim also blocks a ticket from ever
being claimed again. Meanwhile the engine still carries a whole Jules subsystem
(adapter, sessions, overflow, handoff, auto-replies, quota lines, config keys, a
setup script in `add-repo`) that nothing uses.

The developer wants Jules gone completely and the fragments cleaned up, but never at
the cost of an escalated ticket's record: its branch, draft PR and escalation issue
are where the agents' attempts and the developer's investigation live, and they must
survive until the ticket is resolved.

## Solution

Jules comes out of the engine entirely, and the Action dispatcher is retired. The box
is the only dispatcher and takes over the two non-Jules jobs that still matter:
closing a resolved ticket's escalation issue, and the circuit breaker (now a pause
kept on the box and announced by a box alert that the developer closes from GitHub
Mobile to resume).

A ticket is **resolved** when it is `done` on the default branch and has no open PR.
Only a resolved ticket's claim, ticket branch, escalation issue, worktree and local
branch are ever cleaned up. Cleanup has three parts:

- a **cleanup workflow** in every repo that runs when a PR merges and prunes the
  repo's GitHub side (claims, leftover ticket branches, escalation issues);
- GitHub's **automatically delete head branches** setting, on in every repo;
- **`engine-prune`**, one command that prunes a clone's local side (worktrees, local
  ticket branches) and its GitHub side. It is a dry run unless given `--apply`. The
  box runs it on its own clones once a day; the developer runs it by hand on the
  developer's PC.

Nothing is released on its own. An unresolved ticket's claim goes only through the
developer's explicit **release** (`engine-prune --release <effort>/<NN>`), which also
closes the ticket's open PR and escalation issue with a comment and deletes its
ticket branch, so the ticket can be claimed again. Stale claims are shown on the box
status issue as needing the developer, never released. An orphan claim (its ticket no
longer exists on the default branch) is listed, never deleted.

## User Stories

1. As the developer, I want Jules removed from the engine completely, so that no code path, config key, secret or report line refers to a worker I no longer use.
2. As the developer, I want the GitHub Action dispatcher retired, so that nothing silently does nothing every hour.
3. As the developer, I want `dispatch --dry-run` to keep working exactly as it does, so that the planner can still check tickets before handing them off.
4. As the developer, I want a repo config that still sets a retired Jules key to show up as a ticket problem naming that key, so that I notice and remove it instead of the engine crashing or silently ignoring it.
5. As the developer, I want done tickets that carry `Claimed-by: jules` to stay valid, so that history does not turn into ticket problems.
6. As the developer, I want the engine never to write `Claimed-by: jules` again, so that only real workers are recorded.
7. As the developer, I want the morning report to drop its Jules quota line, so that it reports only what exists.
8. As the developer, I want `add-repo` to stop asking for a Jules secret, stop printing a Jules setup script and drop `--no-jules`, so that onboarding a repo involves no Jules step.
9. As the developer, I want bootstrap to stop writing the dispatch caller workflow and to stop requiring `JULES_API_KEY`, so that a newly adopted repo carries no dead wiring.
10. As the developer, I want the worker skill to lose its Jules section, so that a worker's prompt describes only the workers that exist.
11. As the developer, I want the box to close a ticket's escalation issue once the ticket is resolved, so that open escalation issues mean something.
12. As the developer, I want the box to pause a repo after two escalations in 24 hours, so that a run of failures overnight stops instead of burning through the frontier.
13. As the developer, I want that pause announced as a box alert naming the repo, so that I hear about it on GitHub Mobile.
14. As the developer, I want closing that box alert to resume the repo, so that I can resume from my phone without a token or a settings page.
15. As the developer, I want the box not to re-pause on the same escalations right after I resume, so that resuming actually resumes.
16. As the developer, I want the box's GitHub token to stay as narrow as it is, so that the circuit breaker does not widen what a compromised box could do.
17. As the developer, I want a ticket counted as resolved only when it is `done` on the default branch and has no open PR, so that cleanup has one rule I can reason about.
18. As the developer, I want a `blocked` ticket never treated as resolved, however old it is, so that an escalation's branch, draft PR and issue survive until I deal with it.
19. As the developer, I want a resolved ticket's claim deleted automatically when its PR merges, so that claims do not pile up.
20. As the developer, I want the merge-time cleanup to run in the engine repo and in every target repo, including RBL, so that hand-worked repos are cleaned too.
21. As the developer, I want the merge-time cleanup to also sweep any older resolved tickets' leftovers, so that a missed run is caught up by the next merge.
22. As the developer, I want a resolved ticket's leftover ticket branch (for example from a PR closed without merging) deleted, so that the remote holds only live work.
23. As the developer, I want a resolved ticket's open escalation issue closed by the cleanup workflow too, so that it closes even when the box is off.
24. As the developer, I want GitHub's "automatically delete head branches" setting on in every repo, so that a merged PR's ticket branch disappears immediately.
25. As the developer, I want `add-repo` to turn that setting on, and `add-repo --check` to warn when it or the cleanup workflow is missing, so that future repos are set up right.
26. As the developer, I want one `engine-prune` command that shows me what it would delete and why, so that I can trust it before letting it act.
27. As the developer, I want `engine-prune` to delete nothing unless I pass `--apply`, so that a careless run is harmless.
28. As the developer, I want `engine-prune` to remove a resolved ticket's worktree and local ticket branch, so that my clones stop collecting dead branches.
29. As the developer, I want `engine-prune` never to remove a worktree with uncommitted changes or unpushed commits, so that no work is ever lost.
30. As the developer, I want `engine-prune` to list everything it will not touch with the reason, so that I can see what still needs me.
31. As the developer, I want an orphan claim listed in every dry run and never deleted automatically, so that a renumbered or deleted ticket's history is not thrown away by accident.
32. As the developer, I want `engine-prune` to use my own GitHub login on my PC, so that I do not have to create another token.
33. As the developer, I want the box to run `engine-prune --apply` on its own clones once a day, so that the box's disk and the remotes stay clean without me.
34. As the developer, I want the box's daily prune summary in its local log, never in a public issue, so that nothing raw reaches the public repo.
35. As the developer, I want `engine-prune --release <effort>/<NN>` to release one unresolved ticket on purpose, so that I can re-plan or supersede an escalated ticket.
36. As the developer, I want a release to show a dry run first, so that I see exactly which claim, branch, PR and issue it will touch.
37. As the developer, I want a release to close the ticket's open PR and escalation issue with a comment saying it was released, so that the trail explains itself.
38. As the developer, I want a release to delete the ticket branch as well as the claim, so that the ticket can be claimed again by the box or a hand session.
39. As the developer, I want a release to refuse a ticket that is already resolved, and say to use a plain prune instead, so that the two commands never overlap.
40. As the developer, I want stale claims (no new commit on the ticket branch for 8 hours, not being resumed by the box) listed on the box status issue as needing me, so that a dead hand session is visible.
41. As the developer, I want no claim ever released automatically for being stale, so that the box never takes over or discards another session's work.
42. As the developer, I want the box to keep resuming its own claims as it does now, so that a quota pause or reboot still recovers on its own.
43. As the developer, I want the glossary to define resolved, prune, release and orphan claim, and to stop describing Jules, so that agents use the words the code uses.
44. As the developer, I want one checklist ticket for the steps only I can do (callers in Slackbot, TDS-T8 and RBL, the setting on each repo, deleting old dispatch callers and the Jules secret, moving `v1`, the first prune of my clones), so that the rollout is not scattered.
45. As the developer, I want ticket 66 to stop promising a Jules script, so that it can land as written.
46. As a worker, I want a ticket that deletes Jules tests to list every one on its `Deletes tests:` line, so that the integrity gate lets the PR land.

## Implementation Decisions

**Resolved (one definition).**
- A ticket is resolved when the parser reads it as `done` on the default branch and no open PR's head branch belongs to it. A PR belongs to ticket `<effort>/<NN>` when its head branch is `claim/<effort>/<NN>` or starts with `ticket/<effort>-<NN>-`.
- The rule lives in exactly one pure function in a new prune core module, and every caller (the prune command, the cleanup workflow, the box) uses it. No second copy.

**Prune core (new, pure).**
- Input: a snapshot record: the tickets parsed from the default branch, the repo's claim branch names, its ticket branch names, its open PRs' head branches, its open escalation issues (number and title), and, for a local clone, its worktrees (path, branch, whether clean, whether every commit is pushed) and local ticket branches (name, whether every commit is on the remote).
- Output: a plan: actions (delete remote branch, close escalation issue with a comment, remove worktree, delete local branch) and a "kept" list, each kept item with a fixed reason (`blocked`, `not done`, `open PR`, `orphan claim`, `uncommitted changes`, `unpushed commits`).
- Escalation issues are matched to tickets only through the existing escalation-issue title parser in the box status module; an issue whose title does not parse is left alone and listed.
- A release is a second pure function in the same module: input the same snapshot plus one `<effort>/<NN>`; output delete the claim, delete the ticket branch(es), close the ticket's open PR with a comment, close its escalation issue with a comment. A release of a resolved ticket returns no actions and the reason "already resolved; run engine-prune".
- The dry-run text is a pure renderer over the plan: one line per action, one line per kept item with its reason, grouped remote/local.

**`engine-prune` (new console script, adapter).**
- `engine-prune [<clone path>] [--apply] [--remote-only] [--release <effort>/<NN>]`. Default path is the current folder. Without `--apply` it prints the dry run and changes nothing.
- Reads tickets from the clone's `origin/<default>` after `git fetch --prune`, never from the checked-out branch.
- GitHub access: `--token`, else `GITHUB_TOKEN`, else `PIPELINE_TOKEN`, else the output of `gh auth token`. Missing all four is an error that names them, never a silent local-only run.
- Uses the existing GitHub client; adds only the client methods it needs (list open PRs with head refs, close a PR with a comment, comment on and close an issue) beside the existing ones, faked in tests like the others.
- `--remote-only` skips worktrees and local branches (used by the cleanup workflow).
- Every action's failure is logged with its target and reported in the summary; one failure does not stop the others; the exit code is non-zero if any action failed.
- Local removal never uses `--force` on a worktree; a worktree that is not clean and fully pushed is kept.

**Cleanup workflow.**
- A reusable workflow in the engine, triggered by a caller in each repo on `pull_request` `closed` when the PR was merged. It checks out the default branch, installs the engine (from the checkout in the engine repo, from `v1` elsewhere, as the existing reusable workflows do), and runs `engine-prune --remote-only --apply` with the repo's own `GITHUB_TOKEN` (`contents: write`, `issues: write`, `pull-requests: read`). It prunes the whole repo, not only the merged ticket, so a missed run is caught up.
- Bootstrap adopt writes the caller; `add-repo` adopts it, turns on `delete_branch_on_merge`, and `add-repo --check` warns when either is missing.

**Box.**
- A new box step, chosen at most once per 24 hours per repo (time kept in a box-local file in the logs folder, like the existing ledgers), runs the prune plan with apply on that repo's clone and its GitHub side. Its summary goes only to the box's local log.
- The box closes a resolved ticket's escalation issue through the same prune plan; there is no separate rule.
- Circuit breaker: the box counts escalation issues opened in a repo within the configured window (the existing `circuit_breaker_escalations_limit` / `circuit_breaker_window_hours`), counting only issues opened after the repo's last resume. At the limit it records a local pause for that repo (box-local file) and raises a box alert of a new kind naming the repo. A paused repo gets no new claims; in-flight work finishes. When the developer closes that alert issue, the box clears the pause and records the resume time. The rule is pure (box core over a snapshot); the box loop only reads issues and files.
- Stale claims: the box status issue gains a fixed-template "needs you" list of claims in listed repos that are not `Claimed-by: box`, are not resolved, and whose ticket branch has had no new commit for `box_stale_claim_hours` (default 8). Ticket ids and times only (ADR 0007). Nothing is released.
- The box keeps resuming its own claims unchanged.

**Jules removal.**
- Removed: the Jules adapter; the live dispatcher and its run path in the `dispatch` command (the command keeps only the dry run); Jules waiting-session handling, overflow, handoff and Jules-only dispatch core actions; the Jules section of the worker skill and Jules wording in the prompt; the Jules quota line in the morning report and the morning-report script's Jules read; `add-repo`'s `--no-jules`, Jules script step and `jules_enabled` upgrade; bootstrap's dispatch caller, `JULES_API_KEY` requirement and Jules template wording; the engine's own dispatch workflow; the morning-report workflow's Jules secret.
- Config: `jules_reserve`, `jules_limit`, `jules_enabled` and `stale_claim_hours` are retired. `max_auto_replies` and `AUTO_REPLY_TEXT` stay: the box answers its own waiting agy runs with them (ADR 0004 rules 2 and 6). Loading a config that sets one never fails; the dry run reports each as a ticket problem naming the key and saying it is retired. `box_stale_claim_hours` stays.
- Parser: `Claimed-by: jules` is still read without a finding. Writing a claim requires an explicit worker value; nothing passes `jules`.
- What stays in the dispatch core: the frontier, ticket lint wiring, and whatever the dry run, the box, the morning report and the circuit breaker rule use.
- The engine's `AGENTS.md` mentions Jules throughout. It is the developer's file: the checklist ticket lists the passages, and the developer edits them.

**Rollout (developer).** One `ready-for-developer` leaf: add the cleanup caller to Slackbot, TDS-T8 and RBL; turn on "automatically delete head branches" on the engine, Slackbot and TDS-T8; delete the dispatch callers and `JULES_API_KEY` secrets; move `v1`; run `engine-prune` (dry run, then `--apply`) on the developer's clones; update `AGENTS.md`; install the updated parallel ticket skill (its "the box releases it after 12 hours" line is now false).

## Testing Decisions

- Good tests here assert what the engine does in the world: which branches and issues it deletes or closes, what it keeps and the reason it prints, the next step the box chooses, the text on the box status issue and alerts, the files bootstrap writes, the plan `add-repo` prints. Never how a function is structured.
- **Prune core** (pure; prior art: the existing `release_done_claims` tests and the dispatch core tests): resolved ticket → its claim, leftover ticket branch and escalation issue go; `blocked` ticket → everything kept with reason `blocked`; `done` with an open PR → kept with `open PR`; orphan claim → kept with `orphan claim`; dirty or unpushed worktree → kept with its reason; release of an unresolved ticket → the four actions; release of a resolved ticket → none, with the "already resolved" reason. Tickets are built through the real parser.
- **`engine-prune` command** (fake git runner and fake GitHub client; prior art: the existing local worker tests with fake git, and the add-repo tests' recording fake `gh`): nothing is deleted without `--apply`; with `--apply` exactly the planned calls are made; a failing call is reported and the others still run; the token falls back in the stated order.
- **Box core** (pure, `BoxWorld` snapshots; prior art: the existing box core tests): the prune step is chosen once per 24 hours per repo; the circuit breaker pauses at the limit, ignores escalations from before the last resume, and a paused repo gets no claim; closing the alert resumes.
- **Box status issue and alerts** (prior art: the existing box status render/parse tests): the stale-claims list renders and round-trips; the new alert kind renders a fixed-template title naming the repo; no raw text reaches either.
- **Dry run** (prior art: the existing dispatch dry-run CLI tests): a config with a retired Jules key prints a ticket problem naming it.
- **Bootstrap and add-repo** (prior art: the existing bootstrap adopt tests, run twice on fixture copies, and the add-repo tests): adopt writes the cleanup caller and no dispatch caller; no `JULES_API_KEY` is required; `add-repo` plans the setting change and no Jules step; `--check` warns about each missing piece.
- **Workflow files** (prior art: the tests that read workflow files): the cleanup workflow runs only on a merged PR, has the stated permissions and runs `engine-prune --remote-only --apply`.
- Removing Jules deletes tests that exercise only Jules behaviour. Each deleting ticket lists every one on its `Deletes tests:` line; any test that also guards non-Jules behaviour is rewritten in place under its own name instead.
- No test calls the live GitHub API, spawns a real `agy`, or reads the real clock.

## Out of Scope

- Any automatic release of a claim, stale or not, and any box takeover of another session's claim.
- Deleting branches or issues of unresolved tickets other than through an explicit release.
- The escalation skill for Opus sessions: a Claude-only skill the developer installs, proposed separately; it calls `engine-prune --release`.
- Onboarding RBL to the box or `add-repo` (deferred); RBL gets only the cleanup caller, by hand.
- Changing how the box claims, implements, checkpoints or fixes CI.
- Editing `AGENTS.md` (the developer's file) and the parallel ticket skill (installed by the developer).
- The lean-context effort's changes (on its own tickets branch) and the integrity-gate hardening handoff.

## Further Notes

- Ticket numbers continue from 106: the unmerged `tickets/lean-context` branch already uses 92–105.
- The lean-context set also edits tickets 66 and 84 and the `ACTIVE-PLAN` block; whichever tickets PR merges second may need a trivial conflict resolution there.
- "Merged" is not "live" in target repos until the developer moves `v1` (the cleanup caller in a target repo installs the engine from `v1`).
