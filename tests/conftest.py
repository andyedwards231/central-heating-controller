"""Shared fixtures for Central Heating Controller tests."""

import pytest

from custom_components.central_heating_controller.coordinator import ControllerCoordinator

pytest_plugins = "pytest_homeassistant_custom_component"

_PERIOD = "test_period"
_real_period = ControllerCoordinator._period


def set_period(hass, period: str | None) -> None:
    """Pretend the home is in this period, whatever the clock says; None for the real one."""
    hass.data[_PERIOD] = period


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable custom integrations in every test."""


@pytest.fixture(autouse=True)
def chosen_period(monkeypatch) -> None:
    """Let tests choose the period; the real clock is used until they do."""
    monkeypatch.setattr(
        ControllerCoordinator, "_period",
        lambda self, at: self.hass.data.get(_PERIOD) or _real_period(self, at),
    )
