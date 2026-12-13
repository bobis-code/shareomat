# -*- coding: utf-8 -*-
"""Tests for the "Abrechnungen" admin page (shareomat.web.pages.billing). Official SDAT data since P2b."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from shareomat.config import PathConfig, RuntimeConfig
from shareomat.database.community import save_community
from shareomat.database.meters import create_meter
from shareomat.database.participants import create_participant
from shareomat.database.sqlite import init_db
from tests.contract_price import publish_price
from shareomat.leg_const import (
    METER_ROLE_CONSUMER,
    METER_ROLE_PRODUCER,
)
from shareomat.models.community import Community
from shareomat.models.meter import Meter
from shareomat.models.participant import Participant
from shareomat.models.tariff import Tariff
from shareomat.web.pages import billing as billing_page
from shareomat.web.rendering import FormError, Redirect, RequestContext
from shareomat.web.state import get_state
from tests.official_delivery import deliver, mpid, use_official_data
from datetime import date


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "shareomat.db"
    init_db(path)
    get_state().register_db(path)
    return path


@pytest.fixture
def runtime(tmp_path, db_path):
    for name in ("inbox", "archive", "reports", "state"):
        (tmp_path / name).mkdir()
    runtime = RuntimeConfig(paths=PathConfig(
        inbox=tmp_path / "inbox", archive=tmp_path / "archive",
        reports=tmp_path / "reports", state=tmp_path / "state",
    ))
    get_state().register_runtime(runtime)

    save_community(db_path, Community(community_id="ZEV-001", name="Test"))
    use_official_data(db_path)
    create_participant(db_path, Participant("solar", "Solar PV"))
    create_participant(db_path, Participant("cons_a", "Consumer A"))
    create_meter(db_path, Meter(mpid(1), "solar", "PV Meter", METER_ROLE_PRODUCER))
    create_meter(db_path, Meter(mpid(2), "cons_a", "Meter A", METER_ROLE_CONSUMER))
    publish_price(db_path, Tariff(
        local_rate_chf_kwh=Decimal("0.12"), grid_rate_chf_kwh=Decimal("0.28"),
        feed_in_rate_chf_kwh=Decimal("0.08"), valid_from=date(2020, 1, 1),
    ))

    # 01.07.2027, every quarter hour: releasable official data has no gaps.
    start = datetime(2027, 6, 30, 22, 0, tzinfo=timezone.utc)
    rows = []
    for slot in range(96):
        stamp = start + timedelta(minutes=15 * slot)
        rows += [(stamp, mpid(1), "1.0", "export"), (stamp, mpid(2), "0.6", "import")]
    deliver(db_path, tmp_path, rows)
    return runtime


def test_billing_route_is_no_longer_a_placeholder():
    from shareomat.web.navigation import PLACEHOLDER_ROUTES
    assert "billing" not in PLACEHOLDER_ROUTES


def test_list_page_renders_empty_state(db_path):
    html = billing_page.handle_get(RequestContext(method="GET", ingress_path=""))
    assert "Noch keine Abrechnungen" in html


def test_new_page_renders_period_form(db_path):
    html = billing_page.handle_get(RequestContext(method="GET", ingress_path="", segments=["new"]))
    assert "period_start" in html


def test_preview_requires_valid_dates(db_path, runtime):
    ctx = RequestContext(
        method="GET", ingress_path="", segments=["preview"],
        query={"period_start": "not-a-date", "period_end": "2027-07-31"},
    )
    with pytest.raises(FormError):
        billing_page.handle_get(ctx)


def test_full_workflow_save_release(db_path, runtime):
    csrf = get_state().csrf_token

    preview_ctx = RequestContext(
        method="GET", ingress_path="", segments=["preview"],
        query={"period_start": "2027-07-01", "period_end": "2027-07-01"},
    )
    html = billing_page.handle_get(preview_ctx)
    assert "Consumer A" in html

    save_ctx = RequestContext(
        method="POST", ingress_path="", segments=["save"],
        form={"csrf_token": csrf, "period_start": "2027-07-01", "period_end": "2027-07-01"},
    )
    with pytest.raises(Redirect) as exc_info:
        billing_page.handle_post(save_ctx)
    location = exc_info.value.location
    run_id = location.rstrip("/").split("/")[-1]

    detail_html = billing_page.handle_get(RequestContext(method="GET", ingress_path="", segments=[run_id]))
    assert "Abrechnung freigeben" in detail_html

    release_ctx = RequestContext(
        method="POST", ingress_path="", segments=[run_id, "release"], form={"csrf_token": csrf, "override_reason": ""},
    )
    with pytest.raises(Redirect):
        billing_page.handle_post(release_ctx)

    released_html = billing_page.handle_get(RequestContext(method="GET", ingress_path="", segments=[run_id]))
    assert "Stornieren" in released_html
    assert "Freigegeben am" in released_html
    assert '<button type="submit">Freigeben</button>' not in released_html


def test_stored_times_are_shown_in_swiss_time():
    """Stored in UTC, read by people in Switzerland - also in a container whose own zone is UTC."""
    from datetime import date as day
    from datetime import datetime, timezone

    from shareomat.web.rendering import _env
    time, only_date = _env.filters["local_time"], _env.filters["local_date"]
    winter, summer = datetime(2026, 12, 3, 23, 30, tzinfo=timezone.utc), datetime(2026, 7, 1, 22, 5, tzinfo=timezone.utc)
    assert time(winter) == "04.12.2026 00:30" and only_date(winter) == "04.12.2026"
    assert time(summer) == "02.07.2026 00:05" and time(winter.replace(tzinfo=None)) == "04.12.2026 00:30"
    assert only_date(day(2026, 12, 3)) == "03.12.2026" and time(None) == only_date(None) == "–"


def test_no_page_shows_a_stored_moment_without_the_local_zone():
    """`...at.strftime('... %H:%M')` on a stored moment would print UTC."""
    import re
    from pathlib import Path

    import shareomat.web
    allowed = {"analysis/values.html"}                                # already local (database.sdat_analysis)
    templates = Path(shareomat.web.__file__).parent / "templates"
    found = [f"{p.relative_to(templates).as_posix()}: {m}" for p in templates.rglob("*.html")
             for m in re.findall(r"[\w.\[\]()]+\.strftime\([^)]*%H:%M[^)]*\)", p.read_text(encoding="utf-8"))
             if "astimezone(tz)" not in m and p.relative_to(templates).as_posix() not in allowed]
    assert found == []
