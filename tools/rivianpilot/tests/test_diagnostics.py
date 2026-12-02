import ast
import base64
import bz2
import gzip
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import capnp
import pytest
import zstandard

from openpilot.tools.rivianpilot.analyze import DriveAnalysis, analyze_bundle, decode_log, read_events, verify_bundle
from openpilot.tools.rivianpilot.collect import add_bytes, collect, compare_snapshots, json_bytes, select_files, snapshot

REPO = Path(__file__).resolve().parents[3]
capnp.remove_import_hook()
SCHEMA = capnp.load(str(REPO / "cereal/log.capnp"))


@pytest.fixture
def device(tmp_path):
  repo, params, logs = (tmp_path / name for name in ("repo", "params", "logs"))
  for path in (repo / "sunnypilot/sunnylink", repo / "sunnypilot/common", repo / "common", params, logs):
    path.mkdir(parents=True)
  (repo / "sunnypilot/sunnylink/settings_ui.json").write_text(json.dumps({"items": [
    {"key": "NeuralNetworkLateralControl", "title": "NNLC"}, {"key": "IsMetric"},
    {"key": "RivianPilotFeatureLogging"}, {"key": "AccessToken"}, {"key": "CarParamsPersistent"}]}))
  (repo / "common/params_keys.h").write_text('{"NeuralNetworkLateralControl", {PERSISTENT, BOOL, "0"}},\n')
  (repo / "sunnypilot/common/version.h").write_text('#define SUNNYPILOT_VERSION "2026.007.044"\n')
  (params / "NeuralNetworkLateralControl").write_text("0")
  (params / "AccessToken").write_text("NEVER_COPY_THIS_SECRET")
  return repo, params, logs


def segment(logs, number=0, name="rlog.zst", data=b"placeholder"):
  path = logs / f"2026-11-13--12-00-00--{number}"
  path.mkdir(exist_ok=True)
  (path / name).write_bytes(data)
  return path


def archive_from(device, output, **kwargs):
  repo, params, logs = device
  with output.open("wb") as stream:
    collect(logs, "2026-11-13--12-00-00", repo, params, stream, **kwargs)


def test_snapshot_distinguishes_unset_and_saved_and_excludes_credentials(device):
  repo, params, _ = device
  report = snapshot(repo, params)
  assert report["settings"]["NeuralNetworkLateralControl"] == {
    "title": "NNLC", "registered_default_raw": "0", "state": "saved", "raw": "0"}
  assert report["settings"]["IsMetric"]["state"] == "unset"
  assert "AccessToken" not in report["settings"]
  assert "CarParamsPersistent" not in report["settings"]
  assert "NOT proof" in report["scope"]


def test_comparison_distinguishes_unset_from_explicit_false(device):
  repo, params, _ = device
  before = snapshot(repo, params)
  (params / "IsMetric").write_text("0")
  after = snapshot(repo, params)
  changes = compare_snapshots(before, after)["changes"]
  assert len(changes) == 1
  assert changes[0]["key"] == "IsMetric"
  assert changes[0]["before"]["state"] == "unset"
  assert changes[0]["after"]["state"] == "saved"
  assert (params / "IsMetric").read_text() == "0"


def test_snapshot_marks_unreadable(device):
  repo, params, _ = device
  (params / "IsMetric").mkdir()
  assert snapshot(repo, params)["settings"]["IsMetric"]["state"] == "unreadable"


def test_numeric_segment_order_and_requested_missing_segment(device):
  _, _, logs = device
  segment(logs, 10)
  segment(logs, 2)
  files, warnings = select_files(logs, "2026-11-13--12-00-00")
  assert files[0][0].parent.name.endswith("--2")
  assert warnings
  with pytest.raises(ValueError, match="not found"):
    select_files(logs, "2026-11-13--12-00-00", {1, 2})


def test_locked_and_symlink_files_rejected(device):
  _, _, logs = device
  directory = segment(logs)
  (directory / "rlog.lock").touch()
  with pytest.raises(ValueError, match="locked"):
    select_files(logs, "2026-11-13--12-00-00")
  (directory / "rlog.lock").unlink()
  (directory / "rlog.zst").unlink()
  (directory / "rlog.zst").symlink_to(__file__)
  with pytest.raises(ValueError, match="regular"):
    select_files(logs, "2026-11-13--12-00-00")


