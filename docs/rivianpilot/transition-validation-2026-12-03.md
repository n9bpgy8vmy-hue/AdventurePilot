# Offset transitions: implementation and validation

December 3, 2026. Changes are based on source `4b4455276a2f46ff7d6e4b3966f503a443a5b4d0` (.047). Implemented and tested in an isolated native comma4 tree. Not installed, published, or road-tested as a new release.

## Changes

- Fix the native lane-change enum reader: pycapnp exposes `.raw`; calling `int()` on its dynamic enum silently made the old reader report no maneuver.
- Remove the requirement that a valid temporary camera offset reach zero before native lane-change initiation. Native blinker timers, driver authorization, road-edge checks, blind-spot checks, and model-controlled crossing duration remain unchanged.
- A blinker alone no longer resets the nudge or triggers an offset-to-zero stage. While waiting for native permission, ordinary curve protection continues.
- At native maneuver start, cancel the manual nudge. Carry only a recently approved same-side amount toward the configured preference during the crossing, without increasing it. Current physical-edge limits can lower the carried amount permanently for that crossing. Driver override and stale/invalid path data clear it. Carry expires after ten seconds, matching the native maneuver limit.
- During native finishing, fresh destination-corridor geometry can authorize the preferred offset, blended at up to the existing 6 in/s lane-change transition rate. Completion no longer adds a mandatory one-second recovery timer or an unconditional zero-and-rebuild cycle. This does not guarantee that every maneuver can retain its full requested offset.
- Normal position and manual-nudge output can hold through up to 0.5 seconds of fresh, low-confidence detections. The hold cannot increase the applied amount, change its side, or exceed the last approved target. Still-confident requested-side paint/edge evidence can reduce it. Forks, stale/invalid inputs, and sustained uncertainty withdraw it. The existing opt-in poorly-marked-road curve fallback remains capped at three inches and now rejects malformed geometry.
- Predictive curve entry can use the existing maximum curve rate of 5 in/s when the bend is near. S-curve reversals still retire the previous side through zero, with fresh-frame/direction confirmation. Optional speed-based smoothing remains for ordinary positioning; it does not add a second delay to native maneuver or curve transitions.
- Stops preserve a saved manual nudge when lateral assistance stays active. Actual disengagement, mode changes, opposing cancellation gestures, and native lane-change starts still clear it.
- Remove camera-BSM processes, model, runtime dependencies, parameters, settings, and alerts. Keep retired schema ordinals for historical-log compatibility and retain factory BSM/road-edge support.
- Shorten offset messages and move the large DEFAULT/LEFT/RIGHT selector to the bottom right. Settings text describes the revised cancellation and confidence-hold behavior.

Rates and distances describe the **additional model-camera offset**, not the truck's total lateral motion. The model path is still the reference. No imminent-side-collision detector or guarantee of lane containment is provided.

## Native tests

840 feature tests passed in the isolated device tree. Coverage includes real schema enums, both lane-change directions, LEFT/RIGHT/DEFAULT preferences, smoothing on/off, manual-nudge cancellation, driver overrides, persistent stops, stale and malformed model inputs, missing edges, a stuck native maneuver, destination recovery, display modes, and the existing 216 S-curve combinations plus all 27 three-section turn sequences.

A further 61 diagnostics/settings tests passed. One optional JSON Schema validation test was skipped because `jsonschema` is absent from the native test environment (901 passed, one skipped in total).

All ten built-in Sunnylink validation checks passed, and generated settings matched the source. BSM removal, obsolete-parameter cleanup, retained native guards, and camera lifecycle smoke checks passed. Changed Python files passed Ruff. The build workflow now includes the new maneuver, curve-recovery, and offset-display suites.

The installed process configuration, parameter registry, and lane-position controller hashes remained unchanged after validation. Device settings were not changed by the tests or replay.

Controller SHA-256: `c34e9c09a9b33559ff4fdfaa539e2db735789734927fa7eda362f76a023f1a89`.
Camera-offset helper SHA-256: `119986847b1c16ed56553b7e556bcf6eb5ec598a8e3ee6006e230286b06dfab1`.

## Recorded-drive replay

The final controller and the prior .047 controller were run on the same recorded inputs:

| Route | Complete segments | Controller updates |
|---|---:|---:|
| `000001a4--18a90e8f3a` | 24 | 12,972 |
| `000001a5--806b541049` | 14 | 7,852 |
| Total | 38 | 20,824 |

The truncated last segment of the second route was excluded. Both replay runs completed without controller faults. New outputs were finite, bounded to ten inches, zero during recorded lateral inactivity or driver override, and carried no saved manual nudge during native starting/finishing.

Examples, using route monotonic timestamps:

- First route: seven native crossings retained an existing LEFT contribution, approximately 1.45–3 inches at their midpoints, where the baseline had withdrawn it to zero. This is a carry of the previously approved amount, not permission to increase an offset during uncertain crossing geometry.
- Second route, approximately t=1511–1520: the new controller retained the three-inch LEFT contribution through pre-change, crossing, finishing, and completion. The baseline withdrew it and rebuilt it afterward. The replay retains recorded native state timing; it cannot measure a new physical initiation time. Native helper tests separately verify that valid nonzero offsets no longer gate initiation.
- First route, t=1308–1314: the new output remained at least 6.5 inches for all 56 replay samples; the baseline did so for 13. Brief confidence loss no longer repeatedly rebuilt that correction.
- Second route, t=1543–1547: a fork indication and sustained edge uncertainty still reduced the offset. This behavior is intentional. The reported lane/curb approach is **not established as physically fixed** by this replay.

Replay is open-loop: recorded perception, vehicle motion, native lane-change states, and available setting changes are reused. It does not rerun camera inference with the modified transform or simulate truck dynamics. Closed-loop comfort and clearance still require vehicle validation. The existing camera-offset filter is unchanged.

Reproduction tool: `tools/rivianpilot/replay_lane_position.py --baseline <prior_controller.py> --output <comparison.csv> <ordered_rlog_paths...>`. The tool uses in-memory parameter stores and now captures geometry/limiter/target diagnostics alongside both outputs.
