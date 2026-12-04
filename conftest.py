import pathlib

import pytest

pytest_plugins = "pytest_homeassistant_custom_component"
MINE = str(pathlib.Path(__file__).parent / "custom_components")


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations):
    # The plugin ships its own `custom_components` test package; add ours to its search path.
    import custom_components

    if MINE not in list(custom_components.__path__):
        custom_components.__path__.append(MINE)
    yield


@pytest.fixture(autouse=True)
def no_ha_guard(monkeypatch):
    """Most tests jump through time in big steps; that would look like a stuck Home Assistant.

    The guard is switched off here and exercised for real in tests/test_guard.py (which overrides
    this fixture).
    """
    from custom_components.esco_outages import tracker

    monkeypatch.setattr(tracker, "HA_SETTLE", 0)
    monkeypatch.setattr(tracker, "STALL_LAG", 10 ** 9)
