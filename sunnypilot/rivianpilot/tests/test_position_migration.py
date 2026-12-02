import pytest

from openpilot.sunnypilot.system.params_migration import _migrate_rivian_lane_position


@pytest.mark.parametrize("saved", [0, 1, 2, 3])
def test_position_upgrade_preserves_left_right_and_maps_legacy_center(mocker, saved):
  state = {"RivianPilotLanePositionPreference": saved}
  params = mocker.MagicMock()
  params.get.side_effect = lambda key, **kwargs: state[key]
  params.put.side_effect = lambda key, value, **kwargs: state.update({key: value})
  _migrate_rivian_lane_position(params)
  _migrate_rivian_lane_position(params)
  assert state["RivianPilotLanePositionPreference"] == (0 if saved == 1 else saved)
  assert params.put.call_count == (1 if saved == 1 else 0)
