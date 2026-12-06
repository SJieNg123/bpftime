# observe：A 觀測線

## T2：hook 點確認

環境：QEMU v11.1.4、VMware 巢狀虛擬化、fio randread 4k、iodepth 32、10 秒。
工具：`scripts/t2_count.sh`（bpftrace 計數）。

| hook 點 | 次數 |
|---|---|
| kick（virtio_queue_host_notifier_read） | 4,773 |
| pop（virtqueue_pop，回傳非 NULL） | 151,275 |
| submit read（blk_aio_preadv） | 151,581 |
| submit write（blk_aio_pwritev） | 479 |
| done（virtio_blk_rw_complete） | 151,275 |
| push（virtqueue_push） | 151,275 |
| virtio_notify | 151,275 |
| virtio_notify_irqfd_deferred_fn | 89,237 |

### 最終 hook 點清單

| 階段 | 函式 | probe | 取得 req 的方式 |
|---|---|---|---|
| kick | virtio_queue_host_notifier_read | uprobe | 無（以 vq 為單位） |
| pop | virtqueue_pop | uretprobe | 回傳值 |
| submit | blk_aio_preadv / blk_aio_pwritev | uprobe | 第 6 個參數 opaque |
| done | virtio_blk_rw_complete | uprobe | 第 1 個參數 opaque |
| push | virtqueue_push | uprobe | 第 2 個參數 elem |
| notify | virtio_notify_irqfd_deferred_fn | uprobe | 無（以 vq 為單位） |

### 觀察

1. pop、done、push 次數完全相同，每個 request 一對一走完整條路徑。
2. submit 多出的 306 次 read 和 479 次 write 來自 guest 系統碟（AHCI）。A1 在 inflight map 查不到這些 opaque，會直接略過。
3. 平均每 32 個 request 才有一次 kick（等於 iodepth），guest 是批次送出。因此 kick→pop 代表「批次的 kick 到該 request 被取出」，包含批次內的排隊時間。
4. QEMU v11.1.4 已經沒有 virtio_notify_irqfd。virtio_notify 在每次 push 後都會被呼叫，但只負責判斷是否通知並延後處理；真正送出中斷的是 virtio_notify_irqfd_deferred_fn（約每個 request 0.59 次，來自 defer_call 批次和 event idx 抑制）。所以 notify 掛 deferred_fn。
