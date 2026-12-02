# RivianPilot 2026.007.045 candidate: model-relative position and deliberate turn handoff

Based on `.044` source `347942c47ae8f7faa80fc354b79563f341cbad15` and
`.045` diagnostics/metadata commit `1fcd26ab0`. Prepared December 2, 2026.
Source candidate only: not compiled for Comma4 or installed during this work.

## Driving changes

| Feature | Behavior in this candidate |
| --- | --- |
| Position modes | Default follows the model path; Left and Right request a fixed configured distance relative to it. Legacy Center maps to Default. |
| Manual nudge | First press/release uses the selected starting distance (new default 5 inches). Each separate same-direction gesture adds 1 inch, up to the selected maximum, at most 10 inches. Sustained pressure does not repeat. |
| Nudge cancellation | Opposite gesture cancels back to the selected mode; a subsequent gesture can start the opposite nudge. Blinker use, lane changes, disengagement, feature disable, or mode changes clear it. There is no timer. |
| Curves | Configured curve offset temporarily replaces preference or held nudge. It does not add to either. The saved nudge returns smoothly after the curve. |
| Speed | Fixed requested distance; speed changes transition rate, not position target. Curve selection is held below 5 mph to avoid a stop-induced transition. Clearance and driver overrides still apply. |
| Geometry | Current near-body and planned-path clearance constrain the request. Signed margin deficits reduce an existing offset; direction reversals cannot enlarge the opposite-side budget. Unknown geometry blocks a held nudge without forgetting it. |
| Turn pause | Requires enabled feature, active assistance, Drive, one blinker, speed at/below the selected pause threshold, and deliberate driver steering. A blinker alone does not trigger this feature. Started/finishing lane changes retain their existing handoff. |
| Turn resume | Requires signal off, minimum resume speed, settled steering/yaw, and fresh plausible lane geometry continuously through confirmation and countdown. A single good high-speed frame no longer authorizes later stale/invalid frames. Resume speed may exceed pause speed. Zero countdown remains available. |

Distances are bounded camera-transform requests, not guaranteed physical displacements.
Default does not independently correct the model's right/left path preference.
The model's own path may still vary with speed or road geometry. This work removes
our extra geometric-center feedback loop; it does not guarantee elimination of sway.

The existing opt-in poorly-marked-road **curve** fallback remains capped at 3 inches.
It does not authorize manual nudges with missing lane geometry. The separate opt-in
curb-only turn recovery remains available below the turn threshold; keep it off for
strict painted-lane confirmation. Keep the separate **Low-Speed Blinker Pause** off
if blinker-only steering pauses are unwanted. Driver monitoring, brake behavior,
steering torque limits and takeover alerts retain their existing controls.

## Lane-change interaction

The imported sunnypilot lane-change logic is unchanged. Road-edge detection blocks
**automatic initiation** when an edge is detected; deliberate steering nudge can
override the edge-only block. Available factory blind-spot status still blocks even
with nudge, but this vehicle's cable does not supply it. The guard is not a general
obstacle detector, solid-line detector, or guaranteed abort after crossing begins.

Post-turn recovery waits for signal release and does not create a lane-change
request. Tests exercise a blocked request, low-speed manual turn, recovery, then a
new blocked request, in both directions. They also preserve the explicit upstream
nudge override. No stricter custom lane-change rule was introduced.

## Settings and upgrade

- Screen and Sunnylink expose **Left / Default / Right**. Stored Left=2 and Right=3
  retain their meanings. Stored Center=1 migrates once to Default=0.
- Remove geometric-center, city/highway correction, nudge hold-time and countdown
  controls from Sunnylink. Legacy parameter registrations remain for rollback.
- Add **Maximum Nudge Distance**. Starting distance is clamped to this maximum;
  existing saved starting distances are retained.
- Show held nudge status instead of an expiry countdown. Curve status reports a
  saved nudge when appropriate. Boundary and confidence limitations remain visible.
- No device parameter changes or feature activation were performed.

## Diagnostics and upstream changes already included

- Read-only SSH collector compatible with installed `.044`; selected settings,
  route segments and SHA-256 transfer checks.
