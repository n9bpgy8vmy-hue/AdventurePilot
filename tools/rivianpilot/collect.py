#!/usr/bin/env python3
"""Standalone, standard-library-only collector. Can be sent to python over SSH stdin.

Never writes device parameters or changes running processes. Archives contain private
driving data (including locations in rlogs), even when video is not selected.
"""
import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

FORMAT_VERSION = 1
RLOG_NAMES = ("rlog.zst", "rlog.bz2", "rlog")
QLOG_NAMES = ("qlog.zst", "qlog.bz2", "qlog")
VIDEO_NAMES = ("fcamera.hevc", "ecamera.hevc", "qcamera.ts")
# Only settings exposed by the installed schema and matching these names are read.
# Never dump all params: they include credentials, identifiers and binary objects.
SETTING_PREFIXES = ("RivianPilot", "RivianPostTurn", "RivianMads", "Mads")
SETTING_KEYS = frozenset("""
IsMetric OpenpilotEnabledToggle IsLdwEnabled AlwaysOnDM RecordFront RecordAudio
EnforceTorqueControl NeuralNetworkLateralControl LateralJerkTorqueController
LiveTorqueParamsToggle LiveTorqueParamsRelaxedToggle CustomTorqueParams
TorqueParamsOverrideEnabled TorqueParamsOverrideLatAccelFactor TorqueParamsOverrideFriction
TorqueControlTune LagdToggle LagdToggleDelay CameraOffset LaneTurnDesire LaneTurnValue
AutoLaneChangeTimer RoadEdgeLaneChangeEnabled AutoLaneChangeBsmDelay
BlinkerPauseLateralControl BlinkerMinLateralControlSpeed BlinkerLateralReengageDelay
RivianResumeEnabled ExperimentalMode DynamicExperimentalControl LongitudinalPersonality
DisengageOnAccelerator IntelligentCruiseButtonManagement CustomAccIncrementsEnabled
CustomAccShortPressIncrement CustomAccLongPressIncrement SpeedLimitMode SpeedLimitPolicy
SpeedLimitOffsetType SpeedLimitValueOffset SmartCruiseControlVision SmartCruiseControlMap
CurveSpeedControl GreenLightAlert LeadDepartAlert
""".split())


def utc_now():
  return datetime.now(UTC).isoformat()


def json_bytes(value):
  return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def git_value(repo, *args):
  try:
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL, timeout=10).decode().strip()
  except (OSError, subprocess.SubprocessError):
    return None


def schema_settings(node):
  if isinstance(node, dict):
    key = node.get("key", "")
    if key in SETTING_KEYS or (isinstance(key, str) and key.startswith(SETTING_PREFIXES)):
      yield key, node
    for value in node.values():
      yield from schema_settings(value)
  elif isinstance(node, list):
    for value in node:
      yield from schema_settings(value)


def snapshot(repo, params):
  schema = json.loads((repo / "sunnypilot/sunnylink/settings_ui.json").read_text())
  # Defaults are recorded as evidence, never substituted for a missing saved value.
  header = (repo / "common/params_keys.h").read_text()
  defaults = {m[0]: m[1] for m in re.findall(
    r'\{"([^"\n]+)",\s*\{[^\n{}]*?,\s*"([^"\n]*)"\}\}', header)}
  settings = {}
  for key, item in sorted(dict(schema_settings(schema)).items()):
    entry = {"title": item.get("title", key), "registered_default_raw": defaults.get(key)}
    try:
      raw = (params / key).read_bytes()
      if len(raw) > 4096:
        raise ValueError("setting exceeds 4096 bytes")
      entry.update(state="saved", raw=raw.decode("utf-8"))
    except FileNotFoundError:
      entry.update(state="unset", raw=None)
    except (OSError, ValueError, UnicodeError) as error:
      entry.update(state="unreadable", raw=None, error=type(error).__name__)
    settings[key] = entry
  if not settings:
    raise ValueError("installed schema has no recognized driving settings")
  try:
    version = (repo / "sunnypilot/common/version.h").read_text().strip()
  except OSError:
    version = None
  return {"format_version": FORMAT_VERSION, "captured_at_utc": utc_now(),
          "scope": "collection-time saved settings; NOT proof of settings during a recorded drive",
          "installed_commit": git_value(repo, "rev-parse", "HEAD"),
          "installed_branch": git_value(repo, "branch", "--show-current"), "version": version,
          "worktree_status": git_value(repo, "status", "--porcelain", "--untracked-files=no"),
          "settings": settings}


def compare_snapshots(before, after):
  changes = []
  for key in sorted(before["settings"].keys() | after["settings"].keys()):
    old, new = before["settings"].get(key), after["settings"].get(key)
    if old != new:
      changes.append({"key": key, "before": old, "after": new})
  return {"format_version": FORMAT_VERSION, "before_captured_at": before.get("captured_at_utc"),
          "after_captured_at": after.get("captured_at_utc"), "changes": changes,
          "note": "Unset, unreadable and absent-schema settings are distinct; comparison does not apply values."}


def route_segments(root):
  result = {}
  for path in root.iterdir():
    if path.is_symlink() or not path.is_dir() or "--" not in path.name:
      continue
    route, number = path.name.rsplit("--", 1)
    if not number.isdigit() or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", route):
      continue
    result.setdefault(route, []).append((int(number), path))
  return {route: sorted(segments) for route, segments in sorted(result.items())}


