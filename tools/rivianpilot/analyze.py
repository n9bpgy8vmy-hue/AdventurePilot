#!/usr/bin/env python3
"""Offline evidence report, not an automatic tuner or driving-safety assessment."""
import argparse
import bz2
import csv
import hashlib
import json
import math
import struct
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath

SERVICES = {"carState", "carControl", "carOutput", "controlsState", "selfdriveState",
            "liveTorqueParameters", "liveDelay", "logMessage", "onroadEvents", "modelV2", "initData"}
MAX_EVENT_BYTES = 64 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 2 * 1024 ** 3
LANE_FIELDS = ("action", "source", "speed_ms", "published_offset_m", "requested_offset_m",
               "approved_target_offset_m", "curve_avoidance_request_m", "lane_position_request_m",
               "center_correction_m", "center_stability_state", "limiter_reason", "geometry_status",
               "nudge_remaining_seconds", "nudge_direction", "nudge_magnitude_inches", "nudge_held", "nudge_suspended",
               "reference", "reference_state", "movement_clearance_m", "lane_width_m", "path_y_m", "lane_center_y_m",
               "vehicle_left_clearance_m", "vehicle_right_clearance_m", "planned_left_clearance_m", "planned_right_clearance_m",
               "controller_saturated", "requested_torque", "applied_torque",
               "speed_based_offset", "offset_city_rate", "offset_highway_rate", "offset_ramp_time")


def finite(value):
  return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def stats(values):
  values = [v for v in values if finite(v)]
  if not values:
    return {"samples": 0, "min": None, "max": None, "mean": None}
  return {"samples": len(values), "min": min(values), "max": max(values), "mean": sum(values) / len(values)}


def read_json_member(archive, name):
  member = archive.getmember(name)
  if not member.isfile() or member.size > 16 * 1024 * 1024:
    raise ValueError(f"invalid JSON member: {name}")
  with archive.extractfile(member) as stream:
    return json.load(stream)


def verify_bundle(archive):
  names = set()
  for member in archive.getmembers():
    path = PurePosixPath(member.name)
    if member.name in names or path.is_absolute() or ".." in path.parts or not member.isfile():
      raise ValueError(f"unsafe or duplicate archive member: {member.name}")
    names.add(member.name)
  manifest = read_json_member(archive, "manifest.json")
  if manifest.get("format_version") != 1:
    raise ValueError("unsupported bundle format")
  expected = set()
  for item in manifest["files"]:
    name = item["path"]
    if name in expected:
      raise ValueError("duplicate manifest file")
    expected.add(name)
    member = archive.getmember(name)
    if member.size != item["size"]:
      raise ValueError(f"size mismatch: {name}")
    digest = hashlib.sha256()
    with archive.extractfile(member) as source:
      for chunk in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(chunk)
    if digest.hexdigest() != item["sha256"]:
      raise ValueError(f"checksum mismatch: {name}")
  if names != expected | {"manifest.json"} or "settings.json" not in expected:
    raise ValueError("archive contents do not match manifest")
  return manifest


def decode_log(source, name, destination):
  """Reject truncated compressed input instead of silently accepting its prefix."""
  if name.endswith(".zst"):
    import zstandard
    decoder = zstandard.ZstdDecompressor().decompressobj()
  elif name.endswith(".bz2"):
    decoder = bz2.BZ2Decompressor()
  else:
    decoder = None
  total = 0
  for chunk in iter(lambda: source.read(65536), b""):
    if decoder is not None and decoder.eof:
      raise ValueError("unexpected bytes after compressed log frame")
    data = decoder.decompress(chunk) if decoder else chunk
    total += len(data)
    if total > MAX_DECOMPRESSED_BYTES:
      raise ValueError("log exceeds the per-segment decompression limit")
    destination.write(data)
    if decoder is not None and decoder.unused_data:
      raise ValueError("unexpected bytes after compressed log frame")
  if decoder is not None and not decoder.eof:
    raise ValueError("truncated compressed log")
  if total == 0:
    raise ValueError("empty log")
  destination.seek(0)


