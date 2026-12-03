# RivianPilot 2026.007.048

Combined transition and interface release for the Rivian R1 / comma4.

- Remove the extra zero-offset wait before native lane-change initiation. Correct native schema enum handling. Carry only a recently approved same-side amount during crossing; blend toward the destination preference when its geometry confirms clearance. Cancel manual nudges when the native maneuver starts.
- Hold existing offsets briefly through low-confidence detections without allowing growth; retain stale-data, fork and boundary restrictions. Improve predictive curve entry within existing curve rate limits. Ordinary optional speed-based smoothing does not add a second delay to maneuver/curve handling.
- Preserve a manual nudge at stops while lateral assistance stays active.
- Remove camera-based BSM code, model, private runtime, configuration and alerts. Factory BSM support and native lane-change checks remain.
- Shorten offset messages and move the large DEFAULT/LEFT/RIGHT selector to the bottom right.

Source validation: 901 tests passed, one optional JSON Schema test skipped because its dependency was absent; ten settings validation checks passed. Open-loop replay covered 38 complete segments and 20,824 controller updates. See `transition-validation-2026-12-03.md` for limitations and examples. Native release build and installation checks are recorded separately in the device build directory.

Driving settings and the selected model are retained. This release contains the standard committed driver-monitoring policy; local modifications are backed up before installation. The prior installation and parameters are retained for rollback.

No side-collision detector is added. Recorded-input replay cannot establish physical curb clearance or new closed-loop driving comfort.
