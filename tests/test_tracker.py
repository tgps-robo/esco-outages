from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

DOMAIN = "esco_outages"
URL = "https://www.esco.kr.ua/outages.php?line=4.1"
POWER = "switch.shelly_relay"
DAY = ("2026-11-10T00:00:00+02:00", "2026-11-11T00:00:00+02:00")

# Planned (Kyiv, UTC+2): 06:00-07:00, 09:00-11:30, 18:00-22:00  =  UTC 04-05, 07:00-09:30, 16-20
FULL = {
    "line": "4.1", "date": "10.11.2026", "total_outage_minutes": 450,
    "next_outage_time": "18:00", "next_outage_minutes": 240,
    "outages": [
        {"start": "06:00", "duration_minutes": 60},
        {"start": "09:00", "duration_minutes": 150},
        {"start": "18:00", "duration_minutes": 240},
    ],
}


async def prepare(hass, aioclient_mock, freezer, at, power="on", payload=FULL):
    freezer.move_to(at)
    await hass.config.async_set_time_zone("Europe/Kyiv")
    hass.config.language = "uk"
    aioclient_mock.get(URL, json=payload)
    hass.states.async_set(POWER, power)


async def setup(hass, aioclient_mock, freezer, at, power="on", with_power=True, payload=FULL):
    await prepare(hass, aioclient_mock, freezer, at, power, payload)
    data = {"line": "4.1", "interval": 30}
    if with_power:
        data["power_entity"] = POWER
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def cal_id(hass, entry):
    return er.async_get(hass).async_get_entity_id("calendar", DOMAIN, f"{entry.entry_id}_calendar")


async def events(hass, cal, window=DAY):
    resp = await hass.services.async_call(
        "calendar", "get_events", {"entity_id": cal, "start_date_time": window[0], "end_date_time": window[1]},
        blocking=True, return_response=True)
    return [(e["start"][11:16], e["end"][11:16], e["summary"]) for e in resp[cal]["events"]]


async def at(hass, freezer, when, power=None):
    """Move the clock, optionally flip the power entity, let timers fire."""
    freezer.move_to(when)
    if power is not None:
        hass.states.async_set(POWER, power)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def summary(evs, hhmm):
    return next(s for st, _, s in evs if st == hhmm)


async def test_planned_outage_confirmed_ended_and_one_event_only(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00")  # 08:50 Kyiv
    cal = cal_id(hass, entry)
    assert len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)) == 11  # 8 sensors + 2 binary sensors + 1 calendar, no 2nd calendar

    evs = await events(hass, cal)
    # 06:00 window ended before tracking started -> nothing can be concluded, no "не було"
    assert summary(evs, "06:00") == "⚡ Відключення світла · 1 год"

    await at(hass, freezer, "2026-11-10 07:01:00+00:00")  # 09:01, inside window, power on
    assert summary(await events(hass, cal), "09:00") == "🟡 Відключення світла · 2 год 30 хв · світло є"

    await at(hass, freezer, "2026-11-10 07:05:00+00:00", power="unavailable")  # grid lost at 09:05
    await at(hass, freezer, "2026-11-10 07:07:30+00:00")                         # only 2.5 min
    # the device is down but not for 3 minutes yet: no verdict either way. It must neither
    # confirm the outage (🔴) nor claim "power is on" (🟡) while the relay is unavailable.
    assert summary(await events(hass, cal), "09:00") == "⚡ Відключення світла · 2 год 30 хв", "no verdict before 3 minutes"

    await at(hass, freezer, "2026-11-10 07:08:10+00:00")                         # > 3 min
    evs = await events(hass, cal)
    print(evs)
    assert summary(evs, "09:00") == "🔴 Відключення світла · 2 год 30 хв · триває"
    assert len(evs) == 3, "a planned outage that really happened is ONE event, not two"
    assert hass.states.get(cal).state == "on"

    await at(hass, freezer, "2026-11-10 08:00:00+00:00", power="on")             # power back 10:00
    evs = await events(hass, cal)
    assert summary(evs, "09:00") == "✅ Відключення світла · 2 год 30 хв · було"
    assert len(evs) == 3

    await at(hass, freezer, "2026-11-10 20:30:00+00:00")                         # 22:30, evening window passed
    evs = await events(hass, cal)
    print(evs)
    assert summary(evs, "18:00") == "❌ Відключення світла · 4 год · не було"
    assert summary(evs, "09:00").startswith("✅") and len(evs) == 3


