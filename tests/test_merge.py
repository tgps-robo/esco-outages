"""Features that came from the parallel branches and how they combine with the calendar."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.esco_outages.schedule import merge_plan, next_transition, power_state, decode

DOMAIN = "esco_outages"
URL = "https://www.esco.kr.ua/outages.php?line=4.1"
FLAG = "switch.power_outage"
KYIV = ZoneInfo("Europe/Kyiv")

FULL = {
    "line": "4.1", "date": "10.11.2026", "dt": "10.11.2026 05:00:00",
    "total_outage_minutes": 450,
    "next_outage_time": "18:00", "next_outage_minutes": 240,
    "current_outage_time": "09:00", "current_outage_minutes": 150,
    "outages": [
        {"start": "06:00", "duration_minutes": 60},
        {"start": "09:00", "duration_minutes": 150},
        {"start": "18:00", "duration_minutes": 240},
    ],
}


def kyiv(*args):
    return datetime(*args, tzinfo=KYIV)


async def setup(hass, aioclient_mock, freezer, at, payload=FULL, entity=None, mode=None, state="off"):
    freezer.move_to(at)
    await hass.config.async_set_time_zone("Europe/Kyiv")
    hass.config.language = "uk"
    aioclient_mock.get(URL, json=payload)
    data = {"line": "4.1", "interval": 30}
    if entity:
        hass.states.async_set(entity, state)
        data["power_entity"] = entity
    if mode:
        data["power_mode"] = mode
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def uid(hass, entry, platform, key):
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")


async def tick(hass, freezer, at, state=None, entity=FLAG):
    freezer.move_to(at)
    if state is not None:
        hass.states.async_set(entity, state)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def events(hass, cal, start="2026-11-10T00:00:00+02:00", end="2026-11-11T00:00:00+02:00"):
    resp = await hass.services.async_call(
        "calendar", "get_events", {"entity_id": cal, "start_date_time": start, "end_date_time": end},
        blocking=True, return_response=True)
    return [(e["start"][:16], e["end"][11:16], e["summary"]) for e in resp[cal]["events"]]


def summary(evs, hhmm):
    return next(s for st, _, s in evs if st[11:] == hhmm)


# ---- sensors (branch with typed sensors) and the attributes the clock card needs ----------

async def test_typed_sensors_and_clock_card_attributes(hass, aioclient_mock, freezer):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 07:30:00+00:00")  # 09:30 Kyiv
    cur = hass.states.get(uid(hass, entry, "sensor", "current_outage_time"))
    assert dt_util.parse_datetime(cur.state) == kyiv(2026, 11, 10, 9, 0)
    assert hass.states.get(uid(hass, entry, "sensor", "current_outage_minutes")).state == "150"
    nxt = hass.states.get(uid(hass, entry, "sensor", "next_outage_time"))
    assert dt_util.parse_datetime(nxt.state) == kyiv(2026, 11, 10, 18, 0)
    a = nxt.attributes
    assert a["esco_field"] == "next_outage_time" and a["line"] == "4.1"
    assert a["schedule_status"] == "on"
    assert [o["duration_minutes"] for o in a["outages"]] == [60, 150, 240]
    assert dt_util.parse_datetime(a["outages"][1]["start"]) == kyiv(2026, 11, 10, 9, 0)
    assert a["schedule_updated"].startswith("2026-11-10T05:00:00")
    for key in ("line", "date", "next_outage_minutes", "total_outage_minutes", "power_restore"):
        s = hass.states.get(uid(hass, entry, "sensor", key))
        assert s.attributes["esco_field"] == key and s.attributes["line"] == "4.1", key
    assert hass.states.get(uid(hass, entry, "sensor", "line")).state == "4.1"


async def test_nothing_left_today_and_no_current_outage(hass, aioclient_mock, freezer):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 20:30:00+00:00")  # 22:30 Kyiv
    payload = {**FULL, "next_outage_time": None, "next_outage_minutes": None,
               "current_outage_time": None, "current_outage_minutes": None}
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=payload)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    nxt = hass.states.get(uid(hass, entry, "sensor", "next_outage_time"))
    assert nxt.state == "unknown" and nxt.attributes["schedule_status"] == "off"
    assert hass.states.get(uid(hass, entry, "sensor", "current_outage_time")).state == "unknown"


async def test_no_schedule_makes_schedule_sensors_unavailable(hass, aioclient_mock, freezer):
    freezer.move_to("2026-11-10 07:30:00+00:00")
    await hass.config.async_set_time_zone("Europe/Kyiv")
    aioclient_mock.get(URL, json={"line": "4.1", "error": "no schedule"}, status=404)
    entry = MockConfigEntry(domain=DOMAIN, data={"line": "4.1", "interval": 30})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(uid(hass, entry, "sensor", "next_outage_time")).state == "unavailable"
    assert hass.states.get(uid(hass, entry, "sensor", "line")).state == "4.1"
    assert hass.states.get(uid(hass, entry, "binary_sensor", "power_available")).state == "unavailable"
    assert hass.states.get(uid(hass, entry, "binary_sensor", "next_outage_exists")).state == "unavailable"


# ---- binary sensors and exact updates at the edges of the outages --------------------------

async def test_power_available_flips_exactly_at_the_edges_without_polling(hass, aioclient_mock, freezer):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:59:00+00:00")   # 08:59 Kyiv
    power = uid(hass, entry, "binary_sensor", "power_available")
    restore = uid(hass, entry, "sensor", "power_restore")
    assert hass.states.get(power).state == "on"
    assert dt_util.parse_datetime(hass.states.get(restore).state) == kyiv(2026, 11, 10, 9, 0) + timedelta(hours=2, minutes=30)

    await tick(hass, freezer, "2026-11-10 07:00:00+00:00")                            # 09:00:00
    assert hass.states.get(power).state == "off"
    assert dt_util.parse_datetime(hass.states.get(restore).state) == kyiv(2026, 11, 10, 11, 30)
    assert aioclient_mock.call_count == 1, "the boundary must not cost an extra API request"
    await tick(hass, freezer, "2026-11-10 09:30:00+00:00")                            # 11:30:00 (regular polls ran meanwhile)
    assert hass.states.get(power).state == "on"
    # the kept "is there another outage" sensor is still there and still answers
    assert hass.states.get(uid(hass, entry, "binary_sensor", "next_outage_exists")).state == "on"


async def test_calendar_state_changes_on_the_boundary_too(hass, aioclient_mock, freezer):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:59:00+00:00")
    cal = uid(hass, entry, "calendar", "calendar")
    assert hass.states.get(cal).state == "off"
    await tick(hass, freezer, "2026-11-10 07:00:00+00:00")
    assert hass.states.get(cal).state == "on"


async def test_midnight_refreshes_the_schedule(hass, aioclient_mock, freezer):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 21:30:00+00:00")   # 23:30 Kyiv
    assert aioclient_mock.call_count == 1
    tomorrow = {"line": "4.1", "date": "11.11.2026", "total_outage_minutes": 60,
                "next_outage_time": "03:00", "next_outage_minutes": 60,
                "outages": [{"start": "03:00", "duration_minutes": 60}]}
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=tomorrow)
    await tick(hass, freezer, "2026-11-10 22:00:01+00:00")                            # 00:00:01 Kyiv, 11 Nov
    assert aioclient_mock.call_count == 1, "the new day must be fetched right at midnight"
    assert hass.states.get(uid(hass, entry, "sensor", "date")).state == "2026-11-11"


# ---- intervals of tomorrow with their own date --------------------------------------------

TOMORROW_TOO = {
    **FULL, "next_outage_time": "18:00", "next_outage_minutes": 240,
    "outages": FULL["outages"] + [{"date": "11.11.2026", "start": "02:00", "duration_minutes": 120}],
}


async def test_intervals_of_tomorrow_are_calendar_events_and_power_restore_looks_ahead(hass, aioclient_mock, freezer):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 20:30:00+00:00", payload=TOMORROW_TOO)  # 22:30
    cal = uid(hass, entry, "calendar", "calendar")
    evs = await events(hass, cal, "2026-11-10T00:00:00+02:00", "2026-11-12T00:00:00+02:00")
    assert [(s, e) for s, e, _ in evs][-1] == ("2026-11-11T02:00", "04:00")
    assert len(evs) == 4
    power = hass.states.get(uid(hass, entry, "binary_sensor", "power_available"))
    assert power.state == "on"
    restore = dt_util.parse_datetime(hass.states.get(uid(hass, entry, "sensor", "power_restore")).state)
    assert restore == kyiv(2026, 11, 11, 4, 0), "power is on now, the next outage is tomorrow 02:00-04:00"
    # the card still gets every interval, with the date of each one
    outages = hass.states.get(uid(hass, entry, "sensor", "next_outage_time")).attributes["outages"]
    assert dt_util.parse_datetime(outages[-1]["start"]) == kyiv(2026, 11, 11, 2, 0)


def test_interval_dates_are_validated():
    ok = decode({**TOMORROW_TOO}, "4.1")
    assert ok["outages"][-1]["start"].startswith("2026-11-11T02:00")
    legacy = decode({**FULL, "outages": [{"start": "06:00", "duration_minutes": 60}]}, "4.1")
    assert legacy["outages"][0]["start"].startswith("2026-11-10T06:00"), "no date: the response date applies"
    for bad in ("garbage", 20261111, "31.02.2026"):
        try:
            decode({**FULL, "outages": [{"date": bad, "start": "02:00", "duration_minutes": 60}]}, "4.1")
        except (ValueError, TypeError):
            continue
        raise AssertionError(f"accepted a bad interval date {bad!r}")


async def test_bad_interval_date_is_a_failed_update_not_a_crash(hass, aioclient_mock, freezer):
    freezer.move_to("2026-11-10 07:30:00+00:00")
    aioclient_mock.get(URL, json={**FULL, "outages": [{"date": "oops", "start": "02:00", "duration_minutes": 60}]})
    entry = MockConfigEntry(domain=DOMAIN, data={"line": "4.1", "interval": 30})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


# ---- an outage over midnight ----------------------------------------------------------------

def test_merge_plan_keeps_what_runs_into_the_day():
    day = kyiv(2026, 11, 11, 0, 0)
    late = (kyiv(2026, 11, 10, 23, 0), kyiv(2026, 11, 11, 1, 0))      # over midnight
    early = (kyiv(2026, 11, 10, 6, 0), kyiv(2026, 11, 10, 7, 0))      # a day earlier, over
    today = (kyiv(2026, 11, 11, 10, 0), kyiv(2026, 11, 11, 11, 0))
    now = kyiv(2026, 11, 11, 0, 10)
    got = merge_plan([early, late], [today], now, day)
    assert got == [late, today], "yesterday's finished interval goes, the one running into today stays whole"
    # stays whole on the following polls too (it must not be cut at 'now')
    assert merge_plan(got, [today], kyiv(2026, 11, 11, 0, 40), day) == [late, today]
    # and goes once its own day is over
    assert merge_plan(got, [], kyiv(2026, 11, 12, 0, 5), kyiv(2026, 11, 12, 0, 0)) == []


async def test_outage_over_midnight_stays_in_the_calendar_after_the_new_day_starts(hass, aioclient_mock, freezer):
    night = {"line": "4.1", "date": "10.11.2026", "total_outage_minutes": 120,
             "next_outage_time": "23:00", "next_outage_minutes": 120,
             "outages": [{"start": "23:00", "duration_minutes": 120}]}
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 21:00:00+00:00", payload=night)   # 23:00 Kyiv
    cal = uid(hass, entry, "calendar", "calendar")
    new_day = {"line": "4.1", "date": "11.11.2026", "total_outage_minutes": 60,
               "next_outage_time": "10:00", "next_outage_minutes": 60,
               "outages": [{"start": "10:00", "duration_minutes": 60}]}
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=new_day)
    await tick(hass, freezer, "2026-11-10 22:10:00+00:00")                                           # 00:10 Kyiv
    evs = await events(hass, cal, "2026-11-10T22:00:00+02:00", "2026-11-12T00:00:00+02:00")
    print(evs)
    assert [(s, e) for s, e, _ in evs] == [("2026-11-10T23:00", "01:00"), ("2026-11-11T10:00", "11:00")]
    assert hass.states.get(cal).state == "on", "00:10 is still inside the outage that began at 23:00"


# ---- the schedule maths of the other branch -----------------------------------------------------

def test_power_state_and_transitions():
    d = decode(FULL, "4.1")
    assert power_state(d, kyiv(2026, 11, 10, 8, 0)) == {
        "power_available": True, "next_outage": kyiv(2026, 11, 10, 9, 0), "power_restore": kyiv(2026, 11, 10, 11, 30)}
    assert power_state(d, kyiv(2026, 11, 10, 10, 0))["power_available"] is False
    assert power_state(d, kyiv(2026, 11, 10, 23, 0)) == {"power_available": True, "next_outage": None, "power_restore": None}
    assert next_transition(d, kyiv(2026, 11, 10, 8, 0)) == kyiv(2026, 11, 10, 9, 0)
    assert next_transition(d, kyiv(2026, 11, 10, 23, 0)) == kyiv(2026, 11, 11, 0, 0), "midnight is always a boundary"
    # touching intervals are one outage: no flicker in between
    glued = decode({**FULL, "total_outage_minutes": 120, "next_outage_time": None, "next_outage_minutes": None,
                    "current_outage_time": None, "current_outage_minutes": None, "outages": [
        {"start": "09:00", "duration_minutes": 60}, {"start": "10:00", "duration_minutes": 60}]}, "4.1")
    assert power_state(glued, kyiv(2026, 11, 10, 9, 59))["power_restore"] == kyiv(2026, 11, 10, 11, 0)
    # yesterday's schedule is only good for an outage still running past midnight
    old = decode({**FULL, "total_outage_minutes": 120, "next_outage_time": "23:00", "next_outage_minutes": 120,
                  "current_outage_time": None, "current_outage_minutes": None,
                  "outages": [{"start": "23:00", "duration_minutes": 120}]}, "4.1")
    assert power_state(old, kyiv(2026, 11, 11, 0, 30))["power_available"] is False
    assert power_state(old, kyiv(2026, 11, 11, 1, 30))["power_available"] is None
    # an announced total with no usable interval is "don't know", not "power is on"
    broken = decode({"line": "4.1", "date": "10.11.2026", "total_outage_minutes": 60, "outages": None,
                     "next_outage_time": None, "next_outage_minutes": None}, "4.1")
    assert power_state(broken, kyiv(2026, 11, 10, 8, 0))["power_available"] is None


# ---- cleaning up entities of builds that no longer exist ------------------------------------------

async def test_obsolete_entities_removed_but_the_next_outage_flag_is_kept(hass, aioclient_mock, freezer):
    freezer.move_to("2026-11-10 07:30:00+00:00")
    await hass.config.async_set_time_zone("Europe/Kyiv")
    aioclient_mock.get(URL, json=FULL)
    entry = MockConfigEntry(domain=DOMAIN, data={"line": "4.1", "interval": 30})
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    gone = [reg.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_next_outage", config_entry=entry),
            reg.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_outage_schedule", config_entry=entry)]
    stranger = reg.async_get_or_create("sensor", DOMAIN, "someone_elses_entity")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert all(reg.async_get(e.entity_id) is None for e in gone)
    assert reg.async_get(stranger.entity_id), "entities of other entries must not be touched"
    assert uid(hass, entry, "binary_sensor", "next_outage_exists"), "existing automations keep their sensor"


# ---- the entity as an explicit flag: on = outage, off = power present ----------------------------------

async def test_flag_mode_confirms_after_three_minutes_and_ends_on_off(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00", entity=FLAG, mode="switch_on")
    cal = uid(hass, entry, "calendar", "calendar")
    await tick(hass, freezer, "2026-11-10 07:01:00+00:00")
    assert summary(await events(hass, cal), "09:00") == "🟡 Відключення світла · 2 год 30 хв · світло є"

    await tick(hass, freezer, "2026-11-10 07:05:00+00:00", "on")                       # flag raised 09:05
    await tick(hass, freezer, "2026-11-10 07:07:30+00:00")
    assert summary(await events(hass, cal), "09:00") == "⚡ Відключення світла · 2 год 30 хв", "no verdict yet"
    await tick(hass, freezer, "2026-11-10 07:08:10+00:00")
    evs = await events(hass, cal)
    assert summary(evs, "09:00") == "🔴 Відключення світла · 2 год 30 хв · триває" and len(evs) == 3

    await tick(hass, freezer, "2026-11-10 08:00:00+00:00", "off")                      # 10:00 power is back
    evs = await events(hass, cal)
    assert summary(evs, "09:00") == "✅ Відключення світла · 2 год 30 хв · було" and len(evs) == 3
    # recorded from the moment the flag went on, not from when the 3 minutes were up
    [(start, end)] = entry.runtime_data.tracker.actual()
    assert start == datetime(2026, 11, 10, 7, 5, tzinfo=dt_util.UTC) and end == datetime(2026, 11, 10, 8, 0, tzinfo=dt_util.UTC)


async def test_flag_mode_a_short_pulse_is_ignored(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00", entity=FLAG, mode="switch_on")
    cal = uid(hass, entry, "calendar", "calendar")
    await tick(hass, freezer, "2026-11-10 12:00:00+00:00", "on")
    await tick(hass, freezer, "2026-11-10 12:02:00+00:00", "off")
    await tick(hass, freezer, "2026-11-10 12:10:00+00:00")
    assert not [e for e in await events(hass, cal) if "Позапланове" in e[2]]


async def test_flag_mode_unavailable_is_a_gap_not_an_outage(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00", entity=FLAG, mode="switch_on")
    cal = uid(hass, entry, "calendar", "calendar")
    await tick(hass, freezer, "2026-11-10 08:00:00+00:00", "unavailable")             # 10:00, inside 09:00-11:30
    await tick(hass, freezer, "2026-11-10 08:10:00+00:00")                            # well over 3 minutes
    evs = await events(hass, cal)
    assert not [e for e in evs if "Позапланове" in e[2]], "a lost signal is not an outage"
    assert summary(evs, "09:00").startswith("⚡"), "and it says nothing about the plan either"
    await tick(hass, freezer, "2026-11-10 09:00:00+00:00", "off")                     # signal back at 11:00
    await tick(hass, freezer, "2026-11-10 20:30:00+00:00")                            # 22:30, day over
    evs = await events(hass, cal)
    assert summary(evs, "09:00").startswith("⚡"), "the window overlaps the gap: no verdict"
    assert summary(evs, "18:00").startswith("❌"), "the evening window was fully observed: it did not happen"
    assert not [e for e in evs if "Позапланове" in e[2]]


async def test_flag_mode_outage_cut_by_a_lost_signal_ends_there(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00", entity=FLAG, mode="switch_on")
    cal = uid(hass, entry, "calendar", "calendar")
    await tick(hass, freezer, "2026-11-10 07:05:00+00:00", "on")
    await tick(hass, freezer, "2026-11-10 07:09:00+00:00")
    await tick(hass, freezer, "2026-11-10 07:30:00+00:00", "unavailable")
    await tick(hass, freezer, "2026-11-10 07:40:00+00:00")
    evs = await events(hass, cal)
    assert summary(evs, "09:00").startswith("✅"), "it did happen before the signal was lost"
    assert not [e for e in evs if "триває" in e[2]], "and is not claimed to be still going on"


async def test_default_mode_is_the_old_one_even_for_a_switch(hass, aioclient_mock, freezer, hass_storage):
    """A relay (a `switch` entity) that goes unavailable on power loss keeps working as before."""
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00", entity="switch.shelly_relay", state="on")
    assert entry.runtime_data.power_mode == "unavailable"
    cal = uid(hass, entry, "calendar", "calendar")
    await tick(hass, freezer, "2026-11-10 07:00:30+00:00", "unavailable", "switch.shelly_relay")
    await tick(hass, freezer, "2026-11-10 07:04:00+00:00")
    assert summary(await events(hass, cal), "09:00").startswith("🔴")
    await tick(hass, freezer, "2026-11-10 07:30:00+00:00", "on", "switch.shelly_relay")        # `on` = power is back
    assert summary(await events(hass, cal), "09:00").startswith("✅")


async def test_options_flow_offers_and_stores_the_mode(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    schema = result["data_schema"].schema
    assert "power_mode" in schema
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"line": "4.1", "interval": "30", "power_entity": FLAG, "power_mode": "switch_on"})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["power_mode"] == "switch_on" and entry.runtime_data.power_mode == "switch_on"
    assert entry.runtime_data.tracker.mode == "switch_on"
    # a form left at its defaults keeps the old behaviour
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"line": "4.1", "interval": "30", "power_entity": FLAG, "power_mode": "unavailable"})
    await hass.async_block_till_done()
    assert entry.runtime_data.power_mode == "unavailable"


async def test_initial_form_defaults_to_the_old_mode(hass, aioclient_mock):
    aioclient_mock.get(URL, json=FULL)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"line": "4.1", "interval": "30"})
    assert result["type"] == "create_entry"
    assert result["data"]["power_mode"] == "unavailable" and result["data"]["power_entity"] is None
