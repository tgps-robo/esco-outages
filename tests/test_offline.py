"""IPv4 transport and offline schedule behavior."""

from datetime import datetime
from socket import AF_INET
from unittest.mock import patch

import pytest
from aiohttp import ClientConnectionError
from custom_components.esco_outages.coordinator import ScheduleUnavailable, fetch
from custom_components.esco_outages.schedule import TZ, cached_schedule, decode
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .test_plan import DOMAIN, EVENING_ONLY, MORNING, URL, new_schedule, setup

START = "2026-11-10 03:00:00+00:00"


def disconnect(mock, error=None):
    mock.clear_requests()
    mock.get(URL, exc=error or ClientConnectionError("Network unreachable"))


async def test_ipv4_and_live_validation(hass, aioclient_mock):
    disconnect(aioclient_mock)
    with patch(
        "custom_components.esco_outages.coordinator.async_get_clientsession",
        wraps=async_get_clientsession,
    ) as session:
        with pytest.raises(ScheduleUnavailable):
            await fetch(hass, "4.1")
        session.assert_called_once_with(hass, family=AF_INET)


@pytest.mark.parametrize(
    "error", [ClientConnectionError("Network unreachable"), TimeoutError()]
)
async def test_cache_and_recovery(hass, aioclient_mock, freezer, error):
    entry, _ = await setup(hass, aioclient_mock, freezer, START)
    coord = entry.runtime_data
    previous = coord.data["last_poll"]
    entity = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_next_outage_time"
    )
    assert hass.states.get(entity).attributes["schedule_cached"] is False
    disconnect(aioclient_mock, error)
    freezer.move_to("2026-11-10 04:10:00+00:00")
    await coord.async_refresh()
    assert coord.last_update_success
    assert coord.data["current_outage_time"].hour == 6
    assert coord.data["next_outage_time"].hour == 9
    attrs = hass.states.get(entity).attributes
    assert attrs["last_poll"] == previous
    assert attrs["schedule_cached"] is True
    assert attrs["outages"] == decode(MORNING, "4.1")["outages"]
    freezer.move_to("2026-11-10 05:00:00+00:00")
    coord._cancel_transition()
    coord._handle_transition(None)
    assert coord.data["current_outage_time"] is None
    assert coord.data["schedule_cached"]
    await new_schedule(
        hass, aioclient_mock, freezer, entry, "2026-11-10 05:15:00+00:00", EVENING_ONLY
    )
    assert not coord.data["schedule_cached"]
    assert coord.data["last_poll"] != previous
    assert coord.data["next_outage_time"].hour == 18


async def test_offline_reload_and_removal(hass, aioclient_mock, freezer, hass_storage):
    entry, _ = await setup(hass, aioclient_mock, freezer, START)
    key = f"{DOMAIN}.{entry.entry_id}.schedule"
    previous = entry.runtime_data.data["last_poll"]
    disconnect(aioclient_mock)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.data["schedule_cached"]
    assert entry.runtime_data.data["last_poll"] == previous
    assert key in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage


@pytest.mark.parametrize(
    "status,body",
    [
        (404, {"line": "4.1", "error": "no schedule"}),
        (200, {"line": "4.1", "date": None}),
    ],
)
async def test_withdrawal_clears_cache(
    hass, aioclient_mock, freezer, hass_storage, status, body
):
    entry, _ = await setup(hass, aioclient_mock, freezer, START)
    await new_schedule(hass, aioclient_mock, freezer, entry, START, body, status)
    assert not entry.runtime_data.data["schedule_available"]
    assert f"{DOMAIN}.{entry.entry_id}.schedule" not in hass_storage
    disconnect(aioclient_mock)
    await entry.runtime_data.async_refresh()
    assert not entry.runtime_data.last_update_success


async def test_only_transient_errors_use_cache(hass, aioclient_mock, freezer):
    entry, _ = await setup(hass, aioclient_mock, freezer, START)
    await new_schedule(hass, aioclient_mock, freezer, entry, START, {}, 503)
    assert entry.runtime_data.data["schedule_cached"]
    for body, status in [({}, 403), ({"line": "2.1"}, 200)]:
        await new_schedule(hass, aioclient_mock, freezer, entry, START, body, status)
        assert not entry.runtime_data.last_update_success


async def test_cache_expires_at_midnight(hass, aioclient_mock, freezer):
    entry, _ = await setup(hass, aioclient_mock, freezer, START)
    disconnect(aioclient_mock)
    freezer.move_to("2026-11-10 22:00:00+00:00")
    await entry.runtime_data.async_refresh()
    assert not entry.runtime_data.last_update_success


def test_only_active_cross_midnight_outage_carries_over():
    data = decode(
        dict(MORNING, outages=[{"start": "23:00", "duration_minutes": 120}]), "4.1"
    )
    now = datetime(2026, 11, 11, 0, 30, tzinfo=TZ)
    result = cached_schedule(data, now)
    assert result["current_outage_time"].hour == 23
    assert result["next_outage_time"] is None
    assert cached_schedule(data, now.replace(hour=1, minute=0)) is None
    assert cached_schedule(None, now) is None


@pytest.mark.parametrize(
    "bad",
    [
        {
            "payload": dict(MORNING, line="2.1"),
            "last_poll": "2026-11-10T03:00:00+00:00",
        },
        {"payload": MORNING, "last_poll": "not a timestamp"},
        {"payload": {"line": "4.1", "date": "invalid"}},
    ],
)
async def test_never_load_damaged_or_other_line(
    hass, aioclient_mock, freezer, hass_storage, bad
):
    entry, _ = await setup(hass, aioclient_mock, freezer, START)
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass_storage[f"{DOMAIN}.{entry.entry_id}.schedule"]["data"] = bad
    disconnect(aioclient_mock)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state.value == "setup_retry"


async def test_empty_day_is_valid(hass, aioclient_mock, freezer):
    entry, _ = await setup(
        hass,
        aioclient_mock,
        freezer,
        START,
        {"date": "10.11.2026", "line": "4.1", "total_outage_minutes": 0, "outages": []},
    )
    disconnect(aioclient_mock)
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data["schedule_cached"]
    assert entry.runtime_data.data["total_outage_minutes"] == 0
    assert entry.runtime_data.data["next_outage_time"] is None
