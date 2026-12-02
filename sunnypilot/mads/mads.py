"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

import math

from cereal import log, custom

from opendbc.car import structs
from opendbc.car.hyundai.values import HyundaiFlags
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.mads.helpers import MadsSteeringModeOnBrake, read_steering_mode_param, MADS_NO_ACC_MAIN_BUTTON
from openpilot.sunnypilot.mads.state import StateMachine, GEARS_ALLOW_PAUSED_SILENT
from openpilot.sunnypilot.rivianpilot.post_turn_resume import PostTurnAction, PostTurnResume

State = custom.ModularAssistiveDrivingSystem.ModularAssistiveDrivingSystemState
ButtonType = structs.CarState.ButtonEvent.Type
EventName = log.OnroadEvent.EventName
EventNameSP = custom.OnroadEventSP.EventName
GearShifter = structs.CarState.GearShifter
SafetyModel = structs.CarParams.SafetyModel

SET_SPEED_BUTTONS = (ButtonType.accelCruise, ButtonType.resumeCruise, ButtonType.decelCruise, ButtonType.setCruise)
IGNORED_SAFETY_MODES = (SafetyModel.silent, SafetyModel.noOutput)
RIVIAN_MADS_RESUME_WARNING_EVENTS = {
  1: EventNameSP.rivianMadsResumeWarning1Sec,
  2: EventNameSP.rivianMadsResumeWarning2Sec,
  3: EventNameSP.rivianMadsResumeWarning3Sec,
  4: EventNameSP.rivianMadsResumeWarning4Sec,
  5: EventNameSP.rivianMadsResumeWarning5Sec,
}


