#!/usr/bin/env bash
# Everything the paper needs on the lab machine: A's matrix (G0-G5) and E1-E5.
# Run it from the repo, or as the single-file copy that carries the suite after its last line.
set -uo pipefail

usage() {
  cat <<EOF
用法（用自己的帳號執行，不要加 sudo）：

  bash $0 check              檢查環境缺什麼，不改任何東西
  bash $0 setup              只裝缺少的部分：套件、程式碼、QEMU、bpftime、guest
  bash $0 quick              短測，約 40 分鐘。數字不能寫進論文
  bash $0 full               短測後接著跑正式批次，約 37 小時。會自己開 tmux
  bash $0 status             看目前跑到哪裡

選項：
  --ssd 檔案     E5 用的 SSD 測試檔，例如 /mnt/ssd/observer-lab.raw。不存在會建立，寫入 8 GiB。
                 沒有這個選項就略過 E5
  --rounds N     E2、E3 的輪數，預設 10（約 21 小時），5 輪約減半
  --only 清單    只跑其中幾項，預設 e23,a,e14,e5。a 是 A 線的 G0–G5 矩陣，約 12 小時
  --out 目錄     結果目錄，預設 ~/paper-results/quick 或 ~/paper-results/full

結果目錄必須是新的，或是同一版腳本先前建立的。中途換了腳本版本、輪數、SSD 路徑、QEMU 或
bpftime，開跑前就會拒絕，避免不同設定的結果混在一起。
中途有錯誤會記錄下來並繼續跑，全部跑過一遍後再補跑失敗的部分。
斷電或重開機後，重跑同一個指令就會接續，已完成的不會重跑。
環境變數：REPO（預設是這支腳本所在的 repo，單獨複製出來的腳本則是 ~/src/bpftime）
EOF
}

die() { echo "錯誤：$*" >&2; exit 1; }
say() { echo "=== [$(date '+%F %T')] $*"; }

BASE=fcfdde74a91bbb03f81480ce8489f3cf946b6fbf
SELF=$(readlink -f "$0")
HERE=${SELF%/vmm-ext/observer-lab/run_paper.sh}
[ "$HERE" != "$SELF" ] || HERE=$HOME/src/bpftime
REPO=${REPO:-$HERE}
LAB=$REPO/vmm-ext/observer-lab
OBS=$REPO/vmm-ext/observe
QEMU=$HOME/src/qemu/build/qemu-system-x86_64
PY=${PY:-/usr/bin/python3}
CPU_SYS=${CPU_SYS:-/sys/devices/system/cpu}
CPU_FILE=$HOME/.run-paper-cpu
SETTINGS=run-paper.settings
ARGS=("$@")

MODE=${1:-help}
[ $# -gt 0 ] && shift
SSD='' ROUNDS=10 ONLY=e23,a,e14,e5 OUT=''
while [ $# -gt 0 ]; do
  [ $# -ge 2 ] || die "$1 需要一個值，或不是可用的選項"
  case "$1" in
    --ssd) SSD=$2 ;;
    --rounds) ROUNDS=$2 ;;
    --only) ONLY=$2 ;;
    --out) OUT=$2 ;;
    *) usage; die "不認識的選項 $1" ;;
  esac
  shift 2
done
[[ $ROUNDS =~ ^[0-9]+$ ]] && [ "$ROUNDS" -ge 1 ] && [ "$ROUNDS" -le 100 ] || die "--rounds 要在 1 到 100"
for x in ${ONLY//,/ }; do
  case "$x" in e23|a|e14|e5) ;; *) die "--only 只能用 e23,a,e14,e5" ;; esac
done
wants() { [[ ",$ONLY," == *",$1,"* ]]; }

