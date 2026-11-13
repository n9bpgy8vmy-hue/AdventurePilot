# RivianPilot 2026.007.045 candidate: drive evidence and Sunnylink metadata

Based on `.044` source `347942c47ae8f7faa80fc354b79563f341cbad15`.
This candidate adds offline diagnostics and two Sunnylink fixes. It does not change
steering, lane position, lane changes, MADS, BSM, torque limits, or driver monitoring.
Steering changes remain deferred until recorded drives can be analyzed. Local tests
do not establish on-device or on-road behavior; this candidate has not been deployed.

## Changes

- Read-only SSH collector that works with the installed `.044`: list routes, capture
  selected settings, and download selected route segments with SHA-256 checksums.
- Offline report with displayed warning episodes, 10 Hz steering samples, requested
  versus applied command, saturation samples, self-tune/delay estimates, and existing
  lane-position diagnostic records when present.
- Settings comparison preserves the distinction between saved, unset, unreadable,
  and absent-from-schema values. It does not restore or apply settings.
- Sunnylink [#2082](https://github.com/sunnypilot/sunnypilot/pull/2082): expose the
  vehicle-derived capability field list in metadata. Adapted from commit
  `52600eccbf234f206a65e236addcaf7c94f3b7de` to this branch's existing `enable_bsm`
  schema; unsupported newer fields are omitted. This gives compatible Sunnylink
  clients metadata to distinguish vehicle capabilities from general capabilities.
- Sunnylink [#2085](https://github.com/sunnypilot/sunnypilot/pull/2085): hide the
  unsupported Steering Arc setting on Comma4 (`mici`). From commit
  `a86979d2b2b176413a7f3e5cccf8c807596a7def`.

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
