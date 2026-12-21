"""Tests for the Sabik binary sensors."""

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_registry import RegistryEntryDisabler

from custom_components.sabik.controller import SETTLE_SECONDS

from .test_controller import clock  # noqa: F401

OLD_BINARY_SENSOR_IDS = [
    "binary_sensor.sabik_filter_alarm",
    "binary_sensor.sabik_extract_fan_alarm",
    "binary_sensor.sabik_supply_fan_alarm",
    "binary_sensor.sabik_summer_mode",
    "binary_sensor.sabik_boost_status",
]


@pytest.mark.parametrize("entity_id", OLD_BINARY_SENSOR_IDS)
async def test_entity_ids_match_bridge(
    hass: HomeAssistant, setup_integration, entity_id: str
) -> None:
    await setup_integration()

    assert hass.states.get(entity_id) is not None


async def test_boost_status_true_state(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    fake_client.di[29] = True  # observed on the unit: 1 = boost active
    await setup_integration()

    assert hass.states.get("binary_sensor.sabik_boost_status").state == "on"


async def test_alarm_is_problem_class(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    fake_client.di[1] = True
    await setup_integration()

    state = hass.states.get("binary_sensor.sabik_filter_alarm")
    assert state.state == "on"
    assert state.attributes["device_class"] == "problem"


async def test_fault_diagnostics_disabled_by_default(
    hass: HomeAssistant, setup_integration
) -> None:
    await setup_integration()

    registry = er.async_get(hass)
    for key in (
        "active_alarms",
        "extract_air_sensor_fault",
        "exhaust_air_sensor_fault",
        "outdoor_air_sensor_fault",
        "supply_air_sensor_fault",
    ):
        reg = registry.async_get(f"binary_sensor.sabik_{key}")
        assert reg is not None, key
        assert reg.disabled_by is RegistryEntryDisabler.INTEGRATION


@pytest.mark.parametrize(
    ("entity_id", "di"),
    [
        ("binary_sensor.sabik_automatic_bypass", 15),
        ("binary_sensor.sabik_boost_contact", 28),
    ],
)
async def test_unit_inputs(
    hass: HomeAssistant, setup_integration, fake_client, entity_id, di
) -> None:
    fake_client.di[di] = True
    await setup_integration()

    assert hass.states.get(entity_id).state == "on"
    assert er.async_get(hass).async_get(entity_id).disabled_by is None


async def test_drying_possible_on_off_and_unavailable(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entity_id = "binary_sensor.sabik_drying_possible"
    entry = await setup_integration()
    assert hass.states.get(entity_id).state == "unavailable"  # settling after startup
    clock.now += SETTLE_SECONDS
    await entry.runtime_data.async_refresh()
    assert hass.states.get(entity_id).state == "on"

    # Outdoor air as humid as the extract air leaves nothing to dry with.
    fake_client.ir[31] = fake_client.ir[29]
    fake_client.ir[27] = fake_client.ir[25]
    await entry.runtime_data.async_refresh()
    assert hass.states.get(entity_id).state == "off"

    fake_client.coil[17] = True  # snooze: outdoor readings are not usable
    await entry.runtime_data.async_refresh()
    assert hass.states.get(entity_id).state == "unavailable"
