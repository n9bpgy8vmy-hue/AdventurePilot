import math
import platform
import time

from opendbc.car import structs

from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.rivianpilot.offset_smoother import OffsetSmoother
from openpilot.sunnypilot.rivianpilot.offset_display import OffsetDisplayMode, offset_display_mode


def memory_params() -> Params:
  return Params("/dev/shm/params") if platform.system() != "Darwin" else Params()


INCH_TO_M = 0.0254
# Rivian lists the R1T at 82.0 inches with the mirrors folded and 88.4 inches
# with them open. Painted-lane containment uses the folded-width envelope:
# mirrors can cross a painted line without the truck body or tires leaving it.
DEFAULT_R1T_WIDTH_INCHES = 82
DEFAULT_BOUNDARY_BUFFER_INCHES = 5
DEFAULT_POOR_ROAD_OFFSET_INCHES = 2
MAX_AUTOMATIC_OFFSET_M = 15.0 * INCH_TO_M
MAX_MANUAL_OFFSET_M = 10.0 * INCH_TO_M
SAMPLE_DISTANCE_M = 20.0
MIN_LANE_PROBABILITY = 0.65
MIN_LANE_WIDTH_M = 2.7
MAX_LANE_WIDTH_M = 4.8
MAX_CURVE_LAT_ACCEL = 3.0
DEFAULT_NUDGE_TORQUE_THRESHOLD = 0.7
PARAM_REFRESH_SECONDS = 1.0
UPDATE_PERIOD_SECONDS = 0.1
SAMPLE_LOG_PERIOD_SECONDS = 0.5
LOG_ERROR_REPORT_PERIOD_SECONDS = 60.0
CURVE_RELEASE_RATIO = 0.8
CURVE_REFERENCE_SAMPLES = 3
CURVE_CLEARANCE_FILTER_SAMPLES = 5
CURVE_GEOMETRY_MISS_LIMIT = 3
CURVE_RAMP_IN_MPS = 3.0 * INCH_TO_M
STRONG_CURVE_RAMP_IN_MPS = 4.0 * INCH_TO_M
SHARP_CURVE_RAMP_IN_MPS = 5.0 * INCH_TO_M
CURVE_RAMP_OUT_MPS = 8.0 * INCH_TO_M
# Position requests are relative to the model path, never to measured lane center.
# Speed affects transition rate only. Preserve curve selection while stopped.
POSITION_HOLD_SPEED_MS = 5.0 * CV.MPH_TO_MS
GEOMETRY_HOLD_SECONDS = 0.5
SOFT_GEOMETRY_FAILURES = ("lane confidence", "road edge uncertainty", "road edge confirming")
LANE_CHANGE_HANDOFF_MPS = 6.0 * INCH_TO_M
LANE_CHANGE_CARRY_MAX_SECONDS = 10.0  # Same upper bound as the native maneuver.
POSITION_RAMP_LOW_SPEED_IN_MPS = 2.0 * INCH_TO_M
POSITION_RAMP_HIGH_SPEED_IN_MPS = 1.0 * INCH_TO_M
PREDICTIVE_LOOKAHEAD_START_S = 0.5
PREDICTIVE_LOOKAHEAD_END_S = 2.5
PREDICTIVE_DIRECTION_STABLE_FRAMES = 3
FORK_WIDTH_DELTA_M = 0.65
FORK_RECOVERY_STABLE_FRAMES = 5
MIN_CORRIDOR_SAMPLE_M = 10.0
MAX_CORRIDOR_HORIZON_M = 70.0
CURVE_REVERSAL_CONFIRM_SECONDS = 0.3
CURVE_REVERSAL_CONFIRM_FRAMES = 3
MAX_ROAD_EDGE_STD = 0.3
ROAD_EDGE_CONFIRM_SECONDS = 1.0
ROAD_EDGE_MAX_SAMPLE_CHANGE_M = 0.25
ROAD_EDGE_EXTRA_BUFFER_M = 0.15
R1T_MIRRORS_OPEN_WIDTH_INCHES = 88.4


