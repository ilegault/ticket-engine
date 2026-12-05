# 111: Bootstrap and `add-repo` have no Jules step

**Status:** done

**Runner:** any

**Auto-merge:** yes

**Blocked by:** 66, 84

**Deletes tests:** tests/test_add_repo.py::test_plan_jules_script_conditions, tests/test_add_repo.py::test_config_upgrade_no_jules, tests/test_bootstrap_github.py::test_jules_setup_script_contains_python_version, tests/test_bootstrap_github.py::test_jules_setup_script_contains_system_libraries, tests/test_bootstrap_github.py::test_jules_setup_script_is_shell_script, tests/test_bootstrap_github.py::test_jules_setup_script_uses_the_declared_install, tests/test_bootstrap_adopt.py::test_caller_dispatch_workflow_written_when_absent, tests/test_bootstrap_new.py::test_new_mode_produces_caller_dispatch_workflow

**Spec:** `.scratch/retire-jules-and-clean-up/spec.md`
**Binding:** ADR 0015 rules 1 and 2; ADR 0009; ADR 0005 (Deletes tests)

**Read first:** `src/ticket_engine/bootstrap.py` (`caller_dispatch_workflow`, `AdoptInput`, `adopt`, `new`, `REQUIRED_SECRETS`, `_build_jules_setup_script`, `github_setup`, the engine-config template near the top); `src/ticket_engine/add_repo.py` (module docstring, `StepKind`, `config_upgrade`, `plan_add_repo`, `main`); `tests/test_add_repo.py`; `tests/test_bootstrap_adopt.py`; `tests/test_bootstrap_new.py`; `tests/test_bootstrap_github.py`.

## What to build

Onboarding a repo still writes a dispatch caller workflow, requires `JULES_API_KEY`,
writes Jules keys into `.ticket-engine.toml`, builds a Jules setup script and offers
`--no-jules`. Remove all of it. Blocked by 66 and 84 only because they edit the same two
modules; take `master` after they land.

`src/ticket_engine/bootstrap.py`:
- Delete `caller_dispatch_workflow` and every place `new` and `adopt` write or diff
  `.github/workflows/dispatch.yml` (including `AdoptInput.dispatch_workflow_content` and
  the `run_adopt`/`run_new` file reads for it). An existing `dispatch.yml` in a target
  repo is left untouched by adopt (the developer deletes it, ticket 123).
- `REQUIRED_SECRETS` becomes `("PIPELINE_TOKEN",)`.
- Delete `_build_jules_setup_script`, `GitHubSetupResult.jules_setup_script` and its
  computation in `github_setup`.
- The engine-config template stops writing `jules_reserve`, `jules_limit` and
  `jules_enabled`. The generated `AGENTS.md`/`CONTEXT.md` template text stops describing
  claims, workers and the dispatcher in Jules terms (`| **claim** | A Jules session ...`,
  `| **worker** | A Jules session ...`): a claim is a `claim/<effort>/<NN>` branch, a
  worker is the box or a hand session.

`src/ticket_engine/add_repo.py`:
- Delete `--no-jules`, the `no_jules` parameter of `plan_add_repo`, `config_upgrade`
  and the apply functions, `StepKind.jules_script`, and the `jules_enabled` handling in
  `config_upgrade` (it neither adds nor rewrites that key). A config that still has
  `jules_enabled` is reported by the dry run (ticket 106); `add-repo` does not touch it.
- Update the module docstring.

Tests: every existing test that passes `no_jules=` stops passing it (rewrite in place,
same names); `test_fully_wired_repo_plans_only_dry_run_and_jules_script` keeps its name
and now asserts `plan.steps == [StepKind.dry_run]`; adopt and new tests that list the
written paths stop listing `dispatch.yml`. Tests use the recording fake `gh` and fixture
repo copies, as now; bootstrap runs twice to prove the second run changes nothing.

## Acceptance criteria

- [x] Test `test_adopt_never_writes_a_dispatch_caller` in `tests/test_bootstrap_adopt.py`: adopting a fixture repo copy writes no `.github/workflows/dispatch.yml`, and a second adopt run plans no change.
- [x] Test `test_new_repo_has_no_dispatch_caller_and_no_jules_keys` in `tests/test_bootstrap_new.py`: `new` writes no `dispatch.yml`, and the written `.ticket-engine.toml` contains no `jules` (any case).
- [x] Test `test_required_secrets_are_only_the_pipeline_token` in `tests/test_bootstrap_github.py`: `REQUIRED_SECRETS == ("PIPELINE_TOKEN",)` and `github_setup(...)` plans no `SetSecretOp` for `JULES_API_KEY`.
- [x] Test `test_add_repo_has_no_jules_flag_or_step` in `tests/test_add_repo.py`: `main(["owner/repo", "--no-jules", "--check"])` exits with argparse's usage error (code 2), and `StepKind` has no member `jules_script`.
- [x] Test `test_config_upgrade_leaves_jules_enabled_alone` in `tests/test_add_repo.py`: `config_upgrade` on a config containing `jules_enabled = true` and missing `python_version` returns text whose `jules_enabled = true` line is unchanged and which adds `python_version`.
- [x] Existing tests still pass. (no test: CI's full suite)

## Out of scope

- The cleanup caller and the head-branch setting (ticket 119).
- Deleting `dispatch.yml` from the engine itself (ticket 112) or from target repos (ticket 123).

## Gate

In CI order:

    ruff check .
    python scripts/check_tests_first.py
    pytest -q tests/test_bootstrap_adopt.py tests/test_bootstrap_new.py tests/test_bootstrap_github.py tests/test_add_repo.py

Run pytest on the touched test files only (implement-ticket-parallel, section 4). CI runs the full suite on the PR.

## Comments

2026-12-04: Removed Jules wiring from `bootstrap.py` (`caller_dispatch_workflow`, `dispatch_workflow_content`, `JULES_API_KEY` from `REQUIRED_SECRETS`, `_build_jules_setup_script`, `jules_setup_script`, Jules config keys in `ENGINE_CONFIG_TEMPLATE`, and Jules wording in templates) and `add_repo.py` (`--no-jules`, `no_jules` parameters, `StepKind.jules_script`, `apply_jules_script`, and `jules_enabled` handling in `config_upgrade`). Verified with `ruff check .`, `python scripts/check_tests_first.py`, and 164 passing tests across `test_bootstrap_adopt.py`, `test_bootstrap_new.py`, `test_bootstrap_github.py`, `test_add_repo.py`, and `test_config.py`.
