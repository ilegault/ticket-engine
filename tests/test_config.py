"""Tests for RepoConfig install keys and defaults (ticket 54).

WHY THIS EXISTS
---------------
Ticket 54 adds python_version, install, and jules_enabled to RepoConfig so target
repos declare how they install and whether Jules may work them (ADR 0010 rule 1).
"""
from __future__ import annotations

import pathlib
import tomllib

from ticket_engine.bootstrap import ENGINE_CONFIG_TEMPLATE
from ticket_engine.config import RepoConfig, load_repo_config


def test_repo_config_install_keys_default(tmp_path: pathlib.Path):
    cfg = load_repo_config(tmp_path / "nonexistent")
    assert cfg.python_version == "3.12"
    assert cfg.install == "pip install -e .[dev]"

    direct_cfg = RepoConfig()
    assert direct_cfg.python_version == "3.12"
    assert direct_cfg.install == "pip install -e .[dev]"


def test_repo_config_reads_install_keys_from_toml(tmp_path: pathlib.Path):
    config_file = tmp_path / ".ticket-engine.toml"
    config_file.write_text(
        'python_version = "3.11"\n'
        'install = "pip install -r requirements.txt"\n',
        encoding="utf-8",
    )
    cfg = load_repo_config(tmp_path)
    assert cfg.python_version == "3.11"
    assert cfg.install == "pip install -r requirements.txt"


def test_engine_config_template_declares_install_keys():
    data = tomllib.loads(ENGINE_CONFIG_TEMPLATE)
    assert data["python_version"] == "3.12"
    assert data["install"] == "pip install -e .[dev]"
    assert data["jules_enabled"] is True


def test_repo_config_ignores_retired_box_enabled(tmp_path: pathlib.Path):
    config_file = tmp_path / ".ticket-engine.toml"
    config_file.write_text("box_enabled = true\n", encoding="utf-8")
    cfg = load_repo_config(tmp_path)
    assert not hasattr(cfg, "box_enabled")


def test_load_repo_config_lists_retired_jules_keys_without_failing(tmp_path: pathlib.Path):
    config_file = tmp_path / ".ticket-engine.toml"
    config_file.write_text(
        "daily_cap = 4\njules_enabled = false\nstale_claim_hours = 6\n",
        encoding="utf-8",
    )
    cfg = load_repo_config(tmp_path)
    assert cfg.retired_keys == ("jules_enabled", "stale_claim_hours")
    assert cfg.daily_cap == 4


def test_load_repo_config_without_retired_keys_lists_none(tmp_path: pathlib.Path):
    config_file = tmp_path / ".ticket-engine.toml"
    config_file.write_text("daily_cap = 4\n", encoding="utf-8")
    cfg = load_repo_config(tmp_path)
    assert cfg.retired_keys == ()


def test_repo_config_has_no_jules_fields(tmp_path: pathlib.Path):
    direct_cfg = RepoConfig()
    assert not hasattr(direct_cfg, "jules_limit")
    assert not hasattr(direct_cfg, "jules_reserve")
    assert not hasattr(direct_cfg, "jules_enabled")
    assert not hasattr(direct_cfg, "stale_claim_hours")
    assert direct_cfg.max_auto_replies == 2
    assert direct_cfg.box_stale_claim_hours == 8

    config_file = tmp_path / ".ticket-engine.toml"
    config_file.write_text("jules_limit = 5\n", encoding="utf-8")
    cfg = load_repo_config(tmp_path)
    assert cfg.retired_keys == ("jules_limit",)



