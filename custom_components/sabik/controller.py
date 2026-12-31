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
WRITE_RETRY_SECONDS = 300  # a value the unit did not take is sent again after this
STORAGE_VERSION = 1

LEVEL = "fan speed (HR 132)"
BOOST = "boost (coil 16)"


def demand_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.demand")


def _valid(set_points: SetPoints) -> bool:
    return (
        set_points.co2_medium < set_points.co2_high
        and (set_points.co2_boost == 0 or set_points.co2_high < set_points.co2_boost)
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
        # The last boost-on write raised or did not take, so a boost seen off
        # afterwards was not switched off by the user.
        self._boost_write_failed = False
        self._boost_ended_by_user = False
        # Per target, the last value sent while the unit showed otherwise, and when.
        self._attempts: dict[str, tuple[Any, float]] = {}
        self._failing: set[str] = set()
        self._raises: dict[str, int] = {}  # consecutive writes that raised, per target
        self._written: dict[str, Any] = {}  # this refresh's writes, for the read-back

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

    def _failed(self, target: str, value: Any, reason: Any) -> None:
        if target in self._failing:
            return
        self._failing.add(target)
        _LOGGER.warning(
            "Could not set the %s to %s: %s; trying again every %d minutes",
            target,
            value,
            reason,
            WRITE_RETRY_SECONDS // 60,
        )

    def _raised(self, target: str, value: Any, err: SabikModbusError) -> None:
        self._raises[target] = self._raises.get(target, 0) + 1
        self._failed(target, value, err)

    def _settled(self, target: str) -> None:
        self._attempts.pop(target, None)
        self._raises.pop(target, None)
        self._failing.discard(target)

    def _may_write(self, target: str, value: Any, now: float) -> bool:
        """Whether to send `value` now; records the attempt when it may."""
        last = self._attempts.get(target)
        if last is None or last[0] != value:
            self._raises.pop(target, None)
        elif self._raises.get(target) != 1:
            # Sent before and still not shown. Waiting keeps a unit that ignores or
            # rejects writes from being written every poll (HR 132 may wear flash).
            # One error is retried at once: it is mostly a lost reply on the bus.
            self._failed(target, value, "the unit did not take it")
            if now - last[1] < WRITE_RETRY_SECONDS:
                return False
        self._attempts[target] = (value, now)
        return True

    async def _async_stop_boost(self) -> bool:
        try:
            await self._client.async_write_coil(COIL_BOOST, False)
        except SabikModbusError as err:
            # Ending demand mode must not fail; still the owner, so a poll retries.
            self._raised(BOOST, False, err)
            return False
        self._raises.pop(BOOST, None)
        # Ownership ends once a read shows the boost off: a write may not take.
        self._written[BOOST] = False
        return True

    async def async_stop_own_boost(self) -> None:
        """Stop a boost demand mode started, best effort; the unit has no timer."""
        # Cleared once written: a boost started on the panel later is not ours.
        if self._started_boost and await self._async_stop_boost():
            await self._async_set_started_boost(False)

    async def async_activate(self) -> None:
        # Coil 25 is cleared too: otherwise the override check would see auto mode.
        await self._client.async_write_coil(COIL_SNOOZE, False)
        await self._client.async_write_coil(COIL_WORK_MODE_AUTO, False)
        self.active = True
        self._expected = None
        self._boost_ended_by_user = False
        self._attempts.clear()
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
        self._boost_write_failed = False
        self._settled(BOOST)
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

        self._written = {}
        boost_write_failed, self._boost_write_failed = self._boost_write_failed, False
        if not self.active:
            if not self._started_boost:
                return False
            if not data.boost:
                self._settled(BOOST)
                await self._async_set_started_boost(False)
                return False
            if not self._may_write(BOOST, False, now):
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
            self._boost_ended_by_user = decision.boost and not boost_write_failed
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
        if not self.active:
            # Ended while a save above was awaited; the user's choice stands.
            return False
        wrote = False
        running = level
        if level == data.selected_air_volume:
            self._settled(LEVEL)
        elif not self._may_write(LEVEL, level, now):
            # A change is measured against what the unit runs until the retry.
            running = data.selected_air_volume
        else:
            # Unknown until the write is confirmed: a lost reply may still have landed.
            self._expected = None
            try:
                await self._client.async_write_register(HR_AIR_VOLUME, level)
            except SabikModbusError as err:
                self._raised(LEVEL, level, err)
                return False
            self._raises.pop(LEVEL, None)
            wrote = True
            self._written[LEVEL] = level
        if not self.active:
            # Ended during the write: a boost started now would have no owner.
            return wrote
        self._expected = running

        if boost == data.boost:
            self._settled(BOOST)
            return wrote
        if not self._may_write(BOOST, boost, now):
            return wrote
        if boost:
            # Stored before the write: after a restart a boost whose reply was lost
            # must still be ours, or nobody would end it.
            await self._async_set_started_boost(True)
            if not (self.active and self._started_boost):
                return wrote
            self._boost_write_failed = True
        try:
            await self._client.async_write_coil(COIL_BOOST, boost)
        except SabikModbusError as err:
            self._raised(BOOST, boost, err)
            return wrote
        self._raises.pop(BOOST, None)
        self._boost_write_failed = False
        self._written[BOOST] = boost
        return True

    async def async_read_back(self, data: SabikData) -> None:
        """Check a read taken right after this refresh's writes."""
        written, self._written = self._written, {}
        level = written.get(LEVEL)
        if level is not None and data.selected_air_volume != level:
            # Taken but not applied: nobody changed the speed, so it is no override.
            self._expected = data.selected_air_volume
        if BOOST not in written:
            return
        if not data.boost:
            if written[BOOST]:
                self._boost_write_failed = True
            else:
                await self._async_set_started_boost(False)