def test_qlog_fallback_requires_explicit_opt_in(device):
  _, _, logs = device
  segment(logs, name="qlog.zst")
  with pytest.raises(ValueError, match="full rlog"):
    select_files(logs, "2026-11-13--12-00-00")
  _, warnings = select_files(logs, "2026-11-13--12-00-00", allow_qlog=True)
  assert "qlog only" in warnings[0]


def test_archive_integrity_and_video_privacy(device, tmp_path):
  _, _, logs = device
  directory = segment(logs)
  for name in ("dcamera.hevc", "fcamera.hevc", "ecamera.hevc"):
    (directory / name).write_bytes(b"video")
  path = tmp_path / "drive.tar"
  archive_from(device, path)
  with tarfile.open(path) as archive:
    manifest = verify_bundle(archive)
    assert len(manifest["files"]) == 2
    assert not any("camera" in n for n in archive.getnames())
    assert b"NEVER_COPY_THIS_SECRET" not in archive.extractfile("settings.json").read()
  with (tmp_path / "video.tar").open("wb") as stream:
    collect(logs, "2026-11-13--12-00-00", device[0], device[1], stream, video=True)
  with tarfile.open(tmp_path / "video.tar") as archive:
    verify_bundle(archive)
    assert any("fcamera" in n for n in archive.getnames())
    assert not any("dcamera" in n for n in archive.getnames())


@pytest.mark.parametrize("problem", ["tamper", "traversal", "symlink", "duplicate", "unlisted"])
def test_bad_archives_rejected(tmp_path, problem):
  path = tmp_path / "bad.tar"
  with tarfile.open(path, "w") as archive:
    item = add_bytes(archive, "settings.json", b"{}")
    if problem == "tamper":
      item["sha256"] = "0" * 64
    elif problem == "symlink":
      member = tarfile.TarInfo("link")
      member.type, member.linkname = tarfile.SYMTYPE, "/etc/passwd"
      archive.addfile(member)
    else:
      name = {"traversal": "../escape", "duplicate": "settings.json", "unlisted": "extra"}[problem]
      add_bytes(archive, name, b"bad")
    add_bytes(archive, "manifest.json", json_bytes({"format_version": 1, "files": [item]}))
  with tarfile.open(path) as archive, pytest.raises(ValueError):
    verify_bundle(archive)


@pytest.mark.parametrize("extension,compress", [(".zst", zstandard.compress), (".bz2", bz2.compress), ("", lambda b: b)])
def test_native_event_roundtrip(extension, compress):
  event = SCHEMA.Event.new_message(logMonoTime=1000000000, valid=True)
  event.init("carState").vEgo = 20
  decoded = io.BytesIO()
  decode_log(io.BytesIO(compress(event.to_bytes())), "rlog" + extension, decoded)
  records = list(read_events(decoded, SCHEMA))
  assert len(records) == 1
  assert records[0][0] == 1
  assert records[0][2]["vEgo"] == 20


@pytest.mark.parametrize("extension,compress", [(".zst", zstandard.compress), (".bz2", bz2.compress)])
def test_truncated_compression_is_not_silently_accepted(extension, compress):
  raw = compress(b"example log data" * 100)
  with pytest.raises((ValueError, EOFError, OSError)):
    decode_log(io.BytesIO(raw[:-3]), "rlog" + extension, io.BytesIO())


def test_truncated_capnp_is_rejected():
  event = SCHEMA.Event.new_message(logMonoTime=1, valid=True)
  event.init("carState")
  with pytest.raises(ValueError, match="truncated"):
    list(read_events(io.BytesIO(event.to_bytes()[:-1]), SCHEMA))


def test_recorded_build_excludes_device_identifiers():
  event = SCHEMA.Event.new_message(logMonoTime=1, valid=True)
  init = event.init("initData")
  init.gitCommit, init.gitSrcCommit, init.version = "built-commit", "source-commit", "044"
  init.dongleId = "private-device-id"
  analysis = DriveAnalysis()
  for record in read_events(io.BytesIO(event.to_bytes()), SCHEMA):
    analysis.ingest(*record)
  assert analysis.report()["recorded_builds"][0]["gitSrcCommit"] == "source-commit"
  assert "private-device-id" not in json.dumps(analysis.report())


