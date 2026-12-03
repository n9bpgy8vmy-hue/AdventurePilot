"""Regression tests for native maneuvers and bounded confidence hold.

These validate offset commands, not a guarantee of physical lane containment.
"""
from types import SimpleNamespace

import pytest
from cereal import log

from openpilot.sunnypilot.modeld_v2.camera_offset_helper import CameraOffsetHelper
from openpilot.sunnypilot.rivianpilot.lane_position_controller import INCH_TO_M, LanePositionController
from openpilot.sunnypilot.rivianpilot.tests.test_curve_recovery import Drive, feature_for
from openpilot.sunnypilot.rivianpilot.tests.test_lane_position_controller import model


def road_for(state=0, *, crossing=False, edges=True):
  road = model()
  for line in [*road.laneLines, road.position]:
    line.x[-1] = 80.0
  # Use the actual pycapnp enum that the old int() conversion misread.
  native = log.ModelDataV2.new_message()
  native.meta.laneChangeState = state
  road.meta = native.meta
  if crossing:
    road.position.y = [0.0, 1.0, 2.0, 3.6]
  if edges:
    road.roadEdges = [SimpleNamespace(x=[0.0, 10.0, 20.0, 80.0], y=[side * 8.0] * 4) for side in [-1, 1]]
    road.roadEdgeStds = [0.1, 0.1]
  return road


@pytest.mark.parametrize("state", range(4))
def test_native_enum_is_read_without_silent_typeerror(state):
  assert LanePositionController._native_lane_change_state(road_for(state)) == state


@pytest.mark.parametrize("smooth", [False, True])
@pytest.mark.parametrize("preference,direction", [(2, 1), (3, -1)])
@pytest.mark.parametrize("signal", [-1, 1])
@pytest.mark.parametrize("edges", [False, True])
def test_preferred_offset_continues_through_native_change(smooth, preference, direction, signal, edges):
  feature = feature_for(RivianPilotLanePositionPreference=preference, RivianPilotCurveOffset=False,
                        RivianPilotSpeedBasedOffset=smooth, RivianPilotOffsetHighwayRate=0.25)
  drive = Drive(feature)
  drive.run(300, road=road_for())
  expected = direction * 3 * INCH_TO_M
  assert feature.last_output == pytest.approx(expected, abs=0.001)
  drive.cs.leftBlinker, drive.cs.rightBlinker = signal > 0, signal < 0
  for state in (1, 2, 3, 0):
    values = drive.run(20, road=road_for(state, crossing=state == 2, edges=edges))
    assert all(v == pytest.approx(expected, abs=0.001) for v in values)
  assert not feature.lane_change_suppressed
  assert not feature.offset_recovery_pending


@pytest.mark.parametrize("nudge", [-1, 1])
@pytest.mark.parametrize("preference", [0, 2, 3])
@pytest.mark.parametrize("smooth", [False, True])
def test_manual_request_cancels_at_start_and_preference_blends_during_finishing(nudge, preference, smooth):
  feature = feature_for(RivianPilotLanePositionPreference=preference, RivianPilotCurveOffset=False,
                        RivianPilotSpeedBasedOffset=smooth, RivianPilotOffsetHighwayRate=0.25)
  drive = Drive(feature)
  feature.nudge_direction, feature.nudge_magnitude_inches = nudge, 5
  drive.run(350, road=road_for())
  drive.cs.leftBlinker = True
  drive.run(10, road=road_for(1))
  assert feature.nudge_direction == nudge  # a signal alone is not a completed lane-change decision
  drive.run(20, road=road_for(2, crossing=True))
  assert feature.nudge_direction == 0
  values = drive.run(15, road=road_for(3))
  expected = {0: 0, 2: 1, 3: -1}[preference] * 3 * INCH_TO_M
  assert values[-1] == pytest.approx(expected, abs=0.001)
  drive.run(10, road=road_for(0))
  assert feature.nudge_direction == 0
  assert feature.last_output == pytest.approx(expected, abs=0.001)


@pytest.mark.parametrize("state", [1, 2, 3])
def test_native_change_physical_steering_overrides_output_without_new_nudge(state):
  feature = feature_for(RivianPilotLanePositionPreference=2)
  drive = Drive(feature)
  drive.run(60, road=road_for())
  drive.cs.steeringPressed, drive.cs.steeringTorque = True, 1.0
  assert drive.step(road=road_for(state)) == 0
  drive.cs.steeringPressed, drive.cs.steeringTorque = False, 0.0
  drive.run(10, road=road_for(state))
  assert feature.nudge_direction == 0


@pytest.mark.parametrize("state", [2, 3])
def test_native_change_stale_model_removes_offset(state):
  feature = feature_for(RivianPilotLanePositionPreference=2)
  drive = Drive(feature)
  drive.run(60, road=road_for())
  assert drive.step(road=road_for(state), valid=False) == 0


def test_crossing_carry_expires_with_native_time_limit_and_cannot_grow():
  feature = feature_for(RivianPilotLanePositionPreference=2)
  drive = Drive(feature)
  drive.run(60, road=road_for())
  before = feature.last_output
  values = drive.run(110, road=road_for(2, edges=False))
  assert values[:80] == pytest.approx([before] * 80)
  assert all(b <= a for a, b in zip(values, values[1:], strict=False))
  assert values[-1] == 0


@pytest.mark.parametrize("direction", [-1, 1])
def test_crossing_detected_road_edge_reduces_carried_offset(direction):
  feature = feature_for(RivianPilotLanePositionPreference=2 if direction > 0 else 3)
  drive = Drive(feature)
  drive.run(60, road=road_for())
  road = road_for(2, crossing=True)
  road.roadEdges[0 if direction > 0 else 1].y = [-direction * 0.8] * 4
  values = drive.run(20, road=road)
  assert all(abs(b) <= abs(a) for a, b in zip(values, values[1:], strict=False))
  assert values[-1] == 0


