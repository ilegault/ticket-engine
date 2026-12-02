# CONTEXT.md — the vocabulary of ticket-engine

ticket-engine is the machinery that takes a planned ticket set in one of Isaac's
repos and gets it implemented by agents: overnight, in dependency order, merged
only when the tests pass honestly. These are the words it uses. If a term here
and the code disagree, **flag it; do not silently pick a side.** The decisions
behind these terms are in `docs/adr/`.

---

## Repos and roles

**Engine** — this repo, `ticket-engine`. Holds the shared machinery. Never holds
application code, tickets for other repos, or secrets.

**Target repo** — a repo the engine works on (Slackbot, TDS-T8, RBL, any future
one). It holds its own code, its own `AGENTS.md`, `CONTEXT.md`, ADRs and tickets.
It calls the engine; the engine never copies itself into it beyond a thin caller.

**Planner** — the Claude session (Cowork or Claude Code) that grills a design and
writes the spec and tickets. The planner never implements.

**Developer** — Isaac. The only one who approves a merge hold, resumes a paused
repo, or does a bench task.

---

## Tickets

**Ticket** — one markdown file at `.scratch/<effort>/issues/NN-<slug>.md` in a
target repo. The unit of work: one ticket, one branch, one pull request.

**Effort** — a directory under `.scratch/` holding one spec and its tickets.

**Status** — the ticket's `Status:` line. Exactly one of five words, read
mechanically, so no synonyms:

| Status | Meaning |
|---|---|
| `ready-for-agent` | may be claimed by a worker |
| `ready-for-developer` | needs the developer (bench work, a judgement call). A worker must never claim it. The only status from which a ticket may be marked `done` with no change outside `.scratch/` |
| `in-progress` | a worker is on it (only visible on the ticket branch; see *Claim*) |
| `blocked` | escalated; the reason is under the ticket's `## Comments` |
| `done` | merged |

`complete`, `completed` and `human-task` are **not** statuses. They are legacy
spellings and are migrated away.

**Blocked by** — the ticket's `Blocked by:` line. The tickets that must be `done`
before this one can start.

**Runner** — the ticket's `Runner:` line: `any` (default) or `windows`. A
`windows` ticket needs a Windows machine to verify honestly, so a Linux worker
never takes it.

**Auto-merge** — the ticket's `Auto-merge:` line: `yes` (default) or `no`. The
planner sets `no` on safety-critical tickets. A `no` ticket always ends in a
*merge hold*. Read from the *base copy*, so a worker cannot change it.

**Frontier** — the tickets that are `ready-for-agent` and whose every *Blocked
by* ticket is `done`. First by number wins. The frontier is computed from
`master`/`main`, never from a branch.

**Base copy** — a ticket as it stands on the default branch, which the developer
merged. The integrity gate takes everything a ticket asks for or allows from it:
`Auto-merge`, `Deletes tests`, the acceptance criteria, their named tests and their
tags. A worker's PR supplies only `Status:`, the ticks and `## Comments`, so a worker
cannot change what it is judged against (ADR 0005, ADR 0014).

---

## Workers and dispatch

**Worker** — anything that implements a ticket. Two kinds exist:
- **Hand session** — an agent the developer starts by hand on one ticket, with
  the parallel ticket skill. It claims like any worker but carries no
  `Claimed-by:` line.
- **Local worker** — the Antigravity CLI (`agy`) on one of the developer's
  machines, started by the engine's local command. It takes any ticket. See
  **Box**. May optionally fall back to a Claude Sonnet session (`claude -p`)
  on an agy quota error, when configured; still one ticket, one PR.

**Box** — the developer's Windows mini PC, running the local worker permanently.
The highest-priority worker: it takes any ticket, `windows` included (ADR 0006).
The model runs in Google's cloud; the box runs only `agy`, git and the tests.

**Box status issue** — one pinned, locked issue in the engine repo. The box
rewrites it every 30 minutes with its last check-in time, its current ticket and
step (implementing, pre-push gate red, fixing CI, waiting for quota), its last
finished ticket, today's starts per repo, any not-ready repos, the engine commit
it runs, whether it is paused and until when, any repo the circuit breaker has
paused, and the *stale claims* that need the developer. Times are in Central
time. Fixed-template text only (ADR 0007).

**Box silent** — the box status issue's check-in time is more than 12 hours
old. A scheduled check then @mentions the developer.

**Box launcher** — what the box's scheduled task runs. It starts the box worker,
and after an engine update that keeps the box from starting it rolls the engine
back to the last good commit and raises a box alert (ADR 0012).