async def test_unplanned_outage_appears_and_grows(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 09:50:00+00:00")  # 11:50 Kyiv
    cal = cal_id(hass, entry)
    await at(hass, freezer, "2026-11-10 10:00:00+00:00", power="unavailable")        # 12:00 - nothing planned
    await at(hass, freezer, "2026-11-10 10:02:00+00:00")
    assert not any("Позапланове" in s for _, _, s in await events(hass, cal)), "not before 3 minutes"

    await at(hass, freezer, "2026-11-10 10:03:10+00:00")
    evs = await events(hass, cal)
    print(evs)
    assert [e for e in evs if "Позапланове" in e[2]] == [("12:00", "12:04", "🔴 Позапланове відключення · 3 хв · триває")]
    assert hass.states.get(cal).state == "on"
    assert hass.states.get(cal).attributes["message"].startswith("🔴 Позапланове")

    await at(hass, freezer, "2026-11-10 10:30:00+00:00", power="on")
    evs = await events(hass, cal)
    assert ("12:00", "12:30", "🔴 Позапланове відключення · 30 хв") in evs
    assert hass.states.get(cal).state == "off"
    # tracking began at 11:50, after the morning window was over: no verdict on it, neither "було" nor "не було"
    assert summary(evs, "09:00") == "⚡ Відключення світла · 2 год 30 хв"


async def test_overrun_shows_only_the_tail(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00")
    cal = cal_id(hass, entry)
    await at(hass, freezer, "2026-11-10 07:05:00+00:00", power="unavailable")
    await at(hass, freezer, "2026-11-10 07:08:10+00:00")
    await at(hass, freezer, "2026-11-10 10:30:00+00:00", power="on")  # off until 12:30, plan ended 11:30
    evs = await events(hass, cal)
    print(evs)
    assert summary(evs, "09:00") == "✅ Відключення світла · 2 год 30 хв · було"
    assert ("11:30", "12:30", "🔴 Позапланове відключення · 1 год") in evs
    assert len(evs) == 4


async def test_small_overrun_is_noise(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00")
    cal = cal_id(hass, entry)
    await at(hass, freezer, "2026-11-10 07:05:00+00:00", power="unavailable")
    await at(hass, freezer, "2026-11-10 07:08:10+00:00")
    await at(hass, freezer, "2026-11-10 09:32:00+00:00", power="on")  # 2 minutes past the plan's end
    evs = await events(hass, cal)
    assert len(evs) == 3 and summary(evs, "09:00").startswith("✅")


async def test_short_blips_are_ignored(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 09:50:00+00:00")
    cal = cal_id(hass, entry)
    await at(hass, freezer, "2026-11-10 10:10:00+00:00", power="unavailable")
    await at(hass, freezer, "2026-11-10 10:11:50+00:00")                 # 1m50s down: timers run, nothing yet
    await at(hass, freezer, "2026-11-10 10:12:00+00:00", power="on")     # back after 2 min
    await at(hass, freezer, "2026-11-10 10:20:00+00:00")
    assert len(await events(hass, cal)) == 3


async def test_unknown_counts_as_outage_too(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 09:50:00+00:00")
    cal = cal_id(hass, entry)
    await at(hass, freezer, "2026-11-10 10:10:00+00:00", power="unknown")
    await at(hass, freezer, "2026-11-10 10:10:30+00:00", power="unavailable")  # down -> down must not restart the delay
    await at(hass, freezer, "2026-11-10 10:13:05+00:00")
    assert sum("Позапланове" in s for _, _, s in await events(hass, cal)) == 1


async def test_history_survives_reload_and_open_outage_continues(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 09:50:00+00:00")
    cal = cal_id(hass, entry)
    await at(hass, freezer, "2026-11-10 10:00:00+00:00", power="unavailable")
    await at(hass, freezer, "2026-11-10 10:03:10+00:00")

    # reload (e.g. options changed) while the power is still off
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    freezer.move_to("2026-11-10 10:03:20+00:00")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    un = [e for e in await events(hass, cal) if "Позапланове" in e[2]]
    assert len(un) == 1 and un[0][0] == "12:00" and "триває" in un[0][2], un

    await at(hass, freezer, "2026-11-10 10:30:00+00:00", power="on")
    assert ("12:00", "12:30", "🔴 Позапланове відключення · 30 хв") in await events(hass, cal)


async def test_outage_ended_while_ha_was_stopped(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 09:50:00+00:00")
    cal = cal_id(hass, entry)
    await at(hass, freezer, "2026-11-10 10:05:00+00:00", power="unavailable")
    await at(hass, freezer, "2026-11-10 10:08:10+00:00")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    hass.states.async_set(POWER, "on")           # power returned while "HA was down"
    freezer.move_to("2026-11-10 11:00:00+00:00")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    un = [e for e in await events(hass, cal) if "Позапланове" in e[2]]
    assert un == [("12:05", "13:00", "🔴 Позапланове відключення · 55 хв")], un  # closed at the latest possible moment


async def test_yesterdays_outage_is_not_shown(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-09 10:00:00+00:00")  # the day before the schedule's date
    cal = cal_id(hass, entry)
    await at(hass, freezer, "2026-11-09 10:05:00+00:00", power="unavailable")
    await at(hass, freezer, "2026-11-09 10:09:00+00:00")
    await at(hass, freezer, "2026-11-09 10:30:00+00:00", power="on")
    wide = ("2026-11-09T00:00:00+02:00", "2026-11-11T00:00:00+02:00")
    assert not any("Позапланове" in s for _, _, s in await events(hass, cal, wide)), \
        "without yesterday's schedule a planned outage could not be told from an unplanned one"


async def _gap_scenario(hass, aioclient_mock, freezer, back_at):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00")
    cal = cal_id(hass, entry)
    # quick reload: no gap, the 09:00 window is still verifiable
    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.move_to("2026-11-10 06:50:30+00:00")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await at(hass, freezer, "2026-11-10 07:30:00+00:00")
    assert summary(await events(hass, cal), "09:00").startswith("🟡")

    # the integration is not running from 07:30Z until `back_at`
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    freezer.move_to(back_at)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await at(hass, freezer, "2026-11-10 20:30:00+00:00")
    return await events(hass, cal)


async def test_gap_that_ends_before_a_window_does_not_hide_it(hass, aioclient_mock, freezer, hass_storage):
    evs = await _gap_scenario(hass, aioclient_mock, freezer, "2026-11-10 15:00:00+00:00")
    print(evs)
    # the 09:00 window lies inside the gap -> no "не було" claim could be trusted
    assert "не було" not in summary(evs, "09:00") and summary(evs, "09:00").startswith("⚡")
    # the 18:00 window (16:00-20:00Z) starts after the gap ended -> fully verified
    assert summary(evs, "18:00") == "❌ Відключення світла · 4 год · не було"


async def test_gap_overlapping_a_window_makes_it_inconclusive(hass, aioclient_mock, freezer, hass_storage):
    evs = await _gap_scenario(hass, aioclient_mock, freezer, "2026-11-10 16:40:00+00:00")
    print(evs)
    # back at 16:40Z, i.e. after the 16:00Z window started: it was partly unobserved
    assert summary(evs, "18:00") == "⚡ Відключення світла · 4 год"


async def test_options_flow_set_and_clear(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00", with_power=False)
    cal = cal_id(hass, entry)
    assert summary(await events(hass, cal), "09:00") == "⚡ Відключення світла · 2 год 30 хв"

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    assert "power_entity" in result["data_schema"].schema
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"line": "4.1", "interval": "30", "power_entity": POWER})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["power_entity"] == POWER
    await at(hass, freezer, "2026-11-10 07:30:00+00:00")
    assert summary(await events(hass, cal_id(hass, entry)), "09:00").startswith("🟡")

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"line": "4.1", "interval": "30"})   # field left empty
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["power_entity"] is None
    assert summary(await events(hass, cal_id(hass, entry)), "09:00") == "⚡ Відключення світла · 2 год 30 хв"


async def test_calendar_left_over_from_1_4_0_is_removed(hass, aioclient_mock, freezer, hass_storage):
    await prepare(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00")
    entry = MockConfigEntry(domain=DOMAIN, data={"line": "4.1", "interval": 30, "power_entity": POWER})
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    old = reg.async_get_or_create("calendar", DOMAIN, f"{entry.entry_id}_actual_calendar", config_entry=entry)
    assert reg.async_get(old.entity_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert reg.async_get(old.entity_id) is None and hass.states.get(old.entity_id) is None
    assert cal_id(hass, entry), "the main calendar must remain"


async def test_initial_setup_form_has_the_field(hass, aioclient_mock):
    aioclient_mock.get(URL, json=FULL)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert "power_entity" in result["data_schema"].schema
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"line": "4.1", "interval": "30", "power_entity": POWER})
    assert result["type"] == "create_entry" and result["data"]["power_entity"] == POWER


async def test_unplanned_outage_does_not_hide_a_refuted_plan(hass, aioclient_mock, freezer, hass_storage):
    entry = await setup(hass, aioclient_mock, freezer, "2026-11-10 06:50:00+00:00")   # tracking from 08:50
    cal = cal_id(hass, entry)
    await at(hass, freezer, "2026-11-10 09:40:00+00:00", power="unavailable")        # 11:40, after the 09:00-11:30 window
    await at(hass, freezer, "2026-11-10 09:44:00+00:00")
    evs = await events(hass, cal)
    print(evs)
    assert summary(evs, "09:00") == "❌ Відключення світла · 2 год 30 хв · не було"   # planned one refuted ...
    assert summary(evs, "11:40").startswith("🔴 Позапланове")                         # ... and a real one shown