# ---------- 環境 ----------
missing=0
need() {
  if "${@:2}" >/dev/null 2>&1; then echo "  ok    $1"; else echo "  缺少  $1"; missing=1; fi
}
check() {
  missing=0
  need "Linux x86-64" test "$(uname -sm)" = "Linux x86_64"
  need "實體機（非虛擬機）" test "$(systemd-detect-virt 2>/dev/null)" = none
  need "/dev/kvm" test -e /dev/kvm
  for c in git make cc clang ssh nm flock taskset pidstat pkg-config sha256sum tmux; do need "$c" command -v "$c"; done
  need "Python numpy、matplotlib、yaml" "$PY" -c 'import numpy, matplotlib, yaml'
  need "專案程式碼 $REPO" test -f "$OBS/scripts/run_matrix.py"
  need "libbpf submodule" test -f "$REPO/third_party/libbpf/src/Makefile"
  need "bpftool submodule" test -f "$REPO/third_party/bpftool/src/Makefile"
  need "QEMU $QEMU" test -x "$QEMU"
  need "bpftime ~/.bpftime" test -x "$HOME/.bpftime/bpftime"
  need "bpftime agent" test -f "$HOME/.bpftime/libbpftime-agent.so"
  need "guest 映像 ~/vmm-images/guest.qcow2" test -f "$HOME/vmm-images/guest.qcow2"
  need "SSH 金鑰 ~/.ssh/id_ed25519" test -f "$HOME/.ssh/id_ed25519"
  if [ -e "$REPO/.git" ] \
    && ! git -C "$REPO" diff --quiet "$BASE" -- vmm-ext/observe vmm-ext/common 2>/dev/null; then
    echo "  注意  vmm-ext/observe 或 common 和核對過的 ${BASE:0:7} 不同，結果會記錄實際 commit"
  fi
  return $missing
}

setup() {
  # Every part that already exists is left alone.
  say "安裝套件"
  sudo apt-get update || return
  sudo apt-get install -y build-essential git cmake ninja-build pkg-config python3-venv python3-pip \
    clang-18 llvm-18 llvm-18-dev clang libelf1 libelf-dev zlib1g-dev libssl-dev libboost-all-dev \
    binutils-dev libyaml-cpp-dev libbpf-dev fio sysstat systemtap-sdt-dev libglib2.0-dev \
    libpixman-1-dev libslirp-dev cloud-image-utils qemu-utils openssh-client wget util-linux tmux \
    python3-yaml python3-numpy python3-matplotlib || return
  if [ ! -e "$REPO" ]; then
    say "下載程式碼"
    mkdir -p "$(dirname "$REPO")"
    git clone https://github.com/SJieNg123/bpftime.git "$REPO" || return
    git -C "$REPO" checkout --detach "$BASE" || return
  fi
  git -C "$REPO" submodule update --init --recursive || return
  if [ ! -x "$QEMU" ]; then
    say "編譯 QEMU"
    bash "$REPO/vmm-ext/common/build_qemu.sh" || return
  fi
  if [ ! -x "$HOME/.bpftime/bpftime" ]; then
    say "編譯 bpftime"
    (cd "$REPO" && cmake -Bbuild -DCMAKE_BUILD_TYPE:STRING=RelWithDebInfo -DBPFTIME_LLVM_JIT=1 \
      -DBUILD_BPFTIME_DAEMON=1 -DLLVM_DIR=/usr/lib/llvm-18/lib/cmake/llvm \
      && cmake --build build --config RelWithDebInfo --target install -j8) || return
  fi
  if [ ! -f "$HOME/.ssh/id_ed25519" ]; then
    mkdir -p -m 700 "$HOME/.ssh"
    ssh-keygen -t ed25519 -N '' -f "$HOME/.ssh/id_ed25519" || return
  fi
  if [ ! -f "$HOME/vmm-images/guest.qcow2" ]; then
    if [ ! -w /dev/kvm ]; then
      echo "你的帳號不能使用 /dev/kvm。執行 sudo usermod -aG kvm $(id -un)，登出再登入，然後重跑 setup"
      return 1
    fi
    say "建立 guest 映像"
    bash "$REPO/vmm-ext/common/make_guest_image.sh" || return
  fi
}

