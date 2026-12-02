# -*- coding: utf-8 -*-
"""A day is billed once (ADR-0030): no second release of days that are already released, no documents for runs
that were released twice before; cancelling and computing again stays possible."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from datetime import date

import pytest

from shareomat.database import billing
from shareomat.database.billing import (
    BillingWorkflowError,
    cancel_billing_run,
    compute_billing_preview,
    get_billing_run,
    list_billing_runs,
    overlapping_released_runs,
    release_billing_run,
    save_draft,
)
from shareomat.database.community import create_community, list_legs
from shareomat.database.invoicing import InvoicingError, cancel_document, issue_documents, issue_problems, list_documents
from shareomat.leg_context import use_leg
from shareomat.models.community import Community
from shareomat.web.pages import billing as billing_page
from shareomat.web.pages.invoices import render_document
from shareomat.web.rendering import FormError, RequestContext
from tests.test_invoicing import ISSUED, _ready_profile, _released_run, _SIMPLE, db_path, runtime  # noqa: F401

FIRST, LAST = date(2027, 7, 1), date(2027, 7, 31)


def _draft(db, runtime, start=FIRST, end=LAST) -> int:
    return save_draft(db, compute_billing_preview(db, runtime, start, end)).id


def _force_released(db, run_id: int) -> None:
    """As it was possible until 0.6.53: released although the days already were."""
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE billing_runs SET status = 'released', released_at = created_at WHERE id = ?", (run_id,))


@pytest.mark.parametrize("start, end", [(FIRST, LAST), (FIRST, date(2027, 7, 15)), (LAST, LAST),
                                        (date(2027, 7, 10), date(2027, 7, 20)), (FIRST, date(2027, 8, 31))])
def test_days_already_released_can_never_be_released_again(db_path, runtime, start, end):  # noqa: F811
    released = _released_run(db_path, runtime, _SIMPLE)
    draft = _draft(db_path, runtime, start, end)
    for reason in ("", "trotzdem"):                                  # not even with a written reason
        with pytest.raises(BillingWorkflowError, match=f"schon freigegeben in: Abrechnung {released} "):
            release_billing_run(db_path, draft, runtime=runtime, override_reason=reason)
    assert get_billing_run(db_path, draft).run.status == "draft"


def test_the_neighbouring_periods_are_not_affected(db_path, runtime):  # noqa: F811
    _released_run(db_path, runtime, _SIMPLE)
    for start, end in ((date(2027, 6, 1), date(2027, 6, 30)), (date(2027, 8, 1), date(2027, 8, 31))):
        assert overlapping_released_runs(db_path, start, end) == []
    assert overlapping_released_runs(db_path, date(2027, 6, 1), FIRST) != []
    assert overlapping_released_runs(db_path, LAST, date(2027, 8, 31)) != []


def test_the_first_half_of_a_month_does_not_block_the_second(db_path, runtime):  # noqa: F811
    cancel_billing_run(db_path, _released_run(db_path, runtime, _SIMPLE))
    release_billing_run(db_path, _draft(db_path, runtime, FIRST, date(2027, 7, 15)), runtime=runtime)
    assert overlapping_released_runs(db_path, date(2027, 7, 16), LAST) == []
    assert overlapping_released_runs(db_path, date(2027, 7, 15), LAST) != []


def test_cancelling_and_computing_again_stays_possible(db_path, runtime):  # noqa: F811
    released = _released_run(db_path, runtime, _SIMPLE)
    _ready_profile(db_path)
    issue_documents(db_path, released, render_document, today=ISSUED)
    draft = _draft(db_path, runtime)
    with pytest.raises(BillingWorkflowError, match="zuerst die Belege stornieren"):
        cancel_billing_run(db_path, released)
    for doc in list_documents(db_path, run_id=released):
        cancel_document(db_path, doc.id, "neu berechnet", render_document, today=ISSUED)
    cancel_billing_run(db_path, released)
    assert release_billing_run(db_path, draft, runtime=runtime).status == "released"
    assert len(issue_documents(db_path, draft, render_document, today=ISSUED)) == 3


def test_drafts_and_cancelled_runs_do_not_block(db_path, runtime):  # noqa: F811
    released = _released_run(db_path, runtime, _SIMPLE)
    cancel_billing_run(db_path, released)
    _draft(db_path, runtime)                                         # another draft of the same month
    assert release_billing_run(db_path, _draft(db_path, runtime), runtime=runtime).status == "released"


def test_runs_released_twice_before_get_no_documents_until_one_is_cancelled(db_path, runtime):  # noqa: F811
    first = _released_run(db_path, runtime, _SIMPLE)
    second = _draft(db_path, runtime)
    _force_released(db_path, second)
    _ready_profile(db_path)
    for run_id in (first, second):
        assert any("schon freigegeben" in p for p in issue_problems(db_path, run_id))
        with pytest.raises(InvoicingError, match="nur einmal verrechnet"):
            issue_documents(db_path, run_id, render_document, today=ISSUED)
    assert list_documents(db_path) == []
    cancel_billing_run(db_path, second)
    assert len(issue_documents(db_path, first, render_document, today=ISSUED)) == 3


def test_two_releases_at_the_same_time_only_one_wins(db_path, runtime, monkeypatch):  # noqa: F811
    first = _released_run(db_path, runtime, _SIMPLE)
    cancel_billing_run(db_path, first)
    drafts = [_draft(db_path, runtime), _draft(db_path, runtime)]
    barrier, results = threading.Barrier(2), {}
    real = billing.compute_billing_preview

    def together(*args, **kw):
        preview = real(*args, **kw)
        barrier.wait(timeout=60)                                     # both recomputed, both about to release
        return preview

    monkeypatch.setattr(billing, "compute_billing_preview", together)

    def release(run_id):
        try:
            results[run_id] = release_billing_run(db_path, run_id, runtime=runtime).status
        except BillingWorkflowError as exc:
            results[run_id] = str(exc)

    threads = [threading.Thread(target=release, args=(d,)) for d in drafts]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert sorted(r.status for r in list_billing_runs(db_path) if r.id in drafts) == ["draft", "released"], results


def test_the_same_days_of_another_leg_do_not_block(db_path, runtime):  # noqa: F811
    _released_run(db_path, runtime, _SIMPLE)
    create_community(db_path, Community(community_id="ZEV-002", name="LEG Beta"))
    with use_leg(list_legs(db_path)[1]["id"]):
        assert overlapping_released_runs(db_path, FIRST, LAST) == []


def test_the_pages_say_it_before_anybody_clicks(db_path, runtime):  # noqa: F811
    released = _released_run(db_path, runtime, _SIMPLE)
    query = {"period_start": FIRST.isoformat(), "period_end": LAST.isoformat()}
    preview = billing_page.handle_get(RequestContext("GET", "", segments=["preview"], query=query))
    assert "Freigabe wird nicht möglich sein" in preview and f"Abrechnung {released} (01.07.2027–31.07.2027" in preview
    draft = _draft(db_path, runtime)
    html = billing_page.handle_get(RequestContext("GET", "", segments=[str(draft)]))
    assert "Freigabe nicht möglich (Zeitraum schon freigegeben)" in html and ">Freigeben<" not in html
    with pytest.raises(FormError, match="schon freigegeben"):
        billing_page.handle_post(RequestContext("POST", "", segments=[str(draft), "release"]))
    assert "schon freigegeben" not in billing_page.handle_get(RequestContext("GET", "", segments=[str(released)]))
    _force_released(db_path, draft)
    assert "Doppelt freigegeben" in billing_page.handle_get(RequestContext("GET", "", segments=[str(released)]))
    cancel_billing_run(db_path, draft)
    assert "schon freigegeben" not in billing_page.handle_get(RequestContext("GET", "", segments=[str(draft)]))