def read_events(stream, schema):
  """Read framed Cap'n Proto events, detecting partial headers and payloads."""
  while header := stream.read(4):
    if len(header) != 4:
      raise ValueError("truncated event header")
    count = struct.unpack("<I", header)[0] + 1
    if count > 512:
      raise ValueError("invalid event segment count")
    table_size = (count + (1 if count % 2 == 0 else 0)) * 4
    table = stream.read(table_size)
    if len(table) != table_size:
      raise ValueError("truncated event segment table")
    size = sum(struct.unpack(f"<{count}I", table[:count * 4])) * 8
    if size > MAX_EVENT_BYTES:
      raise ValueError("event exceeds size limit")
    payload = stream.read(size)
    if len(payload) != size:
      raise ValueError("truncated event payload")
    with schema.Event.from_bytes(header + table + payload) as event:
      kind = event.which()
      if kind not in SERVICES:
        continue
      if kind == "modelV2":
        value = {"laneLineProbs": list(event.modelV2.laneLineProbs),
                 "roadEdgeStds": list(event.modelV2.roadEdgeStds)}
      elif kind == "initData":
        value = {k: str(getattr(event.initData, k)) for k in ("version", "gitCommit", "gitSrcCommit", "gitBranch")}
      elif kind == "logMessage":
        value = str(event.logMessage)
      elif kind == "onroadEvents":
        value = [{"name": str(e.name)} for e in event.onroadEvents]
      else:
        value = getattr(event, kind).to_dict()
      yield event.logMonoTime / 1e9, kind, value, bool(event.valid)


