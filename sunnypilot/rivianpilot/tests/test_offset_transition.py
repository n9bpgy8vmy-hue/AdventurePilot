from types import SimpleNamespace

import numpy as np
import pytest

from cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.sunnypilot.modeld_v2.camera_offset_helper import CameraOffsetHelper
from openpilot.sunnypilot.modeld_v2.tests.test_camera_offset_helper import MockStruct
from openpilot.sunnypilot.rivianpilot.lane_position_controller import LanePositionController, INCH_TO_M
from openpilot.sunnypilot.rivianpilot.offset_smoother import OffsetSmoother
from openpilot.sunnypilot.rivianpilot.tests.test_lane_position_controller import params, car_state, model


@pytest.mark.parametrize("direction", [-1, 1])
@pytest.mark.parametrize("rate", [0.25, 1.0, 1.5, 2.0])
@pytest.mark.parametrize("ramp", [0.5, 1.0, 2.0])
def test_smooth_request_is_bounded_monotonic_and_settles(direction, rate, ramp):
  smoother = OffsetSmoother()
  target, dt = direction * 3 * INCH_TO_M, 0.1
  previous, velocity = 0.0, 0.0
  for _ in range(400):
    output = smoother.update(target, dt, rate * INCH_TO_M, ramp)
    assert 0 <= direction * output <= abs(target)
    assert direction * (output - previous) >= -1e-12
    assert abs(output - previous) <= rate * INCH_TO_M * dt + 1e-12
    assert abs(smoother.velocity - velocity) <= rate * INCH_TO_M / ramp * dt + 1e-12
    previous, velocity = output, smoother.velocity
  assert output == pytest.approx(target, abs=0.001 * INCH_TO_M)


def test_retarget_does_not_restart_position_or_jump_velocity():
  smoother = OffsetSmoother()
  for _ in range(15):
    smoother.update(3 * INCH_TO_M, 0.1, INCH_TO_M, 1.0)
  old, velocity = smoother.position, smoother.velocity
  new = smoother.update(-3 * INCH_TO_M, 0.1, INCH_TO_M, 1.0)
  assert abs(new - old) <= 0.1 * INCH_TO_M
  assert abs(smoother.velocity - velocity) <= 0.1 * INCH_TO_M + 1e-12
  smoother.reset(0)
  assert smoother.velocity == smoother.position == 0


@pytest.mark.parametrize("mph,expected", [(0, 1.5), (25, 1.5), (40, 1.25), (55, 1.0), (80, 1.0)])
def test_configured_rate_is_continuous_and_speed_bounded(mph, expected):
  feature = LanePositionController(params())
  assert feature._configured_position_rate(mph * CV.MPH_TO_MS) / INCH_TO_M == pytest.approx(expected)


@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), -float("inf"), 2, -2, "invalid"])
def test_base_offset_migration_rejects_invalid_values(value, mocker):
  p = mocker.MagicMock()
  p.get.return_value = value
  assert CameraOffsetHelper.load_base_offset(p) == 0.0
  p.put.assert_called_once_with("CameraOffset", 0.0)


@pytest.mark.parametrize("value", [-0.35, 0.0, 0.02, 0.35])
def test_base_offset_migration_preserves_valid_calibration(value, mocker):
  p = mocker.MagicMock()
  p.get.return_value = value
  assert CameraOffsetHelper.load_base_offset(p) == value
  p.put.assert_not_called()


def make_desire(mocker):
  p = mocker.MagicMock()
  p.get.side_effect = lambda key, **kwargs: {"AutoLaneChangeTimer": 1, "LaneTurnValue": 0}[key]
  p.get_bool.side_effect = lambda key: key == "RoadEdgeLaneChangeEnabled"
  for module in ("auto_lane_change", "lane_turn_desire"):
    mocker.patch(f"openpilot.sunnypilot.selfdrive.controls.lib.{module}.Params", return_value=p)
  return DesireHelper()


@pytest.mark.parametrize("direction", [-1, 1])
@pytest.mark.parametrize("inches", [0, 2, 4, 7])
def test_lane_change_waits_for_consumed_transform(mocker, direction, inches):
  desire = make_desire(mocker)
  helper = CameraOffsetHelper()
  base = 0.02
  helper.set_offset(base + direction * inches * INCH_TO_M, immediate=True)
  helper.set_rivianpilot_offset(base, 0.0, 1.0, 1.0, steering_pressed=False, in_drive=True, lat_active=True)
  cs = SimpleNamespace(vEgo=30.0, leftBlinker=direction > 0, rightBlinker=direction < 0,
                       steeringPressed=False, steeringTorque=0.0,
                       leftBlindspot=False, rightBlindspot=False, brakePressed=False)
  sm = MockStruct(deviceState=MockStruct(deviceType='mici'), roadCameraState=MockStruct(sensor='os04c10'),
                  liveCalibration=MockStruct(rpyCalib=[0.0, 0.0, 0.0], height=[1.22]))
  started_at = None
  for frame in range(100):
    helper.update(np.eye(3, dtype=np.float32), np.eye(3, dtype=np.float32), sm, False)
    ready = helper.lane_change_offset_ready()
    desire.update(cs, True, 1.0, offset_ready=ready)
    if not ready:
      assert desire.lane_change_state == log.LaneChangeState.preLaneChange
    if desire.lane_change_state == log.LaneChangeState.laneChangeStarting:
      started_at = frame
      assert abs(helper.actual_camera_offset - base) <= 0.1 * INCH_TO_M
      # A later readiness change must not abort an already-started maneuver.
      desire.update(cs, True, 1.0, offset_ready=False)
      assert desire.lane_change_state == log.LaneChangeState.laneChangeStarting
      break
  assert started_at is not None
  assert started_at > 3 if inches else started_at <= 3


