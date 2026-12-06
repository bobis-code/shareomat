# -*- coding: utf-8 -*-
"""load_official_values() unpacks only the asked part of a stored series (Tagestabelle step 1, 06.12.2026).

The result must be exactly the one of unpacking the whole series. Both ways exist in the code: with a
`decoded` cache (billing) the whole series is unpacked, without it only the part. Synthetic data only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from shareomat.database.sdat_store import _decode, _wanted_part, load_official_values
from tests.official_delivery import ZURICH, deliver
from tests.test_sdat_import_and_billing import CONSUMER, PRODUCER, leg  # noqa: F401  (fixture)

SLOT = timedelta(minutes=15)
UTC = timezone.utc


def _local(*args) -> datetime:
    return datetime(*args, tzinfo=ZURICH).astimezone(UTC)


def _rows(first: datetime, last: datetime, *, shift: int = 0, gap=None):
    """Values that differ from quarter hour to quarter hour, so a shift by one slot cannot go unnoticed."""
    rows, slot, i = [], first, 0
    while slot < last:
        if gap is None or not gap[0] <= slot < gap[1]:
            rows.append((slot, CONSUMER, f"{0.2 + ((i + shift) % 97) / 1000:.3f}", "import"))
            rows.append((slot, PRODUCER, f"{0.1 + ((i * 7 + shift) % 89) / 1000:.3f}", "export"))
        slot += SLOT
        i += 1
    return rows


@pytest.fixture
def delivered(leg):  # noqa: F811
    db, _, tmp = leg
    october, november = _local(2026, 10, 1), _local(2026, 11, 1)
    # Monthly delivery of October (contains the change to winter time on 25.10.: 100 quarter hours) with a
    # gap of the consumer's data, so one flow comes in two series.
    deliver(db, tmp, _rows(october, november, gap=(_local(2026, 10, 12, 6), _local(2026, 10, 12, 9))),
            name="oktober")
    # A later delivery replaces three days with other values.
    deliver(db, tmp, _rows(_local(2026, 10, 20), _local(2026, 10, 23), shift=5), name="korrektur", e31=False)
    return db


WINDOWS = [
    (_local(2026, 10, 1), _local(2026, 11, 1)),                       # whole month
    (_local(2026, 10, 25), _local(2026, 10, 26)),                     # 100 quarter hours (winter time)
    (_local(2026, 10, 12), _local(2026, 10, 13)),                     # day with the gap
    (_local(2026, 10, 21), _local(2026, 10, 22)),                     # replaced day
    (_local(2026, 10, 12, 10, 7), _local(2026, 10, 12, 13, 52)),      # not on quarter hours
    (_local(2026, 9, 28), _local(2026, 10, 2)),                       # starts before the data
    (_local(2026, 10, 31, 12), _local(2026, 11, 3)),                  # ends after the data
    (_local(2026, 11, 5), _local(2026, 11, 6)),                       # no data at all
    (_local(2026, 10, 15), _local(2026, 10, 15)),                     # empty window
]


@pytest.mark.parametrize("start,end", WINDOWS)
def test_the_part_gives_exactly_what_the_whole_series_gives(delivered, start, end):
    whole = load_official_values(delivered, start, end, decoded={})       # unpacks whole series
    part = load_official_values(delivered, start, end)                    # unpacks the part only
    assert part.values == whole.values
    assert part.sources == whole.sources and part.downgrades == whole.downgrades
    if start < end and start >= _local(2026, 10, 1) and end <= _local(2026, 11, 1):
        assert part.values                                                # the windows really have data


def test_the_part_of_one_point_and_one_flow_too(delivered):
    start, end = _local(2026, 10, 25, 1), _local(2026, 10, 25, 4)         # around the doubled hour
    kwargs = dict(metering_point_ids=[CONSUMER], direction="consumption", energy_type="total")
    whole = load_official_values(delivered, start, end, decoded={}, **kwargs)
    part = load_official_values(delivered, start, end, **kwargs)
    assert part.values == whole.values and len(part.values) == 16       # 3 h + the hour that comes twice


def test_wanted_part():
    begin = datetime(2026, 10, 1, 22, tzinfo=UTC)
    assert _wanted_part(begin, begin, begin + 4 * SLOT) == (0, 4)
    assert _wanted_part(begin, begin - 10 * SLOT, begin + 2 * SLOT) == (0, 2)            # window starts earlier
    assert _wanted_part(begin, begin + 3 * SLOT, begin + 5 * SLOT) == (3, 2)
    assert _wanted_part(begin, begin + 3 * SLOT + timedelta(minutes=7), begin + 5 * SLOT) == (3, 2)  # floor
    assert _wanted_part(begin, begin + 3 * SLOT, begin + 4 * SLOT + timedelta(minutes=1)) == (3, 2)  # ceil
    assert _wanted_part(begin, begin + 3 * SLOT, begin + 3 * SLOT) == (3, 0)             # empty
    assert _wanted_part(begin, begin - 5 * SLOT, begin - SLOT) == (0, 0)                 # before the series


def test_decode_takes_the_part_of_the_text():
    text = "1.000;|2.000;21|3.000;56|4.000;"
    assert _decode(text) == _decode(text, 0, None)
    assert [v for v, _ in _decode(text, 1, 2)] == [_decode(text)[1][0], _decode(text)[2][0]]
    assert _decode(text, 1, 2)[0][1] == "21" and _decode(text, 3, 10) == _decode(text)[3:]
    assert _decode(text, 9, 2) == []
