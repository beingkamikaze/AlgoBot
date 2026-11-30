"""Relative volume: the same time of day on earlier days is the yardstick, and a bar needs enough history."""

from __future__ import annotations

import numpy as np

from app.global_markets import volume_filter as vf


def test_relative_volume_compares_a_bar_with_the_same_slot_on_earlier_days():
    import datetime as dt
    days = [d for d in (dt.date(2024, 3, 4) + dt.timedelta(days=i) for i in range(20)) if d.weekday() < 5][:12]
    starts = [int(dt.datetime(d.year, d.month, d.day, 9, 0, tzinfo=dt.timezone.utc).timestamp()) for d in days]
    t, v = [], []
    for i, s0 in enumerate(starts):
        for m in range(5):                                          # one 5-minute bar a weekday, at 09:00 UTC
            t.append(s0 + m * 60)
            v.append(30.0 if i == 11 else 10.0)                     # the last day trades three times the usual
    r = vf.relative_volume(np.array(t, dtype=np.int64), np.array(v))
    assert r[starts[-1]] == 3.0 and starts[0] not in r              # the first days have no history yet