@pytest.mark.parametrize("failure", [False, True])
def test_ssh_wrapper_publishes_only_complete_download(tmp_path, failure):
  mock = tmp_path / "ssh"
  mock.write_text("#!/bin/sh\ncat >/dev/null\nprintf 'downloaded bytes'\nexit " + ("1" if failure else "0") + "\n")
  mock.chmod(0o700)
  output = tmp_path / "drive with spaces.tar"
  env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]}
  command = ["bash", str(REPO / "scripts/collect_rivianpilot_logs.sh"), "collect", "--route", "test", "--output", str(output)]
  result = subprocess.run(command, env=env, capture_output=True)
  assert bool(result.returncode) == failure
  assert output.exists() != failure
  assert not list(tmp_path.glob("*.partial.*"))
  if not failure:
    assert output.read_bytes() == b"downloaded bytes"
    assert subprocess.run(command, env=env, capture_output=True).returncode != 0
    assert output.read_bytes() == b"downloaded bytes"


def test_offline_cli_settings_comparison(device, tmp_path):
  before = tmp_path / "before.json"
  after = tmp_path / "after.json"
  before.write_bytes(json_bytes(snapshot(device[0], device[1])))
  (device[1] / "IsMetric").write_text("0")
  after.write_bytes(json_bytes(snapshot(device[0], device[1])))
  result = subprocess.run([sys.executable, str(REPO / "tools/rivianpilot/collect.py"), "compare", str(before), str(after)],
                          check=True, capture_output=True)
  assert json.loads(result.stdout)["changes"][0]["key"] == "IsMetric"


def control(saturated=True, active=True):
  return {"curvature": 0.001, "desiredCurvature": 0.002,
          "lateralControlState": {"torqueState": {"active": active, "saturated": saturated}}}


def test_stale_or_invalid_vehicle_samples_not_used():
  analysis = DriveAnalysis()
  analysis.ingest(1, "carState", {"vEgo": 30, "steeringPressed": False})
  analysis.ingest(1.1, "controlsState", control())
  analysis.ingest(2, "controlsState", control())
  assert analysis.report()["steering"]["evaluable_samples"] == 1
  assert analysis.rows[-1]["speed_mph"] is None
  analysis.ingest(2.1, "carState", {"vEgo": 30, "steeringPressed": False})
  analysis.ingest(2.2, "carState", {}, valid=False)
  analysis.ingest(2.3, "controlsState", control())
  assert analysis.rows[-1]["speed_mph"] is None


def test_driver_override_and_inactive_samples_excluded():
  analysis = DriveAnalysis()
  for t, pressed, active in [(1, True, True), (2, False, False), (3, False, True)]:
    analysis.ingest(t, "carState", {"vEgo": 30, "steeringPressed": pressed})
    analysis.ingest(t, "controlsState", control(active=active))
  report = analysis.report()
  assert report["steering"]["evaluable_samples"] == 1
  assert report["steering"]["saturated_samples"] == 1


def test_alert_frames_are_grouped_into_episodes():
  analysis = DriveAnalysis()
  alert = {"alertType": "steerSaturated/warning", "alertText1": "Take Control"}
  for t in (1, 1.1, 1.2):
    analysis.ingest(t, "selfdriveState", alert)
  analysis.ingest(1.3, "selfdriveState", {"alertType": ""})
  analysis.ingest(2, "selfdriveState", alert)
  assert len(analysis.alerts) == 2
  assert analysis.alerts[0]["last_seen_s"] == 1.2


def test_invalid_learning_not_reported_as_applied_estimates():
  analysis = DriveAnalysis()
  analysis.ingest(1, "liveTorqueParameters", {"liveValid": False, "useParams": True, "latAccelFactorFiltered": 99})
  analysis.ingest(2, "liveTorqueParameters", {"liveValid": True, "useParams": False, "latAccelFactorFiltered": 88})
  analysis.ingest(3, "liveTorqueParameters", {"liveValid": True, "useParams": True, "latAccelFactorFiltered": 2.5})
  analysis.ingest(3, "liveDelay", {"status": "unestimated", "lateralDelay": 0.2})
  report = analysis.report()
  assert report["self_tune"]["factor"]["mean"] == 2.5
  assert report["learned_delay"]["seconds"]["samples"] == 0


def test_real_cloudlog_shape_and_missing_diagnostics():
  analysis = DriveAnalysis()
  assert "No lane-position diagnostics" in " ".join(analysis.report()["notes"])
  analysis.ingest(1, "logMessage", json.dumps({"msg": {"event": "rivianpilot lane position",
                  "action": "sample", "published_offset_m": 0.05, "speed_ms": 0, "nudge_held": True, "nudge_magnitude_inches": 5,
                  "nudge_suspended": True, "reference": "model_path"}, "ctx": {"secret": "not included"}}))
  assert analysis.report()["lane_position"]["stopped_offset_m"]["mean"] == 0.05
  assert analysis.lane[0]["nudge_held"] is True
  assert analysis.lane[0]["nudge_suspended"] is True
  assert analysis.lane[0]["nudge_magnitude_inches"] == 5
  assert analysis.lane[0]["reference"] == "model_path"
  assert "secret" not in str(analysis.lane)


