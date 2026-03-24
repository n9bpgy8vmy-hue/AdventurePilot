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
