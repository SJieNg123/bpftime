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

## T4：端到端 overhead（VMware，僅供功能驗證）

`scripts/t4_quick.sh 3 30`：三組各 3 輪、每輪打亂順序，fio randread 4k、iodepth 32、30 秒。追蹤程式暫用 t2_count.sh。

| 組別 | IOPS 平均 | 標準差 |
|---|---|---|
| G0 不追蹤 | 21,156 | 1,642 |
| G2 kernel uprobe | 15,475 | 287 |
| G3 bpftime | 50,481 | 3,400 |

G3 比 G0 快 2.4 倍，而且是系統性差異。用 `scripts/t4_diag.sh 2 30` 診斷，額外記錄每個 request 的 guest 中斷數（guest `/proc/interrupts`）和 VM exit 數（L1 `/sys/kernel/debug/kvm/exits`），兩者都不會干擾 QEMU：

| 組別 | IOPS | 中斷／request | exit／request |
|---|---|---|---|
| G0 不追蹤 | 21,116 | 0.323 | 0.58 |
| G0p bpftime agent 啟動、I/O 路徑無 probe | 21,510 | 0.318 | 0.57 |
| G3 bpftime、8 個 probe | 46,861 | 0.102 | 0.23 |

結論：

1. G0p 與 G0 相同：bpftime agent 本身不會改變 QEMU 的行為，G0 仍是有效基準。
2. G3 的中斷和 exit 大幅減少：probe 讓 iothread 稍慢，guest 累積更多 request 才 kick、QEMU 一次中斷處理更多完成，批次變大。巢狀虛擬化下每次 exit 都非常昂貴，省下的 exit 遠多於 probe 的開銷，所以 IOPS 反而上升。G2 的開銷大到 iothread 成為瓶頸，沒有這個效果。
3. 在 VMware 裡不能用 IOPS 衡量追蹤開銷。正式實驗（實體機）要同時記錄中斷／request 和 exit／request，用來解釋反常的結果。

## A1：五段延遲追蹤程式

檔案：`a1_trace.bpf.c`（eBPF）、`a1_trace.c`（loader）、`a1_trace.h`（兩邊共用的事件格式和直方圖 bucket）。同一個執行檔直接執行就是 kernel uprobe（G2），用 `bpftime load` 包起來就是 bpftime（G3 到 G5）。

```
a1_trace --qemu <qemu-system-x86_64> [--mode rb|hist] [--sample N]
         [--probes kick,pop,submit,done,push,notify] [--duration SEC] [--out FILE.csv]
```

| 參數 | 說明 |
|---|---|
| `--mode rb` | 預設。每個 request 的 5 個時間戳經 ringbuf 送到 userspace，在 userspace 算差值、做直方圖（G2、G3） |
| `--mode hist` | eBPF 直接把差值放進直方圖 map，結束時讀一次（G4） |
| `--sample N` | pop 時每 N 個 request 只追蹤 1 個，notify 也每 N 次取 1 次（G5） |
| `--probes` | 只載入並 attach 指定的 hook，用來量 overhead 對 probe 數量（1 = push、2 = pop,push、4 = pop,submit,done,push、6 = 全部）。某一段只有兩端的 hook 都有掛才會記錄 |
| `--out` | 結束時輸出 CSV：`stage,bucket,lo_ns,count`，兩種模式格式完全一樣 |

### 五段延遲

| 段 | 從 | 到 | 單位 |
|---|---|---|---|
| k2p | kick（`virtio_queue_host_notifier_read`） | pop（`virtqueue_pop` 回傳） | 每個 request |
| p2s | pop | submit（`blk_aio_preadv/pwritev`） | 每個 request |
| s2d | submit | done（`virtio_blk_rw_complete`） | 每個 request |
| d2p | done | push（`virtqueue_push`） | 每個 request |
| p2n | push | notify（`virtio_notify_irqfd_deferred_fn`） | 每次中斷 |

直方圖是 log-linear：0 到 3 ns 各一格，之後每個 2 的冪分成 4 格，共 128 格（0 ns 到約 8.6 秒，解析度約 25%）。eBPF 和 userspace 呼叫的是 `a1_trace.h` 裡同一個 `a1_bucket()`。

### 和手冊不同的設計決定