# Install the suite carried by this file. A different existing copy is kept, not overwritten.
unpack() {
  if [ "$SELF" = "$(readlink -f "$LAB/run_paper.sh")" ]; then
    (cd "$LAB" && grep -v '\.md$' SHA256SUMS | sha256sum --quiet -c) \
      || die "上面列出的程式和 repo 發佈的版本不同。用 git -C $REPO restore vmm-ext/observer-lab 還原"
    return 0
  fi
  local new bad="檔案不完整，請重新複製 $SELF"
  grep -aq '^__SUITE__$' "$SELF" || die "$bad"
  new=$(mktemp -d "$REPO/vmm-ext/.observer-lab.XXXXXX") || die "無法寫入 $REPO/vmm-ext"
  if ! { sed '1,/^__SUITE__$/d' "$SELF" | base64 -d > "$new/suite.zip" \
    && "$PY" -m zipfile -e "$new/suite.zip" "$new/x" \
    && (cd "$new/x/vmm-ext/observer-lab" && sha256sum --quiet -c SHA256SUMS); } 2>/dev/null; then
    rm -r "$new"
    die "$bad"
  fi
  if [ -e "$LAB" ]; then
    if cmp -s "$LAB/SHA256SUMS" "$new/x/vmm-ext/observer-lab/SHA256SUMS" \
      && (cd "$LAB" && sha256sum --quiet -c SHA256SUMS); then
      rm -r "$new"
      return 0
    fi
    local old
    old=$HOME/observer-lab-old-$(date +%Y%m%d-%H%M%S)
    mv "$LAB" "$old" || die "無法移開舊版套件"
    echo "舊版套件移到 $old"
  fi
  mv "$new/x/vmm-ext/observer-lab" "$LAB" && rm -r "$new" || die "無法安裝套件"
}

# ---------- 只動自己的檔案 ----------
# The output directory is new, empty, or one that this script made.
claim_out() {
  if [ -f "$OUT/$SETTINGS" ]; then return 0; fi
  if [ -e "$OUT" ] && { [ ! -d "$OUT" ] || [ -n "$(ls -A "$OUT")" ]; }; then
    die "$OUT 已經有內容，而且不是這一版腳本建立的。請把它改名，或用 --out 換新目錄"
  fi
  [ ! -e "$OUT.tar.gz" ] || die "$OUT.tar.gz 已經存在。請把它改名，或用 --out 換新目錄"
  mkdir -p "$OUT" && : > "$OUT/$SETTINGS" || die "無法建立 $OUT"
}

# same <key> <value> <label>: the first run that gives a value fixes it for this directory.
same() {
  local old
  old=$(sed -n "s/^$1=//p" "$OUT/$SETTINGS")
  if [ -z "$old" ]; then
    echo "$1=$2" >> "$OUT/$SETTINGS"
  elif [ "$old" != "$2" ]; then
    die "$OUT 開始時的$3是 $old，現在是 $2。不同設定的結果不能混在一起，請用 --out 換新目錄"
  fi
}
hash_of() { sha256sum "$1" | cut -c1-16; }

