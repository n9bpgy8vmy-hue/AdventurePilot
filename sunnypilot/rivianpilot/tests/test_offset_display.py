import pytest

from openpilot.sunnypilot.rivianpilot.lane_position_controller import LanePositionController
from openpilot.sunnypilot.rivianpilot.offset_display import offset_display_mode
from openpilot.sunnypilot.rivianpilot.tests.test_lane_position_controller import params
from openpilot.sunnypilot.system.params_migration import _migrate_rivian_offset_display


@pytest.mark.parametrize("master,automatic,expected", [(False, False, 0), (False, True, 0), (True, False, 1), (True, True, 3)])
def test_display_migration_preserves_saved_preferences(mocker, master, automatic, expected):
  values = {"RivianPilotActiveOffsetDisplay": master, "RivianPilotAutoOffsetDisplay": automatic}
  p = mocker.MagicMock()
  p.get.side_effect = lambda key, **kwargs: values.get(key)
  p.put.side_effect = lambda key, value, **kwargs: values.update({key: value})
  _migrate_rivian_offset_display(p)
  _migrate_rivian_offset_display(p)
  assert values["RivianPilotOffsetDisplayMode"] == expected
  assert p.put.call_count == 1
  values["RivianPilotOffsetDisplayMode"] = 2
  _migrate_rivian_offset_display(p)
  assert offset_display_mode(p) == 2


@pytest.mark.parametrize("mode", [0, 1, 2, 3])
@pytest.mark.parametrize("source,minimum", [("manual_nudge", 1), ("automatic_curve_referenced", 2),
                                          ("automatic_curve_fork_hold", 2), ("lane_position_referenced", 3)])
def test_display_modes_filter_messages_only(mocker, mode, source, minimum):
  memory = mocker.MagicMock()
  feature = LanePositionController(params({"RivianPilotOffsetDisplayMode": mode}), memory)
  feature.last_output = 0.05
  memory.put.reset_mock()
  feature._publish_active_offset_status(0.05, 0.05, source, "approved", 3.0)
  titles = [c.args[1] for c in memory.put.call_args_list if c.args[0] == "RivianPilotActiveOffsetTitle"]
  assert any(titles) == (mode >= minimum)
  assert feature.last_output == 0.05


@pytest.mark.parametrize("source,label", [("manual_nudge", "Manual"), ("automatic_curve_referenced", "Curve"),
                                         ("lane_position_referenced", "Auto")])
@pytest.mark.parametrize("direction,letter", [(1, "L"), (-1, "R")])
@pytest.mark.parametrize("distance", [0, 0.5, 7, 15])
@pytest.mark.parametrize("reason", ["approved", "ramp_in", "geometry_wait", "boundary_clearance", "curve_transition"])
def test_compact_status_reports_applied_distance_and_short_reason(source, label, direction, letter, distance, reason):
  feature = LanePositionController(params())
  feature._publish_active_offset_status(direction * 15 * 0.0254, direction * distance * 0.0254, source, reason, 3.0)
  title, detail = feature.last_active_offset_status
  expected = f'{label} {letter} {distance:g}"' if distance else f"{label} {letter} blocked"
  assert title == expected
  assert len(title) <= 16 and len(detail) <= 22
  assert "\n" not in title + detail
  assert detail if reason != "approved" else detail == ""


def test_manual_only_display_identifies_saved_nudge_during_curve():
  feature = LanePositionController(params({"RivianPilotOffsetDisplayMode": 1}))
  feature.nudge_direction, feature.nudge_magnitude_inches = 1, 5
  feature._publish_active_offset_status(-7 * 0.0254, -7 * 0.0254, "automatic_curve_referenced", "approved", 3.0)
  assert feature.last_active_offset_status == ("Manual L held", 'Saved 5" during curve')
