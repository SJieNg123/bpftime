#!/usr/bin/env bash
# run_batch.sh: run the baseline micro-benchmarks, A (observe) and B (control) as one
# batch on one build, and keep everything under ~/batch/<timestamp>-<mode>/.
#
# usage (as your own user, not root, inside tmux):
#   ./vmm-ext/run_batch.sh quick    # smoke batch, about 30 minutes
#   ./vmm-ext/run_batch.sh full     # formal batch, about 21 hours
#
# Order: baseline, A, B, baseline again. The two baseline runs bracket the batch so
# drift.py can show whether the machine stayed the same. A block that fails is
# recorded in blocks.tsv and the batch goes on with the next block.
#
# Env:
#   NO_TURBO=1            1: turbo off for the whole batch, 0: leave turbo as it is
#   BASE_ROUNDS           baseline rounds per run (quick 1, full 6)
#   BASE_CPUS=2,4  BASE_PIN_CORES="2 3 4 5"   CPUs for the baseline (P-cores)
#   B_PIN=2-5             CPUs for B's QEMU threads (taskset)
#   A_MATRIX              A's matrix yaml (quick: configs/matrix_quick.yaml, full: configs/matrix.yaml)
#   SKIP="a_matrix c2"    block names to skip, e.g. to rerun only the failed ones
#   BATCH=<dir>           write into an existing batch directory (A's matrix resumes there)
set -uo pipefail

MODE=${1:-}
if [ "$MODE" != quick ] && [ "$MODE" != full ]
then
  echo "usage: $0 quick|full" >&2
  exit 2
fi
if [ "$(id -u)" = 0 ]
then
  echo "run as your own user: the script calls sudo where it is needed" >&2
  exit 2
fi

REPO="$(cd "$(dirname "$0")/.." && pwd)"
CTRL="$REPO/vmm-ext/control"
OBS="$REPO/vmm-ext/observe"
NO_TURBO=${NO_TURBO:-1}
BASE_CPUS=${BASE_CPUS:-2,4}
BASE_PIN_CORES=${BASE_PIN_CORES:-"2 3 4 5"}
B_PIN=${B_PIN:-2-5}
SKIP=${SKIP:-}
if [ "$MODE" = quick ]
then
  BASE_ROUNDS=${BASE_ROUNDS:-1}
  A_MATRIX=${A_MATRIX:-configs/matrix_quick.yaml}
else
  BASE_ROUNDS=${BASE_ROUNDS:-6}
  A_MATRIX=${A_MATRIX:-configs/matrix.yaml}
fi
BATCH=${BATCH:-$HOME/batch/$(date +%Y%m%d-%H%M%S)-$MODE}
mkdir -p "$BATCH/logs" "$BATCH/b"
exec > >(tee -a "$BATCH/batch.log") 2>&1
echo "batch $MODE in $BATCH"

# ---------- preflight ----------
fail=0
need() {
  if [ ! -e "$1" ]
  then
    echo "missing: $1 ($2)"
    fail=1
  fi
}
need "$HOME/.bpftime/bpftime" "install bpftime with the batch build"
need "$REPO/build/CMakeCache.txt" "cmake -Bbuild"
need "$REPO/build-mpk/CMakeCache.txt" "cmake -Bbuild-mpk ... -DBPFTIME_ENABLE_MPK=1"
need "$REPO/benchmark/test" "make -C benchmark test"
need "$OBS/a1_trace" "make -C vmm-ext/observe"
need "$HOME/src/qemu/build/qemu-system-x86_64" "vmm-ext/common/build_qemu.sh"
need "$HOME/vmm-images/guest.qcow2" "vmm-ext/common/make_guest_image.sh"
need "$HOME/vmm-images/control/base.img" "vmm-ext/control/vm/prepare_guest.sh vm1 vm2 vm3 vm4"
if [ ! -r /dev/kvm ] || [ ! -w /dev/kvm ]
then
  echo "this session cannot open /dev/kvm: B starts QEMU as $(id -un). If 'getent group kvm' lists you,"
  echo "log out and in again (tmux kill-server first), else: sudo usermod -aG kvm $(id -un)"
  fail=1
