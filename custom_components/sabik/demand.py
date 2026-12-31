"""Decision logic for demand-controlled ventilation.

Pure functions and immutable data only, so it can be tested without Home Assistant.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from math import exp

LEVELS: tuple[str, ...] = ("low", "medium", "high")
EXTRACT = "extract"  # key of the unit's own humidity source

DRYING_ON = 1.0  # g/m³ gap that enables drying
DRYING_OFF = 0.5  # g/m³ gap below which it stops
CO2_MARGIN = 100.0  # ppm under a threshold before a vote drops
HUMIDITY_MARGIN = 5.0  # points under a threshold before a vote drops
HOLD_SECONDS = 600  # combined level held this long before stepping down
GRACE_SECONDS = 900  # a missing reading keeps its vote this long
SPIKE_WINDOW = 600  # a spike is a rise within this many seconds
SPIKE_RETURN = 3.0  # points above the baseline at which a spike is over
SPIKE_MAX_SECONDS = 1800  # a spike boost never runs longer than this
SPIKE_MISSING_SECONDS = 60  # a spike ends once its source is missing this long


@dataclass(frozen=True)
class SetPoints:
    co2_medium: float = 800
    co2_high: float = 1000
    co2_boost: float = 0  # 0 turns the CO2 boost off
    humidity_medium: float = 70
    humidity_high: float = 80
    spike_rise: float = 6


@dataclass(frozen=True)
class HumiditySource:
    key: str
    humidity: float | None
    temperature: float | None


@dataclass(frozen=True)
class Inputs:
    co2: Mapping[str, float | None]  # entity_id -> ppm
    humidity: tuple[HumiditySource, ...]  # EXTRACT first
    outdoor_humidity: float | None
    outdoor_temperature: float | None  # both None when not usable


@dataclass(frozen=True)
class Vote:
    """Sticky vote of one source and when it last had a real reading."""

    level: int = 0
    seen: float | None = None


@dataclass(frozen=True)
class Spike:
    key: str
    baseline: float
    started: float


@dataclass(frozen=True)
class State:
    """Carried between calls; callers treat it as opaque."""

    co2: Mapping[str, Vote] = field(default_factory=dict)
    humidity: Mapping[str, Vote] = field(default_factory=dict)
    drying: Mapping[str, bool] = field(default_factory=dict)
    level: int = 0
    level_since: float | None = None
    readings: Mapping[str, tuple[tuple[float, float], ...]] = field(
        default_factory=dict
    )  # key -> (time, humidity) within SPIKE_WINDOW
    spike: Spike | None = None


@dataclass(frozen=True)
class Decision:
    level: str  # one of LEVELS
    boost: bool  # True while a humidity spike or CO2 boost should run
    # none | co2 | humidity | co2_and_humidity | humidity_spike | co2_boost
    reason: str
    drying_possible: bool | None  # for the EXTRACT source; None when unknown
    state: State


def initial_state(level: str, now: float) -> State:
    """State for a unit already running at `level`, held as if chosen at `now`."""
    return State(level=LEVELS.index(level), level_since=now)


def absolute_humidity(temperature: float, humidity: float) -> float:
    """Absolute humidity in g/m³ from °C and relative humidity in %."""
    return (
        216.7
        * (humidity / 100 * 6.112 * exp(17.62 * temperature / (243.12 + temperature)))
        / (273.15 + temperature)
    )


def _update_vote(
    previous: Vote,
    value: float | None,
    thresholds: tuple[float, ...],  # ascending; the vote is how many are reached
    margin: float,
    now: float,
) -> Vote:
    if previous.level > len(thresholds):
        # The boost threshold was switched off while a vote stood at it.
        previous = Vote(len(thresholds), previous.seen)
    if value is None:
        if previous.seen is not None and now - previous.seen < GRACE_SECONDS:
            return previous
        return Vote(0, previous.seen)

    reached = sum(1 for threshold in thresholds if value >= threshold)
    level = previous.level
    if reached >= level:
        level = reached
    else:
        while level > reached and value <= thresholds[level - 1] - margin:
            level -= 1
    return Vote(level, now)


def _drying(
    source: HumiditySource, inputs: Inputs, was_on: bool
) -> bool | None:
    values = (
        source.humidity,
        source.temperature,
        inputs.outdoor_humidity,
        inputs.outdoor_temperature,
    )
    if any(v is None for v in values):
        return None
    # Rounded so a gap of exactly the threshold is not lost to float noise.
    gap = round(
        absolute_humidity(source.temperature, source.humidity)
        - absolute_humidity(inputs.outdoor_temperature, inputs.outdoor_humidity),
        6,
    )
    if was_on:
        return gap >= DRYING_OFF
    return gap >= DRYING_ON


def decide(inputs: Inputs, set_points: SetPoints, state: State, now: float) -> Decision:
    co2_thresholds = (set_points.co2_medium, set_points.co2_high)
    if set_points.co2_boost > 0:
        co2_thresholds += (set_points.co2_boost,)
    co2_votes = {
        key: _update_vote(
            state.co2.get(key, Vote()),
            value,
            co2_thresholds,
            CO2_MARGIN,
            now,
        )
        for key, value in inputs.co2.items()
    }

    humidity_votes: dict[str, Vote] = {}
    drying: dict[str, bool] = {}
    effective_humidity = 0
    readings: dict[str, tuple[tuple[float, float], ...]] = {}
    spike = state.spike
    spike_running = spike is not None
    extract_drying: bool | None = None
    for source in inputs.humidity:
        vote = _update_vote(
            state.humidity.get(source.key, Vote()),
            source.humidity,
            (set_points.humidity_medium, set_points.humidity_high),
            HUMIDITY_MARGIN,
            now,
        )
        possible = _drying(source, inputs, state.drying.get(source.key, False))
        # Unknown restarts the hysteresis from "off".
        drying[source.key] = bool(possible)
        if source.key == EXTRACT:
            extract_drying = possible
        if possible:
            effective_humidity = max(effective_humidity, vote.level)
        else:
            # Forced low, so a returning drying check starts from today's reading.
            vote = Vote(0, vote.seen)
        humidity_votes[source.key] = vote

        history = tuple(
            r for r in state.readings.get(source.key, ()) if now - r[0] <= SPIKE_WINDOW
        )
        if source.humidity is not None:
            history += ((now, source.humidity),)
        readings[source.key] = history

        if spike is not None and spike.key == source.key and spike_running:
            if source.humidity is None:
                over = not history or now - history[-1][0] >= SPIKE_MISSING_SECONDS
            else:
                over = source.humidity <= spike.baseline + SPIKE_RETURN
            if over or now - spike.started >= SPIKE_MAX_SECONDS:
                spike = None
        elif (
            not spike_running
            and spike is None
            and set_points.spike_rise > 0
            and possible
            and source.humidity is not None
        ):
            earlier = [h for t, h in history if t < now]
            # One low sample may be a glitch: the baseline is the lowest reading
            # with at least two readings at or near it.
            low = next(
                (
                    h
                    for h in sorted(earlier)
                    if sum(1 for x in earlier if x <= h + 1) >= 2
                ),
                None,
            )
            if low is not None and source.humidity - low >= set_points.spike_rise:
                spike = Spike(source.key, low, now)

    co2_vote = max((v.level for v in co2_votes.values()), default=0)
    # A third CO2 level asks for boost on top of high.
    co2_boost = co2_vote > 2
    effective_co2 = min(co2_vote, 2)
    target = max(effective_co2, effective_humidity)

    level, level_since = state.level, state.level_since
    if target > level:
        level, level_since = target, now
    elif target < level and level_since is not None and now - level_since >= HOLD_SECONDS:
        level, level_since = target, now

    if spike is not None and spike.key not in readings:
        spike = None  # its source is gone
    boost = spike is not None or co2_boost

    if spike is not None:
        reason = "humidity_spike"
    elif co2_boost:
        reason = "co2_boost"
    elif effective_co2 and effective_humidity:
        reason = "co2_and_humidity"
    elif effective_co2:
        reason = "co2"
    elif effective_humidity:
        reason = "humidity"
    else:
        reason = "none"

    return Decision(
        level=LEVELS[level],
        boost=boost,
        reason=reason,
        drying_possible=extract_drying,
        state=replace(
            state,
            co2=co2_votes,
            humidity=humidity_votes,
            drying=drying,
            level=level,
            level_since=level_since,
            readings=readings,
            spike=spike,
        ),
    )
