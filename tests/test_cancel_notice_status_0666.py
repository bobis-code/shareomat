# -*- coding: utf-8 -*-
"""0.6.66: cancelling a released run removes its «Korrekturabrechnung prüfen» notices; status badges easier to see."""
from __future__ import annotations

import dataclasses
import re
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from shareomat.core.collector.swisseldex_receiver import KIND_SYNC
from shareomat.database import billing
from shareomat.web.pages import billing as billing_page
from shareomat.web.rendering import Redirect, RequestContext
from shareomat.web.state import get_state
from tests.sdat_fixtures import build
from tests.swisseldex_fake import FakeMailbox
from tests.test_sdat_import_and_billing import DAY, _import, _official_day, leg  # noqa: F401
from tests.test_swisseldex_end_to_end import _receiver


def _cancel(run_id: int) -> None:
    ctx = RequestContext(method="POST", ingress_path="", segments=[str(run_id), "cancel"],
                         form={"csrf_token": get_state().csrf_token})
    with pytest.raises(Redirect):
        billing_page.handle_post(ctx)


def _released(db, runtime):
    draft = billing.save_draft(db, billing.compute_billing_preview(db, runtime, DAY, DAY))
    return billing.release_billing_run(db, draft.id, override_reason="Test", runtime=runtime)


def test_cancel_removes_the_notice_of_new_official_data(leg):  # noqa: F811
    db, runtime, tmp = leg
    box = FakeMailbox()
    box.put("first.xml", build(_official_day()))
    receiver = _receiver(db, runtime, box)
    assert receiver.run_now(KIND_SYNC)["imported"] == 1
    run = _released(db, runtime)
    get_state().clear_warnings()
    get_state().add_warning("Andere Warnung bleibt.")

    box.put("correction.xml", build(_official_day(consumer_local="1.000", producer_local="1.000", status="5",
                                                  created=datetime(2026, 12, 10, tzinfo=timezone.utc), document_id="CORR")))
    assert receiver.run_now(KIND_SYNC)["imported"] == 1
    # The import (main.py) raises exactly the notice that cancelling removes.
    assert billing.new_data_correction_notice(run) in get_state().get()["warnings"]

    _cancel(run.id)
    assert get_state().get()["warnings"] == ["Andere Warnung bleibt."]
    assert billing.get_billing_run(db, run.id).run.status == "cancelled"
    get_state().clear_warnings()


def test_cancel_removes_only_this_runs_notices(leg):  # noqa: F811
    db, runtime, tmp = leg
    _import(db, tmp, "month.xml", _official_day())
    run = _released(db, runtime)
    other = dataclasses.replace(run, period_label="", period_start=date(2026, 10, 1), period_end=date(2026, 10, 31))
    get_state().clear_warnings()
    for notice in (*billing.correction_notices(run), *billing.correction_notices(other)):
        get_state().add_warning(notice)
    assert len(get_state().get()["warnings"]) == 4

    _cancel(run.id)
    assert get_state().get()["warnings"] == list(billing.correction_notices(other))
    get_state().clear_warnings()


def _badge(html: str, css_class: str, word: str, symbol: str) -> bool:
    """A status badge: colour class, the line symbol (ov_icons.html) and the word."""
    paths = {"check": "m8 12.5 2.7 2.7L16 9.8", "clock": "M12 7v5l3.2 2", "cross": "m9 9 6 6M15 9l-6 6", "dash": "M7 12h10"}
    pattern = (rf'<span class="bl-badge {css_class}"><svg class="ic"[^>]*>(?:(?!</svg>).)*{re.escape(paths[symbol])}'
               rf'(?:(?!</svg>).)*</svg>{re.escape(word)}</span>')
    return re.search(pattern, html, re.S) is not None


def test_status_badges_show_colour_symbol_and_word(leg):  # noqa: F811
    db, runtime, tmp = leg
    _import(db, tmp, "month.xml", _official_day())
    released = _released(db, runtime)
    draft = billing.save_draft(db, billing.compute_billing_preview(db, runtime, DAY, DAY))

    def page(segments):
        return billing_page.handle_get(RequestContext(method="GET", ingress_path="", segments=segments))

    listing = page([])
    assert _badge(listing, "bl-badge-ok", "Freigegeben", "check")
    assert _badge(listing, "bl-badge-open", "Entwurf", "clock")
    assert "status-pill" not in listing and "bl-run-cancelled" not in listing
    assert _badge(page([str(released.id)]), "bl-badge-ok", "Freigegeben", "check")
    assert _badge(page([str(draft.id)]), "bl-badge-open", "Entwurf, nicht freigegeben", "clock")

    _cancel(released.id)
    _cancel(draft.id)                       # a never released draft is discarded, not cancelled
    listing = page([])
    assert _badge(listing, "bl-badge-cancelled", "Storniert", "cross")
    assert _badge(listing, "bl-badge-idle", "Verworfen", "dash")
    assert listing.count('class="bl-run-cancelled"') == 1          # only the cancelled run's row is tinted
    assert _badge(page([str(released.id)]), "bl-badge-cancelled", "Storniert", "cross")
    assert _badge(page([str(draft.id)]), "bl-badge-idle", "Verworfen", "dash")


def test_list_keeps_period_and_status_first_and_becomes_cards_on_the_phone(leg):  # noqa: F811
    db, runtime, tmp = leg
    _import(db, tmp, "month.xml", _official_day())
    _released(db, runtime)
    listing = billing_page.handle_get(RequestContext(method="GET", ingress_path="", segments=[]))
    assert '<table class="cards bl-runs">' in listing
    labels = re.findall(r'<td data-label="([^"]*)"', listing)
    assert labels[:2] == ["Zeitraum", "Status"] and labels[-1] == ""     # action button stays last (right)
    headers = re.findall(r"<th>([^<]*)</th>", listing)
    assert headers[:2] == ["Zeitraum", "Status"]

    css = (Path(billing_page.__file__).parents[1] / "static" / "app.css").read_text(encoding="utf-8")
    badge = re.search(r"\.bl-badge \{([^}]*)\}", css).group(1)
    assert "font-weight: 700" in badge and ".92rem" in badge
    assert re.search(r"\.bl-runs tr\.bl-run-cancelled td \{ background: #fff5f5", css)
    assert re.search(r"table\.cards\.bl-runs tr\.bl-run-cancelled \{ background: #fff5f5", css)
    get_state().clear_warnings()