# The host's own CPU settings, kept outside the blocks so that no failed block can lose them.
cpu_save() {
  local boot f
  boot="boot $(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
  # Left by a killed run since this boot: the current values are not the host's own.
  if [ "$(head -n 1 "$CPU_FILE" 2>/dev/null)" = "$boot" ]; then return 0; fi
  {
    echo "$boot"
    for f in "$CPU_SYS"/cpufreq/policy*/scaling_governor "$CPU_SYS"/intel_pstate/no_turbo \
      "$CPU_SYS"/cpufreq/boost; do
      if [ -e "$f" ]; then echo "$f $(cat "$f")"; fi
    done
  } > "$CPU_FILE"
}
cpu_restore() {
  local f v bad=()
  [ -f "$CPU_FILE" ] || return 0
  while read -r f v; do
    if [ "$f" = boot ] || [ "$(cat "$f")" = "$v" ]; then continue; fi
    echo "$v" | sudo -n tee "$f" >/dev/null 2>&1
    [ "$(cat "$f")" = "$v" ] || bad+=("echo $v | sudo tee $f")
  done < "$CPU_FILE"
  if [ ${#bad[@]} = 0 ]; then rm -f "$CPU_FILE"; return 0; fi
  echo
  echo "!!! 警告：有 ${#bad[@]} 項 CPU 設定沒有還原。請手動執行："
  printf '  %s\n' "${bad[@]}"
  return 1
}

# ---------- 步驟 ----------
FAILED=()
# A done marker counts only while the results behind it are still there and unmodified.
intact() {
  case "$1" in
    selftest) return 0 ;;
    ssd-file) [ -f "$SSD" ] ;;
    *-report) [ -s "$OUT/${1%-report}-summary/runs.csv" ] ;;
    *) "$PY" -B "$LAB/check_done.py" "$OUT/$1" ;;
  esac
}
# step <name> <command...>: skipped when done, logged, and remembered when it fails.
step() {
  local name=$1 rc t0
  shift
  if [ -e "$OUT/done/$name" ]; then
    if intact "$name"; then echo "=== $name 已完成，略過"; return 0; fi
    echo "=== $name 標記為完成，但結果缺少或被改動，重新執行"
    rm -f "$OUT/done/$name" "$OUT/done/$name-report"
  fi
  say "$name 開始（紀錄：$OUT/logs/$name.log）"
  t0=$SECONDS
  # tee ignores Ctrl+C so that a stopping step can still report what it restores.
  "$@" < /dev/null 2>&1 9>&- | tee -ia "$OUT/logs/$name.log" 9>&-
  rc=${PIPESTATUS[0]}
  if [ "$rc" = 0 ] && ! intact "$name"; then rc=1; fi
  say "$name 結束，rc=$rc，$(((SECONDS - t0) / 60)) 分鐘"
  printf '%s\t%s\t%s\n' "$(date '+%F %T')" "$name" "$rc" >> "$OUT/steps.tsv"
  if [ "$rc" = 0 ]; then touch "$OUT/done/$name"; else FAILED+=("$name"); fi
  return "$rc"
}

# lab <dir> <quick|full> <options...>: continue the batch if it had really started.
lab() {
  local dir=$OUT/$1 resume=()
  shift
  if [ -e "$dir/environment.json" ] && [ -e "$dir/plan.json" ]; then
    resume=(--resume)
  elif [ -e "$dir" ]; then
    sudo mv "$dir" "$dir.aborted-$(date +%Y%m%d-%H%M%S)" || return
  fi
  bash "$LAB/run.sh" "$@" --out "$dir" "${resume[@]}"
}

a_matrix() {
  sudo -- "$PY" -B "$LAB/run_a1.py" "$OBS/configs/$2" --out "$OUT/$1"
}
a_report() {
  local raw=$OUT/$1 sum=$OUT/$1-summary
  "$PY" "$OBS/scripts/parse.py" "$raw" --out "$sum" || return
  "$PY" "$OBS/scripts/plot.py" "$sum" --plain || return
  [ "$1" = a-quick ] && return 0
  rm -rf "$OUT/a-audit.tmp"
  bash "$LAB/run.sh" audit-a1 "$sum/runs.csv" --raw "$raw" --report "$OUT/a-audit.tmp" || return
  rm -rf "$OUT/a-audit"
  mv "$OUT/a-audit.tmp" "$OUT/a-audit"
}

# Written in a new directory beside the target, so that an interrupted copy is never mistaken
# for a full one and no existing file is touched. The directory is recorded for the clean-up.
ssd_clean() {
  local d
  [ -f "$OUT/ssd-tmp" ] || return 0
  d=$(cat "$OUT/ssd-tmp")
  rm -f "$d/image"
  if [ -d "$d" ]; then rmdir "$d"; fi
  rm -f "$OUT/ssd-tmp"
}
ssd_file() {
  local d
  ssd_clean
  [ ! -e "$SSD" ] || return 0
  d=$(mktemp -d "$(dirname "$SSD")/.run-paper.XXXXXX") || return
  echo "$d" > "$OUT/ssd-tmp"
  "$PY" "$LAB/prepare_ssd.py" "$d/image" && mv -n "$d/image" "$SSD"
  ssd_clean
  [ -f "$SSD" ]
}