- Offline warning/steering/saturation evidence, self-tune and learned-delay records.
  Held/suspended nudge and geometry fields are retained in the `.045` CSV output.
- Sunnylink [#2082](https://github.com/sunnypilot/sunnypilot/pull/2082): capability
  field metadata, adapted from `52600eccbf234f206a65e236addcaf7c94f3b7de` to the
  existing schema.
- Sunnylink [#2085](https://github.com/sunnypilot/sunnypilot/pull/2085): hide unsupported
  Steering Arc on Comma4, from `a86979d2b2b176413a7f3e5cccf8c807596a7def`.

## Upstream review since the previous import

Reviewed December 2, 2026; the following changes are **not included** in this candidate.

| Upstream change | Relevance and decision |
| --- | --- |
| [#2127: invalid camera-offset guard](https://github.com/sunnypilot/sunnypilot/pull/2127) | Useful defensive follow-up. Current saved 0.02 m is valid. Adapt separately to our dynamic-offset helper; it is not evidence for recalibration or a bias fix. |
| [#2126: wait for both vehicle parameter payloads](https://github.com/sunnypilot/sunnypilot/pull/2126) | Small startup robustness candidate for separate import and native checks. |
| [#2031: MADS held-brake pause](https://github.com/sunnypilot/sunnypilot/pull/2031) | Applies to brake Pause mode; current Remain Active configuration does not use it. |
| [#2091: low-speed action curvature](https://github.com/sunnypilot/sunnypilot/pull/2091) | Changes the newer action-output calculation. Our current plan-based model path does not contain that affected branch; not a direct backport. |
| [#2013](https://github.com/sunnypilot/sunnypilot/pull/2013), [#2014](https://github.com/sunnypilot/sunnypilot/pull/2014): model downloads | Recovery/retry improvements with wider downloader/UI dependencies. Defer from this driving-behavior candidate. |

No verified fix for the observed high-speed torque saturation was identified in
this reviewed set. Do not increase safety torque limits or suppress warnings.

## Candidate validation

Host checks passed: **321 tests** (160 Rivian features/migration, 22 MADS, 14 selector,
78 road-edge/lane-change, 47 offline diagnostics/settings compiler), all 10 Sunnylink
schema checks, generated-settings consistency, Ruff for changed Python files, and
`git diff --check`. Native Params was substituted only in the host harness; tests
use their own parameter fixtures. Selector tests use `SCALE=1` without a graphics
window and do not validate rendering on the device.

A recorded-input check processed three 60-second rlog segments, including both
previous torque-warning segments: 3,600 model messages and 2,011 position-controller
calls with fresh recorded vehicle/control inputs. No exceptions or offsets above
the 10-inch request limit occurred. Real model path origin roundoff (~1e-11 m) led
to an explicit numerical-tolerance regression test. Of 3,223 probability-qualified
frames, 3,027 also met the added geometric confirmation criteria.

This is **not closed-loop replay**: recorded inputs describe the old controller,
not how the vehicle/model would respond to the candidate. It does not establish
improved tracking, physical offset accuracy, safe automatic resume, or road safety.

Before installation: native Comma4 compilation, active-feature tests, packaging
verification, and offroad UI/parameter/startup checks are required. Preserve the
current installation and settings for rollback. Initial driving validation must
check nudge start/increment/cancel, curve handoffs, stopping behavior and deliberate
turn pause/resume under direct driver supervision before relying on the changes.

## Collect from the Mac, without updating the device

Run from this source checkout. The wrapper uses the existing SSH key
`~/.ssh/id_ed25519_comma4` and `comma@192.168.1.64`. Override with `RP_COMMA_KEY`
and `RP_COMMA_HOST` if needed. It streams a standard-library Python script over
SSH; it installs nothing remotely, writes no params, and stops no processes.

List completed routes and take a settings snapshot:

```bash
cd /Users/anjanpatel/Documents/Codex/2026-10-25/new-chat-2/RivianPilot-diagnostics-045
bash scripts/collect_rivianpilot_logs.sh list
bash scripts/collect_rivianpilot_logs.sh snapshot --output "$HOME/Desktop/rivian-settings-before.json"
```

Replace `ROUTE_FROM_LIST` with the returned route ID. Choose a range containing
the warning and surrounding driving, or omit `--segments` for the whole route.
The example range is inclusive. Collect after recording has finished; locked,
missing, empty, or changing files cause collection to fail.

```bash
cd /Users/anjanpatel/Documents/Codex/2026-10-25/new-chat-2/RivianPilot-diagnostics-045
bash scripts/collect_rivianpilot_logs.sh collect \
  --route 'ROUTE_FROM_LIST' --segments 12:16 \
  --output "$HOME/Desktop/rivian-drive.tar"
```

Full `rlog` files are required by default. `--allow-qlog` explicitly permits
reduced logs and marks the report limited. `--video` includes available forward
road video, never driver-camera video. Video is packaged for later review; the
analyzer does not infer road geometry or vehicles from it. Existing output files
are never overwritten; interrupted downloads are removed rather than published.

Logs may contain locations, device identifiers, and other private driving data.
The settings snapshot is filtered, but raw logs are not anonymized. Nothing is
automatically uploaded. Retain the original bundle for detailed review and share
only deliberately. No device logs are deleted.

## Analyze and compare locally

Use Python 3.12 with `pycapnp==2.1.0` and `zstandard` available (the project's
existing Python environment includes these). No running openpilot services or
native Params extension are needed. If a separate environment is needed:

```bash
python3.12 -m venv .venv-diagnostics
.venv-diagnostics/bin/python -m pip install 'pycapnp==2.1.0' zstandard
.venv-diagnostics/bin/python tools/rivianpilot/analyze.py \
  "$HOME/Desktop/rivian-drive.tar" --output "$HOME/Desktop/rivian-drive-report"
```

The output directory must be new. Read `report.md` first; `report.json` includes
coverage and provenance, and CSV files provide the timestamped evidence. Times
are device-boot monotonic seconds, not wall-clock timestamps. The source schema
commit and log-schema hash are recorded; recorded build metadata is retained
when `initData` is available. A collection-time settings snapshot is **not**
evidence of settings during an older drive.

After a deliberate settings change, take another snapshot and compare:

```bash
bash scripts/collect_rivianpilot_logs.sh snapshot --output "$HOME/Desktop/rivian-settings-after.json"
python3 tools/rivianpilot/collect.py compare \
  "$HOME/Desktop/rivian-settings-before.json" \
  "$HOME/Desktop/rivian-settings-after.json"
```

Exit codes: `0` means processing completed (coverage can still be limited), `2`
means a partial report due to unreadable/truncated logs, and `1` means a fatal
input/dependency/output error. Bundle checksums detect transfer damage, not
authenticity. Archive members are verified and read without extracting paths.

## Interpretation limits

- Missing or invalid streams and segment gaps are reported, not interpreted as
  absence of warnings. Joins use only preceding vehicle/control data no older
  than 0.5 seconds. Saturation percentages count samples, not time or failures.
- Driver steering and inactive controller samples are excluded from the main
  saturation statistics. Applied torque is a reported command, not physical force.
- Learning eligibility is not proof that learned values were actually applied;
  controller selection and overrides still need review.
- Lane-position records require existing feature logging. The collector does not
  enable it. An offset range across separate stops is not evidence of ping-pong;
  preferences and road geometry may differ. Keep full rlogs for detailed analysis.
- Reports make no automatic tuning recommendations and do not certify a drive as
  safe. No attempt is made to raise torque limits or suppress takeover warnings.

## Validation

The standalone suite covers real Cap'n Proto serialization, zstd/bzip2 decoding,
truncation, archive integrity, stale/invalid samples, warning grouping, settings
states, metadata RPC output, Comma4 setting visibility, and SSH download failure.
The build workflow runs it from the source checkout before packaging.

```bash
PYTHONPATH="$PWD" python -m pytest -q -o addopts='' \
  --confcutdir=tools/rivianpilot/tests tools/rivianpilot/tests
python sunnypilot/sunnylink/tools/compile_settings_ui.py --check
bash -n scripts/collect_rivianpilot_logs.sh
```

Full native build and the existing driving-feature regression suite remain
required before deploying a future `.045` release.
