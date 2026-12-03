# RivianPilot Feature Roadmap

This file is the canonical definition and status of RivianPilot features. Do not broaden a feature's behavior without explicit approval.

## Feature 1 — Reverse/MADS

Prevent unwanted lane centering while parking. After returning to Drive, MADS can resume above the configured speed following a configurable warning. Already-active MADS stays active if speed later falls below the engagement threshold.

Status: release-ready and vehicle-tested. Preserve the validated behavior without functional changes in `2026.007.002`.

## Feature 2 — Classic Post-Turn Resume

Pause MADS for a qualifying signaled low-speed manual turn, then warn and resume after detecting a stable lane or approved road-edge recovery path.

Status: vehicle-tested. `2026.007.006` distinguishes light, near-straight road-camber corrections from deliberate steering using driver torque and steering rate. Light correction pressure no longer restarts the stability timer; strong torque, rapid steering, significant wheel angle, yaw, blinkers, speed, and lane/road-edge confidence continue to block resume. The decision is logged for road validation.

`2026.007.035` allows a zero-second post-turn resume delay. Stable-lane confirmation and every existing speed, steering, yaw, lane/road-edge, and geometry requirement remain unchanged; after they succeed, Immediate mode resumes MADS without an additional countdown, message, or chime. Delayed 1–5-second warning modes remain available.

`2026.007.036` adds an optional silent active-offset display. It reports whether Curve Offset, Lane Position, or Manual Nudge is active, the actual published direction and distance, and concise reasons when a request is reduced or blocked (boundary clearance, fork detection, lane confidence, smoothing, or direction stabilization). This is display-only telemetry and does not change steering or offset calculations.

## Feature 3 — Lane Position

Apply a bounded temporary model-camera offset on curves or after a deliberate steering nudge. Driver input, inactive lateral control, invalid geometry, and unsafe boundary clearance constrain the contribution. A blinker alone does not clear the saved nudge or force the offset to zero.

Modes:

- Off: no offset and no detailed samples.
- Observe: calculate and log the complete diagnostic dataset without publishing an offset.
- Go Live: apply the configured bounded offset and log the same dataset as Observe.
- Observe plus Go Live: one control execution and one diagnostic stream; never duplicate processing.

Status: Go Live has completed successful vehicle testing. `2026.007.002` preserves control behavior and expands diagnostics with torque, controller, curvature, steering, lane/road-edge confidence, boundary clearance, and requested/capped/published offset data.

`2026.007.016` adds bounded vehicle-width, boundary-buffer, and poorly-marked-road request settings plus an optional once-per-episode correction message/chime. The requested poorly-marked-road value is configurable from 1–10 inches; without trustworthy boundary clearance the effective runtime approval remains capped at three inches.

`2026.007.031` replaces curve-only lane preference with one unified Default/Center/Left/Right position. Default leaves the model path unchanged. Center corrects model bias toward trusted measured lane center; Left and Right add the configured 1–10-inch position bias on straight roads and curves. The implementation reuses the proven curve controller's geometry validation, compensated reference, fork hold, boundary clearance, ramp limiting, manual-nudge priority, logging, and fail-silent fallback. Automatic inside-curve avoidance remains a higher-priority one-sided constraint. Existing manual-nudge behavior is unchanged; its selectable hold duration now extends to 30 minutes.


`2026.007.033` separates measured center correction from Left/Right lane-position bias. Center correction is configurable from 1–10 inches; Left or Right adds its separately configured 1–10-inch bias, with the combined automatic request capped at 15 inches before the existing geometry, fork, boundary-clearance, and ramp limits. Curve and manual-nudge requests retain their 10-inch configuration limits. Observe-only calculations no longer compensate for an unpublished offset, and enabling Go Live always starts from zero with a fresh geometry reference.

