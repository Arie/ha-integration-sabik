"""Tests for the Sabik sensors."""

import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_registry import RegistryEntryDisabler
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.sabik.controller import SETTLE_SECONDS

from .test_controller import CO2, CO2_OPTIONS, clock, _spiking  # noqa: F401
from .test_migration import OLD_ENTITIES

OLD_SENSOR_IDS = [
    "sensor.sabik_extract_air_temperature",
    "sensor.sabik_exhaust_air_temperature",
    "sensor.sabik_outdoor_air_temperature",
    "sensor.sabik_supply_air_temperature",
    "sensor.sabik_rh_extract_air",
    "sensor.sabik_rh_exhaust_air",
    "sensor.sabik_rh_outdoor_air",
    "sensor.sabik_rh_supply_air",
    "sensor.sabik_voltage_extract_motor",
    "sensor.sabik_voltage_supply_motor",
    "sensor.sabik_rpm_extract_motor",
    "sensor.sabik_rpm_supply_motor",
    "sensor.sabik_bypass_valve_position",
    "sensor.sabik_current_work_mode",
    "sensor.sabik_defrost_status",
    "sensor.sabik_selected_air_volume",
    "sensor.sabik_min_outdoor_temperature_for_bypass",
    "sensor.sabik_min_extract_temperature_for_bypass",
    "sensor.sabik_min_temperature_difference_for_bypass",
]


@pytest.mark.parametrize("entity_id", OLD_SENSOR_IDS)
async def test_entity_ids_match_bridge(
    hass: HomeAssistant, setup_integration, entity_id: str
) -> None:
    await setup_integration()

    assert hass.states.get(entity_id) is not None


@pytest.mark.parametrize("entity_id", [entity_id for entity_id, _ in OLD_ENTITIES])
async def test_entity_ids_english_on_dutch_instance(
    hass: HomeAssistant, setup_integration, entity_id: str
) -> None:
    hass.config.language = "nl"
    await setup_integration()

    assert hass.states.get(entity_id) is not None


async def test_names_dutch_on_dutch_instance(
    hass: HomeAssistant, setup_integration
) -> None:
    hass.config.language = "nl"
    await setup_integration()

    state = hass.states.get("sensor.sabik_extract_air_temperature")
    assert state.attributes["friendly_name"] == "Sabik Afvoerluchttemperatuur"


