from types import SimpleNamespace

import pyray as rl
import pytest

from openpilot.selfdrive.ui.sunnypilot.mici.onroad.lane_position_selector import LanePositionSelector, OPTIONS, PARAM
from openpilot.system.ui.lib.application import MouseEvent, MousePos, gui_app


@pytest.fixture
def picker(mocker):
  params = mocker.MagicMock()
  params.get.return_value = 2
  params.get_bool.return_value = True
  params.put.return_value = None
  widget = LanePositionSelector(params)
  widget.set_rect(rl.Rectangle(0, 0, 476, 240))
  widget.set_available(True)
  mocker.patch("openpilot.selfdrive.ui.sunnypilot.mici.onroad.lane_position_selector.time.monotonic", return_value=10.0)
  widget._update_state()
  return widget


def event(x, y, kind, slot=0):
  return MouseEvent(MousePos(x, y), slot, kind == 'press', kind == 'release', kind == 'down', 10.0)


def tap(widget):
  rect = widget._button_rect()
  x, y = rect.x + rect.width / 2, rect.y + rect.height / 2
  widget._handle_mouse_event(event(x, y, 'press'))
  widget._handle_mouse_event(event(x, y, 'release'))


@pytest.mark.parametrize("current,value", [(0, 2), (2, 3), (3, 0)])
def test_one_tap_cycles_only_lane_preference(picker, current, value):
  picker.selected = current
  tap(picker)
  picker.params.put.assert_called_once_with(PARAM, value, block=False)
  assert picker.selected == current
  picker.params.get.return_value = value
  picker._update_state()
  assert picker.selected == value
  assert picker._pending_value is None


def test_rapid_taps_cycle_from_latest_request(picker):
  for expected in (3, 0, 2, 3):
    tap(picker)
    assert picker._pending_value == expected
  assert [call.args for call in picker.params.put.call_args_list] == [(PARAM, v) for v in (3, 0, 2, 3)]
  picker.params.get.return_value = 3
  picker._update_state()
  assert picker.selected == 3
  assert picker._pending_value is None


def test_drag_off_button_never_selects_even_after_return(picker):
  rect = picker._button_rect()
  x, y = rect.x + 20, rect.y + 20
  picker._handle_mouse_event(event(x, y, 'press'))
  picker._handle_mouse_event(event(x - 50, y, 'down'))
  picker._handle_mouse_event(event(x, y, 'release'))
  picker.params.put.assert_not_called()
  assert picker.consumed and not picker.captured


def test_small_finger_movement_within_choice_still_selects(picker):
  rect = picker._button_rect()
  x, y = rect.x + rect.width / 2, rect.y + rect.height / 2
  picker._handle_mouse_event(event(x, y, 'press'))
  picker._handle_mouse_event(event(x + 12, y + 8, 'down'))
  picker._handle_mouse_event(event(x + 12, y + 8, 'release'))
  picker.params.put.assert_called_once_with(PARAM, 3, block=False)


def test_release_outside_button_does_not_select(picker):
  rect = picker._button_rect()
  y = rect.y + rect.height / 2
  picker._handle_mouse_event(event(rect.x + rect.width - 2, y, 'press'))
  picker._handle_mouse_event(event(rect.x + rect.width + 2, y, 'release'))
  picker.params.put.assert_not_called()


def test_alert_or_disengaging_feature_cancels_active_tap(picker):
  rect = picker._button_rect()
  picker._handle_mouse_event(event(rect.x + 20, rect.y + 20, 'press'))
  picker.set_available(False)
  picker._handle_mouse_event(event(rect.x + 20, rect.y + 20, 'release'))
  picker.params.put.assert_not_called()
  assert picker.consumed and not picker.captured


def test_navigation_owns_touches_that_begin_elsewhere(picker):
  picker._handle_mouse_event(event(50, 150, 'press'))
  rect = picker._button_rect()
  picker._handle_mouse_event(event(rect.x + 20, rect.y + 20, 'release'))
  assert not picker.consumed


