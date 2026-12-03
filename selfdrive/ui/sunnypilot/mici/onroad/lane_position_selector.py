"""Rivian lane-position picker with large targets and exclusive tap ownership."""
import math
import time

import pyray as rl
from cereal import log

from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib.application import gui_app, MouseEvent
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label

OPTIONS = ((0, "DEFAULT"), (2, "LEFT"), (3, "RIGHT"))
PARAM = "RivianPilotLanePositionPreference"


class LanePositionSelector(Widget):
  def __init__(self, params):
    super().__init__()
    self.params = params
    self.selected = 0
    self.go_live = False
    self.available = False
    self.captured = False
    self.consumed = False
    self._cancelled = False
    self._press_option = None
    self._press_pos = None
    self._last_read = -1.0
    self._error_until = 0.0
    self._pending_value = None
    self._save_deadline = 0.0

  @staticmethod
  def should_show(brand, go_live, alert, left_blinker, right_blinker, hud_busy=False):
    routine_alert = (alert is None or (
      alert.status == log.SelfdriveState.AlertStatus.normal and
      alert.size == log.SelfdriveState.AlertSize.small and
      alert.alert_type.split("/")[0] in ("rivianPilotActiveOffset", "rivianPilotNudgeTimer")))
    return brand == "rivian" and go_live and routine_alert and not (left_blinker or right_blinker or hud_busy)

  def set_available(self, available):
    self.available = available
    if not available:
      # Own the rest of an interrupted gesture, but never select on release.
      self._cancelled = True

  def _button_rect(self):
    return rl.Rectangle(self.rect.x + self.rect.width - 196 - 28, self.rect.y + self.rect.height - 72 - 18, 196, 72)

  def _option_at(self, pos):
    return 0 if rl.check_collision_point_rec(pos, self._button_rect()) else None

  def blocks_navigation(self):
    # The scroller runs before children. Claim a new press from the previous
    # frame's rendered hit boxes before it can become a navigation swipe.
    return self.captured or self.consumed or (self.available and any(
      e.slot == 0 and e.left_pressed and self._option_at(e.pos) is not None for e in gui_app.mouse_events
    ))

  def _update_state(self):
    self.consumed = False
    now = time.monotonic()
    if now - self._last_read >= 1.0:
      self.go_live = self.params.get_bool("RivianPilotLanePositionGoLive")
      try:
        value = int(self.params.get(PARAM, return_default=True))
        self.selected = value if value in (0, 2, 3) else 0
      except (TypeError, ValueError):
        self.selected = 0
      self._last_read = now
      if self._pending_value is not None:
        if self.selected == self._pending_value:
          self._pending_value = None
        elif now >= self._save_deadline:
          self._pending_value = None
          self._error_until = now + 3.0

  def _process_mouse_events(self):
    for event in gui_app.mouse_events:
      if event.slot != 0:
        continue
      self._handle_mouse_event(event)

  def _handle_mouse_event(self, event: MouseEvent):
    if event.left_pressed and self.available and self._touch_valid():
      option = self._option_at(event.pos)
      if option is not None:
        self.captured = True
        self._cancelled = False
        self._press_option = option
        self._press_pos = event.pos
    if not self.captured:
      return
    self.consumed = True
    if not self.available or not self._touch_valid():
      self._cancelled = True
    # Allow slight finger movement within the same button; intentional drags
    # still cancel and releasing outside the button never changes preference.
    if math.hypot(event.pos.x - self._press_pos.x, event.pos.y - self._press_pos.y) > 20:
      self._cancelled = True
    if event.left_released:
      if not self._cancelled and self._option_at(event.pos) == self._press_option:
        current = self._pending_value if self._pending_value is not None else self.selected
        values = [value for value, _ in OPTIONS]
        value = values[(values.index(current) + 1) % len(values)]
        try:
          # Cycle from the latest request so rapid taps advance once each.
          # Only preference changes; offset magnitude and enablement stay intact.
          self.params.put(PARAM, value, block=False)
          self._pending_value = value
          self._save_deadline = time.monotonic() + 3.0
          self._last_read = time.monotonic() - 1.0
          self._error_until = 0.0
        except Exception:
          self._pending_value = None
          self._error_until = time.monotonic() + 3.0
          cloudlog.exception("Rivian lane preference could not be saved")
      self.captured = False

  def _render(self, _):
    if not self.available:
      return
    value = self._pending_value if self._pending_value is not None else self.selected
    label = dict(OPTIONS)[value]
    # Amber means requested; blue means the saved preference was read back.
    color = rl.Color(140, 95, 25, 245) if self._pending_value is not None else rl.Color(28, 108, 170, 245)
    rect = self._button_rect()
    rl.draw_rectangle_rounded(rect, 0.3, 8, color)
    if time.monotonic() < self._error_until:
      label = "NOT SAVED"
    gui_label(rect, label, font_size=28, color=rl.WHITE,
              alignment=rl.GuiTextAlignment.TEXT_ALIGN_CENTER,
              alignment_vertical=rl.GuiTextAlignmentVertical.TEXT_ALIGN_MIDDLE)