def test_real_bundle_end_to_end(device, tmp_path):
  messages = []
  for t in (1.0, 1.1, 1.2):
    for kind in ("carState", "carControl", "carOutput", "controlsState", "selfdriveState"):
      event = SCHEMA.Event.new_message(logMonoTime=int(t * 1e9), valid=True)
      value = event.init(kind)
      if kind == "carState":
        value.vEgo = 30
      elif kind == "carControl":
        value.actuators.torque = 1.0
      elif kind == "carOutput":
        value.actuatorsOutput.torque = 0.95
      elif kind == "controlsState":
        value.curvature, value.desiredCurvature = 0.001, 0.002
        lateral = value.lateralControlState.init("torqueState")
        lateral.active, lateral.saturated = True, True
      else:
        value.alertType, value.alertText1 = "steerSaturated/warning", "Take Control"
      messages.append(event.to_bytes())
  segment(device[2], data=zstandard.compress(b"".join(messages)))
  archive_from(device, tmp_path / "drive.tar")
  assert analyze_bundle(tmp_path / "drive.tar", tmp_path / "report", REPO) == 0
  report = json.loads((tmp_path / "report/report.json").read_text())
  assert report["steering"]["saturated_samples"] == 3
  assert len(report["alerts"]) == 1
  assert report["coverage"] == "limited"  # learning/geometry streams intentionally omitted
  assert (tmp_path / "report/steering.csv").is_file()
  with pytest.raises(FileExistsError):
    analyze_bundle(tmp_path / "drive.tar", tmp_path / "report", REPO)


def test_corrupt_log_yields_partial_report_and_failure_exit(device, tmp_path):
  segment(device[2], data=b"not a zstd log")
  archive_from(device, tmp_path / "drive.tar")
  assert analyze_bundle(tmp_path / "drive.tar", tmp_path / "report", REPO) == 2
  report = json.loads((tmp_path / "report/report.json").read_text())
  assert report["read_failures"]
  assert report["steering"]["saturated_sample_percent"] is None


def test_sunnylink_metadata_and_mici_visibility():
  # Execute the actual RPC body with its I/O dependencies supplied, no hardware required.
  caps_tree = ast.parse((REPO / "sunnypilot/sunnylink/capabilities.py").read_text())
  caps = {}
  for node in caps_tree.body:
    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
      if node.targets[0].id in {"CAPABILITY_FIELDS", "CAR_CAPABILITY_FIELDS"}:
        caps[node.targets[0].id] = ast.literal_eval(node.value)
  assert set(caps["CAR_CAPABILITY_FIELDS"]) <= set(caps["CAPABILITY_FIELDS"])
  assert "enable_bsm" in caps["CAR_CAPABILITY_FIELDS"]
  tree = ast.parse((REPO / "sunnypilot/sunnylink/athena/sunnylinkd.py").read_text())
  function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "getParamsMetadata")
  function.decorator_list = []
  namespace = {"generate_schema": dict, "generate_capabilities": lambda: {"brand": "rivian"},
               "CAPABILITY_LABELS": {}, "CAR_CAPABILITY_FIELDS": caps["CAR_CAPABILITY_FIELDS"],
               "DEFAULT_MODEL": "test", "base64": base64, "gzip": gzip, "json": json}
  exec(compile(ast.Module(body=[function], type_ignores=[]), "sunnylinkd.py", "exec"), namespace)
  metadata = json.loads(gzip.decompress(base64.b64decode(namespace["getParamsMetadata"]())))
  assert metadata["car_capability_fields"] == list(caps["CAR_CAPABILITY_FIELDS"])
  from sunnypilot.sunnylink.tools.compile_settings_ui import compile_schema
  schema = compile_schema(str(REPO / "sunnypilot/sunnylink/settings_ui_src"))
  def items(node):
    if isinstance(node, dict):
      if node.get("key") == "TorqueBar":
        yield node
      for v in node.values():
        yield from items(v)
    elif isinstance(node, list):
      for v in node:
        yield from items(v)
  torque_bar = next(items(schema))
  assert torque_bar["visibility"] == [{"type": "not", "condition": {"type": "capability", "field": "device_type", "equals": "mici"}}]
