# RivianPilot 2026.007.046 — source candidate

## Positioning and lane changes

The model's default path remains the zero-offset reference, including the existing base camera calibration. Lane geometry constrains clearance; it does not supply an independent centering target. Limits below apply to the extra offset request, not to physical vehicle motion or movement of the model's path.

- Wait for both the requested and filtered camera offsets to settle within 0.1 inch of the base calibration before initiating a native lane change. Keep upstream road-edge checks. Do not abort an ongoing lane change because this readiness condition changes.
- A lane-change request cancels a held manual nudge. After the maneuver and blinker latch end, require one second of fresh, valid lane geometry without driver steering pressure before gradually restoring the selected preference. Do not restore the canceled nudge.
- Label automatic transitions and curve offsets with `Auto`. Add a separate automatic-status visibility switch; hiding this status does not disable positioning. Preserve manual-nudge status and separate safety alerts.
- Replace the two-tap menu with one large 196 × 72 pixel button labeled `DEFAULT`, `LEFT`, or `RIGHT`. Each tap cycles DEFAULT → LEFT → RIGHT → DEFAULT, including rapid taps while a save is pending. Use 28-pixel text, amber while saving and blue after readback; report save failures. Minor finger movement is allowed, while drags, releases outside the button, and alert interruptions cancel selection.

## Optional adjustment smoothing

`Smooth Speed-Based Adjustment` defaults **off**, preserving existing positioning rates. When enabled, it applies a stateful rate and acceleration limit to preference and manual-nudge offset requests.

| Setting | Initial value | Editable range |
| --- | --- | --- |
| City adjustment rate, at or below 25 mph | 1.5 in/s | 0.25–2.0 in/s |
| Highway adjustment rate, at or above 55 mph | 1.0 in/s | 0.25–2.0 in/s |
| Adjustment ramp time | 1.0 s | 0.5–2.0 s |

Rates interpolate between 25 and 55 mph. Ramp time shapes acceleration and the final approach; it is not the total completion time. Curve adjustment, boundary fallback, driver override, and lane-change handoff retain their existing behavior and take precedence over this optional smoothing. Configure these settings offroad in Sunnylink.

These are initial evaluation values, not validated vehicle-motion guarantees. The reviewed .045 route recorded preference/nudge rate limits primarily at 1–2 in/s, curve limits at 3–5 in/s, and handoff at 6 in/s. Logs showed native lane-change initiation overlapping offset removal; they do not establish that offset overlap caused every reported jerk.

## Selected upstream backports

- sunnypilot [#2127](https://github.com/sunnypilot/sunnypilot/pull/2127): reject invalid legacy base-camera offsets, adapted to retain the dynamic offset helper.
- sunnypilot [#2126](https://github.com/sunnypilot/sunnypilot/pull/2126): wait for both nonempty vehicle-configuration messages before panda safety configuration.
- sunnypilot [#2031](https://github.com/sunnypilot/sunnypilot/pull/2031): honor an already-held brake or regen input in MADS Pause mode.
- opendbc [#516](https://github.com/sunnypilot/opendbc/pull/516): update MADS state once per received CAN message instead of inside each stock-ECU check. This does not raise steering torque limits.

Vision BSM startup isolation: execute the existing optional observer in a fresh Python interpreter so its private numerical libraries and thread settings are not pre-imported into manager. See [the BSM investigation](vision-bsm-review-2026-12-02.md). This is not a validated fix for the reported communication errors. No new detection model, side-vehicle warning UI, solid-line detection, or steering torque-limit increase is included; BSM remains disabled on the device.

## Verification and release status

Host regression suites: **403 passed** across RivianPilot, MADS, lane-selector UI, auto lane change/road-edge guards, camera-offset handling, BSM process isolation, offline diagnostics, and settings compiler tests. The selector suite includes **17 passed**, including rapid taps, finger movement, and release-outside rejection. Host Python tests use a substitute for the unavailable native Params extension; they do not replace device validation.

Compiled host Rivian safety tests: **133 passed, 88 skipped, 80 subtests passed**. Generated Sunnylink settings match their source; all **10** settings validation checks pass. Changed Python lint and whitespace checks pass.

This is a source candidate. A full native device build, installation, and road validation are still outstanding. .045 remains the deployed baseline.
