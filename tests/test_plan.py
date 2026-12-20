"""The server rewrites the schedule during the day and stops listing intervals that are over.
The calendar must keep showing what was planned earlier the same day."""
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.esco_outages.coordinator import plan_store_for

DOMAIN = "esco_outages"
URL = "https://www.esco.kr.ua/outages.php?line=4.1"
POWER = "switch.shelly_relay"
DAY = ("2026-11-10T00:00:00+02:00", "2026-11-11T00:00:00+02:00")

MORNING = {  # what the server said at 05:00
    "line": "4.1", "date": "10.11.2026", "total_outage_minutes": 450,
    "next_outage_time": "06:00", "next_outage_minutes": 60,
    "outages": [
        {"start": "06:00", "duration_minutes": 60},
        {"start": "09:00", "duration_minutes": 150},
        {"start": "18:00", "duration_minutes": 240},
    ],
}


def later(outages, date="10.11.2026", **extra):
    """A newer version of the schedule listing only the given outages."""
    first = outages[0] if outages else None
    return {
        "line": "4.1", "date": date, "total_outage_minutes": sum(o["duration_minutes"] for o in outages),
        "next_outage_time": first["start"] if first else None,
        "next_outage_minutes": first["duration_minutes"] if first else None,
        "outages": outages, **extra,
    }


EVENING_ONLY = later([{"start": "18:00", "duration_minutes": 240}])


async def setup(hass, aioclient_mock, freezer, at, payload=MORNING, power=None, status=200):
    freezer.move_to(at)
    await hass.config.async_set_time_zone("Europe/Kyiv")
    hass.config.language = "uk"
    aioclient_mock.get(URL, json=payload, status=status)
    data = {"line": "4.1", "interval": 30}
    if power:
        hass.states.async_set(POWER, "on")
        data["power_entity"] = POWER
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cal = er.async_get(hass).async_get_entity_id("calendar", DOMAIN, f"{entry.entry_id}_calendar")
    return entry, cal


async def new_schedule(hass, aioclient_mock, freezer, entry, at, payload, status=200):
    """The clock moves on and the next poll returns `payload`."""
    freezer.move_to(at)
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=payload, status=status)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def tick(hass, freezer, at, power=None):
    freezer.move_to(at)
    if power is not None:
        hass.states.async_set(POWER, power)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def events(hass, cal):
    resp = await hass.services.async_call(
        "calendar", "get_events", {"entity_id": cal, "start_date_time": DAY[0], "end_date_time": DAY[1]},
        blocking=True, return_response=True)
    return [(e["start"][11:16], e["end"][11:16], e["summary"]) for e in resp[cal]["events"]]


def spans(evs):
    return [(s, e) for s, e, _ in evs]


MORNING_SPANS = [("06:00", "07:00"), ("09:00", "11:30"), ("18:00", "22:00")]


async def test_update_that_drops_finished_intervals_keeps_them(hass, aioclient_mock, freezer):
    entry, cal = await setup(hass, aioclient_mock, freezer, "2026-11-10 03:00:00+00:00")  # 05:00 Kyiv
    assert spans(await events(hass, cal)) == MORNING_SPANS

    # 12:00 Kyiv: the server republished the day and now lists only what is still ahead
    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 10:00:00+00:00", EVENING_ONLY)
    evs = await events(hass, cal)
    print(evs)
    assert spans(evs) == MORNING_SPANS, "the morning outages disappeared from the calendar"
    assert evs[0][2] == "⚡ Відключення світла · 1 год"


async def test_several_updates_in_a_day(hass, aioclient_mock, freezer):
    entry, cal = await setup(hass, aioclient_mock, freezer, "2026-11-10 03:00:00+00:00")
    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 08:00:00+00:00",   # 10:00
                       later([{"start": "09:00", "duration_minutes": 150}, {"start": "18:00", "duration_minutes": 240}]))
    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 12:00:00+00:00",   # 14:00
                       EVENING_ONLY)
    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 17:00:00+00:00",   # 19:00
                       later([]))
    assert spans(await events(hass, cal))[:2] == MORNING_SPANS[:2]


async def test_future_interval_that_moved_or_was_cancelled_is_not_kept(hass, aioclient_mock, freezer):
    entry, cal = await setup(hass, aioclient_mock, freezer, "2026-11-10 03:00:00+00:00")
    # evening outage moved to 19:00-23:00 and the 09:00 one was cancelled, both still ahead at 05:30
    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 03:30:00+00:00",
                       later([{"start": "06:00", "duration_minutes": 60}, {"start": "19:00", "duration_minutes": 240}]))
    assert spans(await events(hass, cal)) == [("06:00", "07:00"), ("19:00", "23:00")]


