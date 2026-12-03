"""Regression matrix for alternating bends and offset recovery after lane changes.

These tests exercise offset requests and gating, not tire-to-curb clearance or
closed-loop vehicle dynamics. Positive model curvature is a right bend; a positive
extra camera offset requests left, toward the outside of that bend.
"""
from itertools import product
from types import SimpleNamespace

import pytest

from openpilot.common.constants import CV
from openpilot.sunnypilot.rivianpilot.lane_position_controller import (
  LanePositionController, INCH_TO_M, CURVE_RAMP_OUT_MPS,
)
from openpilot.sunnypilot.rivianpilot.tests.test_lane_position_controller import params, car_state, model


class Drive:
  def __init__(self, feature, mph=55):
    self.feature = feature
    self.cs = car_state()
    self.cs.vEgo = mph * CV.MPH_TO_MS
    self.now, self.frame = 1.0, 0

  def step(self, accel=0.0, prediction=0.0, road=None, valid=True, fresh=True):
    self.now += 0.11
    self.frame += 1 if fresh else 0
    self.feature.update(self.cs, True, road or model(predicted_lat_accel=prediction),
                        SimpleNamespace(desiredCurvature=accel / max(self.cs.vEgo ** 2, 1)),
                        now=self.now, model_frame=self.frame, model_valid=valid)
    return self.feature.last_output

  def run(self, frames=35, **kwargs):
    return [self.step(**kwargs) for _ in range(frames)]


def feature_for(**overrides):
  return LanePositionController(params({"RivianPilotCurveThreshold": 25,
                                       "RivianPilotCurveOffsetInches": 7, **overrides}))


@pytest.mark.parametrize("mph", [15, 45, 75])
@pytest.mark.parametrize("preference", [0, 2, 3])
@pytest.mark.parametrize("nudge", [-1, 0, 1])
@pytest.mark.parametrize("smooth", [False, True])
@pytest.mark.parametrize("first_direction", [-1, 1])
@pytest.mark.parametrize("gap", [0, 5])
def test_repeated_s_curves_matrix(mph, preference, nudge, smooth, first_direction, gap):
  feature = feature_for(RivianPilotLanePositionPreference=preference, RivianPilotSpeedBasedOffset=smooth)
  feature.nudge_direction, feature.nudge_magnitude_inches = nudge, 5 if nudge else 0
  drive = Drive(feature, mph)
  drive.run(accel=first_direction * 1.4)
  assert feature.last_output == pytest.approx(first_direction * 7 * INCH_TO_M)
  episodes = []
  for direction in [-first_direction, first_direction, -first_direction, first_direction]:
    old_side = -direction
    # A future bend is visible before the current curve ends. It must not pull
    # toward the inside of the established bend, even if prediction is stronger.
    outputs = drive.run(5, accel=old_side * 1.4, prediction=direction * 2.0)
    assert all(output * old_side > 0 for output in outputs)
    if gap:
      drive.run(gap, accel=0.0, prediction=direction * 2.0)
    previous = feature.last_output
    cleared_at = None
    outputs = []
    for i in range(35):
      output = drive.step(accel=direction * 1.4, prediction=direction * 2.0)
      outputs.append(output)
      assert abs(output - previous) <= CURVE_RAMP_OUT_MPS * 0.11 + 1e-8
      assert abs(output) <= 7 * INCH_TO_M + 1e-8
      if old_side * previous > 0:
        assert old_side * output <= old_side * previous + 1e-8
        assert output * previous >= 0  # an explicit zero before opposite output
      if cleared_at is None and old_side * output <= 0:
        cleared_at = (i + 1) * 0.11
      previous = output
    assert cleared_at is not None and cleared_at <= 1.1
    assert outputs[-1] == pytest.approx(direction * 7 * INCH_TO_M)
    assert feature.curve_direction == direction
    assert feature.nudge_direction == nudge
    episodes.append(feature.curve_episode_id)
  assert all(b > a for a, b in zip(episodes, episodes[1:], strict=False))


@pytest.mark.parametrize("direction", [-1, 1])
def test_direction_noise_does_not_flip_or_extend_confirmation(direction):
  feature = feature_for()
  drive = Drive(feature)
  drive.run(accel=direction * 1.5)
  episode = feature.curve_episode_id
  for _ in range(6):
    drive.run(2, accel=-direction * 1.5)
    drive.run(2, accel=direction * 1.5)
    assert feature.curve_direction == direction
    assert feature.curve_episode_id == episode
  drive.run(accel=direction * 1.5)
  assert feature.last_output == pytest.approx(direction * 7 * INCH_TO_M)


