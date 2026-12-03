"""Display selection only: never changes an offset request or a safety alert."""
from enum import IntEnum


class OffsetDisplayMode(IntEnum):
  off = 0
  manual = 1
  manual_and_curves = 2
  all = 3


def offset_display_mode(params) -> OffsetDisplayMode:
  try:
    saved = params.get("RivianPilotOffsetDisplayMode")
    if saved is not None:
      return OffsetDisplayMode(int(saved))
  except (KeyError, TypeError, ValueError, OverflowError):
    pass
  # Read-only compatibility until manager performs the one-time migration.
  try:
    master = params.get("RivianPilotActiveOffsetDisplay", return_default=True)
    automatic = params.get("RivianPilotAutoOffsetDisplay", return_default=True)
    return OffsetDisplayMode.off if not master else OffsetDisplayMode.all if automatic else OffsetDisplayMode.manual
  except (KeyError, TypeError, ValueError):
    # Older tests/configurations may only provide the master toggle.
    try:
      return OffsetDisplayMode.all if params.get_bool("RivianPilotActiveOffsetDisplay") else OffsetDisplayMode.off
    except (KeyError, TypeError, ValueError):
      return OffsetDisplayMode.all
