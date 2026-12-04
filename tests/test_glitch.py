"""A short drop of the monitored device must not turn a whole planned window into 'it happened'."""
from datetime import datetime, timedelta, timezone

import pytest

from custom_components.esco_outages.schedule import covered_seconds, plan_status

from .test_merge import URL, events, setup, summary, tick, uid  # noqa: F401

U = timezone.utc
RELAY = "light.entrance_light"

EVENING = {
    "line": "4.1", "date": "03.12.2026", "dt": "03.12.2026 05:00:00", "total_outage_minutes": 180,
    "next_outage_time": "19:00", "next_outage_minutes": 180,
    "outages": [{"start": "19:00", "duration_minutes": 180}],     # 19:00-22:00 Kyiv = 17:00-20:00 UTC
}
DAY = ("2026-12-03T00:00:00+02:00", "2026-12-04T00:00:00+02:00")


def t(h, m=0, s=0):
    return datetime(2026, 12, 3, h, m, s, tzinfo=U)


# ---- the function ----------------------------------------------------------------------
W = (t(8), t(11))   # a 3-hour window


@pytest.mark.parametrize("now, actual, tracked, expected", [
    # the evening of 3 December: a 7-minute drop in the middle of the window
    (t(9, 53), [(t(9, 51), None)], True, "active"),                  # still down: shown as going on
    (t(10), [(t(9, 51), t(9, 58))], True, "present"),                # back, window continues
    (t(12), [(t(9, 51), t(9, 58))], True, "missed"),                 # window over, it never happened
    (t(12), [(t(9, 51), t(9, 58))], False, "planned"),               # unobserved stretch: no verdict
    # a real outage cut short is still an outage
    (t(12), [(t(8, 5), t(9, 5))], True, "done"),
    (t(10), [(t(8, 5), t(9, 5))], True, "done"),
    # exactly the minimum counts, a second less does not
    (t(12), [(t(8, 30), t(8, 50))], True, "done"),
    (t(12), [(t(8, 30), t(8, 50) - timedelta(seconds=1))], True, "missed"),
    # a short drop right at the end of the window
    (t(12), [(t(10, 55), t(11, 10))], True, "missed"),
    # the device was down before the window: only the part inside the window counts
    (t(8, 21), [(t(7, 40), t(8, 10))], True, "present"),
    (t(8, 25), [(t(7, 40), t(8, 25))], True, "done"),                # 25 minutes inside the window
    # a long open outage after the window ended
    (t(13), [(t(9), None)], True, "done"),
    # not started yet
    (t(7), [(t(6), t(6, 30))], True, "planned"),
])
def test_plan_status(now, actual, tracked, expected):
    assert plan_status(W[0], W[1], now, actual, tracked) == expected


def test_a_short_window_needs_half_of_it():
    start, end = t(8), t(8, 30)                                       # needs 15 min, not 20
    assert plan_status(start, end, t(9), [(t(8, 5), t(8, 20))], True) == "done"
    assert plan_status(start, end, t(9), [(t(8, 5), t(8, 19))], True) == "missed"


def test_covered_seconds_counts_only_the_window_up_to_now():
    assert covered_seconds(*W, t(10), [(t(7), t(9)), (t(9, 30), None)]) == 3600 + 1800
    assert covered_seconds(*W, t(7, 30), [(t(7), None)]) == 0


# ---- through the integration, on the real evening ---------------------------------------
async def drop(hass, freezer, entry_state="off"):
    """Run 18:50 -> 22:30 Kyiv in tracker-heartbeat steps with the relay down 19:51-19:58."""
    start = datetime(2026, 12, 3, 16, 50, tzinfo=U)
    freezer.move_to(start)
    now = start
    marks = []
    steps = {
        datetime(2026, 12, 3, 17, 51, tzinfo=U): "unavailable",   # 19:51 Kyiv
        datetime(2026, 12, 3, 17, 58, tzinfo=U): entry_state,     # 19:58 Kyiv
    }
    last = datetime(2026, 12, 3, 20, 30, tzinfo=U)                 # 22:30 Kyiv
    while now < last:
        now = min(now + timedelta(minutes=1), last)
        state = steps.get(now)
        await tick(hass, freezer, now, state, RELAY)
        marks.append((now, await events(hass, hass.data["_cal"], *DAY)))
    return marks


async def test_the_evening_when_home_assistant_hung(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-12-03 16:50:00+00:00", EVENING, entity=RELAY, state="off")
    hass.data["_cal"] = uid(hass, entry, "calendar", "calendar")
    marks = dict(await drop(hass, freezer))

    def at(h, m):
        return marks[datetime(2026, 12, 3, h, m, tzinfo=U)]

    window = lambda evs: next(e for e in evs if e[0].endswith("19:00"))   # noqa: E731

    # before the window: just a plan; inside it with the relay up: power is on despite the plan
    assert window(at(16, 55))[2].startswith("⚡")
    assert window(at(17, 50))[2].startswith("🟡")
    # 19:55 Kyiv: down for 4 minutes, confirmed -> shown as going on (it is the best guess at that moment)
    assert window(at(17, 55))[2].startswith("🔴")
    # 20:05 Kyiv: the relay has been back for 7 minutes -> the window is not claimed to have happened
    evs = at(18, 5)
    assert window(evs)[2].startswith("🟡"), window(evs)
    drop_event = [e for e in evs if "Позапланове" in e[2]]
    assert len(drop_event) == 1 and drop_event[0][0].endswith("19:51") and drop_event[0][1] == "19:58"
    # 22:30 Kyiv: the window is over and it did not happen
    evs = at(20, 30)
    assert window(evs)[2].startswith("❌"), window(evs)
    assert len([e for e in evs if "Позапланове" in e[2]]) == 1


async def test_a_real_outage_inside_the_window_still_counts(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-12-03 16:50:00+00:00", EVENING, entity=RELAY, state="off")
    cal = uid(hass, entry, "calendar", "calendar")
    await tick(hass, freezer, "2026-12-03 17:05:00+00:00", "unavailable", RELAY)    # 19:05 Kyiv
    await tick(hass, freezer, "2026-12-03 17:10:00+00:00")
    await tick(hass, freezer, "2026-12-03 18:10:00+00:00", "off", RELAY)            # 20:10 Kyiv, an hour later
    evs = await events(hass, cal, *DAY)
    assert next(s for st, _, s in evs if st.endswith("19:00")).startswith("✅")
    assert not [e for e in evs if "Позапланове" in e[2]], "it is inside a window that happened"
