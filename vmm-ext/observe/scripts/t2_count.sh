#!/usr/bin/env bash
# T2／T3：計算 I/O 路徑上每個 hook 點被呼叫的次數。按 Ctrl+C 結束並印出結果。
# 用法：sudo ./t2_count.sh            → kernel uprobe
#       sudo ./t2_count.sh bpftime    → bpftime（userspace uprobe），要先跑這個再開 VM
set -euo pipefail
USER_HOME="$(getent passwd "${SUDO_USER:-$(id -un)}" | cut -d: -f6)"
QEMU="${QEMU:-$USER_HOME/src/qemu/build/qemu-system-x86_64}"
BPFTIME_DIR="$USER_HOME/.bpftime"
PROG="
uprobe:$QEMU:virtio_queue_host_notifier_read  { @n[\"1 kick\"] = count(); }
uretprobe:$QEMU:virtqueue_pop /retval != 0/   { @n[\"2 pop\"] = count(); }
uprobe:$QEMU:blk_aio_preadv                   { @n[\"3 submit (read)\"] = count(); }
uprobe:$QEMU:blk_aio_pwritev                  { @n[\"3 submit (write)\"] = count(); }
uprobe:$QEMU:virtio_blk_rw_complete           { @n[\"4 done\"] = count(); }
uprobe:$QEMU:virtqueue_push                   { @n[\"5 push\"] = count(); }
uprobe:$QEMU:virtio_notify                    { @n[\"6a virtio_notify\"] = count(); }
uprobe:$QEMU:virtio_notify_irqfd_deferred_fn  { @n[\"6b irqfd_deferred_fn\"] = count(); }
"
if [ "${1:-kernel}" = bpftime ]; then
  # 清掉上一次留下的 shared memory 和鎖定檔（鎖定檔是別的使用者建立的話，root 也打不開）
  rm -f /tmp/bpftime-shm-*.lock /dev/shm/bpftime*
  exec "$BPFTIME_DIR/bpftime" -i "$BPFTIME_DIR" load "$(command -v bpftrace)" -e "$PROG"
else
  exec bpftrace -e "$PROG"
fi