def select_files(root, route, segments=None, video=False, allow_qlog=False):
  available = route_segments(root).get(route, [])
  selected = [(n, p) for n, p in available if segments is None or n in segments]
  if not selected or (segments is not None and {n for n, _ in selected} != segments):
    raise ValueError("route or requested segments not found; run list first")
  files, warnings = [], []
  numbers = [n for n, _ in selected]
  if numbers != list(range(numbers[0], numbers[-1] + 1)):
    warnings.append("Selected segments have gaps; missing intervals cannot be assessed.")
  for _, directory in selected:
    if any(directory.glob("*.lock")):
      raise ValueError(f"segment is still recording/locked: {directory.name}; collect after the drive finishes")
    name = next((n for n in RLOG_NAMES if (directory / n).is_file()), None)
    if name is None and allow_qlog:
      name = next((n for n in QLOG_NAMES if (directory / n).is_file()), None)
      if name:
        warnings.append(f"{directory.name}: qlog only; reduced telemetry and no ordinary feature diagnostic stream")
    if name is None:
      raise ValueError(f"no full rlog in {directory.name}; use --allow-qlog only for a limited report")
    names = [name] + ([n for n in VIDEO_NAMES if (directory / n).is_file()] if video else [])
    for name in names:
      path = directory / name
      if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"not a nonempty regular file: {path}")
      files.append((path, f"logs/{directory.name}/{name}"))
  return files, warnings


class HashReader:
  def __init__(self, stream):
    self.stream = stream
    self.digest = hashlib.sha256()

  def read(self, size=-1):
    data = self.stream.read(size)
    self.digest.update(data)
    return data


def add_bytes(archive, name, data):
  info = tarfile.TarInfo(name)
  info.size, info.mode = len(data), 0o600
  archive.addfile(info, io.BytesIO(data))
  return {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def collect(root, route, repo, params, output, segments=None, video=False, allow_qlog=False):
  files, warnings = select_files(root, route, segments, video, allow_qlog)
  captured = snapshot(repo, params)
  manifest = {"format_version": FORMAT_VERSION, "route": route, "collected_at_utc": utc_now(),
              "warnings": warnings, "video_included": video, "files": [],
              "privacy": "Driving logs may contain location and device identifiers. No raw parameter dump or cabin video is added."}
  with tarfile.open(fileobj=output, mode="w|") as archive:
    manifest["files"].append(add_bytes(archive, "settings.json", json_bytes(captured)))
    for path, name in files:
      print(f"Collecting {path.parent.name}/{path.name}", file=sys.stderr)
      before = path.stat()
      with path.open("rb") as source:
        reader = HashReader(source)
        info = tarfile.TarInfo(name)
        info.size, info.mode = before.st_size, 0o600
        archive.addfile(info, reader)
      after = path.stat()
      if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
        raise ValueError(f"file changed during collection: {path.name}; discard this incomplete archive")
      manifest["files"].append({"path": name, "size": before.st_size, "sha256": reader.digest.hexdigest()})
    add_bytes(archive, "manifest.json", json_bytes(manifest))
  return manifest


def parse_segments(value):
  try:
    first, last = map(int, value.split(":"))
    if first < 0 or last < first or last - first > 10000:
      raise ValueError()
    return set(range(first, last + 1))
  except ValueError as error:
    raise argparse.ArgumentTypeError("use an inclusive segment range, e.g. 12:16") from error


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--repo", type=Path, default=Path("/data/openpilot"))
  parser.add_argument("--params", type=Path, default=Path("/data/params/d"))
  parser.add_argument("--log-root", type=Path, default=Path("/data/media/0/realdata"))
  commands = parser.add_subparsers(dest="command", required=True)
  commands.add_parser("list", help="list routes and available segment numbers")
  commands.add_parser("snapshot", help="print allowlisted settings JSON; never writes params")
  comparison = commands.add_parser("compare", help="compare two snapshots; never restores settings")
  comparison.add_argument("before", type=Path)
  comparison.add_argument("after", type=Path)
  collection = commands.add_parser("collect", help="write a tar archive to stdout")
  collection.add_argument("--route", required=True)
  collection.add_argument("--segments", type=parse_segments)
  collection.add_argument("--video", action="store_true", help="also include existing forward road video")
  collection.add_argument("--allow-qlog", action="store_true")
  args = parser.parse_args()
  try:
    if args.command == "list":
      routes = [{"route": r, "segments": [n for n, _ in segs],
                 "locked_segments": [n for n, p in segs if any(p.glob("*.lock"))]}
                for r, segs in route_segments(args.log_root).items()]
      print(json.dumps(routes, indent=2))
    elif args.command == "snapshot":
      sys.stdout.buffer.write(json_bytes(snapshot(args.repo, args.params)))
    elif args.command == "compare":
      sys.stdout.buffer.write(json_bytes(compare_snapshots(json.loads(args.before.read_text()), json.loads(args.after.read_text()))))
    else:
      collect(args.log_root, args.route, args.repo, args.params, sys.stdout.buffer,
              args.segments, args.video, args.allow_qlog)
  except (OSError, ValueError, tarfile.TarError) as error:
    print(f"ERROR: {error}", file=sys.stderr)
    return 1
  return 0


if __name__ == "__main__":
  sys.exit(main())