@pytest.mark.parametrize("source", ["manual", "curve", "position"])
@pytest.mark.parametrize("direction", [-1, 1])
@pytest.mark.parametrize("smooth", [False, True])
def test_short_confidence_flicker_holds_without_growth_then_expires(source, direction, smooth):
  feature = feature_for(RivianPilotSpeedBasedOffset=smooth,
                        RivianPilotLanePositionPreference=(2 if direction > 0 else 3) if source == "position" else 0)
  if source == "manual":
    feature.nudge_direction, feature.nudge_magnitude_inches = direction, 7
  drive = Drive(feature)
  accel = direction * 1.5 if source == "curve" else 0.0
  drive.run(200, accel=accel, road=road_for())
  previous = feature.last_output
  road = road_for()
  road.laneLineProbs[1:3] = [0.1, 0.1]
  assert drive.run(4, accel=accel, road=road) == [previous] * 4
  # Reacquisition does not require dropping to zero/rebuilding the reference.
  assert drive.step(accel=accel, road=road_for()) == pytest.approx(previous)
  values = drive.run(30, accel=accel, road=road)
  assert all(abs(b) <= abs(a) for a, b in zip(values, values[1:], strict=False))
  assert values[-1] == 0
  if source == "manual":
    assert feature.nudge_direction == direction


@pytest.mark.parametrize("fault", ["stale", "invalid", "fork", "malformed", "clearance"])
def test_confidence_hold_does_not_mask_hard_failures(fault):
  feature = feature_for()
  feature.nudge_direction, feature.nudge_magnitude_inches = 1, 7
  drive = Drive(feature)
  drive.run(100, road=road_for())
  before = feature.last_output
  road = road_for()
  if fault == "fork":
    road.laneLines[2].y[-1] = 4.0
  if fault == "malformed":
    road.laneLineProbs[1] = float("nan")
  if fault == "clearance":
    road.laneLineProbs[2] = 0.1
    road.roadEdgeStds[1] = 0.8
    road.laneLines[1].y = [-0.8] * 4  # still-confident requested-side paint
  after = drive.step(road=road, valid=fault != "invalid", fresh=fault != "stale")
  assert after < before
  drive.run(30, road=road, valid=fault != "invalid", fresh=fault != "stale")
  assert feature.last_output == 0
  assert feature.nudge_direction == 1


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 2.0])
def test_invalid_camera_transform_still_blocks_initiation(value):
  helper = CameraOffsetHelper()
  helper.actual_camera_offset = value
  assert not helper.lane_change_offset_ready()


@pytest.mark.parametrize("direction", [-1, 1])
def test_imminent_predicted_curve_uses_existing_fast_rate_without_slow_option(direction):
  feature = feature_for(RivianPilotSpeedBasedOffset=True, RivianPilotOffsetHighwayRate=0.25)
  drive = Drive(feature)
  values = drive.run(30, prediction=direction * 1.0)
  assert max(abs(b-a) for a, b in zip(values, values[1:], strict=False)) <= 5 * INCH_TO_M * 0.11 + 1e-8
  first = next(i for i, value in enumerate(values) if value)
  reached = next(i for i, value in enumerate(values) if abs(value) >= 6.5 * INCH_TO_M)
  assert (reached - first) * 0.11 < 2.0


def test_waiting_for_native_permission_does_not_remove_curve_protection():
  feature = feature_for(RivianPilotLanePositionPreference=3)
  drive = Drive(feature)
  drive.run(60, accel=1.5, road=road_for())
  drive.cs.rightBlinker = True
  values = drive.run(40, accel=1.5, road=road_for(1))
  assert values == pytest.approx([7 * INCH_TO_M] * 40)
  assert feature.curve_active


@pytest.mark.parametrize("fault", ["nan", "orientation", "missing", "fork"])
def test_relaxed_curve_mode_never_uses_malformed_geometry(fault):
  feature = feature_for(RivianPilotLanePositionRelaxed=True)
  drive = Drive(feature)
  drive.run(60, accel=1.5, road=road_for())
  road = road_for()
  if fault == "nan":
    road.laneLineProbs[1] = float("nan")
  elif fault == "orientation":
    road.laneLines[1].y = [2.0] * 4
  elif fault == "missing":
    road.position.x = []
  else:
    road.laneLines[2].y[-1] = 4.0
  drive.run(40, accel=1.5, road=road)
  assert feature.last_output == 0


def test_no_preapproved_offset_means_no_new_offset_while_crossing():
  feature = feature_for(RivianPilotLanePositionPreference=2)
  drive = Drive(feature)
  assert drive.run(30, road=road_for(2)) == [0] * 30


def test_crossing_carry_cannot_regrow_after_physical_edge_restriction():
  feature = feature_for(RivianPilotLanePositionPreference=2)
  drive = Drive(feature)
  drive.run(60, road=road_for())
  road = road_for(2)
  road.roadEdges[0].y = [-0.8] * 4
  drive.step(road=road)
  values = drive.run(20, road=road_for(2, edges=False))
  assert all(b <= a for a, b in zip(values, values[1:], strict=False))
  assert values[-1] == 0


def test_malformed_crossing_path_immediately_removes_carried_offset():
  feature = feature_for(RivianPilotLanePositionPreference=2)
  drive = Drive(feature)
  drive.run(60, road=road_for())
  road = road_for(2)
  road.position.y[-1] = float("nan")
  assert drive.step(road=road) == 0