def test_waiting_maneuver_cancels_on_signal_release_and_keeps_edge_guard(mocker):
  desire = make_desire(mocker)
  cs = SimpleNamespace(vEgo=30.0, leftBlinker=True, rightBlinker=False,
                       steeringPressed=False, steeringTorque=0.0,
                       leftBlindspot=False, rightBlindspot=False, brakePressed=False)
  for _ in range(10):
    desire.update(cs, True, 1.0, True, False, offset_ready=False)
  cs.leftBlinker = False
  desire.update(cs, True, 1.0, offset_ready=True)
  assert desire.lane_change_state == log.LaneChangeState.off
  cs.leftBlinker = True
  for _ in range(10):
    desire.update(cs, True, 1.0, True, False, offset_ready=True)
  assert desire.lane_change_state == log.LaneChangeState.preLaneChange


@pytest.mark.parametrize("smooth", [False, True])
def test_recovery_requires_fresh_geometry_and_never_restores_nudge(smooth):
  feature = LanePositionController(params({"RivianPilotSpeedBasedOffset": smooth,
                                          "RivianPilotLanePositionPreference": 2, "RivianPilotCurveOffset": False}))
  cs, controls = car_state(), SimpleNamespace(desiredCurvature=0.0)
  feature.nudge_direction, feature.nudge_magnitude_inches = 1, 5
  for i in range(100):
    feature.update(cs, True, model(), controls, now=1 + i * 0.11)
  cs.leftBlinker = True
  feature.update(cs, True, model(), controls, now=12.1)
  assert feature.nudge_direction == 0
  cs.leftBlinker = False
  for i in range(70):
    feature.update(cs, True, model(), controls, now=12.3 + i * 0.11, model_frame=5)
  assert feature.last_output == 0
  assert not feature.lane_change_suppressed
  assert feature.offset_recovery_pending
  for i in range(9):
    feature.update(cs, True, model(), controls, now=20.1 + i * 0.11, model_frame=10+i)
    assert feature.last_output == 0
  for i in range(100):
    feature.update(cs, True, model(), controls, now=21.2 + i * 0.11, model_frame=30+i)
  assert not feature.lane_change_suppressed
  assert feature.nudge_direction == 0
  assert feature.last_output == pytest.approx(3 * INCH_TO_M, abs=0.001)


def test_hidden_automatic_status_keeps_manual_status_and_does_not_change_output(mocker):
  memory = mocker.MagicMock()
  feature = LanePositionController(params({"RivianPilotAutoOffsetDisplay": False}), memory)
  feature.last_output = 0.05
  memory.reset_mock()
  feature._publish_active_offset_status(0.05, 0.05, "lane_position_referenced", "approved", 2.0)
  assert feature.last_output == 0.05
  assert not any("Lane Position" in str(c) for c in memory.put.call_args_list)
  feature.nudge_direction, feature.nudge_magnitude_inches = 1, 4
  feature._publish_active_offset_status(0.05, 0.05, "automatic_curve_referenced", "approved", 3.0)
  memory.put.assert_any_call("RivianPilotActiveOffsetTitle", "Manual Nudge • Left 4 in held")
  feature._publish_active_offset_status(0.05, 0.05, "manual_nudge", "approved", 4.0)
  memory.put.assert_any_call("RivianPilotActiveOffsetTitle", "Manual Nudge • Left 2.0 in")


def test_default_off_preserves_existing_position_steps():
  feature = LanePositionController(params({"RivianPilotLanePositionPreference": 2, "RivianPilotCurveOffset": False}))
  assert not feature.speed_based_offset
  cs, controls = car_state(), SimpleNamespace(desiredCurvature=0.0)
  values = []
  for i in range(50):
    feature.update(cs, True, model(), controls, now=1 + i * 0.11)
    values.append(feature.last_output)
  assert max(b-a for a, b in zip(values, values[1:], strict=False)) == pytest.approx(0.11 * INCH_TO_M)
