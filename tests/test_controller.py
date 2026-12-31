"""Demand controller: decision on every refresh, overrides and stored state."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sabik.const import (
    CONF_CO2_SENSORS,
    CONF_HUMIDITY_SENSORS,
    DOMAIN,
)
from custom_components.sabik.controller import (
    SETTLE_SECONDS,
    WRITE_RETRY_SECONDS,
    DemandController,
)
from custom_components.sabik.demand import EXTRACT, SetPoints, decide
from custom_components.sabik.modbus import SabikModbusError

from .fake_client import FakeSabikClient

CO2 = "sensor.living_co2"
CO2_OPTIONS = {CONF_CO2_SENSORS: [CO2]}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Iterator[Clock]:
    value = Clock()
    with patch("custom_components.sabik.controller.monotonic", value):
        yield value


def _key(entry: MockConfigEntry) -> str:
    return f"{DOMAIN}.{entry.entry_id}.demand"


async def _active(hass, setup_integration, fake_client, co2: str = "900", **options):
    """Set up with a CO2 sensor, switch demand mode on and clear the write log."""
    hass.states.async_set(CO2, co2)
    entry = await setup_integration({**CO2_OPTIONS, **options})
    await entry.runtime_data.async_set_demand_mode()
    fake_client.writes.clear()
    return entry


async def test_activate_writes_level_and_leaves_auto_and_snooze(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    hass.states.async_set(CO2, "900")
    fake_client.hr[132] = 3
    fake_client.coil[25] = True
    fake_client.coil[17] = True
    entry = await setup_integration(CO2_OPTIONS)

    await entry.runtime_data.async_set_demand_mode()

    writes = fake_client.writes
    assert ("coil", 17, False) in writes
    assert ("coil", 25, False) in writes
    assert ("hr", 132, 1) in writes
    assert writes.index(("coil", 17, False)) < writes.index(("hr", 132, 1))
    assert entry.runtime_data.demand.active is True
    assert entry.runtime_data.data.fan_speed == "medium"


async def test_no_write_when_level_unchanged(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)

    await entry.runtime_data.async_refresh()

    assert fake_client.writes == []
    assert entry.runtime_data.demand.active is True


async def test_level_follows_co2(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client, co2="500")
    assert fake_client.hr[132] == 0

    hass.states.async_set(CO2, "1050")
    await entry.runtime_data.async_refresh()

    assert fake_client.writes == [("hr", 132, 2)]
    assert entry.runtime_data.data.fan_speed == "high"


async def test_snooze_pauses_without_ending(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)

    fake_client.coil[17] = True
    hass.states.async_set(CO2, "1050")
    await entry.runtime_data.async_refresh()

    assert fake_client.writes == []
    assert entry.runtime_data.demand.active is True


async def test_user_boost_pauses(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)

    fake_client.coil[16] = True
    hass.states.async_set(CO2, "1050")
    await entry.runtime_data.async_refresh()

    assert fake_client.writes == []
    assert entry.runtime_data.demand.active is True


async def _spiking(hass, setup_integration, fake_client, clock):
    """Demand mode on with extract RH 55, then a rise to 67 five minutes later."""
    fake_client.ir[29] = 55
    entry = await setup_integration()
    await entry.runtime_data.async_set_demand_mode()
    fake_client.writes.clear()

    clock.now += 300
    fake_client.ir[29] = 67
    await entry.runtime_data.async_refresh()
    return entry


async def test_spike_boost_on_and_off(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    assert fake_client.writes == [("coil", 16, True)]
    assert entry.runtime_data.demand.decision.reason == "humidity_spike"

    fake_client.writes.clear()
    clock.now += 300
    fake_client.ir[29] = 57
    await entry.runtime_data.async_refresh()

    assert fake_client.writes == [("coil", 16, False)]
    assert entry.runtime_data.demand.active is True


async def test_user_ending_spike_boost_wins(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    assert fake_client.writes == [("coil", 16, True)]

    fake_client.coil[16] = False
    fake_client.writes.clear()
    for _ in range(3):
        clock.now += 30
        await entry.runtime_data.async_refresh()

    assert entry.runtime_data.demand.decision.boost is True
    assert ("coil", 16, True) not in fake_client.writes
    assert entry.runtime_data.demand.active is True


async def test_fixed_speed_stops_the_demand_boost(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    coordinator = entry.runtime_data
    fake_client.writes.clear()

    await coordinator.async_set_fan_speed("high")

    assert fake_client.writes[0] == ("coil", 16, False)
    assert fake_client.coil[16] is False
    assert coordinator.demand.active is False

    # Back on: the controller owns the boost again instead of pausing for it.
    fake_client.writes.clear()
    await coordinator.async_set_demand_mode()
    assert ("coil", 16, True) in fake_client.writes
    assert coordinator.demand.active is True


async def test_auto_work_mode_stops_the_demand_boost(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    fake_client.writes.clear()

    await entry.runtime_data.async_set_work_mode_auto(True)

    assert fake_client.writes[0] == ("coil", 16, False)
    assert fake_client.coil[16] is False
    assert entry.runtime_data.demand.active is False


async def test_override_on_the_unit_stops_the_demand_boost(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    fake_client.writes.clear()

    fake_client.hr[132] = 2
    await entry.runtime_data.async_refresh()

    assert fake_client.writes == [("coil", 16, False)]
    assert entry.runtime_data.demand.active is False
    assert entry.runtime_data.data.boost is False


async def test_change_on_the_unit_ends_demand_mode(
    hass: HomeAssistant, setup_integration, fake_client, clock, caplog
) -> None:
    fake_client.hr[132] = 0
    entry = await _active(hass, setup_integration, fake_client)
    assert fake_client.hr[132] == 1

    fake_client.hr[132] = 2
    await entry.runtime_data.async_refresh()

    assert entry.runtime_data.demand.active is False
    assert fake_client.writes == []
    [record] = [r for r in caplog.records if "HR 132 1 -> 2" in r.getMessage()]
    assert record.levelname == "WARNING"


async def test_speed_changed_during_an_outage_is_written_back(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    coordinator = entry.runtime_data

    fake_client.fail = True
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False

    fake_client.fail = False
    fake_client.hr[132] = 2  # the unit came back from a power cut at another speed
    await coordinator.async_refresh()

    assert coordinator.demand.active is True
    assert fake_client.writes == [("hr", 132, 1)]


async def test_auto_work_mode_ends_demand_mode(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)

    fake_client.coil[25] = True
    await entry.runtime_data.async_refresh()

    assert entry.runtime_data.demand.active is False
    assert fake_client.writes == []


async def test_manual_speed_ends_demand_mode(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    coordinator = entry.runtime_data

    await coordinator.async_set_fan_speed("snooze")
    assert coordinator.demand.active is True

    await coordinator.async_set_fan_speed("high")
    assert coordinator.demand.active is False


async def test_auto_command_ends_demand_mode(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)

    await entry.runtime_data.async_set_work_mode_auto(False)

    assert entry.runtime_data.demand.active is False


async def test_state_survives_reload(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    await entry.runtime_data.demand.async_set_set_point("co2_medium", 750)
    # Changed while unloaded: no expected value exists yet after a load. Low, not
    # high: a higher level found at startup is held for the hold time.
    fake_client.hr[132] = 0

    with patch(
        "custom_components.sabik.modbus.create_client", return_value=fake_client
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    demand = entry.runtime_data.demand
    assert demand.active is True
    assert demand.set_points.co2_medium == 750
    assert fake_client.hr[132] == 1
    assert ("hr", 132, 1) in fake_client.writes


async def test_remove_entry_deletes_store(
    hass: HomeAssistant, setup_integration, fake_client, hass_storage, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    assert hass_storage[_key(entry)]["data"]["active"] is True

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert _key(entry) not in hass_storage


async def test_co2_boost_on_and_off(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client, co2="1050")
    demand = entry.runtime_data.demand
    await demand.async_set_set_point("co2_boost", 1200)

    hass.states.async_set(CO2, "1250")
    await entry.runtime_data.async_refresh()
    assert fake_client.writes == [("coil", 16, True)]
    assert demand.decision.reason == "co2_boost"

    fake_client.writes.clear()
    hass.states.async_set(CO2, "1090")
    await entry.runtime_data.async_refresh()
    assert fake_client.writes == [("coil", 16, False)]
    assert demand.active is True


async def test_co2_boost_must_be_above_high(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await setup_integration()
    demand = entry.runtime_data.demand

    for name, value in (("co2_boost", 1000), ("co2_boost", 50)):
        with pytest.raises(ServiceValidationError) as err:
            await demand.async_set_set_point(name, value)
        assert err.value.translation_key == "threshold_order"

    await demand.async_set_set_point("co2_boost", 1200)
    with pytest.raises(ServiceValidationError):
        await demand.async_set_set_point("co2_high", 1200)
    await demand.async_set_set_point("co2_boost", 0)
    await demand.async_set_set_point("co2_high", 1200)
    assert demand.set_points == SetPoints(co2_high=1200)


async def test_threshold_order_rejected(
    hass: HomeAssistant, setup_integration, fake_client, hass_storage, clock
) -> None:
    entry = await setup_integration()
    demand = entry.runtime_data.demand

    with pytest.raises(ServiceValidationError) as err:
        await demand.async_set_set_point("co2_medium", 1000)

    assert err.value.translation_key == "threshold_order"
    assert demand.set_points == SetPoints()
    assert _key(entry) not in hass_storage

    await demand.async_set_set_point("humidity_high", 75)
    assert demand.set_points.humidity_high == 75
    assert hass_storage[_key(entry)]["data"]["set_points"]["humidity_high"] == 75


async def test_outdoor_readings_unusable_while_snoozed_and_settling(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    fake_client.coil[17] = True
    entry = await setup_integration()
    demand = entry.runtime_data.demand
    assert demand.absolute_humidity_outdoor is None
    assert demand.decision.drying_possible is None
    assert demand.absolute_humidity_indoor is not None

    fake_client.coil[17] = False
    clock.now += SETTLE_SECONDS - 1
    await entry.runtime_data.async_refresh()
    assert demand.absolute_humidity_outdoor is None
    assert demand.decision.drying_possible is None

    clock.now += 1
    await entry.runtime_data.async_refresh()
    assert demand.absolute_humidity_outdoor == pytest.approx(6.3, abs=0.1)
    assert demand.decision.drying_possible is True


async def test_outdoor_fault_bit_blocks_drying(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    fake_client.di[8] = True
    entry = await setup_integration()

    assert entry.runtime_data.demand.decision.drying_possible is None
    assert entry.runtime_data.demand.absolute_humidity_outdoor is None


def _paired_device(hass: HomeAssistant, temperature_unit: str = "°C") -> str:
    """A device with a humidity and a temperature sensor; returns the humidity id."""
    other = MockConfigEntry(domain="test")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("test", "bathroom")}
    )
    registry = er.async_get(hass)
    humidity = registry.async_get_or_create(
        "sensor", "test", "hum", device_id=device.id, original_device_class="humidity"
    )
    temperature = registry.async_get_or_create(
        "sensor",
        "test",
        "temp",
        device_id=device.id,
        original_device_class="temperature",
    )
    hass.states.async_set(humidity.entity_id, "60", {"unit_of_measurement": "%"})
    hass.states.async_set(
        temperature.entity_id,
        "18" if temperature_unit == "°C" else "71.6",
        {"unit_of_measurement": temperature_unit},
    )
    return humidity.entity_id


def _source(spy, key: str):
    inputs = spy.call_args.args[0]
    return next(s for s in inputs.humidity if s.key == key)


async def test_temperature_paired_from_same_device(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    humidity = _paired_device(hass)
    with patch("custom_components.sabik.controller.decide", wraps=decide) as spy:
        await setup_integration({CONF_HUMIDITY_SENSORS: [humidity]})

    inputs = spy.call_args.args[0]
    assert inputs.humidity[0].key == EXTRACT
    assert inputs.humidity[0].temperature == 21.5
    source = _source(spy, humidity)
    assert source.humidity == 60
    assert source.temperature == 18


async def test_unpaired_humidity_sensor_uses_extract_temperature(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    hass.states.async_set("sensor.loose_rh", "65")
    with patch("custom_components.sabik.controller.decide", wraps=decide) as spy:
        await setup_integration({CONF_HUMIDITY_SENSORS: ["sensor.loose_rh"]})

    assert _source(spy, "sensor.loose_rh").temperature == 21.5


async def test_extract_fault_hides_extract_readings(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    fake_client.di[6] = True
    with patch("custom_components.sabik.controller.decide", wraps=decide) as spy:
        entry = await setup_integration()

    source = _source(spy, EXTRACT)
    assert source.humidity is None
    assert source.temperature is None
    assert entry.runtime_data.demand.absolute_humidity_indoor is None


async def test_bad_sensor_states_count_as_missing(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    coordinator = entry.runtime_data

    for state in ("unavailable", "unknown", "", "abc", "nan"):
        hass.states.async_set(CO2, state)
        with patch("custom_components.sabik.controller.decide", wraps=decide) as spy:
            await coordinator.async_refresh()
        assert coordinator.last_update_success is True
        assert spy.call_args.args[0].co2 == {CO2: None}


async def test_missing_sensor_entity_counts_as_missing(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    with patch("custom_components.sabik.controller.decide", wraps=decide) as spy:
        entry = await setup_integration(
            {CONF_CO2_SENSORS: ["sensor.gone"], CONF_HUMIDITY_SENSORS: ["sensor.gone_rh"]}
        )

    assert entry.runtime_data.last_update_success is True
    inputs = spy.call_args.args[0]
    assert inputs.co2 == {"sensor.gone": None}
    assert _source(spy, "sensor.gone_rh").humidity is None


async def test_write_failure_is_retried_and_is_not_an_override(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    coordinator = entry.runtime_data

    fake_client.fail_writes = True
    hass.states.async_set(CO2, "1050")
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    assert coordinator.demand.active is True
    assert fake_client.writes == []

    fake_client.fail_writes = False
    await coordinator.async_refresh()
    assert fake_client.writes == [("hr", 132, 2)]
    assert coordinator.demand.active is True


async def _load(hass: HomeAssistant, hass_storage, fake_client, data) -> DemandController:
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    hass_storage[_key(entry)] = {
        "version": 1,
        "minor_version": 1,
        "key": _key(entry),
        "data": data,
    }
    controller = DemandController(hass, entry, fake_client)
    await controller.async_load()
    return controller


async def test_partial_or_invalid_store_loads_with_defaults(
    hass: HomeAssistant, hass_storage, fake_client
) -> None:
    partial = await _load(hass, hass_storage, fake_client, {"active": True})
    assert partial.active is True
    assert partial.set_points == SetPoints()

    inverted = await _load(
        hass,
        hass_storage,
        fake_client,
        {"active": False, "set_points": {"co2_medium": 1200, "co2_high": 1000}},
    )
    assert inverted.active is False
    assert inverted.set_points == SetPoints()

    junk = await _load(
        hass, hass_storage, fake_client, {"set_points": {"co2_medium": "x", "bogus": 1}}
    )
    assert junk.set_points == SetPoints()


async def test_fahrenheit_temperature_is_converted(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    humidity = _paired_device(hass, "°F")
    with patch("custom_components.sabik.controller.decide", wraps=decide) as spy:
        await setup_integration({CONF_HUMIDITY_SENSORS: [humidity]})

    assert _source(spy, humidity).temperature == pytest.approx(22.0)


async def _reload(hass: HomeAssistant, entry, fake_client) -> None:
    with patch(
        "custom_components.sabik.modbus.create_client", return_value=fake_client
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()


async def test_reload_during_spike_boost_still_ends_it(
    hass: HomeAssistant, setup_integration, fake_client, hass_storage, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    assert fake_client.coil[16] is True
    assert hass_storage[_key(entry)]["data"]["started_boost"] is True
    fake_client.writes.clear()

    clock.now += 60
    fake_client.ir[29] = 57
    await _reload(hass, entry, fake_client)

    assert ("coil", 16, False) in fake_client.writes
    assert entry.runtime_data.demand.active is True
    assert hass_storage[_key(entry)]["data"]["started_boost"] is False


async def test_failed_boost_stop_is_retried_after_demand_ends(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    coordinator = entry.runtime_data
    fake_client.writes.clear()

    fake_client.fail_writes = True
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_fan_speed("high")
    assert coordinator.demand.active is False
    assert fake_client.coil[16] is True

    fake_client.fail_writes = False
    await coordinator.async_refresh()
    assert fake_client.writes == [("coil", 16, False)]

    fake_client.writes.clear()
    await coordinator.async_refresh()
    assert fake_client.writes == []


async def test_no_boost_starts_when_demand_ends_during_the_level_write(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    fake_client.ir[29] = 55
    entry = await _active(hass, setup_integration, fake_client, co2="500")
    demand = entry.runtime_data.demand
    write_register = fake_client.async_write_register

    async def write_then_deactivate(address: int, value: int) -> None:
        await write_register(address, value)
        demand.deactivate()  # a fixed speed chosen while the write was in flight

    clock.now += 300
    fake_client.ir[29] = 67
    hass.states.async_set(CO2, "900")
    with patch.object(fake_client, "async_write_register", write_then_deactivate):
        await entry.runtime_data.async_refresh()

    assert demand.decision.boost is True
    assert fake_client.writes == [("hr", 132, 1)]
    assert fake_client.coil[16] is False


async def test_boost_contact_pauses(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)

    fake_client.di[28] = True
    fake_client.di[29] = True
    hass.states.async_set(CO2, "1050")
    await entry.runtime_data.async_refresh()

    assert fake_client.writes == []
    assert entry.runtime_data.demand.active is True


async def test_own_boost_showing_as_active_does_not_pause(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    fake_client.di[29] = True  # the unit reports its boost as running
    fake_client.writes.clear()

    clock.now += 300
    fake_client.ir[29] = 57
    await entry.runtime_data.async_refresh()

    assert fake_client.writes == [("coil", 16, False)]
    assert entry.runtime_data.demand.active is True


async def test_reload_holds_the_running_level_before_sensors_report(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    assert fake_client.hr[132] == 1

    hass.states.async_remove(CO2)
    clock.now += 60
    with patch("custom_components.sabik.controller.decide", wraps=decide) as spy:
        await _reload(hass, entry, fake_client)
    coordinator = entry.runtime_data
    assert coordinator.last_update_success is True
    assert spy.call_args.args[0].co2 == {CO2: None}
    assert coordinator.demand.decision.level == "medium"
    assert fake_client.writes == []

    hass.states.async_set(CO2, "900")
    clock.now += 30
    await coordinator.async_refresh()
    assert fake_client.writes == []
    assert coordinator.demand.decision.reason == "co2"


async def test_reload_inside_the_margin_keeps_medium(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    hass.states.async_set(CO2, "750")
    await entry.runtime_data.async_refresh()
    assert fake_client.writes == []

    clock.now += 60
    await _reload(hass, entry, fake_client)

    assert fake_client.writes == []
    assert entry.runtime_data.data.fan_speed == "medium"


async def test_startup_seeds_nothing_while_demand_is_off(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    fake_client.hr[132] = 2
    hass.states.async_set(CO2, "500")
    entry = await setup_integration(CO2_OPTIONS)

    assert entry.runtime_data.demand.decision.level == "low"


async def test_outdoor_readings_settle_after_startup(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    # A restart may follow a snooze whose end was never seen.
    entry = await setup_integration()
    demand = entry.runtime_data.demand
    assert demand.absolute_humidity_outdoor is None
    assert demand.decision.drying_possible is None

    clock.now += SETTLE_SECONDS
    await entry.runtime_data.async_refresh()
    assert demand.absolute_humidity_outdoor is not None
    assert demand.decision.drying_possible is True


async def test_demand_resumes_when_snooze_ends(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client, co2="500")
    coordinator = entry.runtime_data
    assert fake_client.hr[132] == 0
    fake_client.writes.clear()

    fake_client.coil[17] = True
    hass.states.async_set(CO2, "1050")
    clock.now += 60
    await coordinator.async_refresh()
    assert fake_client.writes == []

    fake_client.coil[17] = False
    clock.now += 60
    await coordinator.async_refresh()
    assert fake_client.writes == [("hr", 132, 2)]
    assert coordinator.demand.active is True


async def test_humidity_counts_again_only_after_snooze_settles(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client, co2="500")
    coordinator = entry.runtime_data
    clock.now += SETTLE_SECONDS
    await coordinator.async_refresh()
    fake_client.writes.clear()

    # Wet during a long snooze, so no spike is seen when it ends.
    fake_client.coil[17] = True
    fake_client.ir[29] = 75
    for _ in range(3):
        clock.now += 300
        await coordinator.async_refresh()
    fake_client.coil[17] = False

    clock.now += 60
    await coordinator.async_refresh()
    assert coordinator.demand.decision.drying_possible is None
    assert fake_client.writes == []

    clock.now += SETTLE_SECONDS - 60
    await coordinator.async_refresh()
    assert coordinator.demand.decision.reason == "humidity"
    assert fake_client.writes == [("hr", 132, 1)]


async def test_pairing_skips_diagnostic_and_disabled_temperatures(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    other = MockConfigEntry(domain="test")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("test", "bath")}
    )
    registry = er.async_get(hass)

    def sensor(object_id: str, device_class: str, **kwargs) -> str:
        return registry.async_get_or_create(
            "sensor",
            "test",
            object_id,
            device_id=device.id,
            suggested_object_id=object_id,
            original_device_class=device_class,
            **kwargs,
        ).entity_id

    humidity = sensor("bath_humidity", "humidity")
    chip = sensor(
        "bath_device_temperature",
        "temperature",
        entity_category=EntityCategory.DIAGNOSTIC,
    )
    off = sensor(
        "bath_a_temperature", "temperature", disabled_by=er.RegistryEntryDisabler.USER
    )
    room = sensor("bath_temperature", "temperature")
    assert room == "sensor.bath_temperature"
    hass.states.async_set(humidity, "60")
    hass.states.async_set(chip, "40", {"unit_of_measurement": "°C"})
    hass.states.async_set(off, "30", {"unit_of_measurement": "°C"})
    hass.states.async_set(room, "19", {"unit_of_measurement": "°C"})

    with patch("custom_components.sabik.controller.decide", wraps=decide) as spy:
        await setup_integration({CONF_HUMIDITY_SENSORS: [humidity]})

    assert _source(spy, humidity).temperature == 19


async def test_demand_error_does_not_fail_the_refresh(
    hass: HomeAssistant, setup_integration, fake_client, clock, caplog
) -> None:
    entry = await setup_integration()
    coordinator = entry.runtime_data
    fake_client.ir[29] = 61

    with patch.object(
        DemandController, "async_apply", side_effect=RuntimeError("boom")
    ):
        await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.rh_extract_air == 61
    assert "boom" in caplog.text


async def _spike_with_coil_write(hass, setup_integration, fake_client, clock, write):
    """Like _spiking, but the boost-on write goes through `write`."""
    fake_client.ir[29] = 55
    entry = await setup_integration()
    await entry.runtime_data.async_set_demand_mode()
    fake_client.writes.clear()

    clock.now += 300
    fake_client.ir[29] = 67
    with patch.object(fake_client, "async_write_coil", write):
        await entry.runtime_data.async_refresh()
    return entry


async def test_boost_whose_reply_was_lost_is_adopted(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    write_coil = fake_client.async_write_coil

    async def lands_then_raises(address: int, value: bool) -> None:
        await write_coil(address, value)
        raise SabikModbusError("No response from the unit")

    entry = await _spike_with_coil_write(
        hass, setup_integration, fake_client, clock, lands_then_raises
    )
    assert fake_client.coil[16] is True
    fake_client.writes.clear()

    clock.now += 30
    await entry.runtime_data.async_refresh()
    assert fake_client.writes == []

    clock.now += 300
    fake_client.ir[29] = 57
    await entry.runtime_data.async_refresh()
    assert fake_client.writes == [("coil", 16, False)]
    assert entry.runtime_data.demand.active is True


async def test_boost_write_that_failed_is_retried(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    async def fails(address: int, value: bool) -> None:
        raise SabikModbusError("No response from the unit")

    entry = await _spike_with_coil_write(
        hass, setup_integration, fake_client, clock, fails
    )
    assert fake_client.coil[16] is False

    clock.now += 30
    await entry.runtime_data.async_refresh()
    assert fake_client.writes == [("coil", 16, True)]
    assert entry.runtime_data.demand._started_boost is True


async def test_no_level_write_when_demand_ends_while_saving(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    fake_client.ir[29] = 55
    entry = await _active(hass, setup_integration, fake_client, co2="500")
    demand = entry.runtime_data.demand
    clock.now += 300
    fake_client.ir[29] = 67
    await entry.runtime_data.async_refresh()
    assert fake_client.coil[16] is True

    # The user ends the boost on the unit and picks a fixed speed while the
    # controller saves that it no longer owns a boost.
    fake_client.coil[16] = False
    hass.states.async_set(CO2, "900")
    fake_client.writes.clear()
    save = demand._store.async_save

    async def save_then_deactivate(data) -> None:
        await save(data)
        demand.deactivate()

    with patch.object(demand._store, "async_save", save_then_deactivate):
        await entry.runtime_data.async_refresh()

    assert fake_client.writes == []


async def test_user_boost_after_failed_stop_is_left_alone(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    coordinator = entry.runtime_data
    fake_client.fail_writes = True
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_fan_speed("high")
    fake_client.fail_writes = False

    await coordinator.async_set_boost(True)
    fake_client.writes.clear()
    await coordinator.async_refresh()

    assert fake_client.writes == []
    assert fake_client.coil[16] is True


async def test_user_switching_boost_on_takes_over_the_demand_boost(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    coordinator = entry.runtime_data

    await coordinator.async_set_boost(True)
    fake_client.writes.clear()
    clock.now += 300
    fake_client.ir[29] = 57
    await coordinator.async_refresh()

    assert fake_client.writes == []
    assert fake_client.coil[16] is True
    assert coordinator.demand.active is True


async def test_user_switching_boost_off_keeps_it_off_for_the_spike(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    coordinator = entry.runtime_data

    await coordinator.async_set_boost(False)
    fake_client.writes.clear()
    for _ in range(3):
        clock.now += 30
        await coordinator.async_refresh()

    assert coordinator.demand.decision.boost is True
    assert ("coil", 16, True) not in fake_client.writes


async def test_failed_user_boost_off_keeps_the_demand_boost_owned(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    coordinator = entry.runtime_data

    fake_client.fail_writes = True
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_boost(False)
    fake_client.fail_writes = False
    fake_client.writes.clear()

    clock.now += 300
    fake_client.ir[29] = 57
    await coordinator.async_refresh()
    assert fake_client.writes == [("coil", 16, False)]
    assert coordinator.demand.active is True


async def test_failed_user_boost_off_keeps_the_stop_retry(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    coordinator = entry.runtime_data

    fake_client.fail_writes = True
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_fan_speed("high")
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_boost(False)
    fake_client.fail_writes = False
    fake_client.writes.clear()

    await coordinator.async_refresh()
    assert fake_client.writes == [("coil", 16, False)]


async def test_failed_read_back_keeps_the_first_read(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    coordinator = entry.runtime_data
    read = fake_client.async_read
    reads = 0

    async def second_read_fails(plan):
        nonlocal reads
        reads += 1
        if reads == 2:
            raise SabikModbusError("No response from the unit")
        return await read(plan)

    hass.states.async_set(CO2, "1050")
    with patch.object(fake_client, "async_read", second_read_fails):
        await coordinator.async_refresh()

    assert fake_client.writes == [("hr", 132, 2)]
    assert coordinator.last_update_success is True
    assert coordinator.data.selected_air_volume == 1


def _warnings(caplog, text: str) -> list:
    return [
        r
        for r in caplog.records
        if r.levelname == "WARNING" and text in r.getMessage()
    ]


async def test_fan_speed_the_unit_does_not_take_is_sent_once_per_window(
    hass: HomeAssistant, setup_integration, fake_client, clock, caplog
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    coordinator = entry.runtime_data

    async def dropped(address: int, value: int) -> None:
        fake_client.writes.append(("hr", address, value))

    hass.states.async_set(CO2, "1050")
    with patch.object(fake_client, "async_write_register", dropped):
        for _ in range(10):
            await coordinator.async_refresh()
            clock.now += 30
        assert fake_client.writes == [("hr", 132, 2)]
        assert coordinator.demand.active is True

        clock.now += WRITE_RETRY_SECONDS - 300
        await coordinator.async_refresh()
        assert fake_client.writes == [("hr", 132, 2)] * 2

    assert len(_warnings(caplog, "HR 132")) == 1
    assert coordinator.demand.active is True

    # Still an override when someone changes the speed during the wait.
    fake_client.writes.clear()
    fake_client.hr[132] = 0
    clock.now += 30
    await coordinator.async_refresh()
    assert coordinator.demand.active is False
    assert fake_client.writes == []


async def test_boost_off_the_unit_does_not_take_is_sent_once_per_window(
    hass: HomeAssistant, setup_integration, fake_client, clock, caplog
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    coordinator = entry.runtime_data
    fake_client.writes.clear()
    write_coil = fake_client.async_write_coil

    async def dropped(address: int, value: bool) -> None:
        fake_client.writes.append(("coil", address, value))

    clock.now += 300
    fake_client.ir[29] = 57
    with patch.object(fake_client, "async_write_coil", dropped):
        for _ in range(10):
            await coordinator.async_refresh()
            clock.now += 29
        assert fake_client.writes == [("coil", 16, False)]

        clock.now = clock.now - 290 + WRITE_RETRY_SECONDS
        await coordinator.async_refresh()
        assert fake_client.writes == [("coil", 16, False)] * 2

    assert len(_warnings(caplog, "coil 16")) == 1
    assert coordinator.demand.active is True

    # Still ours: once the unit takes the write, the boost ends.
    fake_client.writes.clear()
    clock.now += WRITE_RETRY_SECONDS
    with patch.object(fake_client, "async_write_coil", write_coil):
        await coordinator.async_refresh()
        await coordinator.async_refresh()
    assert fake_client.writes == [("coil", 16, False)]
    assert fake_client.coil[16] is False
    assert coordinator.demand._started_boost is False


async def test_boost_on_the_unit_does_not_take_is_sent_once_per_window(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    async def dropped(address: int, value: bool) -> None:
        fake_client.writes.append(("coil", address, value))

    entry = await _spike_with_coil_write(
        hass, setup_integration, fake_client, clock, dropped
    )
    coordinator = entry.runtime_data
    assert fake_client.writes == [("coil", 16, True)]

    with patch.object(fake_client, "async_write_coil", dropped):
        for _ in range(9):
            clock.now += 30
            await coordinator.async_refresh()
        assert fake_client.writes == [("coil", 16, True)]

        clock.now += WRITE_RETRY_SECONDS - 270
        await coordinator.async_refresh()
    assert fake_client.writes == [("coil", 16, True)] * 2


async def test_boost_whose_reply_was_lost_stays_ours_after_a_reload(
    hass: HomeAssistant, setup_integration, fake_client, hass_storage, clock
) -> None:
    write_coil = fake_client.async_write_coil

    async def lands_then_raises(address: int, value: bool) -> None:
        await write_coil(address, value)
        raise SabikModbusError("No response from the unit")

    entry = await _spike_with_coil_write(
        hass, setup_integration, fake_client, clock, lands_then_raises
    )
    assert fake_client.coil[16] is True
    assert hass_storage[_key(entry)]["data"]["started_boost"] is True
    fake_client.writes.clear()

    clock.now += 60
    fake_client.ir[29] = 57
    await _reload(hass, entry, fake_client)

    assert fake_client.writes == [("coil", 16, False)]
    assert entry.runtime_data.demand.active is True


async def test_removing_the_entry_stops_the_demand_boost(
    hass: HomeAssistant, setup_integration, fake_client, hass_storage, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    fake_client.writes.clear()
    removal = FakeSabikClient()

    with patch(
        "custom_components.sabik.modbus.create_client", return_value=removal
    ) as create:
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

    create.assert_called_once()
    assert fake_client.writes == []
    assert removal.writes == [("coil", 16, False)]
    assert removal.closed
    assert _key(entry) not in hass_storage


async def test_removal_tries_the_boost_stop_twice(
    hass: HomeAssistant, setup_integration, fake_client, clock, caplog
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    removal = FakeSabikClient()
    write_coil = removal.async_write_coil
    calls = 0

    async def refused_once(address: int, value: bool) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise SabikModbusError("Could not connect to the unit")
        await write_coil(address, value)

    with (
        patch("custom_components.sabik.modbus.create_client", return_value=removal),
        patch.object(removal, "async_write_coil", refused_once),
        patch("custom_components.sabik.sleep", AsyncMock()) as sleep,
    ):
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

    sleep.assert_awaited_once()
    assert removal.writes == [("coil", 16, False)]
    assert removal.closed
    assert "Could not stop the demand boost" not in caplog.text


async def test_removing_the_entry_leaves_a_boost_that_is_not_ours(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    await entry.runtime_data.async_set_boost(True)
    fake_client.writes.clear()

    with patch("custom_components.sabik.modbus.create_client") as create:
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

    create.assert_not_called()
    assert fake_client.writes == []


async def test_disabling_the_entry_stops_the_demand_boost(
    hass: HomeAssistant, setup_integration, fake_client, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    fake_client.writes.clear()

    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert fake_client.writes == [("coil", 16, False)]
    assert fake_client.closed

    # Started on the panel while disabled: not ours, so removal leaves it on.
    fake_client.coil[16] = True
    with patch("custom_components.sabik.modbus.create_client") as create:
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()
    create.assert_not_called()


async def test_plain_unload_leaves_the_demand_boost_to_the_next_controller(
    hass: HomeAssistant, setup_integration, fake_client, hass_storage, clock
) -> None:
    entry = await _spiking(hass, setup_integration, fake_client, clock)
    fake_client.writes.clear()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert fake_client.writes == []
    assert fake_client.coil[16] is True
    assert hass_storage[_key(entry)]["data"]["started_boost"] is True


async def test_second_write_error_in_a_row_waits_for_the_retry_window(
    hass: HomeAssistant, setup_integration, fake_client, clock, caplog
) -> None:
    entry = await _active(hass, setup_integration, fake_client)
    coordinator = entry.runtime_data
    write_register = fake_client.async_write_register
    attempts = []

    async def rejected(address: int, value: int) -> None:
        attempts.append(value)
        raise SabikModbusError("The unit returned an error")

    hass.states.async_set(CO2, "1050")
    with patch.object(fake_client, "async_write_register", rejected):
        await coordinator.async_refresh()
        clock.now += 30
        await coordinator.async_refresh()
        assert attempts == [2, 2]  # one error is retried on the next poll

        for _ in range(8):
            clock.now += 30
            await coordinator.async_refresh()
        assert attempts == [2, 2]

        clock.now += WRITE_RETRY_SECONDS - 240
        await coordinator.async_refresh()
        assert attempts == [2, 2, 2]

    assert len(_warnings(caplog, "HR 132")) == 1
    with patch.object(fake_client, "async_write_register", write_register):
        clock.now += WRITE_RETRY_SECONDS
        await coordinator.async_refresh()
    assert fake_client.writes == [("hr", 132, 2)]
    assert coordinator.demand.active is True