1. **virtio-blk 用 1 個 queue。** 預設 queue 數等於 vCPU 數（SMP=2 時是 2）。A1 用「最近一次 kick」和「最近一次 push」來對應 kick→pop 和 push→notify，只有一個 queue 時這個對應才明確。用 `QEMU_EXTRA="-global virtio-blk-pci.num-queues=1"` 設定，沒有改 `common/`。G0 到 G5 全部使用同一個設定。在 VMware 裡，queue 數會影響 IOPS 和批次行為（見下面的觀察）。
2. **p2n 每次中斷記一筆：notify 時間減去最近一次 push。** 原本嘗試讓每個 push 都等到下一次中斷才結算，但 guest 的 event idx 會抑制中斷：guest 處理中斷時會順便取走之後才完成的結果。這些 push 沒有自己的中斷，低負載時會一直等到幾秒後的下一次中斷，算出 0.3 到 3.6 秒的錯誤值。被抑制的 push 實際等了多久由 guest 決定，host 端量不到，這部分由 guest fio 量到的總延遲涵蓋。
3. **kick→pop 用全域的「最近一次 kick」。** 所有 hook 都在同一個 iothread 裡依序執行，pop 一定發生在當下那次 kick 的處理過程中。量到的時間包含批次內排隊的時間（平均每 10 到 30 個 request 才 kick 一次）。
4. **直方圖用一般的 ARRAY，不是 PERCPU_ARRAY。** 所有 probe 都在單一 iothread 依序執行，不會有兩顆 CPU 同時寫入；也避開 bpftime per-CPU map 在 userspace 讀取時的不確定性。
5. **檔案直接放在 `observe/`，沒有 `bpf/` 子目錄。** 這樣可以直接沿用 `example/malloc` 的 Makefile（`observe/` 和 `example/malloc` 一樣離 repo 根目錄兩層）。
6. **計數對帳要用 `total_ios − read_merges`。** QEMU 的 `request-merging=off` 只關掉 QEMU 端的合併，guest 的 block layer 還是會把少數相鄰的 4K 隨機讀合併（10 分鐘約 0.1%）。fio 算 2 個，QEMU 只看到 1 個。
7. **驗收第 4 項（各段中位數差距 20%）改寫**，見下面的驗收表。

### 驗證方式

每次執行，loader 結束時都會印出 FINAL 統計，`scripts/parse.py` 會自動檢查：

- **push − 151 = fio 完成數 − merges**（暖機加正式量測）。151 是開機的 150 個和關機的 1 個 request。
- `bad=0`（時間順序沒有倒退）、`drop=0`（ringbuf 沒有滿）、`bad_events=0`、`inflight_left` 不超過 iodepth。
- 各段加總等於 kick→push 總時間（`FINAL check = 0 ns`）。
- G5 的 matched/pop 和 1/N 差距在 10% 以內。

第六步逐格開發時，每一格都用 kernel 和 bpftime 兩種模式各跑一次，計數全部吻合。

### VMware 上的觀察（只代表方向，正式數字要在實體機上量）

fio randread 4k、iodepth 32、null-co latency 0、1 個 queue：

| 組態 | IOPS | 中斷／req | exit／req | iothread CPU |
|---|---|---|---|---|
| G0 不追蹤 | 47,375 | 0.035 | 0.28 | 26% |
| G1 QEMU trace，6 個 event | 40,877 | 0.042 | 0.37 | 28% |
| G2 kernel uprobe，1 個 probe | 32,773 | 0.242 | 0.63 | 65% |
| G2 kernel uprobe，6 個 probe | 11,197 | 0.690 | 1.75 | 91% |
| G3 bpftime ringbuf，6 個 probe | 36,679 | 0.082 | 0.40 | 44% |
| G4 bpftime hist，6 個 probe | 36,745 | 0.072 | 0.40 | 42% |
| G5 bpftime hist，取樣 1/16 | 37,788 | 0.062 | 0.39 | 37% |

（短版矩陣，1 輪、5 秒，`results/raw/20261206-202935`。）

1. **kernel uprobe 的開銷隨 probe 數量明顯增加，bpftime 幾乎不受影響。**
2. **s2d 佔每個 request 時間的約 95%。** null-co 的延遲是 0，s2d 是 request 送出後排隊等 iothread 處理完同一批其他 request 的時間，追蹤開銷主要累積在這裡。
3. **d2p 可以當作單次 probe 開銷的粗估。** done 和 push 之間 QEMU 只做很少的事：kernel uprobe 約 9.7 µs、bpftime 約 0.7 µs。
4. **kernel uprobe 下 ringbuf 輸出很貴。** 6 個 probe 時，ringbuf 模式約 1.2 萬 IOPS，hist 模式約 1.7 萬；bpftime 兩種模式差不多。
5. **取樣在 kernel uprobe 下幾乎沒有效果。** 不管有沒有被取樣，每個 probe 都會觸發一次 trap，主要開銷在 trap 本身，不在 eBPF 程式的內容。
6. **T4 的「bpftime 比不追蹤還快」在 1 個 queue 時消失了。** 2 個 queue 時 G3 是 G0 的 2.4 倍；1 個 queue 時 G0 最快，G3 有約 22% 的開銷。

