#!/usr/bin/env bash
# run_rounds.sh: rerun the paper's micro-benchmarks (uprobe, syscall, mpk) in rounds,
# pinned to P-cores, alternating the order of the compared configs between rounds.
#
# usage (as root, from anywhere):
#   sudo ROUNDS=6 ./vmm-ext/baseline/run_rounds.sh
#
# Env:
#   ROUNDS=6            number of rounds, each runs the three benchmarks once
#   CPUS=2,4            CPUs the benchmarks are pinned to (two P-cores on different physical cores)
#   PIN_CORES="2 3 4 5" the pinned CPUs plus their hyperthread siblings
#   SET_GOVERNOR=1      1: set PIN_CORES to performance and restore powersave at the end
#                       0: leave CPU frequency settings alone (run_batch.sh sets them itself)
#   ALTERNATE=1         1: odd rounds normal order, even rounds BENCH_ORDER=reverse
#   OUT=<repo>/results/baseline/<timestamp>
# Needs: build/ and build-mpk/ (same cmake options, build-mpk adds -DBPFTIME_ENABLE_MPK=1),
#        make -C benchmark test, make -C benchmark/uprobe, make -C benchmark/syscall
set -euo pipefail
if [ "$(id -u)" != 0 ]
then
  echo "run as root (sudo)" >&2
  exit 1
fi
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO"
ROUNDS=${ROUNDS:-6}
CPUS=${CPUS:-2,4}
PIN_CORES=${PIN_CORES:-"2 3 4 5"}
SET_GOVERNOR=${SET_GOVERNOR:-1}
ALTERNATE=${ALTERNATE:-1}
OUT=${OUT:-"$REPO/results/baseline/$(date +%Y%m%d-%H%M%S)"}
FIRST=${CPUS%%,*}
mkdir -p "$OUT"

cleanup() {
  if [ "$SET_GOVERNOR" = 1 ]
  then
    for c in $PIN_CORES
    do
      echo powersave > /sys/devices/system/cpu/cpu$c/cpufreq/scaling_governor
    done
  fi
  chown -R "${SUDO_USER:-root}" "$OUT"
}
trap cleanup EXIT
if [ "$SET_GOVERNOR" = 1 ]
then
  for c in $PIN_CORES
  do
    echo performance > /sys/devices/system/cpu/cpu$c/cpufreq/scaling_governor
  done
fi

git -c safe.directory="$REPO" rev-parse HEAD > "$OUT/commit.txt"
git -c safe.directory="$REPO" status --short --untracked-files=no > "$OUT/git-status.txt"
{
  uname -r
  grep -m1 'model name' /proc/cpuinfo
  echo "pinned cpus: $CPUS"
  echo "governor: $(cat /sys/devices/system/cpu/cpu$FIRST/cpufreq/scaling_governor)"
  echo "no_turbo: $(cat /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null || echo n/a)"
  echo "alternate order: $ALTERNATE"
  grep -E '^(CMAKE_BUILD_TYPE|BPFTIME_LLVM_JIT|BPFTIME_UBPF_JIT|BPFTIME_ENABLE_LTO|ENABLE_PROBE_READ_CHECK|ENABLE_PROBE_WRITE_CHECK|CMAKE_CXX_COMPILER):' build/CMakeCache.txt || true
  uptime
} > "$OUT/env.txt"

# A lock file or shm segment that another user left behind makes the agent give up
# silently (fs.protected_regular), so remove them before each benchmark.
clean_bpftime() {
  rm -f /tmp/bpftime-shm-*.lock /dev/shm/bpftime*
}

for r in $(seq 1 "$ROUNDS")
do
  RD="$OUT/round$r"
  mkdir -p "$RD"
  if [ "$ALTERNATE" = 1 ] && [ $((r % 2)) -eq 0 ]
  then
    export BENCH_ORDER=reverse
  else
    export BENCH_ORDER=normal
  fi
  echo "=== round $r / $ROUNDS ($BENCH_ORDER)"
  echo "$BENCH_ORDER" > "$RD/order.txt"
  uptime > "$RD/load-start.txt"
  clean_bpftime
  taskset -c "$CPUS" python3 benchmark/uprobe/benchmark.py --iter 2
  cp benchmark/uprobe/benchmark-output.json "$RD/uprobe.json"
  clean_bpftime
  taskset -c "$CPUS" python3 benchmark/syscall/benchmark.py
  mv benchmark/syscall/syscall_benchmark_results_*.json "$RD/"
  clean_bpftime
  taskset -c "$CPUS" python3 benchmark/mpk/benchmark.py --iter 2
  cp benchmark/mpk/benchmark-output.json "$RD/mpk.json"
  uptime > "$RD/load-end.txt"
done
python3 "$REPO/vmm-ext/baseline/summarize_results.py" "$OUT" > "$OUT/summary.md"
echo "done: $OUT"