fi
# A failed first boot leaves an empty overlay (a few hundred KB) and may leave an old
# firstboot.log behind, so look at both. A booted image with fio installed is far larger.
guest_ok=1
if [ -e "$HOME/vmm-images/guest.qcow2" ]
then
  if [ "$(stat -c %s "$HOME/vmm-images/guest.qcow2")" -lt 50000000 ]
  then
    guest_ok=0
  fi
  if ! grep -q "cloud-init.*finished" "$HOME/vmm-images/firstboot.log" 2>/dev/null
  then
    guest_ok=0
  fi
fi
if [ "$guest_ok" = 0 ]
then
  echo "A's guest image never finished its first boot: rm ~/vmm-images/guest.qcow2 ~/vmm-images/firstboot.log,"
  echo "then rerun vmm-ext/common/make_guest_image.sh"
  fail=1
fi
keys='^(CMAKE_BUILD_TYPE|BPFTIME_LLVM_JIT|BPFTIME_UBPF_JIT|BPFTIME_ENABLE_LTO|ENABLE_PROBE_READ_CHECK|ENABLE_PROBE_WRITE_CHECK|CMAKE_C_COMPILER|CMAKE_CXX_COMPILER|LLVM_DIR):'
if [ -e "$REPO/build/CMakeCache.txt" ] && [ -e "$REPO/build-mpk/CMakeCache.txt" ]
then
  if ! diff <(grep -E "$keys" "$REPO/build/CMakeCache.txt") <(grep -E "$keys" "$REPO/build-mpk/CMakeCache.txt") >/dev/null
  then
    echo "build/ and build-mpk/ use different cmake options:"
    diff <(grep -E "$keys" "$REPO/build/CMakeCache.txt") <(grep -E "$keys" "$REPO/build-mpk/CMakeCache.txt")
    fail=1
  fi
  if ! grep -q '^BPFTIME_ENABLE_MPK:BOOL=\(ON\|1\)' "$REPO/build-mpk/CMakeCache.txt"
  then
    echo "build-mpk/ is not built with BPFTIME_ENABLE_MPK"
    fail=1
  fi
fi
if [ -n "$(git -C "$REPO" status --porcelain --untracked-files=no)" ]
then
  echo "the repo has uncommitted changes to tracked files: the batch must run on a commit"
  git -C "$REPO" status --short --untracked-files=no
  fail=1
fi
for pidfile in "$HOME/vmm-images/qemu.pid" "$HOME"/vmm-images/control/*.pid
do
  if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null
  then
    echo "a VM from an earlier run is still running ($pidfile)"
    fail=1
  fi
done
if [ "$fail" = 1 ]
then
  echo "preflight failed, nothing was run"
  exit 1
fi

sudo -v || exit 1
(
  while true
  do
    sudo -n true
    sleep 50
  done
) 2>/dev/null &
KEEPALIVE=$!

# ---------- environment record ----------
{
  if [ -s "$BATCH/env.txt" ]
  then
    echo
    echo "=== resumed"
  fi
  echo "mode: $MODE"
  echo "start: $(date '+%F %T')"
  echo "repo commit: $(git -C "$REPO" rev-parse HEAD) ($(git -C "$REPO" describe --tags --always))"
  echo "qemu: $("$HOME/src/qemu/build/qemu-system-x86_64" --version | head -1), commit $(git -C "$HOME/src/qemu" rev-parse HEAD 2>/dev/null)"
  echo "kernel: $(uname -r)"
  lscpu | grep -E 'Model name|^CPU\(s\)'
  echo "bpftrace: $(bpftrace --version 2>/dev/null)"
  echo "fio: $(fio --version 2>/dev/null)"
  echo "--- build/ options"
  grep -E "$keys" "$REPO/build/CMakeCache.txt"
  echo "--- build-mpk/ adds"
  grep -E '^BPFTIME_ENABLE_MPK:' "$REPO/build-mpk/CMakeCache.txt"
  echo "--- before the batch"
  echo "governors: $(cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor | sort | uniq -c | xargs)"
  echo "no_turbo: $(cat /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null || echo n/a)"
  uptime
  who
} >> "$BATCH/env.txt"

# ---------- CPU settings for the whole batch, restored at exit ----------
CPUFREQ=/sys/devices/system/cpu
# On a resumed batch keep the settings saved by the first run: they are the machine's own.
if [ ! -s "$BATCH/cpu_saved.txt" ]
then
  for g in "$CPUFREQ"/cpu[0-9]*/cpufreq/scaling_governor
  do
    echo "$g $(cat "$g")"
  done > "$BATCH/cpu_saved.txt"
  cat "$CPUFREQ/intel_pstate/no_turbo" 2>/dev/null > "$BATCH/turbo_saved.txt"
