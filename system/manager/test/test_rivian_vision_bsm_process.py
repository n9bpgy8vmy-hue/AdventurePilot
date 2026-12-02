from types import SimpleNamespace
import sys

from openpilot.system.manager.process_config import camerad_required, run_rivian_vision_bsm_observer, managed_processes
from openpilot.system.manager.process import nativelauncher


class FakeParams:
  def __init__(self, enabled, bench=False):
    self.enabled = enabled
    self.bench = bench

  def get_bool(self, key):
    return {
      "RivianPilotVisionBSMEnabled": self.enabled,
      "RivianPilotVisionBSMBenchMode": self.bench,
      "IsDriverViewEnabled": False,
    }[key]


def test_detector_process_preloads_offroad_when_opted_in():
  rivian = SimpleNamespace(brand="rivian")
  other = SimpleNamespace(brand="toyota")
  unknown = SimpleNamespace(brand="")

  assert run_rivian_vision_bsm_observer(True, FakeParams(True), rivian)
  assert run_rivian_vision_bsm_observer(False, FakeParams(True, bench=True), rivian)
  assert run_rivian_vision_bsm_observer(True, FakeParams(True), other)
  assert run_rivian_vision_bsm_observer(False, FakeParams(True, bench=True), unknown)
  assert run_rivian_vision_bsm_observer(False, FakeParams(True), rivian)
  assert not run_rivian_vision_bsm_observer(True, FakeParams(False), rivian)
  assert not run_rivian_vision_bsm_observer(False, FakeParams(False, bench=True), unknown)


def test_bench_mode_starts_camera_without_starting_driver_preview():
  unknown = SimpleNamespace(brand="")

  assert camerad_required(False, FakeParams(True, bench=True), unknown)
  assert not camerad_required(False, FakeParams(True), unknown)
  assert not camerad_required(False, FakeParams(False, bench=True), unknown)


def test_bsm_runtime_is_not_preimported_into_manager(mocker):
  observer = managed_processes["rivian_vision_bsmd"]
  imports = mocker.patch("openpilot.system.manager.process.importlib.import_module")
  observer.prepare()
  imports.assert_not_called()
  # The execution boundary must replace the inherited interpreter, not fork a
  # Python launcher that reuses manager's already-imported numerical libraries.
  assert observer.launcher is nativelauncher
  assert observer.cmdline == [sys.executable, "-m", "openpilot.sunnypilot.rivianpilot.vision_bsmd"]