@pytest.mark.parametrize("direction", [-1, 1])
@pytest.mark.parametrize("fresh,valid", [(False, True), (True, False)])
def test_stale_or_invalid_model_cannot_confirm_reversal(direction, fresh, valid):
  feature = feature_for()
  drive = Drive(feature)
  drive.run(accel=direction * 1.5)
  episode = feature.curve_episode_id
  drive.run(20, accel=-direction * 1.5, fresh=fresh, valid=valid)
  assert feature.last_output == 0
  assert feature.curve_episode_id == episode
  drive.run(accel=-direction * 1.5)
  assert feature.last_output == pytest.approx(-direction * 7 * INCH_TO_M)


@pytest.mark.parametrize("direction", [-1, 1])
def test_stop_does_not_reverse_curve_from_prediction_or_repeat_episodes(direction):
  feature = feature_for()
  drive = Drive(feature)
  drive.run(accel=direction * 1.5)
  episode = feature.curve_episode_id
  drive.cs.vEgo = 0
  drive.run(20, prediction=-direction * 2)
  assert feature.curve_episode_id == episode
  assert feature.last_output == pytest.approx(direction * 7 * INCH_TO_M)
  drive.cs.vEgo = 20
  drive.run(accel=-direction * 1.5)
  assert feature.curve_episode_id == episode + 1
  assert feature.last_output == pytest.approx(-direction * 7 * INCH_TO_M)


def edge_model(side=1, std=0.1):
  road = model(lane_half_width=1.9)
  for line in [*road.laneLines, road.position]:
    line.x = [0.0, 10.0, 20.0, 80.0]
  road.laneLineProbs[side + 1] = 0.1
  road.roadEdges = [SimpleNamespace(x=[0., 15., 35., 80.], y=[-1.9] * 4),
                    SimpleNamespace(x=[0., 15., 35., 80.], y=[1.9] * 4)]
  road.roadEdgeStds = [std, std]
  return road


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("direction", [-1, 1])
def test_line_plus_edge_requires_stability_then_bounded_curve_offset(side, direction):
  feature = feature_for()
  drive = Drive(feature)
  road = edge_model(side)
  assert drive.run(9, accel=direction * 1.5, road=road) == [0] * 9
  drive.run(45, accel=direction * 1.5, road=road)
  assert feature.last_output == pytest.approx(direction * 7 * INCH_TO_M)
  road.roadEdgeStds[side] = 0.8
  outputs = drive.run(15, accel=direction * 1.5, road=road)
  assert all(abs(b) <= abs(a) for a, b in zip(outputs, outputs[1:], strict=False))
  assert feature.last_output == 0


@pytest.mark.parametrize("fault", ["uncertain", "nan", "missing", "short", "unordered", "wide", "narrow", "fork", "both_lines_missing", "jumping"])
@pytest.mark.parametrize("side", [0, 1])
def test_unreliable_edge_never_authorizes_offset(fault, side):
  feature = feature_for()
  drive = Drive(feature)
  road = edge_model(side)
  edge = road.roadEdges[side]
  if fault == "uncertain":
    road.roadEdgeStds[side] = 0.7
  if fault == "nan":
    edge.y[-1] = float("nan")
  if fault == "missing":
    road.roadEdges = []
  if fault == "short":
    edge.x[-1] = 30
  if fault == "unordered":
    edge.x = [0, 20, 10, 80]
  if fault == "wide":
    edge.y = [(-1 if side == 0 else 1) * 4] * 4
  if fault == "narrow":
    edge.y = [(-1 if side == 0 else 1) * 1.3] * 4
  if fault == "fork":
    edge.y[-1] = (-1 if side == 0 else 1) * 3.3
  if fault == "both_lines_missing":
    road.laneLineProbs[1:3] = [0.1, 0.1]
  for i in range(40):
    if fault == "jumping":
      edge.y = [(-1 if side == 0 else 1) * (1.6 if i % 2 else 2.0)] * 4
    assert drive.step(accel=1.5, road=road) == 0


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("direction", [-1, 1])
def test_lane_change_completion_is_separate_from_boundary_recovery(side, direction):
  feature = feature_for(RivianPilotLanePositionPreference=2)
  feature.nudge_direction, feature.nudge_magnitude_inches = -1, 5
  drive = Drive(feature)
  road = edge_model(side)
  road.meta = SimpleNamespace(laneChangeState=2)
  drive.run(10, accel=direction * 1.5, road=road)
  assert feature.lane_change_suppressed and feature.nudge_direction == 0
  road.meta.laneChangeState = 0
  road.roadEdgeStds[side] = 0.8
  drive.run(30, accel=direction * 1.5, road=road)
  assert not feature.lane_change_suppressed
  assert feature.last_output == 0  # Geometry blocks output, not an extra post-change timer.
  road.roadEdgeStds[side] = 0.1
  assert drive.run(9, accel=direction * 1.5, road=road) == [0] * 9
  drive.run(55, accel=direction * 1.5, road=road)
  assert not feature.offset_recovery_pending
  assert feature.nudge_direction == 0
  assert feature.last_output == pytest.approx(direction * 7 * INCH_TO_M)