# An incomplete matrix is still summarised, but that report is made again after the next pass.
report() {
  [ -e "$OUT/$1/plan.json" ] || return 0
  if [ -e "$OUT/done/$1" ]; then
    step "$1-report" a_report "$1"
  else
    a_report "$1" < /dev/null >> "$OUT/logs/$1-report.log" 2>&1
  fi
}

# No step ends the batch. A failed one is recorded and the next one starts.
quick_steps() {
  step selftest bash "$LAB/run.sh" test
  if wants e23; then step e23-quick lab e23-quick quick --experiments 2,3; fi
  if wants a; then
    step a-quick a_matrix a-quick matrix_quick.yaml
    report a-quick
  fi
  if wants e14; then step e14-quick lab e14-quick quick --experiments 1,4; fi
  if wants e5 && [ -n "$SSD" ]; then
    step ssd-file ssd_file
    step e5-quick lab e5-quick quick --experiments 5 --mq-check --raw-image "$SSD"
  fi
}

full_steps() {
  if wants e23; then step e23 lab e23 full --experiments 2,3 --rounds "$ROUNDS"; fi
  if wants a; then
    step a a_matrix a matrix.yaml
    report a
  fi
  if wants e14; then step e14 lab e14 full --experiments 1,4; fi
  if wants e5 && [ -n "$SSD" ]; then
    step e5 lab e5 full --experiments 5 --mq-check --raw-image "$SSD"
  fi
}

status() {
  [ -d "$OUT" ] || die "沒有 $OUT"
  cat "$OUT/steps.tsv" 2>/dev/null
  "$PY" - "$OUT" <<'EOF'
import json, sys
from pathlib import Path
for plan in sorted(Path(sys.argv[1]).glob("*/plan.json")):
    d, p = plan.parent, json.loads(plan.read_text())
    if "runs" in p:
        total, done = len(p["runs"]), len(list(d.glob("runs/*/complete.json")))
        bad = len(list(d.glob("attempts/*/failure.json")))
    else:
        total, done, bad = sum(map(len, p["plan"])), 0, 0
        for m in d.glob("r*/*/meta.json"):
            state = json.loads(m.read_text())["status"]
            done, bad = done + (state == "ok"), bad + (state == "failed")
        bad += len(list(d.glob("attempts/*")))
    print(f"{d.name:12} {done}/{total} 完成，失敗紀錄 {bad}")
for p in Path(sys.argv[1]).glob("a-audit/a1_audit.json"):
    audit = json.loads(p.read_text())
    print(f"{'a-audit':12} {audit['retained']}/{audit['expected']} 通過檢查，可用於論文")
EOF
}

CPU_OK=1
finish() {
  trap - EXIT
  cpu_restore || CPU_OK=0
  ssd_clean
  # Only what the blocks wrote as root. claim_out made sure that this directory is ours.
  sudo -n find "$OUT" -xdev -user root -exec chown -h "$(id -u):$(id -g)" {} + 2>/dev/null
  [ -n "${KEEPALIVE:-}" ] && kill "$KEEPALIVE" 2>/dev/null
  KEEPALIVE=
}

