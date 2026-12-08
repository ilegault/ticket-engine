# Adding a repo to ticket-engine

How to wire a target repository to `ticket-engine` using `add-repo`. Follow
ADR 0009 and ADR 0010 for the reasoning; this doc is the runbook.

## Before you start

- **`gh` CLI logged in as the repo admin.** `add-repo` acts through your own
  `gh` login to read settings, apply labels/secrets/ruleset, and open PRs.
- **The secrets file.** By default `add-repo` reads `~/secrets.env` (override
  with `--secrets-file`). It must define `PIPELINE_TOKEN` (the fine-grained
  token used by target-repo workflows).

## Run it

From your engine checkout:

```
add-repo owner/name
```

Available flags:

- `--check`: Print the plan of what would change and exit without modifying
  anything.
- `--no-box`: Add the repo to `engine-repos.toml` with `box = false` so the
  box does not work it.
- `--secrets-file <path>`: Path to `secrets.env` (default `~/secrets.env`).
- `--engine-repo <owner/name>`: Engine repository identifier (default
  `ilegault/ticket-engine`).

`add-repo` is idempotent: if interrupted, re-running it picks up where it left
off. It verifies `PIPELINE_TOKEN` can reach the repo, applies repository
settings, labels, secrets, and workflow permissions, opens the adopt (or
upgrade) PR and the `engine-repos.toml` PR, waits for the adopt PR to merge,
creates the branch ruleset, and runs `dispatch --dry-run`.

## What is left for you

1. **Add the repo to `PIPELINE_TOKEN` and to the box's token.** Fine-grained
   token repository lists are manual clicks in GitHub settings; `add-repo`
   verifies `PIPELINE_TOKEN` reachability and reminds you to add the repo to
   the box's token.
2. **Merge the adopt PR** (or upgrade PR) in the target repo when `add-repo`
   prompts you while waiting.
3. **Merge the repo-list PR** in the engine repo (`engine-repos.toml`) to turn
   the repo on.

## On the box

Nothing needs to be done on the box itself. Each tick, the box reads
`engine-repos.toml` from GitHub, clones new `box = true` repos into
`projects_dir`, builds their virtual environment in `envs_dir`, and runs the
repo's `gate_commands` as a baseline.

- **Not ready:** If a repo fails token reachability, cloning, `.ticket-engine.toml`
  lookup, environment creation, or its baseline, the box marks it *not ready*
  (`clone_failed`, `no_token_access`, `no_engine_config`, `env_failed`,
  `baseline_red`), skips it, shows it on the box status issue's `Not ready:`
  line, and raises one `engine:box-alert` issue.
- **Pause the whole box:** Set the `BOX_PAUSED` repository variable on the
  engine repo.
- **Pause one repo:** Set `box = false` for that repo in `engine-repos.toml`
  (or pass `--no-box` when running `add-repo`).
