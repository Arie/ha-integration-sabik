"""Tests for the Sabik bypass threshold numbers."""

from unittest.mock import patch

import pytest
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er


async def _set(hass: HomeAssistant, entity_id: str, value: float) -> None:
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
    )


@pytest.mark.parametrize(("value", "raw"), [(3.0, 30), (6.0, 60)])
async def test_difference_accepts_bounds(
    hass: HomeAssistant, setup_integration, fake_client, value, raw
) -> None:
    await setup_integration()

    await _set(hass, "number.sabik_min_temperature_difference_for_bypass", value)

    assert fake_client.writes == [("hr", 67, raw)]


async def test_out_of_range_rejected(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    await setup_integration()

    with pytest.raises(ServiceValidationError):
        await _set(hass, "number.sabik_min_temperature_difference_for_bypass", 6.1)

    assert fake_client.writes == []


async def test_outdoor_threshold_write(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    await setup_integration()

    await _set(hass, "number.sabik_min_outdoor_temperature_for_bypass", 13.5)

    assert fake_client.writes == [("hr", 63, 135)]
    assert float(hass.states.get("number.sabik_min_outdoor_temperature_for_bypass").state) == 13.5


async def test_extract_threshold_write(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    await setup_integration()

    await _set(hass, "number.sabik_min_extract_temperature_for_bypass", 24.2)

    assert fake_client.writes == [("hr", 65, 242)]


async def test_bypass_timer(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    await setup_integration()

    await _set(hass, "number.sabik_manual_bypass_timer", 4)

    assert fake_client.writes == [("hr", 56, 4)]


SET_POINT_DEFAULTS = {
    "number.sabik_co2_medium_threshold": 800,
    "number.sabik_co2_high_threshold": 1000,
    "number.sabik_co2_boost_threshold": 0,
    "number.sabik_humidity_medium_threshold": 70,
    "number.sabik_humidity_high_threshold": 80,
    "number.sabik_humidity_spike_rise": 6,
}


async def test_set_point_numbers_defaults(
    hass: HomeAssistant, setup_integration
) -> None:
    await setup_integration()

    for entity_id, value in SET_POINT_DEFAULTS.items():
        assert float(hass.states.get(entity_id).state) == value, entity_id
        reg = er.async_get(hass).async_get(entity_id)
        assert reg.entity_category is EntityCategory.CONFIG


async def test_set_point_number_writes_controller_and_survives_reload(
    hass: HomeAssistant, setup_integration, fake_client
) -> None:
    entry = await setup_integration()

    await _set(hass, "number.sabik_co2_medium_threshold", 750)

    assert entry.runtime_data.demand.set_points.co2_medium == 750
    assert float(hass.states.get("number.sabik_co2_medium_threshold").state) == 750
    assert fake_client.writes == []

    with patch(
        "custom_components.sabik.modbus.create_client", return_value=fake_client
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert float(hass.states.get("number.sabik_co2_medium_threshold").state) == 750


async def test_threshold_order_error_reaches_the_service_call(
    hass: HomeAssistant, setup_integration
) -> None:
    entry = await setup_integration()

    with pytest.raises(ServiceValidationError) as err:
        await _set(hass, "number.sabik_co2_medium_threshold", 1000)

    assert err.value.translation_key == "threshold_order"
    assert entry.runtime_data.demand.set_points.co2_medium == 800
    assert float(hass.states.get("number.sabik_co2_medium_threshold").state) == 800


@pytest.mark.parametrize(
    ("entity_id", "minimum", "maximum", "step", "unit"),
    [
        ("number.sabik_co2_medium_threshold", 400, 2000, 50, "ppm"),
        ("number.sabik_co2_high_threshold", 400, 2000, 50, "ppm"),
        ("number.sabik_co2_boost_threshold", 0, 2000, 50, "ppm"),
        ("number.sabik_humidity_medium_threshold", 40, 95, 1, "%"),
        ("number.sabik_humidity_high_threshold", 40, 95, 1, "%"),
        ("number.sabik_humidity_spike_rise", 0, 20, 1, "%"),
    ],
)
async def test_number_ranges(
    hass: HomeAssistant, setup_integration, entity_id, minimum, maximum, step, unit
) -> None:
    await setup_integration()

    attributes = hass.states.get(entity_id).attributes
    assert (attributes["min"], attributes["max"], attributes["step"]) == (
        minimum,
        maximum,
        step,
    )
    assert attributes["unit_of_measurement"] == unit
    assert attributes["mode"] == "box"