`2026.007.034` adds opt-in speed-adaptive measured centering and straight-road anti-ping-pong control. It filters sub-inch lane-center noise, requires a sustained opposite error before reversing, returns a Center-only correction through zero before building the opposite direction, and uses a slower speed-dependent straight-road ramp. The configured Left/Right bias remains additive, automatic curve avoidance remains higher priority, and manual nudge remains an authoritative fixed offset. A configurable silent, low-priority countdown shows the remaining manual-nudge hold time; safety alerts supersede it. Nudge lifecycle logs now distinguish start, re-latch, driver/blinker/inactive cancellation, and timer expiration.

### 2026.007.048 — transition corrections

- Read the native lane-change state using the actual schema enum. A valid nonzero camera offset no longer delays native initiation; native timers, road-edge checks and factory blind-spot checks are unchanged.
- Cancel a saved manual nudge when the native lane change starts. Carry only a recently validated same-side amount through the native crossing, with no growth while the painted boundaries are being crossed and a ten-second maximum. Fresh physical-edge limits can reduce the amount; stale or malformed model data and driver override clear it. Confirm destination-lane geometry during finishing and blend to its allowed preference before native completion, without a mandatory zero-offset stage or one-second recovery wait. Lack of clearance evidence may still reduce the applied amount.
- On normal roads, fresh but briefly uncertain lane/edge detections can hold an already-approved amount for at most 0.5 seconds without growing it. Current requested-side boundary evidence can reduce that hold immediately. Stale/invalid inputs and forks withdraw the contribution. Sustained low confidence withdraws manual/preferred offsets; the existing opt-in poorly-marked-road curve fallback remains capped at three inches. This is not side-obstacle or imminent-collision detection.
- Predictive curve entry can use up to the existing 5 in/s curve limit when the upcoming bend is near. Alternating bends retain the bounded zero crossing and opposite-direction confirmation. Optional city/highway smoothing applies to ordinary position changes, not an extra delay on lane-change or curve transitions.
- Manual nudges persist through stops while lateral assistance remains active; real disengagement still clears them. The model path remains the reference; all rates apply only to the added offset, not total vehicle motion.
- Offset status uses short single-line text; the large DEFAULT/LEFT/RIGHT control is at the bottom right. Camera-based BSM code and settings are removed; native BSM remains.

Validation is native unit/integration testing and open-loop replay of recorded inputs. Neither establishes a new closed-loop vehicle trajectory or guarantees curb clearance. These changes have not yet been deployed or road-tested.

## Feature 4 — Experimental Lane-Change-to-Turn Handover

Create a natural transfer of lateral authority from native Nudge lane change, to a driver-controlled turn, and back to MADS after the new road is stable.

Status: on hold. Feature 2 diagnostics must first establish real Rivian timing and state sequences. Any future implementation must be separate and mutually exclusive with Classic Post-Turn Resume.

## Feature 5 — Calibration Health

Report calibration quality, stability, drift, mount-angle consistency, and conditions that may reduce lateral confidence.

Status: backlog; diagnostic-only first phase.

## Feature 6 — Forward Collision Warning+

Provide a supplemental, model-based visual/audio collision warning without braking or steering commands. Rivian native FCW/AEB remains authoritative.

Status: backlog. Observe-only validation must precede alerts.

## Removed or retired

- Lane-hugging observer
- Navigation/turn assistance
- Current-lane boundary guard
- Custom Curve Confidence Indicator
- Redundant Lane Position Preference backlog entry
- Steering Smoothness Slider
- Startup Welcome/Welcome Name
- Manual-turn recording and location-specific path replay
- Camera-based Vision-BSM observer, model, configuration, runtime dependencies, and alerts. Factory blind-spot support and road-edge lane-change checks remain.

## Diagnostics policy

- Diagnostics use the existing rotated vehicle logging system and never create an unbounded standalone log.
- Optional diagnostics are controlled by `RivianPilotFeatureLogging` and default to off.
- Missing or malformed inputs are omitted or marked unavailable.
- Diagnostic extraction, serialization, and write failures must never alter vehicle control.
- Location is recorded only by features with an explicit location-recording control.
