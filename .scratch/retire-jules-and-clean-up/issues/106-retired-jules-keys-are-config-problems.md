# 106: Retired Jules keys in `.ticket-engine.toml` are config problems in the dry run

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** None (can start immediately)

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015 rule 1; ADR 0005

**Read first:** `src/ticket_engine/config.py` (`RepoConfig`, `load_repo_config`); `src/ticket_engine/cli.py` (`run_dispatch_dry_run`, the `source_paths` "Config problems" block is the shape to copy); `tests/test_cli.py` (`test_dispatch_dry_run_lists_source_paths_that_do_not_exist` is the test to copy).

## What to build

Jules is removed (ADR 0015). A repo config that still sets one of its keys must be
reported, never crash the engine and never be silently ignored.

- In `src/ticket_engine/config.py`, add the module constant
  `RETIRED_CONFIG_KEYS = ("jules_enabled", "jules_limit", "jules_reserve", "stale_claim_hours")`
  and a `RepoConfig` field `retired_keys: tuple[str, ...] = ()`.
- `load_repo_config` sets `retired_keys` to the retired keys present at the top level of
  the table it loaded, in the order of `RETIRED_CONFIG_KEYS`. It keeps reading their
  values exactly as today (tickets 108 and 111 remove those fields and their writers).
- In `src/ticket_engine/cli.py` `run_dispatch_dry_run`, after the existing
  `source_paths` config-problem block, when `config.retired_keys` is not empty print
  `\nConfig problems (remove these keys from .ticket-engine.toml):` and then one line per
  key: `  - <key> is retired: Jules is removed (ADR 0015)`. The return value stays 0.

Tests use real temporary folders and real config files. Nothing is faked.

## Acceptance criteria

- [x] Test `test_load_repo_config_lists_retired_jules_keys_without_failing` in `tests/test_config.py`: a temporary `.ticket-engine.toml` with `daily_cap = 4`, `jules_enabled = false` and `stale_claim_hours = 6` loads; `retired_keys == ("jules_enabled", "stale_claim_hours")` and `daily_cap == 4`.
- [x] Test `test_load_repo_config_without_retired_keys_lists_none` in `tests/test_config.py`: a config with only `daily_cap = 4` gives `retired_keys == ()`.
- [x] Test `test_dry_run_names_each_retired_jules_key_as_a_config_problem` in `tests/test_cli.py`: a temporary repo whose config sets `jules_reserve` and `jules_limit`; the captured output contains the heading line and, in this order, `  - jules_limit is retired: Jules is removed (ADR 0015)` then `  - jules_reserve is retired: Jules is removed (ADR 0015)`; the return value is 0.
- [x] Test `test_dry_run_without_retired_keys_prints_no_retired_key_heading` in `tests/test_cli.py`: a config with no retired key prints no line containing `is retired`.
- [x] Existing tests still pass. (no test: CI's full suite)

## Out of scope

- Removing the `RepoConfig` fields themselves (ticket 108) or the bootstrap template lines that write them (ticket 111).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_config.py tests/test_cli.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

2026-12-02: Added `RETIRED_CONFIG_KEYS` and `RepoConfig.retired_keys` in `src/ticket_engine/config.py`, populated by `load_repo_config` in `RETIRED_CONFIG_KEYS` order while still reading existing field values. Updated `run_dispatch_dry_run` in `src/ticket_engine/cli.py` to print the retired-key config problems block when `config.retired_keys` is non-empty. Covered by `test_load_repo_config_lists_retired_jules_keys_without_failing`, `test_load_repo_config_without_retired_keys_lists_none` in `tests/test_config.py` and `test_dry_run_names_each_retired_jules_key_as_a_config_problem`, `test_dry_run_without_retired_keys_prints_no_retired_key_heading` in `tests/test_cli.py`.
