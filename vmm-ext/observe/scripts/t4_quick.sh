#!/usr/bin/env bash
# T4：粗量端到端 overhead。G0 不追蹤、G2 kernel uprobe、G3 bpftime，每輪打亂順序交錯執行。
# 追蹤程式先用 t2_count.sh（8 個 probe 計數），A1 完成後再換掉。
# 用法：sudo ./t4_quick.sh [輪數=3] [每次 fio 秒數=30]
# 結果：$OUT（預設 /tmp/t4）底下每次的 fio JSON，最後印出各組平均。
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "請用 sudo 執行" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
COMMON="$(cd "$HERE/../../common" && pwd)"
USER_HOME="$(getent passwd "${SUDO_USER:-$(id -un)}" | cut -d: -f6)"
BPFTIME_DIR="$USER_HOME/.bpftime"
ROUNDS="${1:-3}"
RUNTIME="${2:-30}"
OUT="${OUT:-/tmp/t4}"
mkdir -p "$OUT"
tracer_pid=""

start_tracer() {   # $1 = kernel | bpftime
  # setsid 讓追蹤程式自成一個 process group，結束時才能連同子程序一起送 SIGINT
  setsid "$HERE/t2_count.sh" "$1" > "$OUT/tracer.log" 2>&1 &
  tracer_pid=$!
  sleep 8          # 等 probe 掛上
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

run_one() {        # $1 = 組別，$2 = 第幾輪
  local g="$1" r="$2"
  echo "[第 $r 輪] $g"
  case "$g" in
    G0) "$COMMON/run_vm.sh" >/dev/null ;;
    G2) start_tracer kernel;  "$COMMON/run_vm.sh" >/dev/null ;;
    G3) start_tracer bpftime
        QEMU_WRAPPER="$BPFTIME_DIR/bpftime -i $BPFTIME_DIR start" "$COMMON/run_vm.sh" >/dev/null ;;
  esac
  "$COMMON/run_fio.sh" /dev/null 5 32 >/dev/null                       # 暖機 5 秒
  "$COMMON/run_fio.sh" "$OUT/r${r}_${g}.json" "$RUNTIME" 32 >/dev/null
  "$COMMON/stop_vm.sh" >/dev/null
  stop_tracer
}

for r in $(seq 1 "$ROUNDS"); do
  for g in $(shuf -e G0 G2 G3); do
    run_one "$g" "$r"
  done
done

python3 - "$OUT" <<'PY'
import glob, json, os, statistics as st, sys
res = {}
for f in sorted(glob.glob(os.path.join(sys.argv[1], "r*_G*.json"))):
    g = os.path.basename(f).split("_")[1].split(".")[0]
    j = json.load(open(f))["jobs"][0]["read"]
    res.setdefault(g, []).append((j["iops"], j["clat_ns"]["percentile"]["99.000000"] / 1000))
print(f"\n{'group':<6}{'IOPS mean':>12}{'IOPS sd':>10}{'p99 mean(us)':>14}{'runs':>6}")
for g in sorted(res):
    io = [x[0] for x in res[g]]
    p99 = [x[1] for x in res[g]]
    sd = st.stdev(io) if len(io) > 1 else 0
    print(f"{g:<6}{st.mean(io):>12.0f}{sd:>10.0f}{st.mean(p99):>14.1f}{len(io):>6}")
PY