**Box pause** — the `BOX_PAUSED` variable on the engine repo. When set, the
box finishes its current ticket, claims nothing new, and reports `Paused by
developer` (ADR 0010).

**Box alert** — a fixed-template issue in the engine repo about the box as a
whole, not one ticket: weekly cap reached, box silent, login expired, engine
update rolled back, a repo paused by the circuit breaker.

**Dispatcher** — the part of the engine that looks at a target repo, computes the
frontier, and starts a worker on it. The box is the only dispatcher (ADR 0015).
`dispatch --dry-run` computes the same frontier from a local clone and reports
ticket problems; it starts nothing.

**Claim** — a branch named `claim/<effort>/<NN>` in the target repo, created
through the GitHub API before any work starts. Creation fails if it already
exists, so two workers cannot claim one ticket. Deleted only when the ticket is
*resolved* (by *prune*) or *released*. The ticket file on a box claim carries
`Claimed-by: box`; a hand session's claim carries no `Claimed-by:` line. Older done
tickets may read `Claimed-by: jules`, which stays valid but is never written again.

**Stale claim** — an unresolved claim the box is not resuming whose ticket
branch has had no new commit for 8 hours (`box_stale_claim_hours`). Shown on the
box status issue as needing the developer; never released automatically
(ADR 0016). A box that finds its own claim gone drops the ticket.

**Resolved** — a ticket that is `done` on the default branch and has no open PR.
Only a resolved ticket's claim, ticket branch, escalation issue, worktree and
local branch are ever cleaned up. A `blocked` ticket is never resolved, however
old (ADR 0016).

**Prune** — removing what resolved tickets left behind: claims, leftover ticket
branches, open escalation issues, worktrees and local ticket branches. Never
touches an unresolved ticket, an orphan claim, uncommitted changes or unpushed
commits. `engine-prune` does it, as a dry run unless told to apply; so do the
cleanup workflow on every merge and the box once a day.

**Release** — the developer's deliberate removal of an *unresolved* ticket's
attempt so it can be claimed again: its claim and ticket branch are deleted and
its open PR and escalation issue are closed with a comment. Only by
`engine-prune --release`, after a dry run. Nothing releases a claim on its own.

**Orphan claim** — a claim whose ticket is not on the default branch (renumbered,
moved or deleted). Listed by every prune; removed only by a release.

**Checkpoint** — `agy` commits at each acceptance-criterion boundary, and then
the local worker pushes that commit to the ticket branch, plus a progress note
of five lines or fewer under `## Comments`. What a resumed worker continues
from.

**Quota reserve** — the headroom the dispatcher keeps. Jules: never start a
session when fewer than 10 of the rolling-24-hour allowance remain. Local worker: no pre-flight reserve (agy exposes no quota reading); it pauses on a quota error and keeps its claim. That pause is reached only once an optional Claude Sonnet fallback, when configured, has also been tried and also reports quota.

**Daily cap** — the most tickets the dispatcher will start in one target repo in
24 hours. A blast-radius limit, not a quota limit. Configured per repo.

---

## Outcomes

**Fix prompt** — the prompt for a fix attempt. Unlike an implement run's prompt it
says the ticket is already the worker's and `done`, and it carries the failing
output, not just the names of the failing checks.

**Fix attempt** — one worker run sent back to a ticket's PR because CI is red,
counted whether or not the run pushes anything. Red CI is normal and is not an
escalation; running out of fix attempts is. The box owns the fix attempts on its
own PRs.

**Escalation** — the worker gives up: three fix attempts have failed, or the
tests cannot pass without muting or weakening them. The ticket goes `blocked`, the
PR goes to draft, and an **escalation brief** is written under `## Comments`: the
ticket, what each attempt tried, the exact failing output, and the one decision
needed, ready to paste into a stronger model. An **escalation issue** is also
opened in the ticket's target repo, labelled `escalation`, @mentioning the
developer. It is closed once the ticket is *resolved*, or when the ticket is
*released*. The developer is told
through GitHub, never by email.

**Gate** — the required CI check that runs the target repo's `gate_commands`,
every one of them, through the engine's shared workflow. The one list of the
repo's own checks: the same list runs as the *baseline* and the *pre-push gate*
(ADR 0011).

**Integrity gate** — the other required CI check, after the *gate*. It
decides whether a green PR may merge on its own. Its answer is a *verdict*.

**Verdict** — `pass` (auto-merge), `fail` (red check, the worker must fix), or
`hold` (green, but waits for the developer). Always with reasons.