def test_scroller_is_blocked_before_selector_handles_new_press(picker, mocker):
  rect = picker._button_rect()
  mocker.patch.object(gui_app, '_mouse_events', [event(rect.x + 20, rect.y + 20, 'press')])
  assert picker.blocks_navigation()
  mocker.patch.object(gui_app, '_mouse_events', [event(50, 150, 'press')])
  assert not picker.blocks_navigation()


def test_parent_home_click_is_suppressed_for_picker_tap(picker, mocker):
  from openpilot.selfdrive.ui.mici.onroad.augmented_road_view import AugmentedRoadView
  from openpilot.selfdrive.ui.mici.onroad.cameraview import CameraView
  road = AugmentedRoadView.__new__(AugmentedRoadView)
  road.close = lambda: None  # no GPU resources are created by this touch-only fixture
  road._lane_selector = picker
  road._bookmark_icon = SimpleNamespace(interacting=lambda: False)
  release = mocker.patch.object(CameraView, '_handle_mouse_release')
  tap(picker)
  road._handle_mouse_release(MousePos(400, 36))
  release.assert_not_called()
  picker._update_state()
  road._handle_mouse_release(MousePos(50, 150))
  release.assert_called_once()


def test_remote_preference_refresh(picker, mocker):
  picker.params.get.return_value = 3
  mocker.patch('openpilot.selfdrive.ui.sunnypilot.mici.onroad.lane_position_selector.time.monotonic', return_value=100000000)
  picker._update_state()
  assert picker.selected == 3


def test_save_failure_keeps_old_selection_and_reports_failure(picker, mocker):
  mocker.patch('openpilot.selfdrive.ui.sunnypilot.mici.onroad.lane_position_selector.cloudlog.exception')
  picker.params.put.side_effect = OSError('read only')
  tap(picker)
  assert picker.selected == 2
  assert picker._error_until == 13


def test_large_button_fits_camera_area_without_covering_driver_icon(picker):
  rect = picker._button_rect()
  assert rect.x >= 96
  assert rect.x + rect.width <= 476
  assert rect.width >= 196 and rect.height >= 72
  assert rect.y + rect.height == 240 - 18
  assert rect.x + rect.width == 476 - 28


def test_critical_alerts_signals_and_other_vehicles_hide_picker():
  from cereal import log
  alert = SimpleNamespace(status=log.SelfdriveState.AlertStatus.normal,
                          size=log.SelfdriveState.AlertSize.small, alert_type="rivianPilotActiveOffset/permanent")
  assert LanePositionSelector.should_show("rivian", True, alert, False, False)
  alert.status = log.SelfdriveState.AlertStatus.critical
  assert not LanePositionSelector.should_show("rivian", True, alert, False, False)
  assert not LanePositionSelector.should_show("rivian", False, None, False, False)
  assert not LanePositionSelector.should_show("rivian", True, None, True, False)
  assert not LanePositionSelector.should_show("toyota", True, None, False, False)
  assert not LanePositionSelector.should_show("rivian", True, None, False, False, hud_busy=True)


def test_async_write_is_not_shown_as_saved_until_read_back(picker, mocker):
  tap(picker)
  assert picker.selected == 2
  assert picker._pending_value == 3
  picker._update_state()
  assert picker._pending_value == 3
  mocker.patch('openpilot.selfdrive.ui.sunnypilot.mici.onroad.lane_position_selector.time.monotonic', return_value=14.0)
  picker._update_state()
  assert picker._pending_value is None
  assert picker.selected == 2
  assert picker._error_until == 17.0


def test_legacy_center_is_displayed_as_default(picker):
  picker.params.get.return_value = 1
  picker._last_read = -1.0
  picker._update_state()
  assert picker.selected == 0
  assert dict(OPTIONS)[picker.selected] == "DEFAULT"


@pytest.mark.parametrize("origin", [(0, 0), (25, 15)])
def test_bottom_right_picker_does_not_use_old_top_hit_target(picker, origin):
  x, y = origin
  picker.set_rect(rl.Rectangle(x, y, 476, 240))
  assert picker._option_at(MousePos(x + 350, y + 50)) is None
  assert picker._option_at(MousePos(x + 350, y + 190)) == 0
