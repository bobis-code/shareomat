# -*- coding: utf-8 -*-
"""
File: shareomat/web/pages/legs.py

Purpose:
    "LEGs" (System): the LEGs of this installation; create another one,
    archive one or take it back (step P8b, ADR-0012 pt. 1).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Routes (relative to /legs):
        GET  /                    the list
        POST /new                 create a LEG (name, CommunityID of the grid operator)
        POST /<key>/archive       archive / take back

    The key (leg-0001 …) is given by Shareomat and never reused; it is the
    address of the LEG (/leg/<key>/…). An archived LEG keeps all its data
    but is no longer reachable or chosen; the last LEG can't be archived.
    Creating and archiving need the password again (legs.manage) and are
    audited.
"""

from __future__ import annotations

from shareomat.database.audit import log_event
from shareomat.database.community import create_community, list_legs
from shareomat.database.sqlite import connect, now_iso
from shareomat.models.community import Community
from shareomat.web.rendering import FormError, RequestContext, form_required, render_page
from shareomat.web.state import get_state


def _legs_with_ref(db_path) -> list[dict]:
    with connect(db_path) as conn:
        refs = {r["key"]: r["community_ref"] for r in conn.execute("SELECT key, community_ref FROM communities")}
    legs = list_legs(db_path, include_archived=True)
    for leg in legs:
        leg["community_ref"] = refs.get(leg["key"], "")
    return legs


def handle_get(ctx: RequestContext) -> str:
    return render_page("legs/list.html", ctx, "legs", all_legs=_legs_with_ref(ctx.db_path))


def _create(ctx: RequestContext) -> None:
    name = form_required(ctx, "name", label="Name")
    community_ref = (ctx.form.get("community_ref") or "").strip()
    with connect(ctx.db_path) as conn:
        if community_ref and conn.execute("SELECT 1 FROM communities WHERE community_ref = ?",
                                          (community_ref,)).fetchone():
            raise FormError("Diese CommunityID gehört schon zu einer LEG.")
    key = create_community(ctx.db_path, Community(community_id=community_ref, name=name))
    log_event(ctx.db_path, "community", key, "created", f"LEG {key} angelegt")
    get_state().set_flash(f"LEG {key} angelegt. Sie ist unter der Auswahl oben erreichbar.", ok=True)


def _toggle_archive(ctx: RequestContext, key: str) -> None:
    legs = {leg["key"]: leg for leg in list_legs(ctx.db_path, include_archived=True)}
    leg = legs.get(key)
    if leg is None:
        raise FormError("Diese LEG gibt es nicht.")
    active = [k for k, v in legs.items() if not v["archived"]]
    if not leg["archived"] and active == [key]:
        raise FormError("Die letzte LEG lässt sich nicht archivieren.")
    with connect(ctx.db_path) as conn:
        with conn:
            conn.execute("UPDATE communities SET archived_at = ?, updated_at = ? WHERE key = ?",
                         (None if leg["archived"] else now_iso(), now_iso(), key))
    action = "restored" if leg["archived"] else "archived"
    log_event(ctx.db_path, "community", key, action, f"LEG {key} {'zurückgeholt' if leg['archived'] else 'archiviert'}")
    get_state().set_flash(f"LEG {key} {'zurückgeholt' if leg['archived'] else 'archiviert'}.", ok=True)


def handle_post(ctx: RequestContext) -> str | None:
    if ctx.segments == ["new"]:
        _create(ctx)
        return None
    if len(ctx.segments) == 2 and ctx.segments[1] == "archive":
        _toggle_archive(ctx, ctx.segments[0])
        return None
    raise FormError("Unbekannte Aktion.")
