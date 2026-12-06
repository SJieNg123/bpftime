#!/usr/bin/env bash
# T4 診斷：為什麼 G3（bpftime）比 G0（不追蹤）還快？
# 比較三種設定，每次都記錄「每個 request 平均幾次 VM exit、幾次中斷」：
#   G0   不追蹤
#   G0p  bpftime agent 有啟動，但只掛在 main（I/O 路徑上沒有任何 probe）
#   G3   bpftime，8 個 probe 掛在 I/O 路徑上（同 T4）
# 用法：sudo ./t4_diag.sh [輪數=2] [每次 fio 秒數=30]
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "請用 sudo 執行" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
COMMON="$(cd "$HERE/../../common" && pwd)"
USER_HOME="$(getent passwd "${SUDO_USER:-$(id -un)}" | cut -d: -f6)"
BPFTIME_DIR="$USER_HOME/.bpftime"
QEMU="$USER_HOME/src/qemu/build/qemu-system-x86_64"
ROUNDS="${1:-2}"
RUNTIME="${2:-30}"
OUT="${OUT:-/tmp/t4diag}"
EXITS=/sys/kernel/debug/kvm/exits
mkdir -p "$OUT"
[ -r "$EXITS" ] || mount -t debugfs none /sys/kernel/debug 2>/dev/null || true
[ -r "$EXITS" ] || { echo "讀不到 $EXITS（L1 的 KVM 統計）" >&2; exit 1; }
tracer_pid=""

start_tracer() {   # 參數：要執行的追蹤指令
  rm -f /tmp/bpftime-shm-*.lock /dev/shm/bpftime*
  setsid "$@" > "$OUT/tracer.log" 2>&1 &
  tracer_pid=$!
  sleep 8
  kill -0 "$tracer_pid" 2>/dev/null || { echo "追蹤程式啟動失敗：" >&2; cat "$OUT/tracer.log" >&2; exit 1; }
}
stop_tracer() {
  [ -n "$tracer_pid" ] || return 0
  kill -INT -- "-$tracer_pid" 2>/dev/null || true
  wait "$tracer_pid" 2>/dev/null || true
  tracer_pid=""
}
cleanup() { "$COMMON/stop_vm.sh" >/dev/null 2>&1 || true; stop_tracer; }
trap cleanup EXIT

guest_irqs() {     # guest 裡 virtio-blk request queue 的中斷總數
  "$COMMON/vm_ssh.sh" "awk '/virtio.*req/ {for(i=2;i<=NF;i++) if(\$i ~ /^[0-9]+\$/) s+=\$i} END {print s+0}' /proc/interrupts"
}

run_one() {
  local g="$1" r="$2"
  echo "[第 $r 輪] $g"
  local wrap=""
  case "$g" in
    G0)  ;;
    G0p) start_tracer "$BPFTIME_DIR/bpftime" -i "$BPFTIME_DIR" load "$(command -v bpftrace)" \
           -e "uprobe:$QEMU:main { @m = count(); }"
         wrap="$BPFTIME_DIR/bpftime -i $BPFTIME_DIR start" ;;
    G3)  start_tracer "$HERE/t2_count.sh" bpftime
         wrap="$BPFTIME_DIR/bpftime -i $BPFTIME_DIR start" ;;
  esac
  QEMU_WRAPPER="$wrap" "$COMMON/run_vm.sh" >/dev/null
  "$COMMON/run_fio.sh" /dev/null 5 32 >/dev/null
  local irq0 exit0 irq1 exit1
  irq0=$(guest_irqs); exit0=$(cat "$EXITS")
  "$COMMON/run_fio.sh" "$OUT/r${r}_${g}.json" "$RUNTIME" 32 >/dev/null
  irq1=$(guest_irqs); exit1=$(cat "$EXITS")
  echo "$((irq1 - irq0)) $((exit1 - exit0))" > "$OUT/r${r}_${g}.counts"
  "$COMMON/stop_vm.sh" >/dev/null
  stop_tracer
}

for r in $(seq 1 "$ROUNDS"); do
  for g in $(shuf -e G0 G0p G3); do
    run_one "$g" "$r"
  done
done

python3 - "$OUT" <<'PY'
import glob, json, os, statistics as st, sys
d = sys.argv[1]
res = {}
for f in sorted(glob.glob(os.path.join(d, "r*_G*.json"))):
    g = os.path.basename(f).split("_")[1].split(".")[0]
    rd = json.load(open(f))["jobs"][0]["read"]
    irqs, exits = map(int, open(f[:-5] + ".counts").read().split())
    n = rd["total_ios"]
    res.setdefault(g, []).append((rd["iops"], irqs / n, exits / n))
print(f"\n{'group':<6}{'IOPS mean':>11}{'irq/req':>9}{'exit/req':>10}{'runs':>6}")
for g in ["G0", "G0p", "G3"]:
    if g in res:
        v = res[g]
        print(f"{g:<6}{st.mean(x[0] for x in v):>11.0f}{st.mean(x[1] for x in v):>9.3f}"
              f"{st.mean(x[2] for x in v):>10.2f}{len(v):>6}")
PY