class DriveAnalysis:
  def __init__(self):
    self.counts = Counter()
    self.invalid = Counter()
    self.state = {}
    self.rows = []
    self.lane = []
    self.learning = []
    self.delay = []
    self.alerts = []
    self.events = []
    self.last_event = {}
    self.active_alert = None
    self.start = None
    self.end = None
    self.last_row = -math.inf
    self.notes = []
    self.recorded_builds = []

  def fresh(self, kind, t, age=0.5):
    saved = self.state.get(kind)
    return saved[1] if saved is not None and 0 <= t - saved[0] <= age else {}

  def ingest(self, t, kind, value, valid=True):
    self.start = t if self.start is None else min(self.start, t)
    self.end = t if self.end is None else max(self.end, t)
    self.counts[kind] += 1
    if not valid:
      self.invalid[kind] += 1
      # Invalidate cached values immediately; do not reuse them after an invalid message.
      self.state.pop(kind, None)
      return
    old = self.state.get(kind)
    if old is None or t >= old[0]:
      self.state[kind] = (t, value)
    if kind == "initData":
      if value not in self.recorded_builds:
        self.recorded_builds.append(value)
    elif kind == "logMessage":
      try:
        record = json.loads(value)
        fields = record.get("msg", record)
        if isinstance(fields, dict) and fields.get("event") == "rivianpilot lane position":
          self.lane.append({"monotonic_s": t, **{k: fields[k] for k in LANE_FIELDS if k in fields}})
      except (TypeError, ValueError, AttributeError):
        pass
    elif kind == "selfdriveState":
      alert = value.get("alertType", "")
      if alert:
        if self.active_alert and self.active_alert["type"] == alert and 0 <= t - self.active_alert["last_seen_s"] <= 0.5:
          self.active_alert["last_seen_s"] = t
        else:
          self.active_alert = {"type": alert, "text": [value.get("alertText1", ""), value.get("alertText2", "")],
                               "first_seen_s": t, "last_seen_s": t}
          self.alerts.append(self.active_alert)
      else:
        self.active_alert = None
    elif kind == "onroadEvents":
      for event in value:
        name = event.get("name", "")
        if "steer" in name.lower() or name == "controlsMismatch":
          previous = self.last_event.get(name)
          if previous is None or t - previous["last_seen_s"] > 1.5:
            previous = {"name": name, "first_seen_s": t, "last_seen_s": t}
            self.events.append(previous)
            self.last_event[name] = previous
          previous["last_seen_s"] = max(previous["last_seen_s"], t)
    elif kind == "liveTorqueParameters":
      keys = ("liveValid", "useParams", "latAccelFactorFiltered", "frictionCoefficientFiltered", "latAccelOffsetFiltered", "calPerc")
      self.learning.append({"monotonic_s": t, **{k: value.get(k) for k in keys}})
    elif kind == "liveDelay":
      keys = ("status", "lateralDelay", "lateralDelayEstimateStd", "calPerc")
      self.delay.append({"monotonic_s": t, **{k: value.get(k) for k in keys}})
    elif kind == "controlsState" and t - self.last_row >= 0.099:
      self.last_row = t
      car = self.fresh("carState", t)
      control = self.fresh("carControl", t)
      output = self.fresh("carOutput", t)
      lateral = value.get("lateralControlState", {})
      controller = next(iter(lateral), "unknown")
      lac = lateral.get(controller, {})
      speed = car.get("vEgo")
      desired, actual = value.get("desiredCurvature"), value.get("curvature")
      row = {"monotonic_s": t, "speed_mph": speed * 2.236936292 if finite(speed) else None,
             "controller": controller, "active": lac.get("active"), "saturated": lac.get("saturated"),
             "driver_steering": car.get("steeringPressed"), "steering_angle_deg": car.get("steeringAngleDeg"),
             "driver_torque": car.get("steeringTorque"), "brake_pressed": car.get("brakePressed"),
             "desired_curvature": desired, "actual_curvature": actual,
             "requested_torque": control.get("actuators", {}).get("torque"),
             "applied_torque": output.get("actuatorsOutput", {}).get("torque"),
             "applied_torque_can": output.get("actuatorsOutput", {}).get("torqueOutputCan"),
             "actual_lateral_accel": actual * speed ** 2 if finite(speed) and finite(actual) else None,
             "desired_lateral_accel": desired * speed ** 2 if finite(speed) and finite(desired) else None}
      self.rows.append(row)

  def report(self):
    missing = sorted({"carState", "carControl", "carOutput", "controlsState", "selfdriveState",
                      "liveTorqueParameters", "liveDelay", "modelV2"} -
                     {k for k, n in self.counts.items() if n > self.invalid[k]})
    notes = list(self.notes)
    if missing:
      notes.append("Missing valid streams: " + ", ".join(missing))
    if not self.lane:
      notes.append("No lane-position diagnostics found: logging may have been disabled or omitted. Lane behavior cannot be assessed.")
    if any(self.invalid.values()):
      notes.append("Invalid messages were excluded; see invalid_message_counts.")
    if any(b["monotonic_s"] - a["monotonic_s"] > 0.5 for a, b in zip(self.rows, self.rows[1:], strict=False)):
      notes.append("Steering timeline contains gaps greater than 0.5 seconds.")
    active = [r for r in self.rows if r["active"] is True]
    evaluable = [r for r in active if r["driver_steering"] is False and finite(r["speed_mph"])]
    saturated = [r for r in evaluable if r["saturated"] is True]
    if not evaluable:
      notes.append("No active, driver-unassisted steering samples with fresh vehicle data to assess.")
    mismatch = [r for r in evaluable if finite(r["requested_torque"]) and finite(r["applied_torque"])]
    valid_learning = [r for r in self.learning if r["liveValid"] is True and r["useParams"] is True]
    estimated = [r for r in self.delay if r["status"] == "estimated"]
    stopped = [r["published_offset_m"] for r in self.lane if r.get("action") == "sample" and
               finite(r.get("speed_ms")) and r["speed_ms"] < 0.1 and finite(r.get("published_offset_m"))]
    return {"format_version": 1, "coverage": "limited" if notes else "available streams processed",
            "recorded_builds": self.recorded_builds,
            "notes": notes, "first_monotonic_s": self.start, "last_monotonic_s": self.end,
            "message_counts": dict(self.counts), "invalid_message_counts": dict(self.invalid),
            "steering": {"sample_period_s": 0.1, "active_samples": len(active), "evaluable_samples": len(evaluable),
                         "saturated_samples": len(saturated),
                         "saturated_sample_percent": 100 * len(saturated) / len(evaluable) if evaluable else None,
                         "saturated_speed_mph": stats([r["speed_mph"] for r in saturated]),
                         "absolute_torque_difference": stats([abs(r["requested_torque"] - r["applied_torque"]) for r in mismatch]),
                         "tracking_error_ms2": stats([r["desired_lateral_accel"] - r["actual_lateral_accel"] for r in evaluable
                                                      if finite(r["desired_lateral_accel"]) and finite(r["actual_lateral_accel"])])},
            "self_tune": {"samples": len(self.learning), "valid_and_use_params_samples": len(valid_learning),
                          "factor": stats([r["latAccelFactorFiltered"] for r in valid_learning]),
                          "friction": stats([r["frictionCoefficientFiltered"] for r in valid_learning]),
                          "caveat": "useParams describes estimator eligibility, not proof a manual override or NNLC did not supersede it."},
            "learned_delay": {"samples": len(self.delay), "estimated_samples": len(estimated),
                              "seconds": stats([r["lateralDelay"] for r in estimated]),
                              "caveat": "Published estimates do not establish which delay mode was active during this drive."},
            "alerts": self.alerts, "steering_events": self.events,
            "lane_position": {"records": len(self.lane), "actions": dict(Counter(r.get("action") for r in self.lane)),
                              "stopped_offset_m": stats(stopped),
                              "caveat": "Offset range across all stops is descriptive; different preferences or stops may legitimately differ."},
            "interpretation": "Observed samples only. No automatic diagnosis, tuning recommendation, or safety pass. " +
                              "Applied torque is the controller-reported command, not a measurement of physical steering force. " +
                              "10 Hz output is not suitable for high-frequency oscillation analysis; retain full rlogs."}


