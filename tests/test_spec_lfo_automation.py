"""A slow LFO in a session spec is written as automation: a rate, a low and a
high value over a stretch of the song. For movement too slow for a synth's
own LFO, such as a drift of a few cents over four minutes."""
import math

import pytest

from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet


def lfo(**fields):
    return dict({"from": "0:00", "to": "4:00", "rate_hz": 0.0125, "low": -4.0, "high": 2.0}, **fields)


def spec(wave=None, **lane):
    lane = dict({"track": "Drone", "parameter": {"device": "Level", "parameter": "Gain"}, "lfo": lfo() if wave is None else wave}, **lane)
    return {"name": "LFO", "tempo": 60, "tracks": [{"name": "Drone", "kind": "midi", "devices": [{"device": "Utility", "name": "Level"}]}],
            "automation": [lane]}


def problems(data):
    with pytest.raises(sb.SpecError) as caught:
        sb.parse_spec(data)
    return " | ".join(caught.value.problems)


def at(points, time):
    for a, b in zip(points, points[1:]):
        if a["time"] <= time <= b["time"]:
            return a["value"] + (b["value"] - a["value"]) * (time - a["time"]) / (b["time"] - a["time"])
    raise AssertionError("beat %g is outside the points" % time)


def test_a_sine_swings_between_low_and_high_at_its_rate():
    points = sb.lfo_points(lfo(), 60.0)          # 0.0125 Hz: one cycle in 80 s, three cycles in four minutes
    assert points[0]["time"] == 0.0 and points[-1]["time"] == 240.0
    assert all(point["curve"] == "linear" for point in points)
    assert points[0]["value"] == pytest.approx(-1.0)                  # starts at the middle, going up
    assert at(points, 20.0) == pytest.approx(2.0) and at(points, 60.0) == pytest.approx(-4.0)
    assert at(points, 100.0) == pytest.approx(2.0) and at(points, 80.0) == pytest.approx(-1.0, abs=1e-6)
    assert max(p["value"] for p in points) <= 2.0 + 1e-9 and min(p["value"] for p in points) >= -4.0 - 1e-9


def test_the_points_follow_the_sine_closely():
    points = sb.lfo_points(lfo(), 60.0)
    for time in range(0, 240, 3):
        assert at(points, float(time)) == pytest.approx(-1.0 + 3.0 * math.sin(2 * math.pi * 0.0125 * time), abs=0.07)


def test_times_are_beats_at_the_tempo():
    points = sb.lfo_points(lfo(), 120.0)
    assert points[-1]["time"] == 480.0 and at(points, 40.0) == pytest.approx(2.0)      # 20 s is beat 40 at 120


def test_phase_moves_the_start_of_the_cycle():
    assert sb.lfo_points(lfo(phase=0.25), 60.0)[0]["value"] == pytest.approx(2.0)
    assert sb.lfo_points(lfo(phase=0.75), 60.0)[0]["value"] == pytest.approx(-4.0)


def test_a_triangle_rises_in_a_straight_line():
    points = sb.lfo_points(lfo(shape="triangle"), 60.0)
    assert at(points, 10.0) == pytest.approx(0.5) and at(points, 20.0) == pytest.approx(2.0) and at(points, 40.0) == pytest.approx(-1.0)


def test_the_rate_can_slow_down_along_the_way():
    points = sb.lfo_points(lfo(rate_hz=0.05, to_rate_hz=0.0125, to="2:00"), 60.0)
    rises = [a["time"] for a, b in zip(points, points[1:]) if a["value"] < -1.0 <= b["value"]]
    gaps = [later - earlier for earlier, later in zip(rises, rises[1:])]
    assert len(gaps) >= 2 and all(later > earlier for earlier, later in zip(gaps, gaps[1:]))


def test_a_second_lfo_can_swell_the_depth():
    steady = sb.lfo_points(lfo(), 60.0)
    swelling = sb.lfo_points(lfo(depth_lfo={"rate_hz": 0.004, "amount": 0.5}), 60.0)
    assert len(steady) == len(swelling)
    reach = [abs(point["value"] + 1.0) for point in swelling]
    assert max(reach) <= 3.0 + 1e-9 and max(reach) > 2.5              # full depth is reached, never passed
    assert any(abs(a["value"] + 1.0) > 1.2 * abs(b["value"] + 1.0) > 0.3 for a, b in zip(steady, swelling))


def test_a_build_writes_the_lfo_as_automation_and_a_second_build_writes_nothing():
    live = FakeSet()
    report = sb.build(sb.parse_spec(spec()), live)
    assert report["complete"], report
    [(_, written)] = live.commands("write_automation")
    assert len(written["points"]) == 49 and written["points"][0]["value"] == pytest.approx(-1.0)
    del live.sent[:]
    assert sb.build(sb.parse_spec(spec()), live)["complete"] and live.writes() == []


def test_a_parameter_with_an_lfo_is_not_given_a_fixed_value():
    live = FakeSet()
    data = spec()
    data["tracks"][0]["devices"][0]["parameters"] = {"Gain": 0.0}
    sb.build(sb.parse_spec(data), live)
    del live.sent[:]
    assert sb.build(sb.parse_spec(data), live)["complete"] and live.writes() == []


@pytest.mark.parametrize("wave,said", [
    (lfo(high=-4.0), "high: must be above low"),
    (lfo(to="0:00"), "to: must be later than from"),
    (lfo(rate_hz=0), "rate_hz: must be between"),
    (lfo(rate_hz=2.0), "too fast to write as automation"),
    (lfo(shape="square"), "shape: must be sine or triangle"),
    (lfo(phase=1.5), "phase: must be between 0 and 1"),
    (lfo(low="-4 dB"), "low: must be a number"),
    (lfo(depth_lfo={"rate_hz": 0.004}), "depth_lfo.amount: is required"),
    (lfo(depth_lfo={"rate_hz": 0.004, "amount": 1.5}), "depth_lfo.amount: must be between 0 and 1"),
    (lfo(speed=3), "lfo.speed: is not a known field"),
])
def test_an_lfo_that_makes_no_sense_is_refused(wave, said):
    assert said in problems(spec(wave))


def test_a_lane_has_points_or_an_lfo_not_both_and_not_neither():
    both = spec(points=[{"time": 0, "value": 0.0}, {"time": 4, "value": 1.0}])
    assert "needs exactly one of points and lfo" in problems(both)
    neither = spec()
    del neither["automation"][0]["lfo"]
    assert "needs exactly one of points and lfo" in problems(neither)
