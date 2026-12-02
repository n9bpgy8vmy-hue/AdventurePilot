"""Exercise the imported MADS RX update with Rivian brake messages."""
import pytest

from opendbc.car.structs import CarParams
from opendbc.safety.tests.common import CANPackerSafety
from opendbc.safety.tests.libsafety import libsafety_py


@pytest.mark.parametrize("mode", ["remain", "pause", "disengage"])
def test_rivian_brake_transition_reaches_mads_in_same_rx(mode):
  safety = libsafety_py.libsafety
  safety.set_safety_hooks(CarParams.SafetyModel.rivian, 0)
  safety.init_tests()
  safety.set_mads_params(True, mode == "disengage", mode == "pause")
  safety.set_mads_button_press(0)
  safety.set_steering_disengage(False)
  packer = CANPackerSafety("rivian_primary_actuator")

  def brake(pressed):
    assert safety.safety_rx_hook(packer.make_can_msg_safety("iBESP2", 0, {"iBESP2_BrakePedalApplied": pressed}))

  brake(False)
  safety.set_mads_button_press(1)
  brake(False)
  assert safety.get_controls_allowed_lateral()
  safety.set_mads_button_press(0)
  brake(True)
  assert bool(safety.get_controls_allowed_lateral()) == (mode == "remain")
  for _ in range(5):
    brake(True)
    assert bool(safety.get_controls_allowed_lateral()) == (mode == "remain")
  brake(False)
  assert bool(safety.get_controls_allowed_lateral()) == (mode != "disengage")


def test_mads_disabled_does_not_enable_from_button():
  safety = libsafety_py.libsafety
  safety.set_safety_hooks(CarParams.SafetyModel.rivian, 0)
  safety.init_tests()
  safety.set_mads_params(False, False, False)
  safety.set_controls_allowed_lateral(False)
  safety.set_mads_button_press(1)
  packer = CANPackerSafety("rivian_primary_actuator")
  assert safety.safety_rx_hook(packer.make_can_msg_safety("iBESP2", 0, {"iBESP2_BrakePedalApplied": False}))
  assert not safety.get_controls_allowed_lateral()
