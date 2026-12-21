"""Tests for the demand decision logic."""

import pytest

from custom_components.sabik.demand import (
    EXTRACT,
    HumiditySource,
    Inputs,
    SetPoints,
    State,
    absolute_humidity,
    decide,
)

SP = SetPoints()


def inputs(co2=None, rh=50, t=21, out_rh=80, out_t=5, extra=()):
    return Inputs(
        co2={"c": co2},
        humidity=(HumiditySource(EXTRACT, rh, t), *extra),
        outdoor_humidity=out_rh,
        outdoor_temperature=out_t,
    )


def run(steps):
    state = State()
    decisions = []
    for now, step in steps:
        decision = decide(step, SP, state, now)
        state = decision.state
        decisions.append(decision)
    return decisions


def outdoor_for_gap(rh, t, gap):
    """Outdoor humidity at 5 °C giving an absolute humidity `gap` below indoors."""
    target = absolute_humidity(t, rh) - gap
    return 100 * target / absolute_humidity(5, 100)


def test_absolute_humidity_reference_values():
    assert absolute_humidity(30, 80) == pytest.approx(24.3, abs=0.1)
    assert absolute_humidity(20.5, 60) == pytest.approx(10.7, abs=0.1)


def test_co2_votes():
    low, medium, high = run(
        [(0, inputs(co2=799)), (1, inputs(co2=800)), (2, inputs(co2=1000))]
    )
    assert (low.level, low.reason) == ("low", "none")
    assert (medium.level, medium.reason) == ("medium", "co2")
    assert (high.level, high.reason) == ("high", "co2")


def test_highest_co2_sensor_wins():
    step = Inputs(
        co2={"a": 500, "b": 1050},
        humidity=(HumiditySource(EXTRACT, 50, 21),),
        outdoor_humidity=80,
        outdoor_temperature=5,
    )
    assert decide(step, SP, State(), 0).level == "high"


def test_humidity_votes_when_drying_possible():
    low, medium, high = run(
        [(0, inputs(rh=69)), (1, inputs(rh=70)), (2, inputs(rh=80))]
    )
    assert low.level == "low"
    assert (medium.level, medium.reason) == ("medium", "humidity")
    assert (high.level, high.reason) == ("high", "humidity")


def test_humidity_ignored_when_outdoor_is_wetter():
    decision = decide(
        inputs(rh=85, t=24, out_rh=80, out_t=30), SP, State(), 0
    )
    assert decision.level == "low"
    assert decision.reason == "none"
    assert decision.drying_possible is False


def test_drying_hysteresis():
    def step(gap):
        return inputs(rh=60, t=21, out_rh=outdoor_for_gap(60, 21, gap))

    on, keep_on, off, keep_off = run(
        [(0, step(1.0)), (1, step(0.7)), (2, step(0.4)), (3, step(0.7))]
    )
    assert on.drying_possible is True
    assert keep_on.drying_possible is True
    assert off.drying_possible is False
    assert keep_off.drying_possible is False


def test_drying_unknown_without_outdoor_reading():
    decision = decide(
        inputs(rh=90, out_rh=None, out_t=None), SP, State(), 0
    )
    assert decision.drying_possible is None
    assert decision.level == "low"


def test_both_reasons():
    decision = decide(inputs(co2=900, rh=72), SP, State(), 0)
    assert decision.level == "medium"
    assert decision.reason == "co2_and_humidity"


def test_step_up_is_immediate_and_step_down_needs_margin_and_hold():
    levels = [
        d.level
        for d in run(
            [
                (0, inputs(co2=1000)),
                (700, inputs(co2=950)),
                (800, inputs(co2=890)),
                (900, inputs(co2=650)),
                (1400, inputs(co2=650)),
            ]
        )
    ]
    assert levels == ["high", "high", "medium", "medium", "low"]


def test_hold_blocks_early_step_down():
    levels = [
        d.level
        for d in run(
            [(0, inputs(co2=1000)), (60, inputs(co2=500)), (600, inputs(co2=500))]
        )
    ]
    assert levels == ["high", "high", "low"]


def test_forced_low_skips_margin_but_keeps_hold():
    wet = inputs(rh=82, out_rh=80, out_t=30)
    decisions = run([(0, inputs(rh=82)), (60, wet), (600, wet)])
    assert [d.level for d in decisions] == ["high", "high", "low"]
    assert decisions[2].reason == "none"


def test_missing_reading_keeps_vote_for_grace_period():
    levels = [
        d.level
        for d in run(
            [
                (0, inputs(co2=1000)),
                (100, inputs(co2=None)),
                (899, inputs(co2=None)),
                (1000, inputs(co2=None)),
            ]
        )
    ]
    assert levels == ["high", "high", "high", "low"]


def test_extra_humidity_source_uses_its_own_absolute_humidity():
    extra = (HumiditySource("s", 75, 22),)
    decision = decide(inputs(rh=50, t=21, extra=extra), SP, State(), 0)
    assert decision.level == "medium"
    assert decision.reason == "humidity"

    # Outdoor AH (20 °C / 90 %) is above the extra source's AH.
    wet = inputs(rh=50, t=21, out_rh=90, out_t=20, extra=extra)
    assert decide(wet, SP, State(), 0).level == "low"


def test_decide_does_not_mutate_state():
    state = State()
    step = inputs(co2=900, rh=72)
    first = decide(step, SP, state, 0)
    second = decide(step, SP, state, 0)
    assert first == second
    assert state == State()
    with pytest.raises(AttributeError):
        state.level = 2  # type: ignore[misc]