**Deletes tests** — the ticket's optional `Deletes tests:` line: the test functions
the worker may delete, each as its pytest node ID (`<file>.py::<name>`, or
`<file>.py::<Class>::<name>` for a test method). `<file>.py::<name>` also matches a
test method when it is the only test in that file with that name. Read only from
the *base copy* (ADR 0005).

**Named test** — a `test_...` function named in an acceptance criterion of the
ticket's *base copy*. The integrity gate requires each to exist and to have failed
on the base code, unless its criterion says it rewrites an existing test (check 9,
ADR 0013, ADR 0014).

**Ticket lint** — the check that a `ready-for-agent` ticket can land through the
integrity gate as written, including that every criterion has a *named test* or
is tagged `(by hand)` / `(no test: <reason>)`. A ticket with findings is not started (ADR 0005).

**Merge hold** — a PR whose verdict is `hold`. Its gate check is green and it is
labelled `engine:hold`, but it is never auto-merged: the developer merges it by hand.
Tickets that depend on it wait; nothing is built on top of an unmerged PR.

**Hollow PR** — a PR that marks a ticket `done` but changes nothing outside
`.scratch/`. Its verdict is `fail`, so nobody can merge it, unless the ticket's
*base copy* is `ready-for-developer` (ADR 0014).

**New ticket file** — a ticket markdown file the PR adds that did not exist on
the base branch. Check 8 holds any PR that creates one, always, whatever every
other check says: the developer merges it by hand. A worker editing its own
existing ticket's `Status:` or `## Comments` is not affected.

**Auto-reply** — the engine's fixed answer to a worker run that stopped to ask
a question: nobody is watching, decide or escalate. The box sends it as a fresh
agy run, at most `max_auto_replies` times per ticket (default 2), then escalates
(ADR 0004 rules 2 and 6).

**Circuit breaker** — two escalations in one target repo within 24 hours pause
that repo on the box and raise a box alert naming it. Closing that alert resumes
the repo; escalations from before the resume do not count again (ADR 0015).

**Paused** — a target repo the box claims nothing new in: by the circuit
breaker, or by the developer through `TICKET_ENGINE_PAUSED`. Work already in
flight finishes.

**Morning report** — one issue in the engine repo, rewritten daily: what merged,
what escalated, what is held, what waits for a Windows worker, which repos are
paused, and quota standing.

---

## Setup

**Bootstrap** — the engine code that wires a repo to the engine. Two modes:
**new** (a fresh repo) and **adopt** (an existing repo; migrates legacy statuses
and ticket skills). Run through *Add-repo*, not by hand.

**Add-repo** — the `add-repo owner/name` command, run on the developer's PC
through his own `gh` login. Checks token access, applies the GitHub settings,
opens the adopt PR and the *repo list* PR, waits for the adopt merge, then
creates the ruleset. Idempotent; `--check` changes nothing; on an
already-adopted repo it upgrades `.ticket-engine.toml` (ADR 0009).

**Repo list** — `engine-repos.toml` in the engine repo: the one list of target
repos and the one on-switch. Each `[[repos]]` entry has `repo` and `box`
(default `true`). The morning report, the box and the dispatcher read it.

**Repo environment** — the box's own Python virtual environment for one target
repo, at `C:\Users\agent\envs\<name>`, built from the repo's
`python_version` and `install` keys and rebuilt when its dependency files
change (ADR 0010).

**Baseline** — the target repo's `gate_commands` run by the box on the default
branch before it claims any ticket there.

**Pre-push gate** — the target repo's `gate_commands` run by the box on a
ticket's worktree after each worker run and before anything is pushed. A red
pre-push gate sends the worker back with the failing output instead of pushing.

**Not ready** — a listed repo the box will not work: red baseline, failed
repo environment, or no `.ticket-engine.toml` on its default branch. Shown on
the box status issue.

**Secrets file** — `secrets.env` on the developer's machine, outside every repo.
The bootstrap reads it and writes each value into the target repo's GitHub
secrets. The required key is `PIPELINE_TOKEN`.

---

## What a worker reads

**Orientation** — what a *worker* reads before touching code: the *standing
rules*, the ticket, the ADRs the ticket names, the glossary entries for the
ticket's domain words, and the *routed docs* for the paths the ticket touches.
Not the whole repo's documentation.

**Standing rules** — the part of a repo's `AGENTS.md` loaded into every session.
Only rules where a single miss does real damage: muting or deleting a test,
breaking a hardware safety limit, committing to the default branch or leaking a
name or secret, breaking the layering rule. Everything else is a *routed doc*.

**Routed doc** — a document under `docs/agents/` that a worker reads only when
its ticket touches the area the doc covers. `AGENTS.md` names which paths route
to which doc.
