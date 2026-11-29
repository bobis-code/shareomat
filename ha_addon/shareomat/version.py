# -*- coding: utf-8 -*-
"""
File: shareomat/version.py

Purpose:
    The installed Shareomat version, shown at the bottom of the sidebar.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The one place the version is kept is `version:` in ha_addon/config.yaml (the
    add-on version, bumped with every release). The add-on image copies that file
    to /app/addon_config.yaml; the Docker image and a native start read it from
    ha_addon/config.yaml in the project folder. SHAREOMAT_VERSION overrides both.
    Not found: "unbekannt" - never a made-up number.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

UNKNOWN = "unbekannt"
_APP_ROOT = Path(__file__).resolve().parent.parent
_CANDIDATES = (_APP_ROOT / "addon_config.yaml", _APP_ROOT / "ha_addon" / "config.yaml", _APP_ROOT / "config.yaml")
_VERSION_LINE = re.compile(r'^version:\s*["\']?([0-9A-Za-z.+-]{1,40})["\']?\s*$', re.MULTILINE)


# ── Private helpers ──────────────────────────────────────────────────────────


def _from_file(path: Path) -> str | None:
    try:
        match = _VERSION_LINE.search(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    return match.group(1) if match else None


# ── Public functions ─────────────────────────────────────────────────────────


@lru_cache(maxsize=1)
def installed_version() -> str:
    """The version of this installation, e.g. "0.6.47", or "unbekannt"."""
    override = os.environ.get("SHAREOMAT_VERSION", "").strip()
    if override:
        return override
    for candidate in _CANDIDATES:
        found = _from_file(candidate)
        if found:
            return found
    return UNKNOWN
