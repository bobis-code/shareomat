# -*- coding: utf-8 -*-
"""The installed version at the bottom of the sidebar (shareomat/version.py)."""

from __future__ import annotations

import re
from pathlib import Path

from shareomat import version
from tests.test_auth import _setup_admin, server  # noqa: F401  (server is a fixture)

ADDON_CONFIG = Path(__file__).resolve().parent.parent / "ha_addon" / "config.yaml"


def _fresh(monkeypatch, candidates, environ_value=None):
    version.installed_version.cache_clear()
    monkeypatch.setattr(version, "_CANDIDATES", tuple(candidates))
    if environ_value is None:
        monkeypatch.delenv("SHAREOMAT_VERSION", raising=False)
    else:
        monkeypatch.setenv("SHAREOMAT_VERSION", environ_value)


def test_the_version_comes_from_the_addon_config(monkeypatch):
    expected = re.search(r'^version:\s*"([^"]+)"', ADDON_CONFIG.read_text(encoding="utf-8"), re.M).group(1)
    _fresh(monkeypatch, [ADDON_CONFIG])
    assert version.installed_version() == expected
    version.installed_version.cache_clear()


def test_the_copy_in_the_image_and_the_override(tmp_path, monkeypatch):
    copy = tmp_path / "addon_config.yaml"
    copy.write_text('name: "Shareomat"\nversion: "9.8.7"\nslug: shareomat\n', encoding="utf-8")
    _fresh(monkeypatch, [tmp_path / "fehlt.yaml", copy])
    assert version.installed_version() == "9.8.7"
    _fresh(monkeypatch, [copy], environ_value="1.2.3-test")
    assert version.installed_version() == "1.2.3-test"
    _fresh(monkeypatch, [tmp_path / "fehlt.yaml"])
    assert version.installed_version() == "unbekannt"          # never a made-up number
    version.installed_version.cache_clear()


def test_the_sidebar_shows_it(server, monkeypatch):
    _fresh(monkeypatch, [], environ_value="9.8.7")
    admin = _setup_admin(server)
    status, _, html = admin.get("/")
    assert status == 200 and "Shareomat 9.8.7" in html and 'class="sidebar-version"' in html
    version.installed_version.cache_clear()
