# Vision BSM review — December 2, 2026

## Startup errors

The user reports communication/process errors and several flashing alerts when enabling the observer. Retained .040/.041 device logs show repeated `commIssue` records and a six-second selfdrived initialization timeout, with invalid calibration, driver monitoring, planning, localization, and torque/delay messages. Available BSM status records show zero processed frames. This does not establish that slow frame inference caused the startup failure, nor conclusively establish the root cause.

Confirmed integration problem: `PythonProcess.prepare()` imports the BSM module in manager. That import sets numerical-library thread environment variables and prepends a private OpenCV/NumPy directory to `sys.path`. These changes therefore affect manager and can be inherited by unrelated children, even when the observer is disabled. Pre-importing native libraries also couples their initialized state to forked processes.

Prepared correction: start BSM through `NativeProcess`, executing the manager's Python interpreter with `-m openpilot.sunnypilot.rivianpilot.vision_bsmd`. The fresh interpreter confines BSM's private imports and environment changes to its own process. Preserve the existing enable gate, CPU affinity, resource guards and observer-only outputs. Bind the daemon log name inside its entry point. This removes a real isolation defect; it is not yet a demonstrated resolution of the reported device errors.

## Parked device checks

Device connected through ADB, offroad, running .045 with BSM disabled. No camera stream was started, no settings were changed, and no production files were replaced. Tests used a separate low-priority process restricted to cores 0–3, single-threaded OpenCV, and a 25-second timeout.

- Bundled model loads successfully with the installed OpenCV DNN CPU backend.
- Synthetic warmup took approximately 505–512 ms.
- Six synthetic full crop/preprocess/inference samples took 439.9, 407.2, 391.3, 386.0, 387.6, and 383.3 ms.
- Model output shape was `(1, 299, 6)`, consistent with the current detections decoder.
- Current latency guard trips after three samples at or above 250 ms, or one at or above 500 ms. These measured samples would trip the guard after three calls. Warmup uses a separate path and is not itself counted by that guard.

These are synthetic parked measurements, not onroad performance or detection-accuracy validation. Do not simply raise the guard thresholds to make the observer stay running.

## Other gaps

1. Left/right results are written to shared-memory Params but have no display or lane-change consumer. The current visible event is a readiness message, not an adjacent-vehicle warning.
2. At the current 1 Hz baseline/2 Hz followup cadence, `dt / smooth_seconds` saturates at one with the default 0.2-second setting. A single positive sample can activate detection; the smoothing does not supply multi-frame confirmation.
3. Readiness reflects model/configuration/stack health, not proof that a fresh camera frame has been received and processed. The current “Ready to drive” wording overstates what was checked.
4. Default window polygons are bundled; alignment with the current Rivian mounting/view and left/right mapping still needs visual validation. No live cabin images were captured in this review.
5. No verified .045 enabled-observer driving sample was found in the retained BSM event records. Full onroad safety and resource validation remain outstanding.

## Libraries, models, and next steps

No evidence currently requires a library upgrade or retraining to fix startup. Keep the known working runtime while validating process isolation. Then profile a lighter model/optimized compatible runtime offroad before increasing workload. Validate fresh-frame handling, window regions, multi-frame confirmation and explicit unavailable states before adding secondary warning UI. Do not connect unvalidated vision detections to steering decisions.

Upstream StarPilot documentation describes V-ASM as secondary visual warnings, requiring configured window regions, not confirmation that a lane is clear: https://wiki.firestar.link/exclusive/cameras-and-monitoring/

The model author's repository describes limited vehicle training diversity: https://github.com/prabhaavp/vasm-op . This is a reason to evaluate labeled Rivian footage before claiming reliable detection, not proof that retraining is already necessary. The original and relocated StarPilot GitHub API endpoints returned 404 during this review, so no newer implementation patch was verified or imported.

## Verification

24 focused host tests passed: model loading, preprocessing buffers, resource guards, manager gating, and the new no-preimport execution boundary. Lint and whitespace checks passed. Native startup with this source change, controlled BSM-enabled testing and road validation are pending. BSM remains disabled on the device.
