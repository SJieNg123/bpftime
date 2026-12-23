#!/usr/bin/env bash
# Run from any cwd, including a path with spaces. No global cleanup.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export PYTHONDONTWRITEBYTECODE=1
case "${1:-}" in
  test) exec python3 -B "$here/test_lab.py" ;;
  audit-a1) shift; exec python3 -B "$here/audit_a1.py" "$@" ;;
  analyze) shift; exec python3 -B "$here/analyze.py" "$@" ;;
  build) exec bash "$here/build.sh" ;;
  fixture|quick|full)
    for arg in "$@"; do
      case "$arg" in --plan|-h|--help) exec python3 -B "$here/lab.py" "$@" ;; esac
    done
    bash "$here/build.sh"
    if (( EUID == 0 )); then exec python3 -B "$here/lab.py" "$@"; fi
    exec sudo -- /usr/bin/python3 -B "$here/lab.py" "$@" ;;
  *) exec python3 -B "$here/lab.py" "$@" ;;
esac
