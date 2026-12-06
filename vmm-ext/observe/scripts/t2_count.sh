#!/usr/bin/env bash
# T2：計算 I/O 路徑上每個 hook 點被呼叫的次數。按 Ctrl+C 結束並印出結果。
# 用法：sudo ./t2_count.sh [qemu 路徑]
QEMU="${1:-/home/$SUDO_USER/src/qemu/build/qemu-system-x86_64}"
exec bpftrace -e "
uprobe:$QEMU:virtio_queue_host_notifier_read  { @n[\"1 kick\"] = count(); }
uretprobe:$QEMU:virtqueue_pop /retval != 0/   { @n[\"2 pop\"] = count(); }
uprobe:$QEMU:blk_aio_preadv                   { @n[\"3 submit (read)\"] = count(); }
uprobe:$QEMU:blk_aio_pwritev                  { @n[\"3 submit (write)\"] = count(); }
uprobe:$QEMU:virtio_blk_rw_complete           { @n[\"4 done\"] = count(); }
uprobe:$QEMU:virtqueue_push                   { @n[\"5 push\"] = count(); }
uprobe:$QEMU:virtio_notify                    { @n[\"6a virtio_notify\"] = count(); }
uprobe:$QEMU:virtio_notify_irqfd_deferred_fn  { @n[\"6b irqfd_deferred_fn\"] = count(); }
"
