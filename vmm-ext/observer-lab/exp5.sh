#!/usr/bin/env bash
# Standalone Experiment 5. For shared controls, use run.sh with a combined selection.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
mode=quick
case "${1:-}" in
  quick|full) mode=$1; shift ;;
esac
for arg in "$@"; do
  case "$arg" in
    --experiments|--experiments=*) echo "For multiple experiments use run.sh." >&2; exit 2 ;;
  esac
done
exec bash "$here/run.sh" "$mode" --experiments 5 "$@"