### 實驗腳本

```bash
cd vmm-ext/observe
sudo ./scripts/run_matrix.py configs/matrix_quick.yaml      # 短版：10 次，約 7 分鐘
sudo ./scripts/run_matrix.py configs/matrix.yaml            # 正式：600 次，約 12 小時
sudo ./scripts/run_matrix.py configs/matrix.yaml --out results/raw/<dir>   # 中斷後接續
./scripts/parse.py results/raw/<dir>                        # → results/summary/<dir>/*.csv
./scripts/plot.py results/summary/<dir>                     # → 5 張圖（PDF + PNG）
```

- `run_matrix.py`：每一輪用固定 seed 打亂順序，自動處理 loader、VM、fio、bpftime 鎖定檔。每次執行存下 `fio.json`、`warmup.json`、`hist.csv`、`tracer.log`、`pidstat.txt`、`qemu.log`、`meta.json`（含 guest 中斷數和 L1 VM exit 數）。單次失敗不會中止整個矩陣。所有組別的 QEMU 都以 root 執行，條件一致。
- `parse.py`：輸出 `runs.csv`（每次一行）、`summary.csv`（每種組態一行，含相對 G0 的 overhead）、`stages.csv`（各段 p50/p90/p99，各輪直方圖加總後計算）、`hist.csv`，並做上面的對帳。只用 Python 標準函式庫。
- `plot.py`：SciencePlots 的 `science` + `ieee` 樣式。G1 的 trace event 對應：kick → `virtio_queue_notify`、pop → `virtqueue_pop`、submit → `blk_co_preadv/pwritev`、done → `virtio_blk_rw_complete`、push → `virtqueue_fill`、notify → `virtio_notify_irqfd_deferred_fn`。

`hist.csv` 也包含開機那 150 個和暖機期間的 request。暖機和正式量測是同一種負載，開機的部分不到千分之一，不影響分佈。

### 驗收檢查表（VMware）

| 項目 | 結果 |
|---|---|
| T2 hook 點清單寫進本 README | ✅ |
| 6 個 hook 點在 kernel 和 bpftime 都能 attach | ✅ |
| 五段都有值、沒有負數；各段加總等於總時間 | ✅ `bad=0`、`FINAL check = 0 ns` |
| ~~kernel 和 bpftime 各段中位數差距在 20% 以內~~ → 改為下面三項 | ✅ |
| 　1. 兩種模式的計數都等於 fio 完成數，`bad=0`、`drop=0` | ✅ |
| 　2. 分佈形狀一致：兩種模式都是 s2d 最大，各段大小順序相同 | ✅ |
| 　3. 差距可以由 probe 開銷解釋：d2p、p2s 的差距約等於單次 probe 開銷的差 | ✅ |
| ringbuf 和 hist 的 CSV 格式相同、分佈接近 | ✅ G3_p6 和 G4_p6 前四段的 p50 差距在 4% 以內，p2n 約 9% |
| 取樣 1/16 時被取樣數約為 1/16 | ✅ matched/pop = 0.0625 |
| bpftime 連續跑 10 分鐘：QEMU 不 crash、guest 沒有 I/O error | ✅ 見下 |
| `run_matrix.py` 短版完整跑完並產生 5 張圖 | ✅ |
| `vmm-ext/README.md` 寫好從零重現的步驟 | ✅（待組員照著做一次） |

改寫第 4 項的原因：kernel uprobe 每次觸發的開銷比 bpftime 大一個數量級，這些開銷會直接算進被量的時間裡（例如 d2p 是 9.7 µs 對 0.7 µs）。兩種模式的中位數本來就不會接近，這個差距正是 A 線要量的現象。

**10 分鐘穩定性測試**（bpftime、ringbuf、6 個 probe、fio 600 秒）：QEMU 全程存活，fio error 0，guest dmesg 沒有 vda 錯誤。fio 完成 22,109,175 個、merges 25,058；A1 push 22,084,268，減 151 後等於 22,084,117，和 fio 完成數減 merges 完全相同。`bad=0`、`drop=0`、`inflight_left=0`。

### 已知限制

- p2n 只代表 QEMU 端送出中斷的延遲；被 event idx 抑制的 push 等了多久，host 端量不到。
- 追蹤工具本身會改變被觀測系統的行為：kernel uprobe 讓 iothread 變慢，guest 累積更多 request 才 kick，中斷和 exit 的頻率也跟著改變。所以正式結果要同時看中斷／req 和 exit／req。
- notify 掛在 `virtio_notify_irqfd_deferred_fn`，只涵蓋 irqfd 路徑。
- 只支援 1 個 queue、單一 iothread 的設定。