class ModularAssistiveDrivingSystem:
  def __init__(self, selfdrive):
    self.CP = selfdrive.CP
    self.CP_SP = selfdrive.CP_SP
    self.params = selfdrive.params

    self.enabled = False
    self.active = False
    self.available = False
    self.lateral_mismatch_counter = 0
    self.allow_always = False
    self.no_main_cruise = False
    self.selfdrive = selfdrive
    self.selfdrive.enabled_prev = False
    self.state_machine = StateMachine(self)
    self.events = self.selfdrive.events
    self.events_sp = self.selfdrive.events_sp
    self.disengage_on_accelerator = Params().get_bool("DisengageOnAccelerator")
    if self.CP.brand == "hyundai":
      if self.CP.flags & (HyundaiFlags.HAS_LDA_BUTTON | HyundaiFlags.CANFD):
        self.allow_always = True
    if self.CP.brand == "tesla":
      self.allow_always = True

    if self.CP.brand in MADS_NO_ACC_MAIN_BUTTON:
      self.no_main_cruise = True

    # read params on init
    self.enabled_toggle = self.params.get_bool("Mads")
    self.main_enabled_toggle = self.params.get_bool("MadsMainCruiseAllowed")
    self.steering_mode_on_brake = read_steering_mode_param(self.CP, self.CP_SP, self.params)
    self.unified_engagement_mode = self.params.get_bool("MadsUnifiedEngagementMode")
    self.is_metric = self.params.get_bool("IsMetric")
    self.rivian_mads_auto_resume_speed = self.params.get("RivianMadsAutoResumeSpeed", return_default=True)
    self.rivian_mads_resume_delay = self.params.get("RivianMadsResumeDelay", return_default=True)
    self.rivianpilot_feature_logging = self.params.get_bool("RivianPilotFeatureLogging")
    self.rivian_reverse_resume_pending = False
    self.rivian_mads_resume_countdown = 0.0
    self.rivian_mads_last_warning_second = 0
    self.rivian_mads_countdown_ticks = 0
    self.rivian_mads_countdown_delay = 0
    self.rivian_last_config_error = None
    self.post_turn_resume = None
    if self.CP.brand == "rivian":
      try:
        self.post_turn_resume = PostTurnResume(self.params)
      except Exception as e:
        try:
          cloudlog.event("rivianpilot feature error", feature="post_turn_resume",
                         errors=["initialization_failure_suppressed"], error_type=type(e).__name__)
        except Exception:
          pass
    self.post_turn_action = PostTurnAction.none
    self.validate_rivian_mads_config()

  def validate_rivian_mads_config(self) -> None:
    if self.CP.brand != "rivian":
      return

    errors = []
    if not 5 <= self.rivian_mads_auto_resume_speed <= 45:
      errors.append("resume_speed_out_of_range")
    if not 0 <= self.rivian_mads_resume_delay <= 5:
      errors.append("resume_delay_out_of_range")

    error_signature = tuple(errors) or None
    if error_signature is not None and error_signature != self.rivian_last_config_error:
      # Safety/configuration errors are always recorded, independent of the optional diagnostics toggle.
      try:
        cloudlog.event(
          "rivianpilot feature error",
          feature="mads_reverse_resume",
          errors=errors,
          resume_speed=self.rivian_mads_auto_resume_speed,
          resume_delay=self.rivian_mads_resume_delay,
        )
      except Exception:
        pass
    self.rivian_last_config_error = error_signature

  def log_rivian_mads_resume(self, action: str, CS: structs.CarState, **kwargs) -> None:
    if not self.rivianpilot_feature_logging:
      return

    try:
      cloudlog.event(
        "rivian mads reverse resume",
        action=action,
        gear=str(CS.gearShifter),
        speed_ms=round(CS.vEgo, 3),
        threshold=self.rivian_mads_auto_resume_speed,
        is_metric=self.is_metric,
        configured_delay=self.rivian_mads_resume_delay,
        **kwargs,
      )
    except Exception:
      self.rivianpilot_feature_logging = False

  def arm_rivian_reverse_resume(self, CS: structs.CarState, source: str) -> None:
    if not self.rivian_reverse_resume_pending:
      self.log_rivian_mads_resume("armed", CS, source=source)
    self.rivian_reverse_resume_pending = True

  def reset_rivian_mads_countdown(self, CS: structs.CarState, reason: str) -> None:
    if self.rivian_mads_resume_countdown > 0.0:
      self.log_rivian_mads_resume(
        "countdown_reset",
        CS,
        reason=reason,
        remaining_seconds=round(self.rivian_mads_resume_countdown, 2),
        elapsed_control_seconds=round(self.rivian_mads_countdown_ticks * DT_CTRL, 2),
      )
    self.rivian_mads_resume_countdown = 0.0
    self.rivian_mads_last_warning_second = 0
    self.rivian_mads_countdown_ticks = 0
    self.rivian_mads_countdown_delay = 0

  def read_params(self):
    self.main_enabled_toggle = self.params.get_bool("MadsMainCruiseAllowed")
    self.unified_engagement_mode = self.params.get_bool("MadsUnifiedEngagementMode")
    self.is_metric = self.params.get_bool("IsMetric")
    self.rivian_mads_auto_resume_speed = self.params.get("RivianMadsAutoResumeSpeed", return_default=True)
    self.rivian_mads_resume_delay = self.params.get("RivianMadsResumeDelay", return_default=True)
    self.rivianpilot_feature_logging = self.params.get_bool("RivianPilotFeatureLogging")
    if self.post_turn_resume is not None:
      try:
        self.post_turn_resume.read_params()
      except Exception as e:
        self.post_turn_action = PostTurnAction.none
        self.post_turn_resume.suppress_after_error(e)
    self.validate_rivian_mads_config()

  def update_post_turn_resume(self, CS: structs.CarState) -> None:
    if self.post_turn_resume is None or self.post_turn_resume.faulted:
      return

    try:
      model_valid = self.selfdrive.sm.all_checks(['modelV2']) and self.selfdrive.sm.recv_frame['modelV2'] > 0
      self.post_turn_action, warning_second = self.post_turn_resume.update(
        CS, self.selfdrive.sm['modelV2'], model_valid, self.active,
        self.selfdrive.sm['controlsState'], self.selfdrive.sm['carControl'],
        self.selfdrive.sm['carOutput'],
      )
      if warning_second is not None:
        self.events_sp.add(RIVIAN_MADS_RESUME_WARNING_EVENTS[warning_second])
      if self.post_turn_action == PostTurnAction.pause:
        # Feature 4 deliberately hands steering to the driver for a signaled
        # low-speed maneuver. Make the one-time transition unmistakable; this
        # event is never emitted for Observe mode or high-speed lane changes.
        self.events_sp.add(EventNameSP.rivianMadsLowSpeedBlinkerPause)
        if self.rivianpilot_feature_logging:
          try:
            cloudlog.event(
              "rivian mads low speed blinker handoff",
              action="alert_emitted",
              speed_ms=round(float(CS.vEgo), 3),
              max_turn_speed=self.post_turn_resume.max_turn_speed,
              is_metric=self.is_metric,
              left_blinker=bool(CS.leftBlinker),
              right_blinker=bool(CS.rightBlinker),
            )
          except Exception:
            pass
        self.transition_paused_state()
    except Exception as e:
      self.post_turn_action = PostTurnAction.none
      self.post_turn_resume.suppress_after_error(e)

  def pedal_pressed_non_gas_pressed(self, CS: structs.CarState) -> bool:
    # ignore `pedalPressed` events caused by gas presses
    if self.events.has(EventName.pedalPressed) and not (CS.gasPressed and not self.selfdrive.CS_prev.gasPressed and self.disengage_on_accelerator):
      return True

    return False

  def should_silent_lkas_enable(self, CS: structs.CarState) -> bool:
    if self.steering_mode_on_brake == MadsSteeringModeOnBrake.PAUSE and self.pedal_pressed_non_gas_pressed(CS):
      return False

    if self.events_sp.contains_in_list(GEARS_ALLOW_PAUSED_SILENT):
      if self.CP.brand == "rivian" and self.rivian_reverse_resume_pending:
        self.reset_rivian_mads_countdown(CS, "paused_event")
      return False

    if self.post_turn_resume is not None and self.post_turn_resume.pending and self.post_turn_resume.live_sequence:
      return self.post_turn_action == PostTurnAction.resume

    # After a Rivian Reverse-triggered pause, wait to resume lateral control
    # until Drive is selected and the Sunnylink minimum speed is exceeded.
    # Other pause/resume paths are intentionally unaffected by this setting.
    if self.CP.brand == "rivian" and self.rivian_reverse_resume_pending:
      if CS.gearShifter != GearShifter.drive:
        self.reset_rivian_mads_countdown(CS, "not_in_drive")
        return False
      speed_factor = CV.KPH_TO_MS if self.is_metric else CV.MPH_TO_MS
      if CS.vEgo <= self.rivian_mads_auto_resume_speed * speed_factor:
        self.reset_rivian_mads_countdown(CS, "below_resume_speed")
        return False

      if self.rivian_mads_resume_delay == 0:
        self.reset_rivian_mads_countdown(CS, "immediate_resume")
        self.log_rivian_mads_resume("resumed", CS, elapsed_control_seconds=0.0, expected_delay_seconds=0)
        return True

      if self.rivian_mads_resume_countdown <= 0.0:
        delay = max(1, min(5, int(self.rivian_mads_resume_delay)))
        self.rivian_mads_resume_countdown = float(delay)
        self.rivian_mads_last_warning_second = delay
        self.rivian_mads_countdown_ticks = 0
        self.rivian_mads_countdown_delay = delay
        self.log_rivian_mads_resume("countdown_started", CS, delay_seconds=delay)
        self.events_sp.add(RIVIAN_MADS_RESUME_WARNING_EVENTS[delay])

      self.rivian_mads_resume_countdown = max(0.0, self.rivian_mads_resume_countdown - DT_CTRL)
      self.rivian_mads_countdown_ticks += 1
      if self.rivian_mads_resume_countdown > 0.0:
        warning_second = math.ceil(self.rivian_mads_resume_countdown)
        if warning_second < self.rivian_mads_last_warning_second:
          self.rivian_mads_last_warning_second = warning_second
          self.events_sp.add(RIVIAN_MADS_RESUME_WARNING_EVENTS[warning_second])
          self.log_rivian_mads_resume("countdown_tick", CS, remaining_seconds=warning_second)
        return False

      self.log_rivian_mads_resume(
        "resumed",
        CS,
        elapsed_control_seconds=round(self.rivian_mads_countdown_ticks * DT_CTRL, 2),
        expected_delay_seconds=self.rivian_mads_countdown_delay,
      )

    return True

  def block_unified_engagement_mode(self) -> bool:
    # UEM disabled
    if not self.unified_engagement_mode:
      return True

    if self.enabled:
      return True

    if self.selfdrive.enabled and self.selfdrive.enabled_prev:
      return True

    return False

  def get_wrong_car_mode(self, alert_only: bool) -> None:
    if alert_only:
      if self.events.has(EventName.wrongCarMode):
        self.replace_event(EventName.wrongCarMode, EventNameSP.wrongCarModeAlertOnly)
    else:
      self.events.remove(EventName.wrongCarMode)

  def transition_paused_state(self):
    if self.state_machine.state != State.paused:
      self.events_sp.add(EventNameSP.silentLkasDisable)

  def replace_event(self, old_event: int, new_event: int):
    self.events.remove(old_event)
    self.events_sp.add(new_event)

  def data_sample(self):
    # When the safety and selfdrived do not agree on controls_allowed_lateral
    # we want to disengage sunnypilot. However the status from the panda goes through
    # another socket other than the CAN messages and one can arrive earlier than the other.
    # Therefore we allow a mismatch for two samples, then we trigger the disengagement.
    if not self.active or self.selfdrive.enabled:
      self.lateral_mismatch_counter = 0
    elif any(not ps.controlsAllowedLateral for ps in self.selfdrive.sm['pandaStates']
             if ps.safetyModel not in IGNORED_SAFETY_MODES):
      self.lateral_mismatch_counter += 1

  def update_events(self, CS: structs.CarState):
    self.update_post_turn_resume(CS)

    if not self.selfdrive.enabled and self.enabled:
      if CS.standstill:
        if self.events.has(EventName.doorOpen):
          self.replace_event(EventName.doorOpen, EventNameSP.silentDoorOpen)
          self.transition_paused_state()
        if self.events.has(EventName.seatbeltNotLatched):
          self.replace_event(EventName.seatbeltNotLatched, EventNameSP.silentSeatbeltNotLatched)
          self.transition_paused_state()
      if self.events.has(EventName.wrongGear) and (CS.vEgo < 2.5 or CS.gearShifter == GearShifter.reverse):
        if self.CP.brand == "rivian" and CS.gearShifter == GearShifter.reverse:
          self.arm_rivian_reverse_resume(CS, "wrongGear")
        self.replace_event(EventName.wrongGear, EventNameSP.silentWrongGear)
        self.transition_paused_state()
      if self.events.has(EventName.reverseGear):
        if self.CP.brand == "rivian":
          self.arm_rivian_reverse_resume(CS, "reverseGear")
        self.replace_event(EventName.reverseGear, EventNameSP.silentReverseGear)
        self.transition_paused_state()
      if self.events.has(EventName.brakeHold):
        self.replace_event(EventName.brakeHold, EventNameSP.silentBrakeHold)
        self.transition_paused_state()
      if self.events.has(EventName.parkBrake):
        self.replace_event(EventName.parkBrake, EventNameSP.silentParkBrake)
        self.transition_paused_state()

      if self.steering_mode_on_brake == MadsSteeringModeOnBrake.PAUSE:
        if CS.brakePressed or CS.regenBraking or self.pedal_pressed_non_gas_pressed(CS):
          self.transition_paused_state()

      self.events.remove(EventName.preEnableStandstill)
      self.events.remove(EventName.belowEngageSpeed)
      self.events.remove(EventName.speedTooLow)
      self.events.remove(EventName.cruiseDisabled)
      self.events.remove(EventName.manualRestart)
      self.events.remove(EventName.espActive)

    selfdrive_enable_events = self.events.has(EventName.pcmEnable) or self.events.has(EventName.buttonEnable)
    set_speed_btns_enable = any(be.type in SET_SPEED_BUTTONS for be in CS.buttonEvents)

    # wrongCarMode alert only or actively block control
    self.get_wrong_car_mode(selfdrive_enable_events or set_speed_btns_enable)

    if selfdrive_enable_events:
      if self.pedal_pressed_non_gas_pressed(CS):
        self.events_sp.add(EventNameSP.pedalPressedAlertOnly)

      if self.block_unified_engagement_mode():
        self.events.remove(EventName.pcmEnable)
        self.events.remove(EventName.buttonEnable)
    else:
      if self.main_enabled_toggle:
        if CS.cruiseState.available and not self.selfdrive.CS_prev.cruiseState.available:
          self.events_sp.add(EventNameSP.lkasEnable)

    for be in CS.buttonEvents:
      if be.type == ButtonType.cancel:
        if not self.selfdrive.enabled and self.selfdrive.enabled_prev:
          self.events_sp.add(EventNameSP.manualLongitudinalRequired)
      if be.type == ButtonType.lkas and be.pressed and (CS.cruiseState.available or self.allow_always):
        if self.enabled:
          if self.selfdrive.enabled:
            self.events_sp.add(EventNameSP.manualSteeringRequired)
          else:
            self.events_sp.add(EventNameSP.lkasDisable)
        else:
          self.events_sp.add(EventNameSP.lkasEnable)

    if not CS.cruiseState.available and not self.no_main_cruise:
      self.events.remove(EventName.buttonEnable)
      if self.selfdrive.CS_prev.cruiseState.available:
        self.events_sp.add(EventNameSP.lkasDisable)

    if self.steering_mode_on_brake == MadsSteeringModeOnBrake.DISENGAGE:
      if self.pedal_pressed_non_gas_pressed(CS):
        if self.enabled:
          self.events_sp.add(EventNameSP.lkasDisable)
        else:
          # block lkasEnable if being sent, then send pedalPressedAlertOnly event
          if self.events_sp.contains(EventNameSP.lkasEnable):
            self.events_sp.remove(EventNameSP.lkasEnable)
            self.events_sp.add(EventNameSP.pedalPressedAlertOnly)

    if self.should_silent_lkas_enable(CS):
      if self.state_machine.state == State.paused:
        resume_event = EventNameSP.lkasEnable if self.rivian_reverse_resume_pending else EventNameSP.silentLkasEnable
        self.events_sp.add(resume_event)

    if self.lateral_mismatch_counter >= 200:
      self.events_sp.add(EventNameSP.controlsMismatchLateral)

    self.events.remove(EventName.pcmDisable)
    self.events.remove(EventName.buttonCancel)
    self.events.remove(EventName.pedalPressed)
    self.events.remove(EventName.wrongCruiseMode)

  def update(self, CS: structs.CarState):
    if not self.enabled_toggle:
      return

    self.data_sample()

    self.update_events(CS)

    if not self.CP.passive and self.selfdrive.initialized:
      self.enabled, self.active = self.state_machine.update()
      if self.post_turn_resume is not None:
        if self.state_machine.state == State.disabled:
          self.post_turn_resume.reset(CS, "mads_disabled")
          self.post_turn_action = PostTurnAction.none
        elif self.post_turn_action == PostTurnAction.resume and self.state_machine.state != State.paused:
          self.post_turn_resume.reset()
          self.post_turn_action = PostTurnAction.none
      if self.CP.brand == "rivian" and self.state_machine.state != State.paused:
        self.rivian_reverse_resume_pending = False
        self.rivian_mads_resume_countdown = 0.0
        self.rivian_mads_last_warning_second = 0
        self.rivian_mads_countdown_ticks = 0
        self.rivian_mads_countdown_delay = 0

    # Copy of previous SelfdriveD states for MADS events handling
    self.selfdrive.enabled_prev = self.selfdrive.enabled
