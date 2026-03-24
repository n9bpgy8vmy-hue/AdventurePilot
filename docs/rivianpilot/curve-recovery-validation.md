# Curve transitions, boundary recovery, and offset messages

Prepared December 3, 2026, against source `24febe9528b30fa20526c4042a4702a83e7e1508` (.046).
These changes have been tested in a separate device directory; they have not been installed as driving software.

## Behavior

- An active curve no longer locks its offset direction across an S bend. An opposite current bend, or a stable opposite prediction after the current curve releases, starts retiring the old offset. Confirmation requires at least three fresh model updates and 0.3 seconds. A new curve episode gets a fresh clearance reference.
- Removal uses the existing 8 inches/second release rate and explicitly reaches zero before applying an opposite request. New curve requests retain the existing 3/4/5 inches/second rates. Optional slow straight-road adjustment cannot delay this release. No steering torque limits or actuator tuning changed.
- A future opposite prediction cannot override a still-established current bend. Stop behavior, driver override, persistent nudge semantics, and lane-change nudge cancellation remain covered by regression tests.
- Lane-change completion is recorded separately from waiting for permission to restore an offset. Restoration still requires fresh, stable geometry. The status can say “Offset paused / Boundary uncertain” when all offset messages are enabled.
- One reliable painted boundary plus a low-uncertainty road edge may establish a corridor. Both missing painted boundaries remain insufficient. The alternative requires near/far width and path consistency, actual lookahead coverage, one second of temporal stability, mirror-width clearance, and an additional edge margin. Uncertain or stale data withdraws the extra offset. This is not a curb collision-avoidance guarantee.
- Offset Messages replaces the two display toggles with Off, Manual only, Manual + curves, and All offsets. Existing preferences migrate once. Legacy parameters remain for rollback. Safety alerts are independent of this selector.
- Curve Offset remains available. No saved threshold or offset distance was changed; the reviewed drive used 25% and 7 inches.

## Verification

Native comma4, isolated copy of the .046 build with these source changes:

- Recompiled `common/params_pyx.so` for the new registered display parameter.
- 682 feature tests passed: RivianPilot, MADS resume, lane selector, road-edge lane-change blocking, automatic lane change, torque-controller initialization, delay selection, BSM process management, and camera-offset helper.
- 47 diagnostics/settings compiler tests passed.
- 40 additional settings schema/regression tests passed. One optional JSON Schema test was skipped because `jsonschema` is not installed in that test environment. The project's ten built-in settings validation checks all passed.
- Native typed Params registration and one-time display migration passed.
- Ruff and `git diff --check` passed.

The new turn matrix includes 216 speed/mode/nudge/smoothing/direction/spacing combinations and all 27 three-section combinations of left, straight, and right. Additional tests cover stops, noisy direction changes, stale/invalid frames, unreliable edges, forks, lane-change recovery, and message filtering.

In the synthetic transition cases, the previous seven-inch command cleared within 1.1 seconds of an opposite bend. A separate test includes the real 20 Hz camera-offset filter and crosses the old side within two seconds. These are offset-command/filter timings, not measured truck displacement or guaranteed response times on every road.

## Recorded-drive replay

Replayed all 26 full-log segments of the December 3 morning drive through the baseline and changed controllers: 14,626 updates, no controller faults, finite bounded outputs, and zero extra offset when lateral control was inactive.

In the earlier S bend, the baseline retained a seven-inch right request for 41 replay samples while current requested right-turn acceleration exceeded the configured activation threshold. The changed controller had zero such samples and applied the opposite-side offset for that bend.

In the later bend after moving into the rightmost lane—the user's likely curb incident—both versions still withheld the added offset. The captured boundary observations do not pass the conservative alternative-corridor checks. That incident is **not established as fixed** by this change.

This is open-loop replay of recorded model frames, controls, vehicle state, and available recorded setting changes. It does not regenerate perception or simulate the vehicle's response to the modified offset. It cannot prove tire-to-curb clearance, comfort, or road safety. The existing camera filter is not changed.

The reusable replay tool is `tools/rivianpilot/replay_lane_position.py`. It accepts local rlogs, an unmodified baseline controller file, and a CSV output path. Its parameter stores are in memory; it does not change live device settings.

## BSM investigation

The installed runtime's OpenCV 4.11.0 loaded the bundled model and completed a synthetic inference. An isolated startup probe using the installed BSM daemon also passed annotation loading, model loading, and warm-up. No camera was connected by that probe and no live BSM toggle was changed.

The reported driving-screen load failure was not reproduced, and no matching failure was found in the retained logs examined. This does not validate BSM under on-road CPU load or its detection accuracy. No BSM library/model change is included. BSM remains disabled on the device.