batch() {
  [ "$(id -u)" != 0 ] || die "請用自己的帳號執行，腳本會在需要時呼叫 sudo"
  if [ "$MODE" = full ] && [ -z "${TMUX:-}${STY:-}" ]; then
    # A lost SSH connection must not end a batch of more than a day.
    command -v tmux >/dev/null || die "請先安裝 tmux：sudo apt-get install -y tmux"
    if tmux has-session -t paper 2>/dev/null; then
      die "已經有一個叫 paper 的 tmux。用 tmux attach -t paper 查看"
    fi
    exec tmux new-session -s paper "$(printf '%q ' env "REPO=$REPO" bash "$SELF" "${ARGS[@]}"); exec bash"
  fi
  check || die "環境不完整。可執行 bash $0 setup 安裝缺少的部分"
  if [ -n "$SSD" ]; then
    [[ $SSD == /* && $SSD != /dev/* ]] || die "--ssd 要給一般檔案的絕對路徑，不能是 /dev 裝置"
    [ -d "$(dirname "$SSD")" ] || die "沒有目錄 $(dirname "$SSD")"
    SSD=$(readlink -m "$SSD")
  fi
  # A second copy would restore the CPU settings while the first one still measures.
  exec 9> "$HOME/.run-paper.lock"
  flock -n 9 || die "已經有另一份在執行"
  claim_out
  OUT=$(readlink -f "$OUT")
  mkdir -p "$OUT/logs" "$OUT/done" || die "無法寫入 $OUT"
  [ "$(df -Pk "$OUT" | awk 'NR==2{print $4}')" -ge 20971520 ] || die "$OUT 所在磁碟要有 20 GB 以上空間"
  unpack
  same suite "$(hash_of "$LAB/SHA256SUMS")" "腳本版本"
  same rounds "$ROUNDS" "輪數"
  same qemu "$(hash_of "$QEMU")" " QEMU "
  same bpftime "$(hash_of "$HOME/.bpftime/libbpftime-agent.so")" " bpftime "
  if [ -n "$SSD" ]; then same ssd "$SSD" " SSD 測試檔"; fi
  sudo -v || die "需要 sudo"
  sudo -n true || die "這台機器每次 sudo 都要密碼，無法自己跑完。請管理員把 timestamp_timeout 改成大於 1"
  (while :; do sudo -n true; sleep 50; done) >/dev/null 2>&1 9>&- &
  KEEPALIVE=$!
  # Keep a desktop from suspending. Ends by itself together with this script.
  sudo -n systemd-inhibit --what=sleep:idle --who=run-paper --why=experiments \
    tail --pid=$$ -f /dev/null >/dev/null 2>&1 9>&- &
  cpu_save || die "無法記錄目前的 CPU 設定"
  trap finish EXIT
  trap 'exit 130' INT TERM HUP
  sha256sum "$SELF" > "$OUT/script.sha256"

  local pass
  for pass in 1 2; do
    FAILED=()
    quick_steps
    if [ "$MODE" = full ]; then full_steps; fi
    [ ${#FAILED[@]} -gt 0 ] || break
    if [ "$pass" = 1 ]; then say "第一遍跑完，補跑不完整的步驟：${FAILED[*]}"; sleep "${RETRY_WAIT:-60}"; fi
  done
  finish
  if wants e5 && [ -z "$SSD" ]; then echo "E5 沒有跑：沒有給 --ssd"; fi
  local pack
  if ! pack=$(mktemp "$OUT.tar.gz.XXXXXX") \
    || ! tar -czf "$pack" -C "$(dirname "$OUT")" "$(basename "$OUT")"; then
    [ -z "$pack" ] || rm -f "$pack"
    die "結果無法打包，資料仍在 $OUT"
  fi
  chmod 644 "$pack"
  mv "$pack" "$OUT.tar.gz"
  echo
  status
  echo "結果：$OUT.tar.gz"
  if [ ${#FAILED[@]} -gt 0 ]; then
    die "全部跑過了，但這些步驟仍不完整：${FAILED[*]}。重跑同一個指令會只補缺少的部分"
  fi
  [ "$CPU_OK" = 1 ] || die "結果完整，但 CPU 設定沒有還原，請執行上面列出的指令"
  say "全部完成"
}

case "$MODE" in
  check) check && echo "環境齊全" ;;
  setup) setup && check && echo "環境齊全，下一步：bash $0 quick" ;;
  quick|full) OUT=${OUT:-$HOME/paper-results/$MODE}; batch ;;
  status)
    OUT=${OUT:-$HOME/paper-results/full}
    [ -d "$OUT" ] || OUT=$HOME/paper-results/quick
    status ;;
  *) usage ;;
esac
exit