@pytest.mark.parametrize("master,automatic", [(False, False), (False, True), (True, False), (True, True)])
def test_recovery_status_respects_display_switches(master, automatic):
  feature = feature_for(RivianPilotActiveOffsetDisplay=master, RivianPilotAutoOffsetDisplay=automatic)
  feature.params_memory.put.reset_mock()
  feature._publish_recovery_status("Boundary uncertain", 3.0)
  titles = [c.args[1] for c in feature.params_memory.put.call_args_list if c.args[0] == "RivianPilotActiveOffsetTitle"]
  assert ("Offset paused" in titles) == (master and automatic)


@pytest.mark.parametrize("direction", [-1, 1])
@pytest.mark.parametrize("mph", [25, 55, 75])
def test_fast_s_transition_includes_camera_filter_response(direction, mph):
  import numpy as np
  from openpilot.sunnypilot.modeld_v2.camera_offset_helper import CameraOffsetHelper
  from openpilot.sunnypilot.modeld_v2.tests.test_camera_offset_helper import MockStruct

  feature = feature_for(RivianPilotSpeedBasedOffset=True, RivianPilotOffsetHighwayRate=0.25)
  drive = Drive(feature, mph)
  drive.run(accel=direction * 1.5)
  helper = CameraOffsetHelper()
  base = 0.02
  helper.set_offset(base + feature.last_output, immediate=True)
  sm = MockStruct(deviceState=MockStruct(deviceType='mici'), roadCameraState=MockStruct(sensor='os04c10'),
                  liveCalibration=MockStruct(rpyCalib=[0.0, 0.0, 0.0], height=[1.22]))
  # Current bend releases while prediction already sees the next bend. Use real
  # CameraOffsetHelper at 20 Hz; controller updates at its own 10 Hz throttle.
  started = drive.now
  crossed_at = None
  for i in range(100):
    now = started + (i + 1) * 0.05
    accel = 0 if i < 8 else -direction * 1.5
    feature.update(drive.cs, True, model(predicted_lat_accel=-direction * 2.0),
                   SimpleNamespace(desiredCurvature=accel / drive.cs.vEgo ** 2), now=now, model_frame=1000+i)
    helper.set_rivianpilot_offset(base, feature.last_output, now, now, steering_pressed=False, in_drive=True, lat_active=True)
    helper.update(np.eye(3, dtype=np.float32), np.eye(3, dtype=np.float32), sm, False)
    dynamic = helper.actual_camera_offset - base
    if crossed_at is None and dynamic * direction <= 0:
      crossed_at = now - started
    assert abs(dynamic) <= 7 * INCH_TO_M + 1e-8
  assert crossed_at is not None and crossed_at <= 2.0
  assert helper.actual_camera_offset - base == pytest.approx(-direction * 7 * INCH_TO_M, abs=0.1 * INCH_TO_M)


@pytest.mark.parametrize("turns", product([-1, 0, 1], repeat=3))
def test_all_three_section_turn_sequences(turns):
  feature = feature_for()
  drive = Drive(feature)
  for direction in turns:
    # Includes repeated same-direction bends, straights, and either S order.
    drive.run(90, accel=direction * 1.5)
    assert feature.last_output == pytest.approx(direction * 7 * INCH_TO_M)
    assert feature.curve_active == (direction != 0)


def test_zero_target_is_published_even_below_normal_write_threshold():
  feature = feature_for()
  feature.last_output = 0.0005
  feature._publish(0.0)
  assert feature.last_output == 0
  feature.params.put.assert_any_call("RivianPilotDynamicCameraOffset", 0.0, block=False)
