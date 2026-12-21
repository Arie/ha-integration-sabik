"""Runs the demand decision against Home Assistant sensors and the unit."""

from __future__ import annotations

from dataclasses import asdict, fields, replace
import logging
from math import isfinite
from time import monotonic
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import CONF_CO2_SENSORS, CONF_HUMIDITY_SENSORS, DOMAIN
from .demand import (
    EXTRACT,
    LEVELS,
    Decision,
    HumiditySource,
    Inputs,
    SetPoints,
    State,
    absolute_humidity,
    decide,
    initial_state,
)
from .modbus import SabikClient, SabikModbusError
from .registers import (
    COIL_BOOST,
    COIL_SNOOZE,
    COIL_WORK_MODE_AUTO,
    FAN_SPEED_VALUES,
    FAN_SPEEDS,
    HR_AIR_VOLUME,
    SabikData,
)

_LOGGER = logging.getLogger(__name__)

SETTLE_SECONDS = 300  # outdoor sensor reads stale air for this long after snooze
STORAGE_VERSION = 1


def demand_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.demand")


def _valid(set_points: SetPoints) -> bool:
    return (
        set_points.co2_medium < set_points.co2_high
        and set_points.humidity_medium < set_points.humidity_high
    )


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


class DemandController:
    """Holds demand mode, its set points and the decision history."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: SabikClient
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._store = demand_store(hass, entry.entry_id)
        self.active = False
        self.set_points = SetPoints()
        self.decision: Decision | None = None
        self.absolute_humidity_indoor: float | None = None
        self.absolute_humidity_outdoor: float | None = None
        self._state = State()
        self._started = False
        # A restart may follow a snooze whose end was never seen, so start settling.
        self._settle_start = monotonic()
        # HR 132 as last written or confirmed; None means "not known yet".
        self._expected: int | None = None
        self._started_boost = False
        # A boost-on write that raised may still have landed; settled on the next read.
        self._boost_pending = False
        self._boost_ended_by_user = False

    async def async_load(self) -> None:
        stored = await self._store.async_load()
        if not isinstance(stored, dict):
            return
        self.active = bool(stored.get("active", False))
        self._started_boost = bool(stored.get("started_boost", False))
        raw = stored.get("set_points")
        if not isinstance(raw, dict):
            return
        names = {f.name for f in fields(SetPoints)}
        values = {k: _number(v) for k, v in raw.items() if k in names}
        if any(v is None for v in values.values()):
            return
        set_points = SetPoints(**values)
        if _valid(set_points):
            self.set_points = set_points

    async def async_remove(self) -> None:
        await self._store.async_remove()

    def _data_to_save(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "set_points": asdict(self.set_points),
            "started_boost": self._started_boost,
        }

    async def _async_set_started_boost(self, value: bool) -> None:
        if value == self._started_boost:
            return
        self._started_boost = value
        # Stored, or after a restart our boost would look like the user's and never end.
        await self._store.async_save(self._data_to_save())

    async def _async_stop_boost(self) -> bool:
        try:
            await self._client.async_write_coil(COIL_BOOST, False)
        except SabikModbusError as err:
            # Ending demand mode must not fail; the flag stays so the next poll retries.
            _LOGGER.warning("Could not stop the demand boost: %s", err)
            return False
        await self._async_set_started_boost(False)
        return True

    async def async_activate(self) -> None:
        # Coil 25 is cleared too: otherwise the override check would see auto mode.
        await self._client.async_write_coil(COIL_SNOOZE, False)
        await self._client.async_write_coil(COIL_WORK_MODE_AUTO, False)
        self.active = True
        self._expected = None
        self._boost_ended_by_user = False
        await self._store.async_save(self._data_to_save())

    def deactivate(self) -> None:
        if not self.active:
            return
        self.active = False
        self._expected = None
        self._store.async_delay_save(self._data_to_save)

    def connection_lost(self) -> None:
        # The unit may come back from a power cut at another speed; that is no
        # one's choice, so the level is written again instead of ending demand mode.
        self._expected = None

    async def async_deactivate(self) -> bool:
        """End demand mode and stop a boost it started; True when it wrote."""
        self.deactivate()
        if not self._started_boost:
            return False
        return await self._async_stop_boost()

    async def async_release_boost(self, on: bool) -> None:
        """The user set boost: it is theirs now, whoever started it."""
        if self._started_boost and not on:
            self._boost_ended_by_user = True
        self._boost_pending = False
        await self._async_set_started_boost(False)

    async def async_set_set_point(self, name: str, value: float) -> None:
        set_points = replace(self.set_points, **{name: value})
        if not _valid(set_points):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="threshold_order"
            )
        self.set_points = set_points
        await self._store.async_save(self._data_to_save())

    def _state_value(self, entity_id: str) -> float | None:
        state = self._hass.states.get(entity_id)
        return None if state is None else _number(state.state)

    def _paired_temperature(self, entity_id: str) -> str | None:
        registry = er.async_get(self._hass)
        entity = registry.async_get(entity_id)
        if entity is None or entity.device_id is None:
            return None
        candidates = sorted(
            e.entity_id
            for e in er.async_entries_for_device(registry, entity.device_id)
            if e.domain == "sensor"
            and (e.device_class or e.original_device_class)
            == SensorDeviceClass.TEMPERATURE
            # A diagnostic sensor is usually the chip, not the room.
            and e.entity_category is None
            and not e.disabled
        )
        return candidates[0] if candidates else None

    def _temperature(self, entity_id: str) -> float | None:
        state = self._hass.states.get(entity_id)
        value = None if state is None else _number(state.state)
        if value is None:
            return None
        try:
            return TemperatureConverter.convert(
                value,
                state.attributes.get(ATTR_UNIT_OF_MEASUREMENT),
                UnitOfTemperature.CELSIUS,
            )
        except HomeAssistantError:
            return None

    def _inputs(self, data: SabikData, now: float) -> Inputs:
        options = self._entry.options
        extract_temperature = (
            None if data.extract_sensor_fault else data.extract_air_temperature
        )
        sources = [
            HumiditySource(
                EXTRACT,
                None if data.extract_sensor_fault else data.rh_extract_air,
                extract_temperature,
            )
        ]
        for entity_id in options.get(CONF_HUMIDITY_SENSORS, []):
            paired = self._paired_temperature(entity_id)
            sources.append(
                HumiditySource(
                    entity_id,
                    self._state_value(entity_id),
                    extract_temperature if paired is None else self._temperature(paired),
                )
            )

        if data.snooze:
            self._settle_start = now
        outdoor_usable = not (
            data.snooze
            or data.outdoor_sensor_fault
            or now - self._settle_start < SETTLE_SECONDS
        )
        return Inputs(
            co2={e: self._state_value(e) for e in options.get(CONF_CO2_SENSORS, [])},
            humidity=tuple(sources),
            outdoor_humidity=data.rh_outdoor_air if outdoor_usable else None,
            outdoor_temperature=data.outdoor_air_temperature if outdoor_usable else None,
        )

    async def async_apply(self, data: SabikData) -> bool:
        """Decide and write the result; True when the unit was written to."""
        now = monotonic()
        if not self._started:
            self._started = True
            # Sensors may not report yet after a restart; hold the running level
            # instead of dropping to low and climbing back.
            level = FAN_SPEEDS.get(data.selected_air_volume)
            if self.active and level in LEVELS:
                self._state = initial_state(level, now)
        inputs = self._inputs(data, now)
        decision = decide(inputs, self.set_points, self._state, now)
        self._state = decision.state
        self.decision = decision
        extract = inputs.humidity[0]
        self.absolute_humidity_indoor = (
            None
            if extract.humidity is None or extract.temperature is None
            else absolute_humidity(extract.temperature, extract.humidity)
        )
        self.absolute_humidity_outdoor = (
            None
            if inputs.outdoor_humidity is None or inputs.outdoor_temperature is None
            else absolute_humidity(inputs.outdoor_temperature, inputs.outdoor_humidity)
        )

        if self._boost_pending:
            self._boost_pending = False
            if data.boost:
                await self._async_set_started_boost(True)
        if not self.active:
            if not self._started_boost:
                return False
            if not data.boost:
                await self._async_set_started_boost(False)
                return False
            return await self._async_stop_boost()
        if data.snooze:
            return False
        # DI 29 is also on during our own boost; only someone else's boost pauses.
        boosting = data.boost or data.boost_contact or data.boost_active
        if boosting and not self._started_boost:
            return False
        if self._started_boost and not data.boost:
            await self._async_set_started_boost(False)
            self._boost_ended_by_user = decision.boost
        if not decision.boost:
            self._boost_ended_by_user = False

        if self._expected is not None and (
            data.selected_air_volume != self._expected or data.work_mode_auto
        ):
            _LOGGER.warning(
                "Fan speed changed outside demand mode (HR 132 %s -> %s, auto work"
                " mode %s); demand mode ends",
                self._expected,
                data.selected_air_volume,
                "on" if data.work_mode_auto else "off",
            )
            return await self.async_deactivate()

        level = FAN_SPEED_VALUES[decision.level]
        boost = decision.boost and not self._boost_ended_by_user
        wrote = False
        if not self.active:
            # Ended while a save above was awaited; the user's choice stands.
            return False
        try:
            if level != data.selected_air_volume:
                # Unknown until the write is confirmed: a lost reply may still have landed.
                self._expected = None
                await self._client.async_write_register(HR_AIR_VOLUME, level)
                wrote = True
            if not self.active:
                # Ended during the write: a boost started now would have no owner.
                return wrote
            self._expected = level
            if boost != data.boost:
                self._boost_pending = boost
                await self._client.async_write_coil(COIL_BOOST, boost)
                self._boost_pending = False
                wrote = True
                await self._async_set_started_boost(boost)
        except SabikModbusError as err:
            _LOGGER.warning("Could not apply the demand decision: %s", err)
        return wrote
