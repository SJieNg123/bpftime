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

## T3：kernel 與 bpftime 一致性

bpftime 模式：先 `sudo scripts/t2_count.sh bpftime`，再用 `QEMU_WRAPPER="bpftime start"` 開 VM（一定要先 load 再 start）。

| hook 點 | kernel（T2） | bpftime |
|---|---|---|
| pop / push / virtio_notify | 151,275 | 544,814 |
| done | 151,275 | 544,812 |
| submit read / write | 151,581 / 479 | 553,215 / 780 |
| kick | 4,773 | 55,192 |
| virtio_notify_irqfd_deferred_fn | 89,237 | 52,503 |

1. bpftime 下 pop、push、virtio_notify 完全相同，done 少 2 次（約百萬分之四），一對一關係與 kernel 一致。
2. submit 多出較多，因為 bpftime 必須先 load 再開 VM，guest 開機時系統碟的 I/O 也被計入。
3. kick／pop（kernel 1/32、bpftime 1/9.9）和中斷／pop（0.59、0.096）不同。批次程度取決於 QEMU 的處理速度：kernel uprobe 的開銷讓 QEMU 變慢，guest 累積更多 request 才 kick 一次。追蹤工具本身會改變被觀測系統的行為。
4. 10 分鐘穩定性：bpftime 下 fio 跑 600 秒，QEMU 沒有 crash，fio error 為 0，guest 的 vda 沒有 I/O error（dmesg 唯一一筆是開機時探測空軟碟機 fd0，與實驗無關）。
5. 同一函式同時掛 uprobe 和 uretprobe：virtqueue_pop 的 entry 和 return 都是 31,460,904 次，bpftime 支援。
6. VMware 單次 IOPS 雜訊極大（bpftime 甚至比不追蹤還快），不能拿來比較，見 T4。

### 已知問題：用 root 跑 bpftime 時 agent 會無聲失敗

bpftime agent 初始化時會以 O_CREAT 開啟 `/tmp/bpftime-shm-bpftime_maps_shm.lock`。如果這個檔案是別的使用者建立的，在 `fs.protected_regular=2`（Ubuntu 預設）下，即使是 root 也會開啟失敗。agent 不會輸出任何 log 就放棄初始化，結果是 probe 完全不觸發。

解法：切換身分執行 bpftime 前，先執行 `sudo rm -f /tmp/bpftime-shm-*.lock /dev/shm/bpftime*`。`t2_count.sh` 的 bpftime 模式已經會自動處理。