def write_csv(path, rows):
  if not rows:
    return
  keys = list(dict.fromkeys(key for row in rows for key in row))
  with path.open("x", newline="") as stream:
    writer = csv.DictWriter(stream, fieldnames=keys)
    writer.writeheader()
    writer.writerows(rows)


def markdown_report(report):
  steering = report["steering"]
  lines = ["# RivianPilot drive evidence", "", f"Coverage: **{report['coverage']}**", "",
           report["interpretation"], "", "## Steering", "",
           f"- Active samples: {steering['active_samples']}",
           f"- Evaluable samples: {steering['evaluable_samples']}",
           f"- Saturated samples: {steering['saturated_samples']}",
           f"- Displayed alert episodes: {len(report['alerts'])}", "",
           "## Data limitations", ""]
  lines += [f"- {note}" for note in report["notes"]] or ["No missing required streams detected. This is not a safety assessment."]
  lines += ["", "## Alert timeline", "", "Times are seconds since device boot, not wall-clock time.", ""]
  for alert in report["alerts"]:
    text = " / ".join(alert["text"]).replace("\n", " ")
    lines.append(f"- {alert['first_seen_s']:.2f}–{alert['last_seen_s']:.2f}: {text} ({alert['type']})")
  lines += ["", "## Learning and lane position", ""]
  for label, values in (("Self-tune factor", report["self_tune"]["factor"]),
                        ("Self-tune friction", report["self_tune"]["friction"]),
                        ("Estimated delay (seconds)", report["learned_delay"]["seconds"]),
                        ("Published offset while stopped (meters)", report["lane_position"]["stopped_offset_m"])):
    detail = f"{values['min']:.4g} to {values['max']:.4g}, {values['samples']} samples" if values["samples"] else "no eligible samples"
    lines.append(f"- {label}: {detail}")
  lines += ["", report["self_tune"]["caveat"], report["learned_delay"]["caveat"], report["lane_position"]["caveat"]]
  lines += ["", "See report.json for learning statistics and lane-position counts. CSV files contain timestamped evidence.", "",
            "settings.json is a collection-time snapshot, not proof of settings at the time of these logs.", ""]
  return "\n".join(lines)


