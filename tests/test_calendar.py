from datetime import timedelta

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

DOMAIN = "esco_outages"
URL = "https://www.esco.kr.ua/outages.php?line=4.1"

FULL = {
    "line": "4.1", "date": "10.11.2026", "dt": "10.11.2026 06:00:00",
    "total_outage_minutes": 450,
    "next_outage_time": "18:00", "next_outage_minutes": 240,
    "current_outage_time": "09:00", "current_outage_minutes": 150,
    "outages": [
        {"start": "06:00", "duration_minutes": 60},
        {"start": "09:00", "duration_minutes": 150},
        {"start": "18:00", "duration_minutes": 240},
    ],
}


async def setup(hass, aioclient_mock, payload, status=200, now="2026-11-10 09:30:00"):
    await hass.config.async_set_time_zone("Europe/Kyiv")
    hass.config.language = "uk"
    aioclient_mock.get(URL, json=payload, status=status)
    entry = MockConfigEntry(domain=DOMAIN, data={"line": "4.1", "interval": 30})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reg = er.async_get(hass)
    cal = reg.async_get_entity_id("calendar", DOMAIN, f"{entry.entry_id}_calendar")
    assert cal, "calendar entity was not created"
    return entry, cal


async def get_events(hass, cal, start, end):
    resp = await hass.services.async_call(
        "calendar", "get_events",
        {"entity_id": cal, "start_date_time": start, "end_date_time": end},
        blocking=True, return_response=True)
    return resp[cal]["events"]


async def test_full_schedule(hass, aioclient_mock, freezer):
    freezer.move_to("2026-11-10 07:30:00+00:00")  # 09:30 Kyiv, inside 09:00-11:30
    entry, cal = await setup(hass, aioclient_mock, FULL)

    # 8 sensors (incl. power_restore) + 2 binary sensors + 1 calendar
    reg = er.async_get(hass)
    assert len(er.async_entries_for_config_entry(reg, entry.entry_id)) == 11

    state = hass.states.get(cal)
    print(cal, state.state, dict(state.attributes))
    assert state.state == "on"
    assert state.attributes["message"] == "⚡ Відключення світла · 2 год 30 хв"
    assert state.attributes["start_time"] == "2026-11-10 09:00:00"
    assert state.attributes["end_time"] == "2026-11-10 11:30:00"
    assert state.attributes["friendly_name"].endswith("Черга 4.1") or "4.1" in state.attributes["friendly_name"]

    events = await get_events(hass, cal, "2026-11-10T00:00:00+02:00", "2026-11-11T00:00:00+02:00")
    print([(e["start"], e["end"], e["summary"]) for e in events])
    assert [(e["start"], e["end"], e["summary"]) for e in events] == [
        ("2026-11-10T06:00:00+02:00", "2026-11-10T07:00:00+02:00", "⚡ Відключення світла · 1 год"),
        ("2026-11-10T09:00:00+02:00", "2026-11-10T11:30:00+02:00", "⚡ Відключення світла · 2 год 30 хв"),
        ("2026-11-10T18:00:00+02:00", "2026-11-10T22:00:00+02:00", "⚡ Відключення світла · 4 год"),
    ]

    # window filter: only the evening outage overlaps 17:00-19:00
    events = await get_events(hass, cal, "2026-11-10T17:00:00+02:00", "2026-11-10T19:00:00+02:00")
    assert len(events) == 1 and events[0]["start"].startswith("2026-11-10T18:00")
    # window touching the end edge exactly must not return the 09:00-11:30 outage
    events = await get_events(hass, cal, "2026-11-10T11:30:00+02:00", "2026-11-10T12:00:00+02:00")
    assert events == []


async def test_state_follows_time(hass, aioclient_mock, freezer):
    freezer.move_to("2026-11-10 07:30:00+00:00")  # 09:30 Kyiv
    entry, cal = await setup(hass, aioclient_mock, FULL)
    assert hass.states.get(cal).state == "on"

    freezer.move_to("2026-11-10 09:31:00+00:00")  # 11:31 Kyiv, outage just ended
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    s = hass.states.get(cal)
    print("after end:", s.state, s.attributes["message"], s.attributes["start_time"])
    assert s.state == "off"
    assert s.attributes["start_time"] == "2026-11-10 18:00:00"  # next one is announced

    freezer.move_to("2026-11-10 16:01:00+00:00")  # 18:01 Kyiv, evening outage began
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(cal).state == "on"

    freezer.move_to("2026-11-10 20:01:00+00:00")  # 22:01 Kyiv, nothing left today
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    s = hass.states.get(cal)
    assert s.state == "off" and "message" not in s.attributes


async def test_old_server_without_outages_list(hass, aioclient_mock, freezer):
    freezer.move_to("2026-11-10 07:30:00+00:00")
    payload = {k: v for k, v in FULL.items() if k != "outages"}
    entry, cal = await setup(hass, aioclient_mock, payload)
    events = await get_events(hass, cal, "2026-11-10T00:00:00+02:00", "2026-11-11T00:00:00+02:00")
    assert [e["summary"] for e in events] == ["⚡ Відключення світла · 2 год 30 хв", "⚡ Відключення світла · 4 год"]


async def test_no_schedule_for_today(hass, aioclient_mock, freezer):
    freezer.move_to("2026-11-10 07:30:00+00:00")
    entry, cal = await setup(hass, aioclient_mock, {"line": "4.1", "error": "no schedule"}, status=404)
    assert hass.states.get(cal).state == "off"
    assert await get_events(hass, cal, "2026-11-10T00:00:00+02:00", "2026-11-11T00:00:00+02:00") == []


async def test_languages_and_reload(hass, aioclient_mock, freezer):
    freezer.move_to("2026-11-10 07:30:00+00:00")
    entry, cal = await setup(hass, aioclient_mock, FULL)
    hass.config.language = "en"
    ev = await get_events(hass, cal, "2026-11-10T09:00:00+02:00", "2026-11-10T10:00:00+02:00")
    assert ev[0]["summary"] == "⚡ Power outage · 2 h 30 min"
    hass.config.language = "ru"
    ev = await get_events(hass, cal, "2026-11-10T09:00:00+02:00", "2026-11-10T10:00:00+02:00")
    assert ev[0]["summary"] == "⚡ Отключение света · 2 ч 30 мин"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(cal).state == "unavailable"
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(cal).state == "on"
