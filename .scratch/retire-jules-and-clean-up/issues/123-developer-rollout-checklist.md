# 123: Developer rollout: callers, settings, secrets, `v1`, the first prune, and the docs only the developer edits

**Status:** ready-for-developer

**Runner:** windows

**Auto-merge:** no

**Blocked by:** 112, 113, 117, 118, 119, 120, 121, 122

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015; ADR 0016

**An agent must not claim this ticket.** It needs the developer's `gh` login, merges in
four repos, the box, and the developer's own files.

## What to build

Everything in this effort that lives outside the engine's code.

## Acceptance criteria

- [ ] **`v1` moved.** Move the `v1` tag to the engine's `master` after tickets 106–122 merge, so target repos' workflows run the new code. (by hand)
- [ ] **Old dispatch wiring gone.** Delete `.github/workflows/dispatch.yml` and the `JULES_API_KEY` repository secret in Slackbot and TDS-T8 (and the secret in the engine repo). Remove `jules_enabled`, `jules_limit`, `jules_reserve` and `stale_claim_hours` from each repo's `.ticket-engine.toml`; `dispatch --dry-run` on each clone prints no `is retired` line. (by hand)
- [ ] **Cleanup callers added.** Add the caller YAML from ticket 118 as `.github/workflows/cleanup.yml` to Slackbot, TDS-T8 and RBL. After the next merge in each, its Actions run shows the `cleanup` job green. (by hand)
- [ ] **Head branches auto-delete.** `gh api -X PATCH repos/<owner>/<repo> -F delete_branch_on_merge=true` for ticket-engine, Slackbot and TDS-T8 (RBL already has it). (by hand)
- [ ] **First prune of the developer's clones.** In each clone (ticket-engine, Slackbot, TDS-T8, RBL): `engine-prune`, read the dry run, then `engine-prune --apply`. Anything kept as `orphan claim` is checked and, if dead, removed with `engine-prune --release <effort>/<NN>`. (by hand)
- [ ] **The box runs it.** After the box updates itself, its log shows a `pruning` step per listed repo and the status issue shows the two new `Needs you` / `Paused by the circuit breaker` lines. (by hand)
- [ ] **Docs only the developer edits.** Reword the Jules passages in the engine's `AGENTS.md` (§1 Quick facts, §2 "starts Jules sessions" and the dispatch workflow, §3's `jules.py` rows, §7 Known traps' Jules bullets, §9). Install the updated parallel ticket skill: its "the box releases it after 12 hours" line is false now (nothing releases a claim on its own; `engine-prune --release` does). (by hand)


## Comments