def analyze_bundle(bundle, output, repo):
  # Pure schema load avoids importing hardware services, Params or the network-enabled LogReader.
  import capnp
  capnp.remove_import_hook()
  schema = capnp.load(str(repo / "cereal/log.capnp"))
  analysis = DriveAnalysis()
  with tarfile.open(bundle, "r:*") as archive:
    manifest = verify_bundle(archive)
    settings = read_json_member(archive, "settings.json")
    analysis.notes.extend(manifest.get("warnings", []))
    paths = [x["path"] for x in manifest["files"] if PurePosixPath(x["path"]).name in
             {"rlog", "rlog.zst", "rlog.bz2", "qlog", "qlog.zst", "qlog.bz2"}]
    if not paths:
      raise ValueError("bundle contains no logs")
    routes = {PurePosixPath(p).parent.name.rsplit("--", 1)[0] for p in paths}
    if routes != {manifest["route"]}:
      raise ValueError("bundle route mismatch or multiple routes")
    paths.sort(key=lambda p: int(PurePosixPath(p).parent.name.rsplit("--", 1)[1]))
    if len({PurePosixPath(p).parent for p in paths}) != len(paths):
      raise ValueError("duplicate segment logs (rlog and qlog must not be counted twice)")
    previous_end = None
    failures = []
    for name in paths:
      if PurePosixPath(name).name.startswith("qlog"):
        analysis.notes.append(f"Reduced qlog input: {name}")
      print(f"Analyzing {name}", file=sys.stderr)
      try:
        with archive.extractfile(name) as source, tempfile.TemporaryFile() as decoded:
          decode_log(source, name, decoded)
          first = True
          for t, kind, value, valid in read_events(decoded, schema):
            if first and previous_end is not None and t < previous_end - 5:
              raise ValueError("timestamps restart or segments overlap; cannot combine boot timelines")
            first = False
            analysis.ingest(t, kind, value, valid)
          previous_end = analysis.end
      except Exception as error:
        failures.append({"file": name, "error": str(error)})
        # Stop: continuing across a corrupted/restarted timeline could produce misleading joins.
        break
    if failures:
      analysis.notes.append("A log could not be read completely; this partial report must not be treated as a clean drive.")
    report = analysis.report()
    try:
      schema_commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                             stderr=subprocess.DEVNULL, timeout=10).decode().strip()
    except (OSError, subprocess.SubprocessError):
      schema_commit = None
    report.update(read_failures=failures, route=manifest["route"], analyzed_log_count=len(paths) if not failures else None,
                  analysis_schema_commit=schema_commit,
                  analysis_log_schema_sha256=hashlib.sha256((repo / "cereal/log.capnp").read_bytes()).hexdigest())
    output.mkdir(parents=True, exist_ok=False)
    for name, value in (("report.json", report), ("settings.json", settings)):
      (output / name).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    (output / "report.md").write_text(markdown_report(report))
    for name, rows in (("steering.csv", analysis.rows), ("lane_position.csv", analysis.lane),
                       ("self_tune.csv", analysis.learning), ("delay.csv", analysis.delay)):
      write_csv(output / name, rows)
    return 2 if failures else 0


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("bundle", type=Path)
  parser.add_argument("--output", required=True, type=Path, help="new directory for the report")
  parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
  args = parser.parse_args()
  try:
    return analyze_bundle(args.bundle, args.output, args.repo)
  except Exception as error:
    print(f"ERROR: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
  sys.exit(main())
