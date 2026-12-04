"""A stuck or restarting Home Assistant must not turn the monitored entity's drop into an outage."""
from datetime import datetime, timedelta, timezone

import pytest
from homeassistant.core import State
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.esco_outages.tracker import outage_state

from .test_glitch import DAY, EVENING
from .test_merge import events, setup, uid

U = timezone.utc
RELAY = "light.entrance_light"


@pytest.fixture(autouse=True)
def no_ha_guard():
    """Override of the conftest fixture: here the guard is the thing under test."""


def at(h, m=0, s=0):
    return datetime(2026, 12, 3, h, m, s, tzinfo=U)


class Run:
    """Moves time like Home Assistant would: small steps when healthy, one jump when stuck."""

    def __init__(self, hass, freezer, entry, now):
        self.hass, self.freezer, self.entry, self.now = hass, freezer, entry, now
        self.cal = uid(hass, entry, "calendar", "calendar")
        self.tracker = entry.runtime_data.tracker

    async def _go(self, to):
        self.now = to
        self.freezer.move_to(to)
        async_fire_time_changed(self.hass)
        await self.hass.async_block_till_done()

    async def healthy(self, until, step=10):
        while self.now < until:
            await self._go(min(self.now + timedelta(seconds=step), until))

    async def jump(self, to):
        await self._go(to)

    async def relay(self, state, attributes=None):
        self.hass.states.async_set(RELAY, state, attributes or {})
        await self.hass.async_block_till_done()

    async def window(self):
        evs = await events(self.hass, self.cal, *DAY)
        return next(e[2] for e in evs if e[0].endswith("19:00")), evs


async def start(hass, aioclient_mock, freezer, state="off"):
    entry = await setup(hass, aioclient_mock, freezer, "2026-12-03 16:50:00+00:00", EVENING, entity=RELAY, state=state)
    return Run(hass, freezer, entry, at(16, 50))


def unplanned(evs):
    return [e for e in evs if "Позапланове" in e[2]]


# ---- what the entity says ---------------------------------------------------------------------
def test_a_placeholder_written_by_home_assistant_is_not_a_drop():
    assert outage_state(State(RELAY, "unavailable")) is True
    assert outage_state(State(RELAY, "unavailable", {"restored": True})) is None
    assert outage_state(State(RELAY, "off", {"restored": True})) is False
    assert outage_state(None) is True


# ---- a stuck Home Assistant -------------------------------------------------------------------
async def test_a_healthy_home_assistant_leaves_no_gaps(hass, aioclient_mock, freezer, hass_storage):
    run = await start(hass, aioclient_mock, freezer)
    await run.healthy(at(19, 50))
    assert run.tracker._gaps == [] and run.tracker.actual() == []


async def test_a_drop_right_after_a_stall_is_not_an_outage(hass, aioclient_mock, freezer, hass_storage):
    """The evening of 3 December: Home Assistant hung, the relay dropped for 7 minutes."""
    run = await start(hass, aioclient_mock, freezer)
    await run.healthy(at(17, 30))
    await run.jump(at(17, 36))                        # six minutes of nothing
    await run.relay("unavailable")
    await run.healthy(at(17, 43))
    await run.relay("off")
    await run.healthy(at(18, 20))
    assert run.tracker.actual() == []
    window, evs = await run.window()
    assert window.startswith("⚡"), "no verdict is passed on a stretch that was not observed"
    assert not unplanned(evs)


async def test_the_same_drop_with_a_healthy_home_assistant_is_recorded(hass, aioclient_mock, freezer, hass_storage):
    run = await start(hass, aioclient_mock, freezer)
    await run.healthy(at(17, 30))
    await run.relay("unavailable")
    await run.healthy(at(17, 37))
    await run.relay("off")
    await run.healthy(at(18, 20))
    assert run.tracker.actual() == [(at(17, 30), at(17, 37))]
    window, evs = await run.window()
    assert window.startswith("🟡") and len(unplanned(evs)) == 1     # 7 minutes is a glitch, but a seen one


async def test_a_drop_that_was_still_counting_when_home_assistant_got_stuck(hass, aioclient_mock, freezer, hass_storage):
    run = await start(hass, aioclient_mock, freezer)
    await run.healthy(at(17, 30))
    await run.relay("unavailable")
    await run.healthy(at(17, 30, 30))
    await run.jump(at(17, 34))                        # the 3-minute timer was due at 17:33, inside the stall
    await run.healthy(at(17, 36))
    await run.relay("off")
    await run.healthy(at(18, 0))
    assert run.tracker.actual() == []


async def test_a_real_outage_after_a_stall_counts_from_when_things_settled(hass, aioclient_mock, freezer, hass_storage):
    run = await start(hass, aioclient_mock, freezer)
    await run.healthy(at(17, 30))
    await run.jump(at(17, 36))
    await run.relay("unavailable")
    await run.healthy(at(17, 40))
    assert run.tracker.actual() == [], "inside the settling period nothing is decided"
    await run.healthy(at(17, 50))
    assert run.tracker.actual() == [(at(17, 46), None)], "10 minutes after the stall + 3 minutes to confirm"
    await run.healthy(at(18, 30))
    window, _ = await run.window()
    assert window.startswith("🔴")                    # still down and it has been long enough


# ---- a restarting Home Assistant --------------------------------------------------------------
async def test_an_entity_that_is_down_at_start_is_not_an_outage_yet(hass, aioclient_mock, freezer, hass_storage):
    run = await start(hass, aioclient_mock, freezer, state="unavailable")
    await run.healthy(at(16, 56))
    await run.relay("off")                            # the integration connected after a few minutes
    await run.healthy(at(17, 30))
    assert run.tracker.actual() == []


async def test_an_entity_still_down_after_the_start_settled_is_an_outage(hass, aioclient_mock, freezer, hass_storage):
    run = await start(hass, aioclient_mock, freezer, state="unavailable")
    await run.healthy(at(17, 10))
    assert run.tracker.actual() == [(at(17, 0), None)], "10 minutes after the start + 3 to confirm; counted from 17:00"


async def test_a_placeholder_for_an_entity_that_is_not_loaded_is_not_an_outage(hass, aioclient_mock, freezer, hass_storage):
    run = await start(hass, aioclient_mock, freezer)
    await run.healthy(at(17, 30))
    await run.relay("unavailable", {"restored": True})   # what Home Assistant writes while the integration is down
    await run.healthy(at(18, 0))
    await run.relay("off")
    await run.healthy(at(18, 10))
    assert run.tracker.actual() == []
    window, evs = await run.window()
    assert not window.startswith("✅") and not unplanned(evs)


async def test_the_same_half_hour_as_a_real_unavailable_is_an_outage(hass, aioclient_mock, freezer, hass_storage):
    run = await start(hass, aioclient_mock, freezer)
    await run.healthy(at(17, 30))
    await run.relay("unavailable")
    await run.healthy(at(18, 0))
    await run.relay("off")
    await run.healthy(at(18, 10))
    assert run.tracker.actual() == [(at(17, 30), at(18, 0))]
    window, _ = await run.window()
    assert window.startswith("✅")
