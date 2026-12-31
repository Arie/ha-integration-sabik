"""Numbers for the Sabik unit: bypass thresholds and manual bypass timer."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SabikConfigEntry, SabikCoordinator
from .entity import SabikEntity
from .registers import (
    HR_BYPASS_TIMER,
    HR_MIN_ETA,
    HR_MIN_ETA_ODA,
    HR_MIN_ODA,
    SabikData,
    celsius_to_raw,
)

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class SabikNumberEntityDescription(NumberEntityDescription):
    """Number description with value lookup and register write."""

    value_fn: Callable[[SabikData], float]
    address: int
    to_raw: Callable[[float], int]


def _threshold(
    key: str, address: int, minimum: float, maximum: float, device_class
) -> SabikNumberEntityDescription:
    return SabikNumberEntityDescription(
        key=key,
        device_class=device_class,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=minimum,
        native_max_value=maximum,
        native_step=0.1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda data: getattr(data, key),
        address=address,
        to_raw=celsius_to_raw,
    )


NUMBERS: tuple[SabikNumberEntityDescription, ...] = (
    _threshold(
        "min_outdoor_temperature_for_bypass",
        HR_MIN_ODA,
        12.0,
        20.0,
        NumberDeviceClass.TEMPERATURE,
    ),
    _threshold(
        "min_extract_temperature_for_bypass",
        HR_MIN_ETA,
        21.0,
        30.0,
        NumberDeviceClass.TEMPERATURE,
    ),
    # No device class: a difference must not be unit-converted like an absolute.
    _threshold(
        "min_temperature_difference_for_bypass", HR_MIN_ETA_ODA, 3.0, 6.0, None
    ),
    SabikNumberEntityDescription(
        key="manual_bypass_timer",
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        native_min_value=1,
        native_max_value=8,
        native_step=1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda data: data.manual_bypass_timer,
        address=HR_BYPASS_TIMER,
        to_raw=int,
    ),
)


@dataclass(frozen=True, kw_only=True)
class SabikSetPointEntityDescription(NumberEntityDescription):
    """Demand set point; ``field`` is the name in ``SetPoints``."""

    field: str


def _set_point(
    key: str, field: str, unit: str, minimum: float, maximum: float, step: float, device_class=None
) -> SabikSetPointEntityDescription:
    return SabikSetPointEntityDescription(
        key=key,
        field=field,
        device_class=device_class,
        native_unit_of_measurement=unit,
        native_min_value=minimum,
        native_max_value=maximum,
        native_step=step,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
    )


SET_POINTS: tuple[SabikSetPointEntityDescription, ...] = (
    _set_point(
        "co2_medium_threshold", "co2_medium", UnitOfRatio.PARTS_PER_MILLION,
        400, 2000, 50, NumberDeviceClass.CO2,
    ),
    _set_point(
        "co2_high_threshold", "co2_high", UnitOfRatio.PARTS_PER_MILLION,
        400, 2000, 50, NumberDeviceClass.CO2,
    ),
    # 0 is off, so the range starts below the other CO2 thresholds.
    _set_point(
        "co2_boost_threshold", "co2_boost", UnitOfRatio.PARTS_PER_MILLION,
        0, 2000, 50, NumberDeviceClass.CO2,
    ),
    _set_point(
        "humidity_medium_threshold", "humidity_medium", PERCENTAGE,
        40, 95, 1, NumberDeviceClass.HUMIDITY,
    ),
    _set_point(
        "humidity_high_threshold", "humidity_high", PERCENTAGE,
        40, 95, 1, NumberDeviceClass.HUMIDITY,
    ),
    # A rise in points, not a humidity: no device class.
    _set_point("humidity_spike_rise", "spike_rise", PERCENTAGE, 0, 20, 1),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SabikConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(SabikNumber(coordinator, desc) for desc in NUMBERS)
    async_add_entities(SabikSetPointNumber(coordinator, desc) for desc in SET_POINTS)


class SabikNumber(SabikEntity, NumberEntity):
    entity_description: SabikNumberEntityDescription

    def __init__(
        self, coordinator: SabikCoordinator, description: SabikNumberEntityDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float:
        return self.entity_description.value_fn(self.coordinator.data)

    async def async_set_native_value(self, value: float) -> None:
        # The unit silently ignores out-of-range writes; HA's number service
        # already rejects them against native_min/max_value.
        desc = self.entity_description
        await self.coordinator.async_set_register(desc.address, desc.to_raw(value))


class SabikSetPointNumber(SabikEntity, NumberEntity):
    """A demand set point, kept by the integration rather than the unit."""

    entity_description: SabikSetPointEntityDescription

    def __init__(
        self,
        coordinator: SabikCoordinator,
        description: SabikSetPointEntityDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float:
        return getattr(self.coordinator.demand.set_points, self.entity_description.field)

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.demand.async_set_set_point(
            self.entity_description.field, value
        )
        self.async_write_ha_state()
