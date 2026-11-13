#!/usr/bin/env bash
# Read-only collection via the Mac's existing SSH key. No remote installation.
set -euo pipefail

rp_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
rp_host=${RP_COMMA_HOST:-comma@192.168.1.64}
rp_key=${RP_COMMA_KEY:-$HOME/.ssh/id_ed25519_comma4}
rp_output=""
rp_args=()
while (($#)); do
  case "$1" in
    --output)
      [[ $# -ge 2 ]] || { echo 'Missing --output path' >&2; exit 1; }
      rp_output=$2
      shift 2
      ;;
    *) rp_args+=("$1"); shift ;;
  esac
done
if ((${#rp_args[@]} == 0)); then
  echo "Usage: $0 list | snapshot --output FILE.json | collect --route ROUTE [--segments 12:16] [--video] --output FILE.tar" >&2
  exit 1
fi
case "${rp_args[0]}" in
  list) ;;
  snapshot|collect) [[ -n "$rp_output" ]] || { echo '--output is required' >&2; exit 1; } ;;
  *) echo 'Use list, snapshot or collect.' >&2; exit 1 ;;
esac
# %q quotes each argument for the remote bash login shell; no eval of user text locally.
printf -v rp_command '%q ' /usr/local/venv/bin/python - "${rp_args[@]}"
rp_ssh=(ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3
        -o IdentitiesOnly=yes -i "$rp_key" "$rp_host" "$rp_command")
if [[ -z "$rp_output" ]]; then
  "${rp_ssh[@]}" < "$rp_root/tools/rivianpilot/collect.py"
else
  [[ ! -e "$rp_output" ]] || { echo "Output already exists: $rp_output" >&2; exit 1; }
  rp_partial=$(mktemp "${rp_output}.partial.XXXXXX")
  trap 'rm -f -- "$rp_partial"' EXIT
  "${rp_ssh[@]}" < "$rp_root/tools/rivianpilot/collect.py" > "$rp_partial"
  # Hard-link publication is atomic and refuses an existing destination.
  ln "$rp_partial" "$rp_output"
  echo "Saved: $rp_output"
fi
