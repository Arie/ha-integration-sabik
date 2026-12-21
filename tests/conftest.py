"""Shared test fixtures."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import MqttMockHAClient

from custom_components.sabik.const import (
    CONF_BAUDRATE,
    CONF_PARITY,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
    CONF_SLAVE,
    CONF_TRANSPORT,
    DOMAIN,
)

from .fake_client import FakeSabikClient


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Allow Home Assistant to load the custom integration under test."""


@pytest.fixture
def fake_client() -> FakeSabikClient:
    return FakeSabikClient()


@pytest.fixture
def setup_integration(
    hass: HomeAssistant, fake_client: FakeSabikClient
) -> Callable[..., Awaitable[MockConfigEntry]]:
    """Return a coroutine that sets up the entry; adjust fake_client first."""

    async def _setup(options: Mapping[str, Any] | None = None) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="Sabik",
            data={
                CONF_TRANSPORT: "serial",
                CONF_PORT: "/dev/serial/by-id/usb-FTDI_TEST-if00-port0",
                CONF_BAUDRATE: 19200,
                CONF_PARITY: "E",
                CONF_SLAVE: 1,
                CONF_SCAN_INTERVAL: 5,
            },
        )
        entry.add_to_hass(hass)
        if options is not None:
            hass.config_entries.async_update_entry(entry, options=dict(options))
        with patch(
            "custom_components.sabik.modbus.create_client", return_value=fake_client
        ):
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
        return entry

    return _setup


@pytest.fixture
async def mqtt_entry(hass: HomeAssistant, mqtt_mock: MqttMockHAClient) -> ConfigEntry:
    """A loaded MQTT config entry with a mocked broker."""
    return hass.config_entries.async_entries("mqtt")[0]