async def test_interval_cut_short_while_in_progress(hass, aioclient_mock, freezer):
    entry, cal = await setup(hass, aioclient_mock, freezer, "2026-11-10 03:00:00+00:00")
    # 10:00 Kyiv: the 09:00-11:30 outage is in progress, the server now says it ends at 10:15
    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 08:00:00+00:00",
                       later([{"start": "09:00", "duration_minutes": 75}, {"start": "18:00", "duration_minutes": 240}]))
    assert ("09:00", "10:15") in spans(await events(hass, cal))


async def test_plan_survives_reload_and_restart(hass, aioclient_mock, freezer, hass_storage):
    entry, cal = await setup(hass, aioclient_mock, freezer, "2026-11-10 03:00:00+00:00")
    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 10:00:00+00:00", EVENING_ONLY)
    assert f"{DOMAIN}.{entry.entry_id}.plan" in hass_storage

    # HA restarts later in the day; the server keeps returning the shortened schedule
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    freezer.move_to("2026-11-10 10:30:00+00:00")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert spans(await events(hass, cal)) == MORNING_SPANS


async def test_new_day_starts_a_new_plan(hass, aioclient_mock, freezer):
    entry, cal = await setup(hass, aioclient_mock, freezer, "2026-11-10 03:00:00+00:00")
    tomorrow = later([{"start": "03:00", "duration_minutes": 120}], date="11.11.2026")
    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 22:30:00+00:00", tomorrow)  # 00:30 Kyiv
    resp = await hass.services.async_call(
        "calendar", "get_events",
        {"entity_id": cal, "start_date_time": "2026-11-10T00:00:00+02:00", "end_date_time": "2026-11-12T00:00:00+02:00"},
        blocking=True, return_response=True)
    got = [(e["start"][:16], e["end"][11:16]) for e in resp[cal]["events"]]
    assert got == [("2026-11-11T03:00", "05:00")], "yesterday's plan must not leak into the new day"


async def test_no_schedule_response_keeps_the_plan(hass, aioclient_mock, freezer):
    entry, cal = await setup(hass, aioclient_mock, freezer, "2026-11-10 03:00:00+00:00")
    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 10:00:00+00:00",
                       {"line": "4.1", "error": "no schedule"}, status=404)
    assert spans(await events(hass, cal)) == MORNING_SPANS


async def test_corrupt_plan_file_is_ignored(hass, aioclient_mock, freezer, hass_storage):
    freezer.move_to("2026-11-10 03:00:00+00:00")
    entry = MockConfigEntry(domain=DOMAIN, data={"line": "4.1", "interval": 30})
    hass_storage[f"{DOMAIN}.{entry.entry_id}.plan"] = {
        "version": 1, "minor_version": 1, "key": f"{DOMAIN}.{entry.entry_id}.plan",
        "data": {"date": "garbage", "plan": [["x"]]}}
    entry2, cal = None, None
    await hass.config.async_set_time_zone("Europe/Kyiv")
    aioclient_mock.get(URL, json=MORNING)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cal = er.async_get(hass).async_get_entity_id("calendar", DOMAIN, f"{entry.entry_id}_calendar")
    assert spans(await events(hass, cal)) == MORNING_SPANS


async def test_removing_the_entry_deletes_the_plan(hass, aioclient_mock, freezer, hass_storage):
    entry, cal = await setup(hass, aioclient_mock, freezer, "2026-11-10 03:00:00+00:00")
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{entry.entry_id}.plan" in hass_storage
    key = f"{DOMAIN}.{entry.entry_id}.plan"
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage


async def test_real_outage_in_a_vanished_window_stays_one_confirmed_event(hass, aioclient_mock, freezer, hass_storage):
    """09:00-11:30 really happened; later the server drops it. It must stay ✅ and must not
    turn into a separate "unplanned" event."""
    entry, cal = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00", power=True)  # 08:50 Kyiv
    await tick(hass, freezer, "2026-11-10 07:00:30+00:00", power="unavailable")   # 09:00:30
    await tick(hass, freezer, "2026-11-10 07:04:00+00:00")                        # confirmed
    await tick(hass, freezer, "2026-11-10 09:31:00+00:00", power="on")            # 11:31 power back

    await new_schedule(hass, aioclient_mock, freezer, entry, "2026-11-10 10:00:00+00:00", EVENING_ONLY)  # 12:00
    evs = await events(hass, cal)
    print(evs)
    assert [s for s in spans(evs) if s[0] == "09:00"] == [("09:00", "11:30")]
    assert next(t for s, _, t in evs if s == "09:00").startswith("✅")
    assert not [e for e in evs if "Позапланове" in e[2]], evs
