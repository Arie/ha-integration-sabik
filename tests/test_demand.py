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
    initial_state,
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


def _co2_steps(set_points, steps, state=None):
    state = state or State()
    results = []
    for now, co2 in steps:
        decision = decide(inputs(co2=co2), set_points, state, now)
        state = decision.state
        results.append((decision.level, decision.boost, decision.reason))
    return results, state


def test_co2_boost_is_off_by_default():
    results, _ = _co2_steps(SP, [(0, 1950)])
    assert results == [("high", False, "co2")]


def test_co2_boost_starts_at_the_threshold_and_ends_under_the_margin():
    results, _ = _co2_steps(
        SetPoints(co2_boost=1200), [(0, 1199), (1, 1200), (2, 1101), (3, 1100)]
    )
    assert results == [
        ("high", False, "co2"),
        ("high", True, "co2_boost"),
        ("high", True, "co2_boost"),
        ("high", False, "co2"),
    ]


def test_co2_boost_keeps_through_a_short_sensor_gap_only():
    results, _ = _co2_steps(
        SetPoints(co2_boost=1200), [(0, 1300), (899, None), (900, None)]
    )
    assert [boost for _, boost, _ in results] == [True, True, False]


def test_co2_boost_switched_off_while_it_runs():
    _, state = _co2_steps(SetPoints(co2_boost=1200), [(0, 1300)])
    results, _ = _co2_steps(SP, [(1, 1300)], state)
    assert results == [("high", False, "co2")]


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
        [(0, inputs(rh=69)), (700, inputs(rh=70)), (1400, inputs(rh=80))]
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


def test_humidity_vote_is_low_while_drying_is_impossible():
    wet = {"out_rh": 80, "out_t": 30}
    decisions = run(
        [
            (0, inputs(rh=82)),
            (60, inputs(rh=82, **wet)),
            (700, inputs(rh=76, **wet)),
            (760, inputs(rh=76)),
        ]
    )
    assert [d.level for d in decisions] == ["high", "high", "low", "medium"]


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


def rises(values, step=300, **kw):
    return [(i * step, inputs(rh=v, **kw)) for i, v in enumerate(values)]


def test_spike_starts_boost():
    decisions = run(rises([55, 56, 62]))
    assert [d.boost for d in decisions] == [False, False, True]
    assert decisions[2].reason == "humidity_spike"


def test_slow_rise_is_not_a_spike():
    assert not any(d.boost for d in run(rises(range(55, 66))))


def test_spike_needs_drying_possible():
    decisions = run(rises([55, 56, 62], out_rh=90, out_t=20))
    assert not any(d.boost for d in decisions)


def test_spike_set_point_zero_disables():
    state = State()
    for now, rh in ((0, 50), (60, 65)):
        decision = decide(inputs(rh=rh), SetPoints(spike_rise=0), state, now)
        state = decision.state
        assert decision.boost is False


# A spike needs a baseline of two readings, so these start with two at 55.
BASELINE = [(0, inputs(rh=55)), (30, inputs(rh=55))]


def test_boost_ends_when_humidity_returns():
    decisions = run(
        [*BASELINE, (60, inputs(rh=67)), (900, inputs(rh=59)), (960, inputs(rh=58))]
    )
    assert [d.boost for d in decisions] == [False, False, True, True, False]


def test_boost_ends_after_thirty_minutes():
    start = 60
    steps = [*BASELINE, (start, inputs(rh=67))]
    steps += [(start + s, inputs(rh=67)) for s in (600, 1200, 1799, 1800, 2400)]
    decisions = run(steps)
    assert [d.boost for d in decisions] == [
        False, False, True, True, True, True, False, False
    ]


def test_level_underneath_is_still_decided_during_boost():
    decisions = run([*BASELINE, (60, inputs(co2=900, rh=67))])
    assert decisions[2].boost is True
    assert decisions[2].level == "medium"


def test_spike_on_an_extra_source():
    def step(rh):
        return inputs(rh=50, extra=(HumiditySource("s", rh, 22),))

    decisions = run([(0, step(55)), (30, step(55)), (60, step(65))])
    assert [d.boost for d in decisions] == [False, False, True]


def test_lone_low_sample_is_not_a_baseline():
    decisions = run(rises([62, 55, 62], step=60))
    assert not any(d.boost for d in decisions)


def test_spike_survives_a_short_gap_in_readings():
    decisions = run(
        [*BASELINE, (60, inputs(rh=67)), (90, inputs(rh=None)), (119, inputs(rh=None))]
    )
    assert [d.boost for d in decisions] == [False, False, True, True, True]


def test_spike_ends_when_readings_stay_missing():
    decisions = run(
        [*BASELINE, (60, inputs(rh=67)), (90, inputs(rh=None)), (120, inputs(rh=None))]
    )
    assert [d.boost for d in decisions] == [False, False, True, True, False]


def test_spike_ends_when_its_source_is_removed():
    def step(rh, extra=True):
        return inputs(rh=50, extra=(HumiditySource("s", rh, 22),) if extra else ())

    decisions = run(
        [(0, step(55)), (30, step(55)), (60, step(65)), (90, step(None, extra=False))]
    )
    assert [d.boost for d in decisions] == [False, False, True, False]


def test_initial_state_holds_the_given_level():
    state = initial_state("medium", 100)
    held = decide(inputs(co2=None), SP, state, 699)
    dropped = decide(inputs(co2=None), SP, held.state, 700)
    assert (held.level, dropped.level) == ("medium", "low")


def test_lone_low_sample_does_not_block_a_spike():
    decisions = run(rises([56, 56, 50, 56, 56, 65, 66], step=60))
    assert [d.boost for d in decisions] == [False] * 5 + [True, True]
    assert decisions[5].state.spike.baseline == 56
