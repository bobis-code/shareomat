# -*- coding: utf-8 -*-
"""The files for running without Home Assistant (concept 14.1, ADR-0027) match what the code reads.

They are not run here (no systemd, no Docker in the tests): these checks catch a renamed variable,
a wrong path or a stop timeout shorter than the orderly shutdown.
"""

from __future__ import annotations

import configparser
import re
from pathlib import Path

import yaml

import main
from shareomat.config import load_runtime_config

REPO = Path(__file__).resolve().parents[1]
UNIT = REPO / "deploy" / "systemd" / "shareomat.service"
LINUX_CONFIG = REPO / "deploy" / "systemd" / "leg_config.yaml"


def _unit() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string(UNIT.read_text(encoding="utf-8"))
    return parser


def _environment() -> dict[str, str]:
    text = UNIT.read_text(encoding="utf-8")
    return dict(re.findall(r"^Environment=([A-Z_]+)=(\S+)$", text, re.M))


def test_the_unit_sets_the_variables_the_code_reads():
    env = _environment()
    source = (REPO / "main.py").read_text(encoding="utf-8") + (REPO / "shareomat" / "config.py").read_text(encoding="utf-8") \
        + (REPO / "shareomat" / "database" / "sqlite.py").read_text(encoding="utf-8")
    for name in ("SHAREOMAT_CONFIG_PATH", "SHAREOMAT_SECRETS_PATH", "SHAREOMAT_DB_PATH", "SHAREOMAT_TZ",
                 "SHAREOMAT_LOG_LEVEL"):
        assert name in env and f'"{name}"' in source, name
    assert env["SHAREOMAT_CONFIG_PATH"].startswith("/etc/shareomat/")
    assert env["SHAREOMAT_SECRETS_PATH"].startswith("/etc/shareomat/")
    assert env["SHAREOMAT_DB_PATH"].startswith("/var/lib/shareomat/")


def test_the_unit_runs_as_its_own_user_restarts_after_a_crash_and_waits_for_the_orderly_stop():
    service = _unit()["Service"]
    assert service["User"] == "shareomat" and service["Restart"] == "on-failure"
    assert service["KillSignal"] == "SIGTERM"
    assert int(service["TimeoutStopSec"]) > main._SHUTDOWN_DRAIN_SECONDS
    assert service["StateDirectory"] == "shareomat" and service["StateDirectoryMode"] == "0700"
    assert service["UMask"] == "0077" and service["ProtectSystem"] == "strict"
    assert "/var/lib/shareomat" in service["ReadWritePaths"]
    assert service["ExecStart"].endswith("/main.py")


def test_the_linux_config_loads_and_keeps_everything_in_the_data_folder():
    runtime = load_runtime_config(LINUX_CONFIG, environ={})
    assert runtime.web.bind == "127.0.0.1" and runtime.web.reset_login is False
    for path in (runtime.paths.state, runtime.paths.backups):
        assert str(path).replace("\\", "/").startswith("/var/lib/shareomat/")
    raw = yaml.safe_load(LINUX_CONFIG.read_text(encoding="utf-8"))
    assert not any("password" in str(section) for section in raw.values())   # secrets go to secrets.yaml


def test_docker_restarts_after_a_crash_and_waits_for_the_orderly_stop():
    service = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["shareomat"]
    assert service["restart"] == "unless-stopped"
    assert int(str(service["stop_grace_period"]).rstrip("s")) > main._SHUTDOWN_DRAIN_SECONDS
    assert service["ports"] == ["127.0.0.1:8099:8099"]


def test_the_empty_secrets_file_of_the_guide_does_not_stop_the_start(tmp_path):
    """docs/local-setup.md creates /etc/shareomat/secrets.yaml empty (install ... /dev/null)."""
    config = tmp_path / "leg_config.yaml"
    config.write_text(LINUX_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "secrets.yaml").write_text("", encoding="utf-8")
    runtime = load_runtime_config(config, secrets_path=tmp_path / "secrets.yaml", environ={})
    assert runtime.secret_sources == {}