fi
TURBO_SAVED=$(cat "$BATCH/turbo_saved.txt" 2>/dev/null)

CHILD=
restore() {
  if [ -n "$CHILD" ]
  then
    echo "=== stopping the running block"
    kill -TERM -- "-$CHILD" 2>/dev/null
    wait "$CHILD" 2>/dev/null
  fi
  echo "=== restoring CPU settings and cleaning up"
  while read -r path gov
  do
    echo "$gov" | sudo tee "$path" >/dev/null
  done < "$BATCH/cpu_saved.txt"
  if [ -n "$TURBO_SAVED" ]
  then
    echo "$TURBO_SAVED" | sudo tee "$CPUFREQ/intel_pstate/no_turbo" >/dev/null
  fi
  stray_attach
  sudo "$REPO/vmm-ext/common/stop_vm.sh" >/dev/null 2>&1
  for i in 1 2 3 4
  do
    NAME=vm$i bash "$CTRL/vm/stop_vm.sh" >/dev/null 2>&1
  done
  sudo chown -R "$(id -un)" "$BATCH"
  kill "$KEEPALIVE" 2>/dev/null
  echo "end: $(date '+%F %T')" >> "$BATCH/env.txt"
}
trap restore EXIT
trap 'exit 130' INT TERM

echo performance | sudo tee "$CPUFREQ"/cpu[0-9]*/cpufreq/scaling_governor >/dev/null
if [ "$NO_TURBO" = 1 ] && [ -n "$TURBO_SAVED" ]
then
  echo 1 | sudo tee "$CPUFREQ/intel_pstate/no_turbo" >/dev/null
fi
{
  echo "--- during the batch"
  echo "governors: $(cat "$CPUFREQ"/cpu*/cpufreq/scaling_governor | sort | uniq -c | xargs)"
  echo "no_turbo: $(cat "$CPUFREQ/intel_pstate/no_turbo" 2>/dev/null || echo n/a)"
} >> "$BATCH/env.txt"

# ---------- blocks ----------
# Job control gives each block its own process group, so an interrupted batch can stop
# the whole block (VM, loaders, fio) and not only the subshell that started it.
set -m
if [ ! -s "$BATCH/blocks.tsv" ]
then
  printf 'block\tstart\tend\trc\n' > "$BATCH/blocks.tsv"
fi
# Per-block limits in minutes, about twice the time each block took in a full batch.
declare -A LIMIT_MIN=(
  [baseline_pre]=40 [baseline_post]=40 [a_matrix]=1200 [a_parse]=10
  [b1exp]=420 [c1]=180 [c1_noiot]=180 [who_stops]=15 [mainstop]=30 [c2]=60 [drift]=5
)
if [ "$MODE" = quick ]
then
  LIMIT_MIN[a_matrix]=60
