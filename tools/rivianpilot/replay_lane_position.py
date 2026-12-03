#!/usr/bin/env python3
"""Compare offset controllers on recorded inputs, without writing device Params.

This is an open-loop regression replay: model frames and vehicle motion remain
recorded. It cannot predict the new vehicle trajectory or physical curb clearance.
Run with the matching compiled openpilot dependencies. Supply local rlog paths.
"""
import argparse
import csv
import importlib.util
import json
import math
from pathlib import Path

from openpilot.sunnypilot.rivianpilot.lane_position_controller import LanePositionController
from openpilot.tools.lib.logreader import LogReader


class ReplayParams:
  def __init__(self):
    self.values = {}

  def get(self, key, **kwargs):
    return self.values[key]

  def get_bool(self, key):
    value = self.values[key]
    return value not in (False, 0, "0", "false", "False", "")

  def put(self, key, value, **kwargs):
    self.values[key] = value


def replay(paths, baseline, output):
  spec = importlib.util.spec_from_file_location("baseline_lane_position", baseline)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  stores = [ReplayParams(), ReplayParams()]
  controllers, state = [], {}
  diagnostics = [{}, {}]

  def capture(index):
    def record(action, **fields):
      if action in ("sample", "lane_change_offset", "lane_change_suppressed", "offset_recovery_wait", "reset"):
        diagnostics[index] = {"action": action, **fields}
    return record
  count = 0
  recorded_setting_keys = {
    "configured_lane_position": "RivianPilotLanePositionPreference",
    "configured_lane_position_inches": "RivianPilotLanePositionBiasInches",
    "configured_offset_inches": "RivianPilotCurveOffsetInches",
    "speed_based_offset": "RivianPilotSpeedBasedOffset",
  }
  with open(output, "w", newline="") as f:
    writer = None
    for path in paths:
      print(f"Replaying {Path(path).parent.name}", flush=True)
      # One segment at a time: LogReader caches decoded messages.
      for event in LogReader(str(path), sort_by_time=True):
        kind, now = event.which(), event.logMonoTime / 1e9
        if kind == "initData" and not controllers:
          for entry in event.initData.params.entries:
            if entry.key.startswith("RivianPilot") or entry.key == "IsMetric":
              raw = bytes(entry.value).decode("utf-8")
              try:
                value = json.loads(raw)
              except ValueError:
                value = raw
              for store in stores:
                store.values[entry.key] = value
          for store in stores:
            store.values["RivianPilotFeatureLogging"] = False
          controllers = [module.LanePositionController(stores[0]), LanePositionController(stores[1])]
          for index, feature in enumerate(controllers):
            feature._log = capture(index)
        if kind == "logMessage":
          try:
            msg = json.loads(event.logMessage).get("msg", {})
            if isinstance(msg, dict) and msg.get("event") == "rivianpilot lane position" and msg.get("action") == "sample":
              for field, key in recorded_setting_keys.items():
                if field in msg:
                  for store in stores:
                    store.values[key] = msg[field]
          except (ValueError, TypeError):
            pass
        if kind not in ("carState", "carControl", "controlsState", "modelV2"):
          continue
        state[kind] = (now, getattr(event, kind), event.valid)
        if kind != "controlsState" or not controllers or any(k not in state for k in ("carState", "carControl", "modelV2")):
          continue
        if any(not state[k][2] or not 0 <= now - state[k][0] <= 0.25 for k in ("carState", "carControl", "controlsState")):
          continue
        mt, road, mv = state["modelV2"]
        cs, cc, controls = state["carState"][1], state["carControl"][1], state["controlsState"][1]
        if now - controllers[1].last_update < 0.1:
          continue
        for feature in controllers:
          feature.update(cs, cc.latActive, road, controls, now=now, model_valid=mv and 0 <= now - mt < 0.2, model_frame=road.frameId)
          if not math.isfinite(feature.last_output or 0.0) or abs(feature.last_output or 0.0) > 10 * 0.0254 + 1e-6:
            raise RuntimeError(f"Invalid offset at {now}: {feature.last_output}")
          if feature.faulted:
            raise RuntimeError(f"Controller fault at {now}")
        row = dict(t=now, speed_ms=cs.vEgo, lat_active=cc.latActive, driver_steering=cs.steeringPressed,
                   lateral_accel=controls.desiredCurvature * cs.vEgo ** 2, left_prob=road.laneLineProbs[1],
                   right_prob=road.laneLineProbs[2], lane_change=str(road.meta.laneChangeState))
        for index, (label, feature) in enumerate(zip(("old", "new"), controllers, strict=True)):
          row.update({f"{label}_{k}": getattr(feature, k, False) for k in (
            "last_output", "curve_direction", "curve_episode_id", "lane_change_suppressed", "offset_recovery_pending",
            "lane_position_preference", "nudge_direction")})
          row.update({f"{label}_{k}": diagnostics[index].get(k) for k in (
            "action", "source", "geometry_status", "limiter_reason", "requested_offset_m", "approved_target_offset_m", "geometry_age_s")})
        if writer is None:
          writer = csv.DictWriter(f, fieldnames=list(row))
          writer.writeheader()
        writer.writerow(row)
        count += 1
  print(f"Replayed {count} controller updates; recorded motion unchanged.")


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--baseline", required=True, type=Path)
  parser.add_argument("--output", required=True, type=Path)
  parser.add_argument("logs", nargs="+", type=Path)
  args = parser.parse_args()
  replay(args.logs, args.baseline, args.output)
