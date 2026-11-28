# -*- coding: utf-8 -*-
"""
File: shareomat/leg_context.py

Purpose:
    The LEG a request (or a background job) works on (step P8a, ADR-0012
    pt. 1). Every database function finds its LEG through
    shareomat.database.community.current_community_row_id(), which reads
    this first; so each one works on the chosen LEG without the LEG being
    passed through every call.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    A context variable: each request thread of the web server starts with
    none set, and the web server sets it from the address (/leg/<key>/…).
    Without one, the first LEG by id applies, as before, so an installation
    with one LEG behaves exactly as it did.

    The URL prefix (/leg/<key>) of the current request is kept next to it;
    shareomat.web.navigation.url_for() puts it in front of every LEG page,
    but only when the installation has more than one LEG.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

_ACTIVE_LEG: ContextVar[int | None] = ContextVar("shareomat_active_leg", default=None)
_URL_PREFIX: ContextVar[str] = ContextVar("shareomat_leg_url_prefix", default="")


def active_leg() -> int | None:
    """Internal id of the chosen LEG, or None (then the first LEG applies)."""
    return _ACTIVE_LEG.get()


def leg_url_prefix() -> str:
    """'/leg/<key>' for links of the current request, '' with a single LEG."""
    return _URL_PREFIX.get()


@contextmanager
def use_leg(row_id: int | None, url_prefix: str = "") -> Iterator[None]:
    """Work on the LEG `row_id` inside the block (restored afterwards)."""
    leg_token = _ACTIVE_LEG.set(row_id)
    prefix_token = _URL_PREFIX.set(url_prefix)
    try:
        yield
    finally:
        _URL_PREFIX.reset(prefix_token)
        _ACTIVE_LEG.reset(leg_token)