class LanePositionController:
  """Compute a bounded temporary model camera offset.

  The controller cannot send steering commands. Go Live only publishes a temporary
  offset consumed by modeld. Brief confidence loss can hold, but never enlarge,
  an established offset; persistent uncertainty withdraws it.
  """

  def __init__(self, params: Params | None = None, params_memory: Params | None = None):
    self.params = params or Params()
    self.params_memory = params_memory if params_memory is not None else (params if params is not None else memory_params())
    self.observe = False
    self.go_live = False
    self.feature_logging = False
    self.is_metric = False
    self.curve_enabled = True
    self.relaxed_geometry = False
    self.nudge_enabled = True
    self.curve_offset_inches = 3
    self.curve_threshold_pct = 35
    self.lane_position_preference = 0
    self.lane_position_bias_inches = 3
    self.nudge_offset_inches = 5
    self.nudge_max_inches = 10
    self.nudge_torque_threshold = DEFAULT_NUDGE_TORQUE_THRESHOLD
    self.active_offset_display = True
    self.correction_alert_enabled = False
    self.vehicle_width_inches = DEFAULT_R1T_WIDTH_INCHES
    self.boundary_buffer_inches = DEFAULT_BOUNDARY_BUFFER_INCHES
    self.poor_road_offset_inches = DEFAULT_POOR_ROAD_OFFSET_INCHES
    self.last_alert_episode = 0
    self.last_param_read = 0.0
    self.last_update = 0.0
    self.last_heartbeat = 0.0
    self.last_sample_log = 0.0
    self.last_output = None
    self.nudge_direction = 0
    self.nudge_magnitude_inches = 0
    self.nudge_started_at = 0.0
    self.nudge_timer_cleared = False
    self.last_active_offset_status = None
    self.last_active_offset_heartbeat = 0.0
    self.active_offset_status_cleared = False
    self.nudge_gesture_origin = None
    self.pending_nudge_direction = 0
    self.pending_nudge_peak_torque = 0.0
    self.pending_nudge_action = "none"
    self.nudge_trigger_peak_torque = 0.0
    self.curve_active = False
    self.curve_direction = 0
    self.curve_reversal_direction = 0
    self.curve_reversal_since = 0.0
    self.curve_reversal_frames = 0
    self.curve_episode_id = 0
    self.curve_episode_started = 0.0
    self.curve_reference_samples = []
    self.curve_reference_clearance = None
    self.curve_geometry_misses = 0
    self.fork_hold = False
    self.fork_recovery_frames = 0
    self.predicted_curve_direction = 0
    self.predicted_curve_stable_frames = 0
    self.automatic_request_direction = 0
    self.automatic_output = 0.0
    self.offset_smoother = OffsetSmoother()
    self.lane_change_suppressed = False
    self.offset_recovery_pending = False
    self.last_model_frame = None
    self.edge_geometry_reference = None
    self.edge_geometry_since = 0.0
    self.edge_geometry_at = 0.0
    self.lane_change_state = 0
    self.lane_change_started_at = 0.0
    self.lane_change_carry_limit = 0.0
    self.last_trusted_geometry_at = None
    self.last_trusted_target = 0.0
    self.last_lane_change_log = 0.0
    self.faulted = False
    self.error_logged = False
    self.log_failure_count = 0
    self.last_log_error_at = None
    self.diagnostic_faulted = False
    self.diagnostic_error_logged = False
    self.get_params()
    self._publish(0.0)
    self._log("initialized", observe=self.observe, go_live=self.go_live)

  @staticmethod
  def _finite(value) -> float:
    value = float(value)
    if not math.isfinite(value):
      raise ValueError("non-finite lane-position input")
    return value

  def _bounded_int_param(self, key: str, default: int, minimum: int, maximum: int) -> int:
    try:
      return max(minimum, min(maximum, int(self.params.get(key, return_default=True))))
    except (KeyError, TypeError, ValueError, OverflowError):
      return default

  def _bool_param(self, key: str, default: bool) -> bool:
    try:
      return bool(self.params.get_bool(key))
    except (KeyError, TypeError, ValueError, OverflowError):
      return default

  def _bounded_float_param(self, key: str, default: float, minimum: float, maximum: float) -> float:
    try:
      return max(minimum, min(maximum, self._finite(self.params.get(key, return_default=True))))
    except (KeyError, TypeError, ValueError, OverflowError):
      return default

  def get_params(self) -> None:
    self.observe = self._bool_param("RivianPilotLanePositionObserve", False)
    self.go_live = self._bool_param("RivianPilotLanePositionGoLive", False)
    self.feature_logging = self._bool_param("RivianPilotFeatureLogging", False)
    self.is_metric = self._bool_param("IsMetric", False)
    self.curve_enabled = self._bool_param("RivianPilotCurveOffset", True)
    self.relaxed_geometry = self._bool_param("RivianPilotLanePositionRelaxed", False)
    self.nudge_enabled = self._bool_param("RivianPilotNudgeOffset", True)
    self.curve_offset_inches = self._bounded_int_param("RivianPilotCurveOffsetInches", 3, 1, 10)
    self.curve_threshold_pct = self._bounded_int_param("RivianPilotCurveThreshold", 35, 10, 90)
    self.lane_position_preference = self._bounded_int_param("RivianPilotLanePositionPreference", 0, 0, 3)
    # Keep stored 2/3 meanings for upgrades; legacy Center (1) is now Default.
    if self.lane_position_preference == 1:
      self.lane_position_preference = 0
    self.lane_position_bias_inches = self._bounded_int_param("RivianPilotLanePositionBiasInches", 3, 1, 10)
    self.nudge_offset_inches = self._bounded_int_param("RivianPilotNudgeOffsetInches", 5, 2, 10)
    self.nudge_max_inches = self._bounded_int_param("RivianPilotNudgeMaxInches", 10, 2, 10)
    self.nudge_offset_inches = min(self.nudge_offset_inches, self.nudge_max_inches)
    self.nudge_torque_threshold = self._bounded_int_param("RivianPilotNudgeTorqueThresholdTenths", 7, 5, 15) / 10.0
    self.offset_display_mode = offset_display_mode(self.params)
    self.active_offset_display = self.offset_display_mode != OffsetDisplayMode.off
    self.auto_offset_display = self.offset_display_mode == OffsetDisplayMode.all
    self.speed_based_offset = self._bool_param("RivianPilotSpeedBasedOffset", False)
    self.offset_city_rate = self._bounded_float_param("RivianPilotOffsetCityRate", 1.5, 0.25, 2.0)
    self.offset_highway_rate = self._bounded_float_param("RivianPilotOffsetHighwayRate", 1.0, 0.25, 2.0)
    self.offset_ramp_time = self._bounded_float_param("RivianPilotOffsetRampTime", 1.0, 0.5, 2.0)
    self.correction_alert_enabled = self._bool_param("RivianPilotLaneCorrectionAlert", False)
    self.vehicle_width_inches = self._bounded_int_param("RivianPilotVehicleWidthInches", DEFAULT_R1T_WIDTH_INCHES, 78, 86)
    self.boundary_buffer_inches = self._bounded_int_param("RivianPilotBoundaryBufferInches", DEFAULT_BOUNDARY_BUFFER_INCHES, 3, 12)
    self.poor_road_offset_inches = self._bounded_int_param("RivianPilotPoorRoadOffsetInches", DEFAULT_POOR_ROAD_OFFSET_INCHES, 1, 10)

  @staticmethod
  def _position_ramp_mps(speed_ms: float) -> float:
    blend = max(0.0, min(1.0, (speed_ms - 25 * CV.MPH_TO_MS) / (55 * CV.MPH_TO_MS - 25 * CV.MPH_TO_MS)))
    return POSITION_RAMP_LOW_SPEED_IN_MPS + blend * (
      POSITION_RAMP_HIGH_SPEED_IN_MPS - POSITION_RAMP_LOW_SPEED_IN_MPS
    )

  def _configured_position_rate(self, speed_ms: float) -> float:
    blend = max(0.0, min(1.0, (speed_ms * CV.MS_TO_MPH - 25.0) / 30.0))
    return (self.offset_city_rate + blend * (self.offset_highway_rate - self.offset_city_rate)) * INCH_TO_M

  @staticmethod
  def _native_lane_change_state(model) -> int:
    try:
      state = model.meta.laneChangeState
      # pycapnp enums expose .raw; int(_DynamicEnum) raises TypeError.
      value = int(getattr(state, "raw", state))
      return value if value in (0, 1, 2, 3) else -1
    except AttributeError:
      return 0
    except (TypeError, ValueError, OverflowError):
      return -1

  def _begin_lane_change(self, now: float) -> None:
    self.lane_change_suppressed = True  # Suppress nudge/curve requests, not the preferred offset.
    self.offset_recovery_pending = True
    self._log("lane_change_started", starting_offset_m=round(self.last_output or 0.0, 4))
    if self.nudge_direction:
      self._log("nudge_cancelled", reason="lane_change",
                elapsed_seconds=round(max(0.0, now - self.nudge_started_at), 2),
                magnitude_inches=self.nudge_magnitude_inches)
    self.nudge_direction = 0
    self.nudge_magnitude_inches = 0
    self.nudge_started_at = 0.0
    self.nudge_gesture_origin = None
    self.pending_nudge_direction = 0
    self.pending_nudge_action = "none"
    self.pending_nudge_peak_torque = 0.0
    self._clear_nudge_timer()
    self.curve_active = False
    self.curve_direction = 0
    self.curve_reversal_direction = 0
    self.curve_reversal_frames = 0
    self.curve_reference_samples = []
    self.curve_reference_clearance = None
    self.edge_geometry_reference = None
    self.lane_change_started_at = now
    recently_approved = (self.last_trusted_geometry_at is not None and
                         now - self.last_trusted_geometry_at <= GEOMETRY_HOLD_SECONDS and
                         self.automatic_output * self.last_trusted_target > 0)
    self.lane_change_carry_limit = min(abs(self.automatic_output), abs(self.last_trusted_target)) if recently_approved else 0.0
    # The native maneuver owns crossing the painted boundary. Carry only this
    # prevalidated amount, never enlarge it on ambiguous crossing geometry.
    self.offset_smoother.reset(self.automatic_output)

  def _independent_clearance(self, model, direction: int, horizon: float, *, edges_only: bool = False):
    """Current requested-side evidence, independent of the full lane corridor.

    During a native crossing paint is intentionally crossed, so only physical
    road edges can bound this check. Missing evidence is not clearance approval.
    """
    side = 0 if direction > 0 else 1
    candidates = []
    try:
      if not edges_only and model.laneLineProbs[side + 1] >= MIN_LANE_PROBABILITY:
        candidates.append((model.laneLines[side + 1], self.vehicle_width_inches, 0.0))
      edges, stds = list(getattr(model, "roadEdges", [])), list(getattr(model, "roadEdgeStds", []))
      if len(edges) == 2 and len(stds) == 2 and 0 <= self._finite(stds[side]) <= MAX_ROAD_EDGE_STD:
        candidates.append((edges[side], max(self.vehicle_width_inches, R1T_MIRRORS_OPEN_WIDTH_INCHES), ROAD_EDGE_EXTRA_BUFFER_M))
      allowances = []
      for boundary, width, extra in candidates:
        margin = (width / 2 + self.boundary_buffer_inches) * INCH_TO_M + extra
        clearances = []
        for distance in (0.0, MIN_CORRIDOR_SAMPLE_M, SAMPLE_DISTANCE_M, horizon):
          edge = self._interpolate_boundary(boundary, distance)
          path = 0.0 if distance == 0 else self._interpolate_boundary(model.position, distance)
          clearances.append(direction * (path - edge) - margin)
        allowances.append(max(0.0, min(clearances) + direction * (self.last_output or 0.0)))
      return min(allowances) if allowances else None
    except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
      return None

  def _held_target(self, requested: float, now: float, independent_clearance=None) -> float:
    output = self.automatic_output
    if (self.last_trusted_geometry_at is None or now - self.last_trusted_geometry_at > GEOMETRY_HOLD_SECONDS or
        requested * output <= 0 or requested * self.last_trusted_target <= 0):
      return 0.0
    limit = min(abs(output), abs(requested), abs(self.last_trusted_target))
    if independent_clearance is not None:
      limit = min(limit, independent_clearance)
    return math.copysign(limit, requested)

  def _update_lane_change(self, CS, model, horizon: float, fresh_model: bool, dt: float, now: float) -> None:
    requested = {2: 1, 3: -1}.get(self.lane_position_preference, 0) * self.lane_position_bias_inches * INCH_TO_M
    direction = 1 if requested > 0 else -1 if requested < 0 else 0
    target, reason = 0.0, "approved"
    try:
      for distance in (0.0, SAMPLE_DISTANCE_M, horizon):
        self._interpolate_boundary(model.position, distance)
      valid_path = True
    except (AttributeError, TypeError, ValueError, OverflowError):
      valid_path = False
    if CS.steeringPressed or not fresh_model or not valid_path:
      self.automatic_output = 0.0
      self.last_trusted_geometry_at = None
      self.lane_change_carry_limit = 0.0
      reason = "driver_steering" if CS.steeringPressed else "model stale or invalid"
    elif direction:
      geometry, reason = self._confirmed_geometry(model, horizon, now, fresh_model)
      edge_clearance = self._independent_clearance(model, direction, horizon, edges_only=True)
      if edge_clearance is not None:
        self.lane_change_carry_limit = min(self.lane_change_carry_limit, edge_clearance)
      # In finishing the model has selected the destination lane. Its fresh
      # corridor can authorize the destination preference before native off.
      if self.lane_change_state == 3 and geometry is not None:
        clearance = min(geometry[5], geometry[3]) if direction > 0 else min(geometry[6], geometry[4])
        allowance = max(0.0, clearance + direction * (self.last_output or 0.0))
        if edge_clearance is not None:
          allowance = min(allowance, edge_clearance)
        target = math.copysign(min(abs(requested), allowance), requested)
        self.last_trusted_geometry_at, self.last_trusted_target = now, target
        reason = "destination_geometry"
      elif requested * self.automatic_output > 0 and now - self.lane_change_started_at <= LANE_CHANGE_CARRY_MAX_SECONDS:
        target = math.copysign(min(abs(requested), abs(self.automatic_output), self.lane_change_carry_limit), requested)
        reason = "native_crossing_carry" if target else "geometry_wait"
      else:
        reason = "geometry_wait"
    step = LANE_CHANGE_HANDOFF_MPS * dt
    self.automatic_output += max(-step, min(step, target - self.automatic_output))
    self.offset_smoother.reset(self.automatic_output)
    self._publish(self.automatic_output)
    status = "ramp_in" if abs(target - self.automatic_output) > 1e-6 else "approved"
    if reason in ("geometry_hold", "geometry_wait"):
      status = reason
    elif abs(target) < abs(requested) and reason in ("destination_geometry", "native_crossing_carry"):
      status = "boundary_clearance"
    self._publish_active_offset_status(requested, self.last_output or 0.0, "lane_position_referenced", status, now)
    if now - self.last_lane_change_log >= SAMPLE_LOG_PERIOD_SECONDS:
      self._log("lane_change_offset", native_state=self.lane_change_state, geometry_status=reason,
                requested_offset_m=round(requested, 4), approved_target_offset_m=round(target, 4),
                published_offset_m=round(self.last_output or 0.0, 4))
      self.last_lane_change_log = now

  def _clear_nudge_timer(self) -> None:
    if self.nudge_timer_cleared:
      return
    try:
      self.params_memory.put("RivianPilotNudgeTimerRemaining", 0)
      self.params_memory.put("RivianPilotNudgeTimerHeartbeat", 0.0)
    except Exception:
      pass
    self.nudge_timer_cleared = True

  def _clear_active_offset_status(self) -> None:
    if self.active_offset_status_cleared:
      return
    self.last_active_offset_status = None
    self.last_active_offset_heartbeat = 0.0
    try:
      self.params_memory.put("RivianPilotActiveOffsetTitle", "")
      self.params_memory.put("RivianPilotActiveOffsetDetail", "")
      self.params_memory.put("RivianPilotActiveOffsetHeartbeat", 0.0)
    except Exception:
      pass
    self.active_offset_status_cleared = True

  @staticmethod
  def _offset_source_label(source: str) -> str:
    if source == "manual_nudge":
      return "Manual"
    if source.startswith("automatic_curve"):
      return "Curve"
    if source.startswith("lane_position"):
      return "Auto"
    return "Offset"

  @staticmethod
  def _limiter_label(reason: str) -> str:
    return {
      "boundary_clearance": "Boundary limit",
      "poor_road_cap": "Road limit",
      "fork_hold": "Fork",
      "geometry_wait": "Low confidence",
      "geometry_hold": "Holding briefly",
      "ramp_in": "Adjusting",
      "curve_transition": "Curve transition",
    }.get(reason, "")

  def _publish_active_offset_status(self, requested_m: float, applied_m: float, source: str,
                                    limiter_reason: str, now: float) -> None:
    if not self.active_offset_display or not self.go_live:
      self._clear_active_offset_status()
      return
    show_source = (source == "manual_nudge" or self.offset_display_mode == OffsetDisplayMode.all or
                   (self.offset_display_mode == OffsetDisplayMode.manual_and_curves and source.startswith("automatic_curve")))
    if not show_source:
      if self.nudge_direction and self.nudge_magnitude_inches:
        direction = "L" if self.nudge_direction > 0 else "R"
        # Show the saved request explicitly as held, never as applied movement.
        self._write_active_offset_status(f"Manual {direction} held",
                                         f'Saved {self.nudge_magnitude_inches}" during curve', now)
      else:
        self._clear_active_offset_status()
      return
    requested_inches = abs(requested_m) / INCH_TO_M
    applied_inches = abs(applied_m) / INCH_TO_M
    # Ignore sub-quarter-inch noise, but keep a blocked request visible.
    if requested_inches < 0.25 and applied_inches < 0.25:
      self._clear_active_offset_status()
      return
    direction_value = applied_m if applied_inches >= 0.25 else requested_m
    direction = "L" if direction_value > 0.0 else "R"
    source_label = self._offset_source_label(source)
    distance = f"{applied_inches:.1f}".removesuffix(".0")
    title = f'{source_label} {direction} {distance}"' if applied_inches >= 0.25 else f"{source_label} {direction} blocked"
    detail = self._limiter_label(limiter_reason)
    if not detail and self.nudge_direction and source != "manual_nudge":
      saved_direction = "L" if self.nudge_direction > 0 else "R"
      detail = f'Saved {saved_direction} {self.nudge_magnitude_inches}"'
    self._write_active_offset_status(title, detail, now)

  def _write_active_offset_status(self, title: str, detail: str, now: float) -> None:
    status = (title, detail)
    try:
      self.active_offset_status_cleared = False
      if status != self.last_active_offset_status:
        self.params_memory.put("RivianPilotActiveOffsetTitle", title)
        self.params_memory.put("RivianPilotActiveOffsetDetail", detail)
        self.last_active_offset_status = status
      if now - self.last_active_offset_heartbeat >= 0.5:
        self.params_memory.put("RivianPilotActiveOffsetHeartbeat", float(now))
        self.last_active_offset_heartbeat = now
    except Exception as e:
      # Display telemetry is optional and cannot alter the control output.
      self._log("active_offset_display_failure_suppressed", error_type=type(e).__name__)

  def _publish_correction_alert(self, target_m: float, source: str, now: float) -> None:
    if (not self.correction_alert_enabled or not self.go_live or
        not source.startswith("automatic_curve") or abs(target_m) < 0.5 * INCH_TO_M or
        self.last_alert_episode == self.curve_episode_id):
      return
    try:
      direction = "left" if target_m > 0.0 else "right"
      inches = max(1, min(10, int(round(abs(target_m) / INCH_TO_M))))
      self.params_memory.put("RivianPilotLaneCorrectionAlertDirection", direction)
      self.params_memory.put("RivianPilotLaneCorrectionAlertInches", inches)
      self.params_memory.put("RivianPilotLaneCorrectionAlertAt", float(now))
      self.last_alert_episode = self.curve_episode_id
      self._log("correction_alert", episode_id=self.curve_episode_id, direction=direction,
                approved_inches=inches, source=source)
    except Exception as e:
      # Notification is optional and must never affect the offset controller.
      self._log("correction_alert_failure_suppressed", error_type=type(e).__name__)

  def _log(self, action: str, **kwargs) -> None:
    if not self.feature_logging:
      return
    # Optional diagnostic values are represented by a missing key. Keeping
    # unsupported values out of the structured record prevents a diagnostic
    # serialization problem from affecting future records.
    fields = {key: value for key, value in kwargs.items() if value is not None}
    fields["log_failure_count"] = self.log_failure_count
    try:
      cloudlog.event("rivianpilot lane position", action=action, **fields)
    except Exception as e:
      # Logging is observational and must never alter lane-position state or
      # permanently disable itself after one malformed/dropped record.
      self.log_failure_count += 1
      now = time.monotonic()
      if self.last_log_error_at is None or now - self.last_log_error_at >= LOG_ERROR_REPORT_PERIOD_SECONDS:
        self.last_log_error_at = now
        try:
          cloudlog.error(f"rivianpilot lane position logging failure: {type(e).__name__}")
        except Exception:
          pass

  def _publish(self, offset_m: float) -> None:
    # Go Live always includes observation. Do not require both toggles or run a
    # second copy of the feature when both are enabled.
    try:
      output = self._finite(offset_m) if self.go_live and not self.faulted else 0.0
      if abs(output) > MAX_AUTOMATIC_OFFSET_M:
        raise ValueError("custom offset exceeds R1T limit")
      # Slow optional rates need smaller writes to avoid accumulating several
      # updates into one visible step. The consumer still filters the transform.
      publish_threshold = 0.00005 if self.speed_based_offset else 0.001
      if self.last_output is None or abs(output - self.last_output) >= publish_threshold or (output == 0.0 and self.last_output != 0.0):
        self.params.put("RivianPilotDynamicCameraOffset", float(round(output, 4)), block=False)
        self.last_output = output
      now = time.monotonic()
      if now - self.last_heartbeat >= 0.5:
        self.params.put("RivianPilotDynamicCameraOffsetUpdated", float(now), block=False)
        self.last_heartbeat = now
    except Exception:
      # Stop refreshing the heartbeat. modeld rejects the stale custom offset
      # within one second and resumes unmodified core behavior.
      self.faulted = True
      self.last_output = 0.0
      raise

  def _sample_geometry(self, model, corridor_horizon_m: float = SAMPLE_DISTANCE_M) -> tuple[
    float, float, float, float, float, float, float, float, float, float, float,
  ]:
    probs = list(model.laneLineProbs)
    lines = list(model.laneLines)
    path_x = list(model.position.x)
    path_y = list(model.position.y)
    if (len(probs) < 3 or len(lines) < 3 or
        any(not math.isfinite(p) or not 0.0 <= p <= 1.0 for p in probs[1:3])):
      raise ValueError("invalid lane confidence")
    confident = [p >= MIN_LANE_PROBABILITY for p in probs[1:3]]
    edge_side = None
    if not all(confident):
      if not any(confident):
        raise ValueError("lane confidence")
      edge_side = 0 if not confident[0] else 1
      edges, stds = list(getattr(model, "roadEdges", [])), list(getattr(model, "roadEdgeStds", []))
      if len(edges) != 2 or len(stds) != 2 or not 0.0 <= self._finite(stds[edge_side]) <= MAX_ROAD_EDGE_STD:
        raise ValueError("road edge uncertainty")
      lines[edge_side + 1] = edges[edge_side]
    left_x, left_y = list(lines[1].x), list(lines[1].y)
    right_y = list(lines[2].y)
    usable = min(len(left_x), len(left_y), len(right_y))
    if usable == 0 or not path_x or not path_y:
      raise ValueError("lane geometry")
    def sample_at(distance_m: float):
      if edge_side is not None:
        # An edge and a painted line need not share the same x grid. Require
        # actual coverage; extrapolating an unseen curb is not clearance evidence.
        left = self._interpolate_boundary(lines[1], distance_m)
        right = self._interpolate_boundary(lines[2], distance_m)
        path = self._interpolate_boundary(model.position, distance_m)
        return left, right, path
      lane_index = min(range(usable), key=lambda i: abs(float(left_x[i]) - distance_m))
      path_index = min(range(min(len(path_x), len(path_y))),
                       key=lambda i: abs(float(path_x[i]) - float(left_x[lane_index])))
      return float(left_y[lane_index]), float(right_y[lane_index]), float(path_y[path_index])

    left, right, path = sample_at(SAMPLE_DISTANCE_M)
    near_left, near_right, _ = sample_at(0.0)
    if not all(math.isfinite(v) for v in (left, right, path, near_left, near_right)):
      raise ValueError("non-finite geometry")
    # Live model coordinates increase toward driver-right: laneLines[1] is the
    # current lane's left boundary and laneLines[2] is its right boundary.
    if left >= right:
      raise ValueError("lane orientation")
    width = right - left
    if not MIN_LANE_WIDTH_M <= width <= MAX_LANE_WIDTH_M:
      raise ValueError("implausible lane width")
    near_width = near_right - near_left
    if near_left >= near_right or not MIN_LANE_WIDTH_M <= near_width <= MAX_LANE_WIDTH_M:
      raise ValueError("implausible near lane width")
    corridor_widths = []
    corridor_samples = []
    for distance_m in (MIN_CORRIDOR_SAMPLE_M, SAMPLE_DISTANCE_M,
                       max(SAMPLE_DISTANCE_M, min(MAX_CORRIDOR_HORIZON_M, corridor_horizon_m))):
      corridor_left, corridor_right, corridor_path = sample_at(distance_m)
      if not all(math.isfinite(v) for v in (corridor_left, corridor_right, corridor_path)):
        raise ValueError("non-finite geometry")
      corridor_width = corridor_right - corridor_left
      if not MIN_LANE_WIDTH_M <= corridor_width <= MAX_LANE_WIDTH_M:
        raise ValueError("fork or merge")
      if not corridor_left < corridor_path < corridor_right:
        raise ValueError("fork or merge")
      corridor_widths.append(corridor_width)
      corridor_samples.append((corridor_left, corridor_right, corridor_path))
    width_delta = max(corridor_widths) - min(corridor_widths)
    if width_delta > FORK_WIDTH_DELTA_M:
      raise ValueError("fork or merge")
    # Unlike paint, a physical road edge also requires mirror clearance. The
    # extra margin is conservative, not a calibrated probability guarantee.
    vehicle_width = max(self.vehicle_width_inches, R1T_MIRRORS_OPEN_WIDTH_INCHES) if edge_side is not None else self.vehicle_width_inches
    half_vehicle_width_m = vehicle_width * INCH_TO_M / 2.0
    boundary_buffer_m = self.boundary_buffer_inches * INCH_TO_M
    left_buffer = boundary_buffer_m + (ROAD_EDGE_EXTRA_BUFFER_M if edge_side == 0 else 0.0)
    right_buffer = boundary_buffer_m + (ROAD_EDGE_EXTRA_BUFFER_M if edge_side == 1 else 0.0)
    # position.y at the lookahead is the model's future planned path, not the
    # truck's current physical position. Use the near-field lane boundaries
    # around vehicle center (y=0) and the planned path for movement clearance.
    # Keep signed deficits so an already-crossed margin reduces the next target.
    planned_left_clearance = path - left - half_vehicle_width_m - left_buffer
    planned_right_clearance = right - path - half_vehicle_width_m - right_buffer
    vehicle_left_clearance = -near_left - half_vehicle_width_m - left_buffer
    vehicle_right_clearance = near_right - half_vehicle_width_m - right_buffer
    if edge_side is not None:
      if max(corridor_widths + [near_width]) - min(corridor_widths + [near_width]) > FORK_WIDTH_DELTA_M:
        raise ValueError("fork or merge")
      planned_left_clearance = min(p - l - half_vehicle_width_m - left_buffer for l, r, p in corridor_samples)
      planned_right_clearance = min(r - p - half_vehicle_width_m - right_buffer for l, r, p in corridor_samples)
      # Do not infer a usable lane from an edge corridor that already places
      # either side of the vehicle outside its clearance envelope.
      if min(planned_left_clearance, planned_right_clearance, vehicle_left_clearance, vehicle_right_clearance) < 0.0:
        raise ValueError("road edge clearance")
    lane_center = (left + right) / 2.0
    return (width, path, lane_center, planned_left_clearance, planned_right_clearance,
            vehicle_left_clearance, vehicle_right_clearance,
            float(probs[1]), float(probs[2]), width_delta, near_width)

  def _sample_geometry_if_authoritative(self, model, corridor_horizon_m: float):
    try:
      geometry = self._sample_geometry(model, corridor_horizon_m)
      source = ("road_edge_left" if geometry[7] < MIN_LANE_PROBABILITY else
                "road_edge_right" if geometry[8] < MIN_LANE_PROBABILITY else "authoritative")
      return geometry, source
    except (ValueError, TypeError, AttributeError, IndexError, OverflowError) as e:
      # Unknown geometry blocks custom movement, but does not erase a held
      # manual preference. A fresh valid reference is required before reapplying it.
      return None, str(e)

  @staticmethod
  def _interpolate_boundary(line, distance_m: float) -> float:
    x, y = list(line.x), list(line.y)
    if (len(x) < 2 or len(x) != len(y) or
        not all(math.isfinite(v) for v in x + y) or
        any(b <= a for a, b in zip(x, x[1:], strict=False)) or x[0] > 0.5 or x[-1] < distance_m):
      raise ValueError("road edge coverage")
    if distance_m <= x[0]:
      return y[0]
    for i in range(1, len(x)):
      if x[i] >= distance_m:
        fraction = (distance_m - x[i - 1]) / (x[i] - x[i - 1])
        return y[i - 1] + fraction * (y[i] - y[i - 1])
    raise ValueError("road edge coverage")

  def _confirmed_geometry(self, model, horizon: float, now: float, fresh_model: bool):
    geometry, source = self._sample_geometry_if_authoritative(model, horizon) if fresh_model else (None, "model stale or invalid")
    if geometry is None or not source.startswith("road_edge_"):
      self.edge_geometry_reference = None
      return geometry, source
    # Confirm the inferred corridor over distinct fresh model frames. Compare
    # widths and near-body clearances, which are not shifted by lookahead yaw.
    signature = (geometry[0], geometry[5], geometry[6], geometry[9], geometry[10])
    previous = self.edge_geometry_reference
    stable = (previous is not None and previous[0] == source and now - self.edge_geometry_at <= 0.25 and
              max(abs(a - b) for a, b in zip(signature, previous[1], strict=True)) <= ROAD_EDGE_MAX_SAMPLE_CHANGE_M)
    if not stable:
      self.edge_geometry_since = now
    self.edge_geometry_reference = (source, signature)
    self.edge_geometry_at = now
    if now - self.edge_geometry_since < ROAD_EDGE_CONFIRM_SECONDS:
      return None, "road edge confirming"
    return geometry, source

  def _publish_recovery_status(self, reason: str, now: float) -> None:
    if self.active_offset_display and self.auto_offset_display and self.go_live:
      self._write_active_offset_status("Offset paused", reason, now)
    else:
      self._clear_active_offset_status()

  @staticmethod
  def _predicted_curve(model) -> tuple[float, float]:
    """Return strongest predicted lateral acceleration and its time in the near horizon."""
    try:
      times = list(model.position.t)
      yaw_rates = list(model.orientationRate.z)
      speeds = list(model.velocity.x)
      usable = min(len(times), len(yaw_rates), len(speeds))
      candidates = []
      for i in range(usable):
        t = float(times[i])
        yaw_rate = float(yaw_rates[i])
        speed = max(0.0, float(speeds[i]))
        if not all(math.isfinite(v) for v in (t, yaw_rate, speed)):
          continue
        if PREDICTIVE_LOOKAHEAD_START_S <= t <= PREDICTIVE_LOOKAHEAD_END_S:
          candidates.append((yaw_rate * speed, t))
      return max(candidates, key=lambda value: abs(value[0])) if candidates else (0.0, 0.0)
    except (AttributeError, TypeError, ValueError, OverflowError):
      return 0.0, 0.0

  @staticmethod
  def _diagnostics(CS, model, controls, car_control=None, car_output=None) -> dict:
    """Best-effort diagnostic fields; unavailable inputs never affect control."""
    diagnostics = {}
    try:
      diagnostics["driver_torque"] = round(float(CS.steeringTorque), 3)
      diagnostics["eps_torque"] = round(float(getattr(CS, "steeringTorqueEps", 0.0)), 3)
      diagnostics["steering_angle_deg"] = round(float(getattr(CS, "steeringAngleDeg", 0.0)), 3)
      diagnostics["steering_rate_deg_s"] = round(float(getattr(CS, "steeringRateDeg", 0.0)), 3)
      diagnostics["yaw_rate_rad_s"] = round(float(getattr(CS, "yawRate", 0.0)), 4)
      diagnostics["accel_ms2"] = round(float(getattr(CS, "aEgo", 0.0)), 3)
    except (TypeError, ValueError, OverflowError):
      pass
    try:
      actual_curvature = float(controls.curvature)
      desired_curvature = float(controls.desiredCurvature)
      if math.isfinite(actual_curvature) and math.isfinite(desired_curvature):
        diagnostics["actual_curvature"] = round(actual_curvature, 7)
        diagnostics["desired_curvature"] = round(desired_curvature, 7)
        diagnostics["actual_lateral_accel_ms2"] = round(actual_curvature * float(CS.vEgo) ** 2, 3)
        diagnostics["desired_lateral_accel_ms2"] = round(desired_curvature * float(CS.vEgo) ** 2, 3)
      lateral_state = getattr(controls, "lateralControlState", None)
      controller_type = lateral_state.which() if lateral_state is not None else "unavailable"
      diagnostics["controller_type"] = controller_type
      lateral_log = getattr(lateral_state, controller_type) if lateral_state is not None else None
      diagnostics["controller_saturated"] = bool(getattr(lateral_log, "saturated", False))
      diagnostics["controller_output"] = round(float(getattr(lateral_log, "output", 0.0)), 4)
    except (AttributeError, TypeError, ValueError, OverflowError):
      pass
    try:
      diagnostics["requested_torque"] = round(float(car_control.actuators.torque), 4)
    except (AttributeError, TypeError, ValueError, OverflowError):
      pass
    try:
      diagnostics["applied_torque"] = round(float(car_output.actuatorsOutput.torque), 4)
    except (AttributeError, TypeError, ValueError, OverflowError):
      pass
    try:
      edge_stds = list(getattr(model, "roadEdgeStds", []))
      diagnostics["left_road_edge_std"] = round(float(edge_stds[0]), 3) if len(edge_stds) >= 2 else None
      diagnostics["right_road_edge_std"] = round(float(edge_stds[1]), 3) if len(edge_stds) >= 2 else None
    except (TypeError, ValueError, OverflowError):
      pass
    return diagnostics

  def _safe_diagnostics(self, CS, model, controls, car_control=None, car_output=None) -> dict:
    if self.diagnostic_faulted:
      return {}
    try:
      return self._diagnostics(CS, model, controls, car_control, car_output)
    except Exception as e:
      self.diagnostic_faulted = True
      if not self.diagnostic_error_logged:
        self.diagnostic_error_logged = True
        try:
          cloudlog.event("rivianpilot feature error", feature="lane_position_diagnostics",
                         errors=["diagnostic_failure_suppressed"], error_type=type(e).__name__)
        except Exception:
          pass
      return {}

  def _reset(self, reason: str) -> None:
    had_offset = self.last_output not in (None, 0.0) or self.nudge_direction != 0 or self.curve_active
    if self.nudge_direction:
      now = time.monotonic()
      self._log("nudge_cancelled", reason=reason,
                elapsed_seconds=round(max(0.0, now - self.nudge_started_at), 2),
                magnitude_inches=self.nudge_magnitude_inches)
    self.nudge_direction = 0
    self.nudge_magnitude_inches = 0
    self.nudge_started_at = 0.0
    self._clear_nudge_timer()
    self.nudge_gesture_origin = None
    self.pending_nudge_direction = 0
    self.pending_nudge_peak_torque = 0.0
    self.pending_nudge_action = "none"
    self.nudge_trigger_peak_torque = 0.0
    self.curve_active = False
    self.curve_direction = 0
    self.curve_reversal_direction = 0
    self.curve_reversal_frames = 0
    self.curve_episode_started = 0.0
    self.curve_reference_samples = []
    self.curve_reference_clearance = None
    self.curve_geometry_misses = 0
    self.fork_hold = False
    self.fork_recovery_frames = 0
    self.predicted_curve_direction = 0
    self.predicted_curve_stable_frames = 0
    self.automatic_request_direction = 0
    self.automatic_output = 0.0
    self.lane_change_suppressed = False
    self.offset_recovery_pending = False
    self.edge_geometry_reference = None
    self.last_model_frame = None
    self.offset_smoother.reset(0.0)
    self.lane_change_state = 0
    self.lane_change_started_at = 0.0
    self.lane_change_carry_limit = 0.0
    self.last_trusted_geometry_at = None
    self.last_trusted_target = 0.0
    self.last_lane_change_log = 0.0
    self._publish(0.0)
    if had_offset:
      self._log("reset", reason=reason)

  def update(self, CS: structs.CarState, lat_active: bool, model, controls, car_control=None,
             car_output=None, now: float | None = None, *, model_valid: bool = True,
             model_frame: int | None = None) -> None:
    now = time.monotonic() if now is None else now
    if now - self.last_param_read >= PARAM_REFRESH_SECONDS:
      previous_go_live = self.go_live
      previous_lane_position_preference = self.lane_position_preference
      self.get_params()
      self.last_param_read = now
      if self.lane_position_preference != previous_lane_position_preference or not self.nudge_enabled:
        self.nudge_direction = 0
        self.nudge_magnitude_inches = 0
        self.nudge_gesture_origin = None
        self.pending_nudge_direction = 0
        self.pending_nudge_action = "none"
      if self.go_live and not previous_go_live:
        # Observation may have a fully ramped simulated output. A live session
        # must always start from zero and build a fresh geometry reference.
        self._reset("go_live_enabled")
    if self.faulted or now - self.last_update < UPDATE_PERIOD_SECONDS:
      return
    update_dt = min(0.5, max(UPDATE_PERIOD_SECONDS, now - self.last_update)) if self.last_update > 0.0 else UPDATE_PERIOD_SECONDS
    self.last_update = now

    if not (self.observe or self.go_live):
      self._reset("disabled")
      return
    if CS.gearShifter != structs.CarState.GearShifter.drive or not lat_active:
      self._reset("inactive")
      return
    fresh_model = model_valid and (model_frame is None or model_frame != self.last_model_frame)
    self.last_model_frame = model_frame
    horizon = max(SAMPLE_DISTANCE_M, min(MAX_CORRIDOR_HORIZON_M,
                  max(self._finite(CS.vEgo), 0.0) * PREDICTIVE_LOOKAHEAD_END_S))
    previous_lane_change_state = self.lane_change_state
    self.lane_change_state = self._native_lane_change_state(model)
    if self.lane_change_state < 0:
      self._reset("invalid_lane_change_state")
      return
    if self.lane_change_state in (2, 3):
      if not self.lane_change_suppressed:
        self._begin_lane_change(now)
      self._update_lane_change(CS, model, horizon, fresh_model, update_dt, now)
      return
    if self.lane_change_suppressed:
      self.lane_change_suppressed = False
      self._log("lane_change_complete", native_state=self.lane_change_state,
                published_offset_m=round(self.last_output or 0.0, 4))
      self.curve_reference_samples = []
      self.curve_reference_clearance = None
      self.curve_geometry_misses = 0
      self.automatic_request_direction = 0
    lane_change_reentry = previous_lane_change_state in (2, 3)

    torque = self._finite(CS.steeringTorque)
    if CS.steeringPressed:
      self.offset_recovery_pending = False
      self.last_trusted_geometry_at = None
      # Steering always overrides the offset. Only a completed gesture changes
      # the stored request; sustained pressure cannot produce repeated increments.
      if self.nudge_gesture_origin is None:
        self.nudge_gesture_origin = self.nudge_direction
      if self.nudge_enabled and self.lane_change_state == 0 and not (CS.leftBlinker or CS.rightBlinker) and abs(torque) >= self.nudge_torque_threshold:
        candidate_direction = 1 if torque > 0.0 else -1
        if self.pending_nudge_direction != candidate_direction:
          self.pending_nudge_peak_torque = torque
        elif abs(torque) > abs(self.pending_nudge_peak_torque):
          self.pending_nudge_peak_torque = torque
        self.pending_nudge_direction = candidate_direction
        self.pending_nudge_action = ("cancel_opposite" if self.nudge_gesture_origin and
                                     candidate_direction != self.nudge_gesture_origin else
                                     "increment" if self.nudge_gesture_origin else "start")
      self.curve_reference_samples = []
      self.curve_reference_clearance = None
      self.edge_geometry_reference = None
      self.curve_reversal_direction = 0
      self.curve_reversal_frames = 0
      self.automatic_request_direction = 0
      self.automatic_output = 0.0
      self.offset_smoother.reset(0.0)
      self._clear_nudge_timer()
      self._publish(0.0)
      return
    if self.nudge_enabled and self.pending_nudge_direction:
      action = self.pending_nudge_action
      if action == "cancel_opposite":
        self.nudge_direction = 0
        self.nudge_magnitude_inches = 0
        self.nudge_started_at = 0.0
        self._log("nudge_neutralized", requested_direction=self.pending_nudge_direction)
      else:
        self.nudge_direction = self.pending_nudge_direction
        self.nudge_magnitude_inches = min(self.nudge_max_inches,
          self.nudge_magnitude_inches + 1 if action == "increment" else self.nudge_offset_inches)
        self.nudge_started_at = now
        self.nudge_trigger_peak_torque = self.pending_nudge_peak_torque
        self._log("nudge_incremented" if action == "increment" else "nudge_started",
                  direction=self.nudge_direction, magnitude_inches=self.nudge_magnitude_inches,
                  trigger_peak_torque=round(self.nudge_trigger_peak_torque, 3),
                  configured_torque_threshold=round(self.nudge_torque_threshold, 2),
                  activation_after_release=True, persistent=True)
    self.nudge_gesture_origin = None
    self.pending_nudge_direction = 0
    self.pending_nudge_action = "none"
    self.pending_nudge_peak_torque = 0.0
    self._clear_nudge_timer()  # Clear legacy countdown telemetry; there is no expiry.

    desired_curvature = self._finite(controls.desiredCurvature)
    lat_accel = desired_curvature * max(self._finite(CS.vEgo), 0.0) ** 2
    current_curve_strength = min(100.0, abs(lat_accel) / MAX_CURVE_LAT_ACCEL * 100.0)
    predicted_lat_accel, predicted_curve_time = self._predicted_curve(model) if fresh_model else (0.0, 0.0)
    predicted_curve_strength = min(100.0, abs(predicted_lat_accel) / MAX_CURVE_LAT_ACCEL * 100.0)
    predicted_direction = 1 if predicted_lat_accel > 0.0 else -1 if predicted_lat_accel < 0.0 else 0
    if predicted_direction and predicted_curve_strength >= self.curve_threshold_pct:
      if predicted_direction == self.predicted_curve_direction:
        self.predicted_curve_stable_frames += 1
      else:
        self.predicted_curve_direction = predicted_direction
        self.predicted_curve_stable_frames = 1
    else:
      self.predicted_curve_direction = 0
      self.predicted_curve_stable_frames = 0
    predictive_stable = self.predicted_curve_stable_frames >= PREDICTIVE_DIRECTION_STABLE_FRAMES
    current_direction = 1 if lat_accel > 0.0 else -1 if lat_accel < 0.0 else 0
    current_curve_established = current_curve_strength >= self.curve_threshold_pct * CURVE_RELEASE_RATIO
    # Never let a future opposite bend pull against a curve the truck is
    # currently traversing. Prediction may strengthen the same bend or pre-arm
    # the next bend only after current curvature has released.
    prediction_direction_compatible = predicted_direction == current_direction or not current_curve_established
    use_prediction = predictive_stable and prediction_direction_compatible and predicted_curve_strength > current_curve_strength
    curve_lat_accel = predicted_lat_accel if use_prediction else lat_accel
    curve_strength = predicted_curve_strength if use_prediction else current_curve_strength

    # Curves temporarily replace, rather than add to, the saved straight request.
    release_threshold = self.curve_threshold_pct * CURVE_RELEASE_RATIO
    was_curve_active = self.curve_active
    moving = CS.vEgo > POSITION_HOLD_SPEED_MS
    next_curve_active = self.curve_enabled and (
      curve_strength >= (release_threshold if was_curve_active else self.curve_threshold_pct)
      if moving else was_curve_active
    )
    next_direction = 1 if curve_lat_accel > 0.0 else -1 if curve_lat_accel < 0.0 else 0
    reversing = False
    if was_curve_active and next_curve_active and moving and next_direction != self.curve_direction:
      # A future opposite bend alone cannot reverse an established current
      # curve (prediction_direction_compatible above). Once the current request
      # releases or reverses, retire the old offset while confirming the new
      # direction. Require elapsed time AND distinct frames, not one noisy sign.
      if fresh_model:
        if self.curve_reversal_direction != next_direction or update_dt > 0.25:
          self.curve_reversal_direction = next_direction
          self.curve_reversal_since = now
          self.curve_reversal_frames = 0
        self.curve_reversal_frames += 1
        confirmed = (self.curve_reversal_frames >= CURVE_REVERSAL_CONFIRM_FRAMES and
                     now - self.curve_reversal_since >= CURVE_REVERSAL_CONFIRM_SECONDS)
      else:
        self.curve_reversal_direction = 0
        self.curve_reversal_frames = 0
        confirmed = False
      if confirmed:
        self._log("curve_direction_changed", previous_direction=self.curve_direction, next_direction=next_direction)
        was_curve_active = False  # Start a new episode and a new clearance reference.
        self.curve_reversal_direction = 0
        self.curve_reversal_frames = 0
      else:
        reversing = True
    else:
      self.curve_reversal_direction = 0
      self.curve_reversal_frames = 0
    if was_curve_active and next_curve_active:
      next_direction = self.curve_direction
    self.curve_active = next_curve_active
    if next_curve_active and not was_curve_active:
      self.curve_episode_id += 1
      self.curve_episode_started = now
      self.curve_direction = next_direction
      self._log("curve_started", episode_id=self.curve_episode_id,
                turn_direction="right" if next_direction > 0 else "left",
                offset_direction="left" if next_direction > 0 else "right",
                configured_offset_inches=self.curve_offset_inches)

    lane_position_request = ({2: 1, 3: -1}.get(self.lane_position_preference, 0) *
                             self.lane_position_bias_inches * INCH_TO_M)
    nudge_request = self.nudge_direction * min(self.nudge_magnitude_inches or self.nudge_offset_inches,
                                              self.nudge_max_inches) * INCH_TO_M
    curve_request = self.curve_direction * self.curve_offset_inches * INCH_TO_M if self.curve_active else 0.0
    if self.curve_active:
      requested, source = (0.0 if reversing else curve_request), "automatic_curve_referenced"
    elif self.nudge_direction:
      requested, source = nudge_request, "manual_nudge"
    elif self.lane_position_preference:
      requested, source = lane_position_request, "lane_position_referenced"
    else:
      requested, source = 0.0, "none"
    requested = max(-MAX_MANUAL_OFFSET_M, min(MAX_MANUAL_OFFSET_M, requested))
    request_direction = 1 if requested > 0 else -1 if requested < 0 else 0
    if request_direction != self.automatic_request_direction:
      self.curve_reference_samples = []
      self.curve_reference_clearance = None
      self.curve_geometry_misses = 0
      self.automatic_request_direction = request_direction
      self.last_trusted_geometry_at = None

    geometry = None
    geometry_status = "not_needed"
    movement_clearance = None
    reference_state = "inactive"
    limiter_reason = "approved"
    safety_capped = False
    target = 0.0
    if request_direction:
      geometry, geometry_status = self._confirmed_geometry(model, horizon, now, fresh_model)
      if geometry is not None:
        (width, path, lane_center, planned_left, planned_right, vehicle_left, vehicle_right,
         left_prob, right_prob, width_delta, near_width) = geometry
        self.curve_geometry_misses = 0
        if self.fork_hold:
          self.fork_recovery_frames += 1
          if self.fork_recovery_frames >= FORK_RECOVERY_STABLE_FRAMES:
            self.fork_hold = False
            self.fork_recovery_frames = 0
            self._log("fork_recovered", episode_id=self.curve_episode_id)
        # Both near-body and planned-path clearance constrain the movement.
        # Restore only the signed feedback in the requested direction: adding
        # abs(output) on a reversal would incorrectly enlarge the opposite budget.
        movement_clearance = min(vehicle_left, planned_left) if request_direction > 0 else min(vehicle_right, planned_right)
        budget = max(0.0, near_width - (self.vehicle_width_inches + 2 * self.boundary_buffer_inches) * INCH_TO_M)
        compensated_clearance = min(budget, max(0.0, movement_clearance + request_direction * (self.last_output or 0.0)))
        if not self.fork_hold:
          self.curve_reference_samples.append(compensated_clearance)
          self.curve_reference_samples = self.curve_reference_samples[-CURVE_CLEARANCE_FILTER_SAMPLES:]
          if len(self.curve_reference_samples) >= CURVE_REFERENCE_SAMPLES:
            ordered = sorted(self.curve_reference_samples)
            self.curve_reference_clearance = ordered[len(ordered) // 2]
        reference_state = "ready" if self.curve_reference_clearance is not None else "collecting"
      else:
        self.curve_geometry_misses += 1
        reference_state = "missing"
        soft_hold = (fresh_model and geometry_status in SOFT_GEOMETRY_FAILURES and
                     self.last_trusted_geometry_at is not None and now - self.last_trusted_geometry_at <= GEOMETRY_HOLD_SECONDS)
        if not soft_hold:
          self.curve_reference_samples = []
          self.curve_reference_clearance = None
          self.last_trusted_geometry_at = None
        if geometry_status == "fork or merge":
          self.fork_hold = True
          self.fork_recovery_frames = 0
          source = "automatic_curve_fork_hold" if self.curve_active else source
      if geometry is not None and not self.fork_hold and self.curve_reference_clearance is not None:
        clearance = self.curve_reference_clearance
        if geometry is not None:
          clearance = min(clearance, compensated_clearance)
        target = math.copysign(min(abs(requested), clearance), requested)
        safety_capped = abs(target) + 1e-6 < abs(requested)
        limiter_reason = "boundary_clearance" if safety_capped else "approved"
        self.last_trusted_geometry_at, self.last_trusted_target = now, target
      elif not self.fork_hold and fresh_model and geometry_status in SOFT_GEOMETRY_FAILURES and self.last_trusted_geometry_at is not None:
        independent = self._independent_clearance(model, request_direction, horizon)
        target = self._held_target(requested, now, independent)
        safety_capped = abs(target) + 1e-6 < abs(requested)
        limiter_reason = "geometry_hold" if target and abs(target) >= abs(self.automatic_output) - 1e-6 else "geometry_wait"
      elif (self.curve_active and not self.fork_hold and self.relaxed_geometry and
            fresh_model and geometry_status == "lane confidence" and
            self.curve_geometry_misses >= CURVE_GEOMETRY_MISS_LIMIT):
        target = math.copysign(min(abs(requested), min(self.poor_road_offset_inches, 3) * INCH_TO_M), requested)
        safety_capped = abs(target) + 1e-6 < abs(requested)
        limiter_reason = "poor_road_cap" if safety_capped else "poor_road_approved"
      else:
        safety_capped = True
        limiter_reason = "fork_hold" if self.fork_hold else "geometry_wait"

    if lane_change_reentry and geometry is not None and not self.fork_hold and reference_state == "collecting":
      target = math.copysign(min(abs(requested), max(0.0, compensated_clearance)), requested) if requested else 0.0
      # Seed from the confirmed destination on native completion, without a new
      # zero/rebuild cycle. Subsequent frames use normal filtered clearance.
      self.curve_reference_samples = [compensated_clearance] * CURVE_REFERENCE_SAMPLES
      self.curve_reference_clearance = compensated_clearance
      self.last_trusted_geometry_at, self.last_trusted_target = now, target
      limiter_reason = "approved" if abs(target) >= abs(requested) else "boundary_clearance"

    if reversing or (self.curve_active and requested * self.automatic_output < 0.0):
      # Finish removing the previous side before building the new side. This
      # uses the existing safety release rate, independent of optional slow
      # straight-road adjustment. Never jump directly across zero in one step.
      target = 0.0
      limiter_reason = "curve_transition"

    # A single bounded output carries every handoff, including nudge cancellation
    # and curve exit. Speed changes the slew rate, never the requested distance.
    rate = self._position_ramp_mps(max(self._finite(CS.vEgo), 0.0))
    if self.curve_active:
      rate = SHARP_CURVE_RAMP_IN_MPS if curve_strength >= 75 else STRONG_CURVE_RAMP_IN_MPS if curve_strength >= 55 else CURVE_RAMP_IN_MPS
      if use_prediction and predicted_curve_time > 0:
        # Reach toward the upcoming bend within the existing 5 in/s ceiling.
        # Never accelerate a geometry-limited or reversed-side request.
        rate = max(rate, min(SHARP_CURVE_RAMP_IN_MPS, abs(target - self.automatic_output) / max(0.5, predicted_curve_time)))
    if self.offset_recovery_pending and not self.curve_active:
      rate = LANE_CHANGE_HANDOFF_MPS
    if limiter_reason in ("boundary_clearance", "geometry_wait", "fork_hold", "curve_transition"):
      rate = CURVE_RAMP_OUT_MPS
    max_step = rate * update_dt
    smooth_position = self.speed_based_offset and not self.curve_active and not self.offset_recovery_pending and limiter_reason not in (
      "boundary_clearance", "geometry_wait", "geometry_hold", "fork_hold", "curve_transition")
    if smooth_position:
      rate = self._configured_position_rate(max(self._finite(CS.vEgo), 0.0))
      self.automatic_output = self.offset_smoother.update(target, update_dt, rate, self.offset_ramp_time)
    else:
      self.automatic_output += max(-max_step, min(max_step, target - self.automatic_output))
      self.offset_smoother.reset(self.automatic_output)
    if abs(self.automatic_output) < 1e-6:
      self.automatic_output = 0.0
    if abs(self.automatic_output - target) > 1e-6 and limiter_reason == "approved":
      limiter_reason = "ramp_in"
    if self.offset_recovery_pending and (self.curve_active or (geometry is not None and abs(self.automatic_output - requested) < 0.001)):
      self.offset_recovery_pending = False
    applied = self.automatic_output

    self._publish(applied)
    self._publish_active_offset_status(requested, self.last_output or 0.0, source,
                                       limiter_reason, now)
    self._publish_correction_alert(target, source, now)
    diagnostics = self._safe_diagnostics(CS, model, controls, car_control, car_output) if self.feature_logging else {}
    if now - self.last_sample_log >= SAMPLE_LOG_PERIOD_SECONDS:
      geometry_fields = dict(zip(("lane_width_m", "path_y_m", "lane_center_y_m", "planned_left_clearance_m",
                                  "planned_right_clearance_m", "vehicle_left_clearance_m", "vehicle_right_clearance_m",
                                  "left_lane_probability", "right_lane_probability", "corridor_width_delta_m",
                                  "near_lane_width_m"), geometry, strict=True)) if geometry is not None else {}
      self._log("sample", source=source, reference="model_path", speed_ms=round(float(CS.vEgo), 3),
                configured_lane_position=self.lane_position_preference,
                configured_lane_position_inches=self.lane_position_bias_inches,
                configured_offset_inches=self.curve_offset_inches,
                current_curve_strength_pct=round(current_curve_strength, 1),
                predicted_curve_strength_pct=round(predicted_curve_strength, 1),
                predictive_curve_used=use_prediction, curve_active=self.curve_active,
                requested_offset_m=round(requested, 4), approved_target_offset_m=round(target, 4),
                published_offset_m=round(self.last_output or 0.0, 4), safety_capped=safety_capped,
                nudge_direction=self.nudge_direction, nudge_magnitude_inches=self.nudge_magnitude_inches,
                nudge_held=bool(self.nudge_direction), nudge_suspended=bool(self.nudge_direction and self.curve_active),
                limiter_reason=limiter_reason, geometry_status=geometry_status, reference_state=reference_state,
                native_lane_change_state=self.lane_change_state,
                geometry_age_s=round(now - self.last_trusted_geometry_at, 3) if self.last_trusted_geometry_at is not None else None,
                movement_clearance_m=movement_clearance, fork_hold=self.fork_hold,
                ramp_in_inches_per_second=round(rate / INCH_TO_M, 1), go_live=self.go_live, observe=self.observe,
                speed_based_offset=self.speed_based_offset,
                offset_city_rate=self.offset_city_rate, offset_highway_rate=self.offset_highway_rate,
                offset_ramp_time=self.offset_ramp_time,
                **geometry_fields, **diagnostics)
      self.last_sample_log = now

  def suppress_after_error(self, exception: Exception) -> None:
    self.faulted = True
    try:
      self.params.put("RivianPilotDynamicCameraOffset", 0.0, block=False)
      self.params.put("RivianPilotDynamicCameraOffsetUpdated", 0.0, block=False)
      self.last_output = 0.0
      self._clear_active_offset_status()
    except Exception:
      # A stale heartbeat independently forces modeld back to the core offset.
      pass
    if self.error_logged:
      return
    self.error_logged = True
    try:
      cloudlog.event("rivianpilot feature error", feature="lane_position",
                     errors=["runtime_failure_suppressed"], error_type=type(exception).__name__)
    except Exception:
      pass
