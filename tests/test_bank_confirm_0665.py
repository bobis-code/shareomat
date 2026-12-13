# -*- coding: utf-8 -*-
"""0.6.65 (operator, 13.12.2026): confirming the bank account (ADR-0038). Synthetic data only.

The confirmation did not stick: the password field was hidden while the last password entry was under
10 minutes old, the scan with the banking app took longer, the server refused, and the error was shown on
the overview instead of the settings tab, where nobody saw it.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from shareomat.database.invoicing import (PROFILE_CHECK, PROFILE_MISSING, PROFILE_READY, SIX_SAMPLE_IBAN,
                                          SIX_SAMPLE_QR_IBAN, get_payment_profile, payment_problems,
                                          payment_profile_status, save_payment_profile, six_sample_payment_part)
from shareomat.database.sqlite import connect
from shareomat.models.invoicing import PaymentProfile
from tests.test_auth import IBAN, PASSWORD, _setup_admin, server  # noqa: F401
from tests.test_invoicing import db_path, runtime  # noqa: F401

_FORM = {"payee": "LEG Test Konto", "street": "Weg", "building": "1", "postal_code": "4000", "city": "Basel",
         "country": "CH", "iban": IBAN}


def _expire_password(db) -> None:
    old = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    with connect(db) as conn:
        with conn:
            conn.execute("UPDATE auth_sessions SET auth_at = ?", (old,))


def _confirm(browser, **extra):
    _, _, html = browser.get("/invoices?tab=settings")
    form = html[html.index('action="/invoices/settings/confirm"'):]
    form = form[:form.index("</form>")]
    hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form))  # as a browser sends
    return browser.post("/invoices/settings/confirm", {**hidden, "bank_matched": "on", "scan_tested": "on", **extra})


def test_the_confirmation_always_asks_for_the_password_and_an_error_stays_on_the_settings(server):  # noqa: F811
    a = _setup_admin(server)
    a.post("/invoices/settings", {**_FORM, "csrf_token": a.page_csrf()})       # password entered just now
    assert payment_profile_status(server["db"]) == PROFILE_CHECK
    _, _, html = a.get("/invoices?tab=settings")
    confirm_form = html[html.index("/invoices/settings/confirm"):]
    assert 'name="confirm_password"' in confirm_form                          # shown although still fresh

    _expire_password(server["db"])                                           # the scan took over 10 minutes
    status, headers, _ = _confirm(a)
    assert status == 303 and headers["Location"] == "/invoices?tab=settings"   # back where the error is read
    assert payment_profile_status(server["db"]) == PROFILE_CHECK
    _, _, html = a.get("/invoices?tab=settings")
    assert "Passwort" in html[:html.index("Status QR-Rechnung")]               # the message is on this page

    _confirm(a, confirm_password="falsch")
    assert payment_profile_status(server["db"]) == PROFILE_CHECK
    _confirm(a, confirm_password=PASSWORD)
    assert payment_profile_status(server["db"]) == PROFILE_READY


def test_a_wrong_password_is_refused_even_while_the_last_entry_is_fresh(server):  # noqa: F811
    a = _setup_admin(server)
    a.post("/invoices/settings", {**_FORM, "csrf_token": a.page_csrf()})
    _confirm(a)                                                               # no password at all
    _confirm(a, confirm_password="falsch")
    assert payment_profile_status(server["db"]) == PROFILE_CHECK


def test_saved_but_not_confirmed_says_so(db_path):  # noqa: F811
    assert payment_profile_status(db_path) == PROFILE_MISSING
    assert payment_problems(db_path)[0].startswith("Bankdaten fehlen")
    save_payment_profile(db_path, PaymentProfile(**{k: v for k, v in _FORM.items()}))
    assert payment_problems(db_path) == ["Zahlungsangaben noch nicht bestätigt: Musterzahlteil mit einer "
                                         "Banking-App scannen, dann unter Rechnungen › Einstellungen bestätigen."]
    assert "SIX" not in payment_problems(db_path)[0]


def test_the_six_sample_holds_fictitious_data_only(db_path):  # noqa: F811
    part = six_sample_payment_part(db_path)                                   # also without a bank account
    payload = part.payload
    assert payload.iban == SIX_SAMPLE_IBAN and payload.creditor.name == "Muster LEG"
    assert payload.debtor.name == "Max Muster" and str(payload.amount) == "1.00"
    own = "CH35 0000 0123 4567 8901 2"                                         # synthetic, institution id 00000
    save_payment_profile(db_path, PaymentProfile(**{**_FORM, "iban": own}))
    sample = str(six_sample_payment_part(db_path).payload)
    assert own.replace(" ", "") not in sample and "LEG Test Konto" not in sample and "Basel" not in sample
    save_payment_profile(db_path, PaymentProfile(**{**_FORM, "iban": "CH44 3199 9123 0008 8901 2"}))
    qr = six_sample_payment_part(db_path).payload                             # QR-IBAN: same path as the operator's
    assert qr.iban == SIX_SAMPLE_QR_IBAN and qr.reference_type == "QRR"
    assert get_payment_profile(db_path).payee == "LEG Test Konto"             # the operator's data untouched


def test_preview_and_steps_say_confirm_not_missing(db_path, runtime):  # noqa: F811
    from shareomat.web.pages import invoices as invoices_page
    from shareomat.web.rendering import RequestContext
    from tests.test_invoicing import _SIMPLE, _released_run

    run_id = _released_run(db_path, runtime, _SIMPLE)
    save_payment_profile(db_path, PaymentProfile(**_FORM))
    preview = invoices_page.handle_get(RequestContext(method="GET", ingress_path="",
                                                      segments=["runs", str(run_id), "preview"]))
    assert "Zahlungsangaben noch nicht bestätigt" in preview and "Bankkonto bestätigen" in preview
    assert "Bankdaten fehlen" not in preview
    overview = invoices_page.handle_get(RequestContext(method="GET", ingress_path=""))
    assert "Bankkonto bestätigen" in overview and "Bankkonto einrichten" not in overview


def test_the_six_sample_pdf_page_shows_no_real_account(db_path):  # noqa: F811
    from shareomat.web.pages import invoices as invoices_page

    save_payment_profile(db_path, PaymentProfile(**{**_FORM, "iban": "CH35 0000 0123 4567 8901 2"}))
    page = invoices_page.six_sample_pdf_page(db_path)
    assert "Fiktives Muster" in page and "Muster LEG" in page and "Max Muster" in page
    assert "LEG Test Konto" not in page and "0123 4567 8901" not in page