fi
# sudo starts bpftime attach in a process group of its own, so stopping a block's group
# can leave it behind. Only this user's bpftime install is matched.
stray_attach() {
  sudo pkill -TERM -f -- "$HOME/.bpftime/bpftime -i $HOME/.bpftime attach" 2>/dev/null
}
block() {
  local name=$1
  shift
  if [[ " $SKIP " == *" $name "* ]]
  then
    echo "=== skip $name"
    return
  fi
  local t0
  t0=$(date +%s)
  # bpftime's lock file and shm segment are global. One left by another user (B runs
  # bpftime as you, the baseline and A as root) cannot be opened even by root under
  # fs.protected_regular, and the agent then gives up without a word: no probe fires.
  sudo rm -f /tmp/bpftime-shm-*.lock /dev/shm/bpftime*
  local limit=${LIMIT_MIN[$name]:-60}
  echo "=== [$(date '+%F %T')] start $name (timeout $limit min)"
  ( "$@" ) < /dev/null > "$BATCH/logs/$name.log" 2>&1 &
  CHILD=$!
  # Watchdog: a block that hangs (e.g. bpftime attach waiting on a VM that died) is
  # stopped after its limit so the rest of the batch still runs.
  (
    sleep $((limit * 60))
    echo "=== run_batch: $name passed its $limit min limit, stopping it" >> "$BATCH/logs/$name.log"
    kill -TERM -- "-$CHILD" 2>/dev/null
    sleep 30
    kill -KILL -- "-$CHILD" 2>/dev/null
  ) > /dev/null 2>&1 &
  local dog=$!
  wait "$CHILD"
  local rc=$?
  kill -- "-$dog" 2>/dev/null
  CHILD=
  stray_attach
  printf '%s\t%s\t%s\t%d\n' "$name" "$(date -d "@$t0" '+%F %T')" "$(date '+%F %T')" "$rc" >> "$BATCH/blocks.tsv"
  echo "=== [$(date '+%F %T')] end $name rc=$rc ($(( ($(date +%s) - t0) / 60 )) min)"
}

baseline() {
  sudo env ROUNDS="$BASE_ROUNDS" CPUS="$BASE_CPUS" PIN_CORES="$BASE_PIN_CORES" SET_GOVERNOR=0 \
    OUT="$BATCH/$1" "$REPO/vmm-ext/baseline/run_rounds.sh"
}
a_matrix() {
  cd "$OBS" && sudo ./scripts/run_matrix.py "$A_MATRIX" --out "$BATCH/a_raw"
}
a_parse() {
  sudo chown -R "$(id -un)" "$BATCH/a_raw"
  cd "$OBS" && ./scripts/parse.py "$BATCH/a_raw" --out "$BATCH/a_summary" && ./scripts/plot.py "$BATCH/a_summary"
}
in_ctrl() {
  cd "$CTRL" && "$@"
}

block baseline_pre baseline baseline_pre
block a_matrix a_matrix
block a_parse a_parse
if [ "$MODE" = quick ]
then
  block b_t6 in_ctrl bash t6/run_t6.sh override
  block b_demo in_ctrl bash b1/demo.sh
  block b_accuracy in_ctrl bash b1/accuracy.sh
  block b_t5 in_ctrl bash c1/t5.sh
  block b_t7 in_ctrl env OUT="$BATCH/b/t7" bash t7/t7.sh
else
  block b1exp in_ctrl env ROUNDS=5 PIN="$B_PIN" OUT="$BATCH/b/b1exp" bash b1-exp/run.sh
  block c1 in_ctrl env ROUNDS=20 K=10 PIN="$B_PIN" OUT="$BATCH/b/c1" bash c1/c1.sh
  block c1_noiot in_ctrl env IOTHREADS=0 ROUNDS=20 K=10 PIN="$B_PIN" OUT="$BATCH/b/c1-noiot" bash c1/c1.sh
  block who_stops in_ctrl env VCPUS=4 bash c1/who_stops.sh
  block mainstop in_ctrl env N=30 bash c1/mainstop.sh
  block c2 in_ctrl env ROUNDS=5 PIN=1 OUT="$BATCH/b/c2" bash c2/c2.sh
fi
block baseline_post baseline baseline_post
block drift python3 "$REPO/vmm-ext/baseline/drift.py" "$BATCH/baseline_pre" "$BATCH/baseline_post"
cp "$BATCH/logs/drift.log" "$BATCH/drift.md" 2>/dev/null

echo
echo "=== blocks"
column -t -s $'\t' "$BATCH/blocks.tsv" 2>/dev/null || cat "$BATCH/blocks.tsv"
grep -v -P '\t0$' "$BATCH/blocks.tsv" | tail -n +2 | grep -q . && echo "some blocks failed: see $BATCH/logs/" || echo "all blocks finished with rc=0"