async def test_states_and_units(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    fake_client.ir[27] = 65531
    fake_client.ir[59] = 45
    fake_client.ir[90] = 12
    await setup_integration()

    state = hass.states.get("sensor.sabik_extract_air_temperature")
    assert state.state == "21.5"
    assert state.attributes["unit_of_measurement"] == "°C"
    assert hass.states.get("sensor.sabik_outdoor_air_temperature").state == "-0.5"
    rpm = hass.states.get("sensor.sabik_rpm_extract_motor")
    assert rpm.state == "1200"
    assert rpm.attributes["unit_of_measurement"] == "RPM"
    volt = hass.states.get("sensor.sabik_voltage_extract_motor")
    assert volt.state == "4.5"
    assert volt.attributes["unit_of_measurement"] == "V"
    assert hass.states.get("sensor.sabik_current_work_mode").state == "week_program_4"
    assert hass.states.get("sensor.sabik_selected_air_volume").state == "1"
    assert "unit_of_measurement" not in hass.states.get(
        "sensor.sabik_selected_air_volume"
    ).attributes


async def test_diagnostics_disabled_by_default(
    hass: HomeAssistant, setup_integration
) -> None:
    entry = await setup_integration()

    registry = er.async_get(hass)
    for key in ("communication_error", "unit_clock"):
        reg = registry.async_get(f"sensor.sabik_{key}")
        assert reg is not None, key
        assert reg.config_entry_id == entry.entry_id
        assert reg.disabled_by is RegistryEntryDisabler.INTEGRATION


async def test_motor_voltage_shows_one_decimal(
    hass: HomeAssistant, setup_integration
) -> None:
    await setup_integration()

    entry = er.async_get(hass).async_get("sensor.sabik_voltage_extract_motor")
    assert entry.options["sensor"]["suggested_display_precision"] == 1


async def test_unit_clock_is_local_time(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    entry = await setup_integration()
    registry = er.async_get(hass)
    reg = registry.async_get("sensor.sabik_unit_clock")
    registry.async_update_entity(reg.entity_id, disabled_by=None)
    with patch("custom_components.sabik.modbus.create_client", return_value=fake_client):
        await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    # Fake clock is 2026-11-07 12:30:00 local (CET, UTC+1).
    assert hass.states.get("sensor.sabik_unit_clock").state == "2026-11-07T11:30:00+00:00"


async def test_unavailable_on_connection_loss(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    await setup_integration()
    fake_client.fail = True
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()

    assert hass.states.get("sensor.sabik_extract_air_temperature").state == "unavailable"


REASON = "sensor.sabik_demand_reason"


async def test_demand_reason_unavailable_when_inactive(
    hass: HomeAssistant, setup_integration
) -> None:
    await setup_integration()

    assert hass.states.get(REASON).state == "unavailable"


async def test_demand_reason_states(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    hass.states.async_set(CO2, "500")
    entry = await setup_integration(CO2_OPTIONS)
    await entry.runtime_data.async_set_demand_mode()
    assert hass.states.get(REASON).state == "none"

    hass.states.async_set(CO2, "900")
    await entry.runtime_data.async_refresh()
    assert hass.states.get(REASON).state == "co2"


async def test_demand_reason_humidity_spike(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    await _spiking(hass, setup_integration, fake_client, clock)

    assert hass.states.get(REASON).state == "humidity_spike"


async def test_absolute_humidity_sensors(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await setup_integration()
    clock.now += SETTLE_SECONDS  # outdoor readings settle after startup
    await entry.runtime_data.async_refresh()
    indoor = hass.states.get("sensor.sabik_absolute_humidity_indoor")
    outdoor = hass.states.get("sensor.sabik_absolute_humidity_outdoor")
    demand = entry.runtime_data.demand
    assert float(indoor.state) == pytest.approx(demand.absolute_humidity_indoor, abs=0.1)
    assert float(outdoor.state) == pytest.approx(6.3, abs=0.1)
    assert indoor.attributes["unit_of_measurement"] == "g/m³"

    fake_client.coil[17] = True  # snooze: the outdoor air is not measured
    await entry.runtime_data.async_refresh()

    assert hass.states.get("sensor.sabik_absolute_humidity_indoor").state != "unavailable"
    assert hass.states.get("sensor.sabik_absolute_humidity_outdoor").state == "unavailable"


NEW_ENTITIES = {
    "number": [
        "co2_medium_threshold",
        "co2_high_threshold",
        "co2_boost_threshold",
        "humidity_medium_threshold",
        "humidity_high_threshold",
        "humidity_spike_rise",
    ],
    "sensor": ["demand_reason", "absolute_humidity_indoor", "absolute_humidity_outdoor"],
    "binary_sensor": ["drying_possible"],
}


@pytest.mark.parametrize("language", ["en", "nl"])
def test_every_new_key_is_translated_in_both_languages(language: str) -> None:
    path = Path(__file__).parent.parent / "custom_components/sabik/translations"
    entity = json.loads((path / f"{language}.json").read_text())["entity"]

    for platform, keys in NEW_ENTITIES.items():
        for key in keys:
            assert entity[platform][key]["name"], (platform, key)
    reasons = entity["sensor"]["demand_reason"]["state"]
    assert set(reasons) == {
        "none",
        "co2",
        "humidity",
        "co2_and_humidity",
        "humidity_spike",
        "co2_boost",
    }
    assert entity["select"]["fan_speed"]["state"]["demand"]
    assert entity["fan"]["ventilation"]["state_attributes"]["preset_mode"]["state"]["demand"]
