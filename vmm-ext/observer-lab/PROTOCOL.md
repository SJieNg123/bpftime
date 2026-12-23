# 實驗流程與判讀

## 先定義要回答的問題

| 實驗 | 主要問題 | 最小可驗證比較 | 主要輸出 |
|---|---|---|---|
| 2 | 降到 1/64 取樣後，還付了哪些成本？ | 同一輪的 G0、agent、空 hook、時鐘、查表、完整記錄與取樣 | `paired_summary.csv`、`sampling_summary.csv` |
| 3 | 增加 handler 工作是否改變批次、通知和 guest 表現？ | 兩條固定站點的 0、8、32 次時鐘讀取序列，分 QD1、QD32 | `e3_depth_interactions.csv`、`e3_interaction_summary.csv` |
| 1 | 同一串請求只改選取位置，能解釋多少 p99 差異？ | 相同 trace 的所有起始相位、等量隨機抽樣、線上 G5 | `e1_phases.csv`、`e1_phase_spread.csv`、`e1_decomposition.csv` |
| 4 | 視窗和 histogram 近似各引入多少偏差？ | 同一 VM 生命期與計時窗口對照，同一批資料比較精確與分桶 p99 | `stages.csv`、`e4_precision.csv` |
| 5 | 換成 SSD 後，對 guest 的損失是否仍存在？ | 每一後端各用自己的 G0，再做成對差異 | `e5_backend_interactions.csv`、`e5_backend_summary.csv` |

本套件沿用 [A1 的標頭與事件設計](https://github.com/SJieNg123/bpftime/tree/fcfdde74a91bbb03f81480ce8489f3cf946b6fbf/vmm-ext/observe)。新探針額外記錄序號、計數及 kick 到 push 的總時間。新舊版本應分開報告。G2、G3 等名稱在這裡均指本套件內的對照組。原實驗的原生 QEMU tracing G1 可由 `audit-a1` 核對，這次機制實驗不會將 G1 的不同事件邊界套進同一份 stage 比較。

## 共用設定與單次流程

1. 在獨占的 Linux x86-64 實體機確認 KVM、kernel BTF、QEMU 符號、bpftime、guest、SSH 和磁碟。記錄作業系統、CPU 型號與拓撲、可用 CPU、governor、turbo、程式雜湊及編譯資訊。程式固定 governor 與 turbo，並把 IOThread、vCPU、loader、QEMU 主迴圈綁在各自的 P-core，計時窗口前後核對。勿在正式批次中途改設定。
2. `build.sh` 利用 A1 Makefile 準備 libbpf、標頭和 vmlinux.h，從 `profiles.tsv` 編譯 19 個 ELF。`verify_objects.py` 對每個程式的 hook、section、helper 及額外工作次數做靜態驗證。先用 `fixture.c` 在兩套 runtime 跑已知事件流。這一步驗證指標配對、順序、取樣、直方圖、ring 與雙 queue 的基本行為。
3. 每格重開 snapshot VM。2 vCPU、2 GiB、單一 IOThread、`poll-max-ns=0`、`request-merging=off`，系統碟為 AHCI，網路為 e1000，唯一 virtio-blk 測試碟為 8 GiB。主分析只用 1 queue。G2 的 kernel uprobe 作用在指定可執行檔的 inode，執行前後偵測同一 binary 的其他執行個體。
4. 依 `plan.json` 決定順序。預設 seed 為 2526，每輪先打亂工作條件，同一條件的所有組別連續執行，組內次序再打亂。E2、3 同一延遲的兩個深度相鄰，因 E3 要比較兩者。這樣處理組與對照只隔數分鐘，機器狀態的緩慢漂移較不會混入配對差。同一輪、同一 QD 與延遲的各組使用相同 fio seed。E5 兩個後端也共用 seed。相同 seed 使讀取順序可比，時間控制下的完成筆數仍可不同。除純 G0 外先啟動 loader 並等 ready，再開 VM。userspace 組檢查 agent、專屬共享記憶體及掛載成功紀錄。
5. guest 核對 `/dev/vda` 的 serial、容量、queue 數，SSD 組另要求 `ro=1`。沿用 [4 KiB randread](https://github.com/SJieNg123/bpftime/blob/fcfdde74a91bbb03f81480ce8489f3cf946b6fbf/vmm-ext/common/fio/randread_4k.fio)，`libaio`、`direct=1`，額外使用 `--readonly`。正式組暖機 10 秒，另開 fio 量測 30 秒。E1、4 以固定筆數取代 30 秒。
6. 暖機結束、guest 已準備後，等 150 ms，排空 ring、讀取 before、檢查 in-flight map 為空，清除舊 kick 和 pending push。取樣序號保持連續。host 在發送 go 前讀 CPU 及 exits，收到結束信號後立即再讀。guest 在 fio 前後讀 block stat 與該 virtio 裝置的 request IRQ。接著收集 after。host 窗口須落在 tracer 兩個邊界之間。時間差由同一端的單調時鐘計算，禁止直接相減 host 與 guest 的時間戳。
7. 關機後收集 whole。用 `after − before` 計算主要結果。有跨界請求、非靜止邊界、壞事件、掉事件或計數不符時，該次作廢。每格都有 `spec.json`、`commands.json`、`warmup.json`、`guest.json`、`measurement.json`、`fio.json`、`host.json`、`result.json` 及 log。完成標記 `complete.json` 保存主要檔案雜湊。作廢的原檔移到 `attempts/` 並自動重試，規則見 [README](README.md#停止續跑與重算)。
8. 先看 `audit.json`，再看每輪值、成對比較及區間。保留全部失敗嘗試、原因和原定樣本數。若某一組別反覆失敗，須報告為可用性限制。勿只留下成功的快跑結果。

### 指標與單位

| 欄位 | 定義 | 解讀限制 |
|---|---|---|
| `iops`、`p50_us`、`p99_us` | fio read IOPS 和 `clat_ns` 轉成 µs | guest completion latency 不含 fio 的 submission latency |
| `ios`、`reads`、`merges` | fio 完成量、guest block read 增量、guest read merge 增量 | 要求 `ios − merges = reads` 且讀取磁區增量為 `8 × ios` |
| `qemu_cpu_pct`、`io_cpu_ns_per_io` | process CPU ticks 與 IOThread schedstat 執行時間除以 fio 完成數 | process CPU 包含 vCPU，可能超過 100%。IOThread 不是整台 host |
| `irq_per_io` | 指定 virtio 裝置的 request IRQ 增量 ÷ ios | 與 QEMU callback 次數不同 |
| `exits_per_io`、`exit_scope` | KVM exits 增量 ÷ ios，範圍標註 vm、host 或 missing | host-wide 可能含別的 VM。空值不能當 0。host 控制訊息也有成本 |
| `pop_per_kick`、`push_per_notify` | 成功 pop ÷ kick handler 進入次數，push ÷ deferred notify 呼叫次數 | 是每輪事件比，不代表每一批的大小分布，也不等於硬體通知數 |
| `calls_per_io` | 七個函式觸發總次數 ÷ ios，包括 NULL pop、讀寫 submit | AHCI 也可能經過 submit，解讀時看 `sub_r`、`sub_w` 和 matched |
| `depth_bin_pct` | fio 落在目標深度區間的百分比 | 區間不等於精確平均深度。低於 90% 或缺值會列入檢查提醒 |

六個邏輯觀測點實際對應七個函式。kick 使用 `virtio_queue_host_notifier_read`，pop 使用 `virtqueue_pop` 的回傳值，submit 同時觀察 `blk_aio_preadv` 和 `blk_aio_pwritev`，done 使用 `virtio_blk_rw_complete`，push 使用 `virtqueue_push`，notify 使用 `virtio_notify_irqfd_deferred_fn`。x86-64 SysV 的第六個引數為 submit 的 opaque，依此將指標串回 pop、done、push。關閉 QEMU 合併，guest 仍可能合併請求。

`k2p`、`p2s`、`s2d`、`d2p` 和 `k2push` 各以 request 為單位，依序是 kick→pop、pop→submit、submit→done、done→push、kick→push。`p2n` 使用最近一次尚未消耗的 push 到 deferred notify，單位是一次有對應 push 的 notification。被抑制的通知無法用這條線還原。不能將 p2n 加入逐筆 request 的總時間，也不能把各段 p99 相加當作總 p99。

## Experiment 2　固定觀測點的成本拆解

**問題。** 1/64 選取是否仍須支付大部分 hook 進入、時鐘、查表和固定記帳成本？先以 IOPS 損失與 IOThread ns/I/O 測量，p99 為第二項 guest 結果。以 QD32、0 ns 做主要對照，QD1 與 10、100 µs 用來檢查結果是否依賴負載。正式批次開始前先鎖定主要比較，避免看過結果再選設定。

### 實際操作

```bash
L=vmm-ext/observer-lab
R="$HOME/observer-results"
bash "$L/run.sh" quick --experiments 2,3 --out "$R/quick23"
bash "$L/run.sh" full --experiments 2,3 --out "$R/main23"
# 若只需要 Exp. 2，可用以下指令取代前兩行的正式批次
# bash "$L/run.sh" full --experiments 2 --out "$R/only2"
```

E2 單獨執行有 14 組，full 為 420 次。與 E3 合併後每個條件只新增四組，共 540 次。合併使用同輪基線，可以直接比較。G0 與 agent 是兩個必要參考層，後續對照都固定七個函式。每個 profile 都是獨立編譯的 BPF object，避免在熱路徑用一個大 switch 模擬空 hook。

| 組別 | 執行內容 | 主要配對 |
|---|---|---|
| G0 | 無 loader、agent、hook 的同一 VM | 所有組別的 guest 參考 |
| agent | bpftime loader、已載入 agent，0 個 attach links | agent 對 G0，包括 runtime 常駐和 loader |
| empty | 七個函式均只回傳 0 | empty 對 agent，衡量掛載與進入成本 |
| clock | 每次進入讀一次單調時間，包括 NULL pop | clock 對 empty |
| hit、miss | 時鐘再加一次固定 key 的 hash lookup。key 1 預放，key 2 保持不存在 | 各對 clock，再比較 hit 對 miss |
| count | 只統計各點觸發次數及成功 pop | count 對 empty，辨識計數器本身的影響 |
| countclock、counthit、countmiss | 在前述微型操作上附加計數，後兩組另查驗實際 hit/miss 是否符合預期 | 各與未加計數版本配對，觀察每筆 I/O 的觸發率變化 |
| G2、G3 | 同一份指標關聯與 ring 匯出程式，分別用 kernel 及 bpftime | G3 對 G2，保持事件處理一致 |
| G4 | bpftime 直接聚合全部 request 及 notification 直方圖 | G4 對 G3 衡量更改聚合路徑的整體影響 |
| G5_64 | bpftime 同樣掛全部點，以成功 pop 與有效 notify 各自每 64 次選一次 | G5_64 對 G4，估計選取可省的工作 |

1. **先確認處置真的有差異。** 查看 `.build/objects.json`。對每個 hook，empty 無 helper、clock 只有 helper 5，hit 與 miss 依序呼叫 5 和 1。loader 在開始前讀回既有 key，也驗證另一個 key 不存在。看 `tracer.log` 的 link 數、agent 成功訊息及 companion 的 `bad=0`。未計數的微型組保留乾淨的熱路徑，沒有逐站次數，報表留白。
2. **核對總成本。** 在 `paired.csv` 取出同一 block、round、QD、delay、backend 的處置 T 和參考 B。令 `L(T,B) = 100 × (1 − IOPS_T / IOPS_B)`，`P(T,B) = 100 × (p99_T / p99_B − 1)`。正值表示效能變差，負值保留。同步報告原始 IOPS、µs、`delta_io_cpu_ns_per_io` 和 `delta_calls_per_io`。額外的時間讀取也可能改變每筆的呼叫次數。
3. **量化剩餘成本。** `sampling_cost.csv` 的 `recovery_pp = L(G4,G0) − L(G5_64,G0)`，另列 `guest_p99_recovery_us`、`io_cpu_recovery_ns` 與實際選取比例。正的 recovery 表示取樣有幫助。當兩個損失都穩定為正且 G4 遠離零時，才討論剩餘比例。例子中的 24% 到 19% 是 5 個百分點，19/24 約為 79%。這是簡報概算，應以每輪資料更新。
4. **檢查替代說法。** 若 clock 或 lookup 相對參考的 CPU 差異很小，就不能把殘餘損失主要歸因於該操作。若 CPU 增加但 IOPS 影響只在低 delay 出現，較符合負載依賴。若計數版與純版的方向不一致，報告量測本身的影響並查 E3。固定 key 的命中測試沒有重現動態指標的 cache locality。不可加總多個 IOPS 百分比，也不可將它們直接換算成每次 helper 的奈秒成本。

## Experiment 3　受控增加處理工作，檢驗批次回饋

**可否證假設。** 同一組 hook 下，在成功 pop 後增加處理工作，可能改變 guest 累積請求的速度以及 QEMU 通知節奏。若批次是關鍵路徑，與 QD1 相比，QD32 的事件比和每筆 IRQ 應有較明顯的變化。方向可能相反，必須保留符號。先指定主比較為零後端延遲下 32 次對 0 次，8 次作為中間檢查。

```bash
# 已跑合併批次 main23 可直接分析，無須再測
bash "$L/run.sh" analyze "$R/main23" --report "$R/check23"
# 只跑 E3 的獨立流程如下。建議短測也包含兩個深度
# bash "$L/run.sh" quick --experiments 3 --depths 1,32 --out "$R/q3"
# bash "$L/run.sh" full --experiments 3 --out "$R/only3"
```

E3 單跑共 9 組，full 為 270 次。G0、G2、G3 供 guest 參考，另有下表兩條系列。**工作量的單位是 helper 呼叫次數**，不假設每次呼叫固定耗時。

| 觀測方式 | 0 次 | 8 次 | 32 次 | 能檢驗的現象 |
|---|---|---|---|---|
| 計數器 | count | count8 | count32 | 不產生時間分布時，增加工作是否改變事件比、IRQ 與 guest 表現 |
| 完整直方圖 | G4 | hist8 | hist32 | 相同劑量下的 stage p99、事件比和 guest 表現 |

1. **控制處置位置。** `extra_work()` 在每次成功 pop 後讀 0、8 或 32 次 `bpf_ktime_get_ns`，NULL pop 不執行。hist 系列的額外工作位於 pop 時間戳之後、寫入 inflight 之前。檢查編譯後 `on_pop_ret` 的時鐘呼叫數，count 系列為 0、8、32，hist 系列為 1、9、33。兩系列內都固定站點、queue、IOThread、fio 種子和 workload。
2. **檢查處置強度。** 先看 `io_cpu_ns_per_io`、`io_cpu_pct` 和 `calls_per_io`，確認增加工作是否真的消耗了較多 IOThread 時間。若 CPU 差異被噪聲蓋過或 IOThread 長期飽和，不能以沒有檢出變化推論沒有回饋。`count vs G0` 包含 runtime、hook 和計數的總影響。若有 E2 的 empty，再估 `count vs empty`。
3. **觀察批次和獨立邊界。** 每輪同時報告 `pop_per_kick`、`push_per_notify`、`irq_per_io`、`exits_per_io`。兩種事件比都使用實際 hook 進入次數，通知的分母為所有 deferred callback。對照 guest IRQ，分別記錄每個 IRQ 向量的前後值。KVM exits 涵蓋所有退出原因，無法單憑總數標定 virtio 所佔份額。host-wide 計數存在其他 VM 時放棄該段的 exits 推論。缺值保留空欄，不能補零。
4. **比較深度交互作用。** 對每輪、每一 delay、每條系列，先算 `Δ_q = M(q,32 次) − M(q,0 次)`，再算 `D = Δ_QD32 − Δ_QD1`。`e3_depth_interactions.csv` 同時含 8 次的對照。以 `qd32_minus_qd1_delta_irq_per_io` 為主要獨立指標。原始指標用同一單位。若比較 `iops_loss_pct` 或 `p99_increase_pct`，先用各深度的 0 次為基準，再相減，單位為百分點。看每輪散點與 `e3_interaction_summary.csv`。
5. **解釋時避開機械性延長。** `p2s` 直接包含新增工作，即使沒有回饋也可能拉長。重點看沒有直接插入處置的 `s2d`、批次比、IRQ、guest IOPS 和 p99 是否共同改變。`s2d` 也包含事件迴圈派送，不能解讀成純 SSD service time。
6. **決定是否支持機制。** 若 QD32 的兩條系列都呈現隨工作量變化的事件比，guest IRQ 方向合理，並在 QD1 減弱，可主張觀察到與批次回饋一致的跡象。若只有 p2s 或 CPU 上升，應縮限為直接追蹤成本。若只在 hist 系列出現，要討論記帳與負載交互作用。即使以上現象都成立，也不能宣稱已估計整條因果中介路徑，或每一個 VM exit 都由通知造成。

## Experiment 1　同一條 trace 的選取誤差

1. 使用 `full --experiments 1,4`。QD1 和 QD32 各跑五輪，延遲固定 0 ns。每輪打亂 G4、capture、G5_4、G5_16、G5_64。固定 262,144 筆 4 KiB 讀，quick 為 16,384 筆。因 guest merge，應以成功 pop 數作為實際母體。若 notification 的尾部樣本過少，可事先指定 `--reads 1048576` 並另建批次。
2. capture 在 G4 的直方圖路徑上增加 ring 匯出。只保存計時區間，最多 `2 × reads + 2048` 筆。每筆為七個 little-endian uint64，共 56 bytes。第一個值沿用 A1 的 `EV_REQ=0` 或 `EV_NOTIFY=1`，第二個值為各自序號。request 接著是 k、p、s、d、u，notify 為最後 push、notify、三個 0。抽樣依成功 pop 順序，不能依完成順序。notification 使用獨立的有效通知序號。
3. 重播先核對紀錄數、獨立序號連續、時間戳單調，並把原始資料重建成六個各 480 格的直方圖，與 BPF 全部逐格相等才接受。每個 N = 4、16、64 列舉相位 r = 0 到 N−1，保留 `X[r::N]`，另用固定 seed 無放回等量隨機抽樣。不同 request 階段重用同一組隨機索引。隨機對照每相位一組，若要研究極端分布應另增加重抽次數。
4. 同一 trace 的精確 p99 用第 `ceil(0.99 × n)` 個順序統計量。`e1_phases.csv` 保留週期與隨機的有號差，以及樣本量。`e1_phase_spread.csv` 各輪報告相位的最小、最大與絕對差中位數。64 個相位彼此相關，統計單位仍然是獨立 VM 輪次。若週期與隨機分布相近，不宣稱取樣與批次同步。
5. 線上 G5 的實際相位為 `(−before.pop) mod N`，通知為 `(−before.eligible) mod N`。在 `e1_decomposition.csv` 用同一種直方圖估計器形成下式。C 是完整 capture，S 是以線上起點回放的 capture，O 是另一輪線上 G5，H 是同輪配對的 G4。各項用 ns 表示。

```text
O − H = (S − C) + (O − S) + (C − H)
          選取       跨執行      額外記錄與執行差異
```

第一項隔離同一串事件的選取效果。第二項含排程、merge、批次和執行間噪音。第三項用於辨識 capture 參考本身的成本。另查 `capture vs G4` 的 IOPS 和 p99，並對照不同輪 G4 的分散程度。跨執行項不能直接當成因果估計。G0 沒有可見的內部時間線，以上比較不能重建未受干擾的 stage 真值。

## Experiment 4　視窗差與分桶差

- 與 E1 共用同一批次資料。單獨 `--experiments 4` 只跑 G4、capture。`before.txt` 是暖機結束，`after.txt` 是 fio 完成，`whole.txt` 是關機後。主分析用差分，生命期值包含開機、暖機及關機的完整事件。邊界清除未消耗的 push 和 kick，故此處 whole 是本套件的生命期對照，無法逐位元複製舊版 A1。
- 用 `stages.csv` 比較 G4 每一輪的 `timed_n`、`whole_n` 和 `whole_vs_timed_pct`。如生命期有逆序、掉事件或 map 等錯誤，`whole_valid=False`，不算此項差值。`whole_partial` 記錄生命期中未形成完整事件的次數，含可能的裝置探測請求，須查核後才可解釋。計時期間的 partial 會使 trial 失敗。
- `e4_precision.csv` 只用 capture 計時視窗的相同樣本，分別算精確 p50、p99 以及本套件 histogram 的桶內線性插值。本套件每個 2 的冪次切 16 格，單格相對寬度 3–6%。原 A1 切 4 格，寬度 14–25%，與舊簡報的取樣差異同量級。`a1_hist_p99_ns` 與 `a1_p99_error_pct` 用同一批資料重算 A1 分桶，可量化舊結果的分桶誤差。`p99_error_pct = 100 × (hist_p99 − exact_p99) / exact_p99`。若量化差與觀察到的 G4 對 G5 差距同量級，論文必須將分桶不確定性列為限制，並優先報 exact replay。
- p99 落在最後無上界桶、分母為零或無樣本時，不填造估計。`tail_small` 指 n 小於 1,000，名義上最高 1% 不足十個樣本。這是提醒，不是統計保證。對稀疏的 p2n 應報 sample count，預先規劃較長記錄或放棄尾端推論。

## Experiment 5　外部效度與雙佇列驗收

1. 在 SSD 上建立專用完整檔案，按照 [執行手冊](README.md) 核對來源、型號、容量與權限。結果與系統碟盡可能放到其他裝置。記錄介面、檔案系統、溫度、韌體、加密或快取層，測試期間避免其他工作讀寫同一 SSD。程式記下 findmnt、lsblk 和檔案雜湊，裝置實際連線及溫度需由實驗者核對。
2. 同一輪、深度與 seed 下交錯兩種後端，各自跑 G0、G2、G3、G4、G5_64。第一組用 null-co 0 ns，第二組為唯讀 raw image，file 設 `cache.direct=on`、`aio=native`，guest 仍為 libaio direct read。不同後端差異包括 QEMU driver 與 host storage stack，不能解讀成純介質效果。
3. 先報每組的絕對 IOPS 和 guest p99 µs，再各自除以本後端同輪 G0。`raw_minus_null_iops_loss_pp` 是兩項相對損失之差，正值表示 raw 損失較大。`raw_minus_null_p99_cost_us` 是兩個絕對延遲增量的差。相對損失縮小時，仍須檢查絕對時間是否可觀。只能外推至測過的設備、佇列設定與讀取工作負載。
4. `--mq-check` 額外使用 raw、兩個 queue、兩個 fio job，各 QD16 並分別安排至 guest CPU 0、1，共用同一 IOThread。記錄 `virtqueue_pop` 入口的 queue 指標，再將成功回傳的 element 與 push 的 queue 指標配對。兩條 queue 都必須有活動、各自 pop=push、總和等於 reads 且 `wrong_q=0`。q0 和 q1 依首次觀察命名。通過只涵蓋指標身分，不涵蓋多 IOThread、per-queue kick、通知或延遲歸因。mq 不納入單 queue 的效能配對。

## 報表與統計規格

分析會依實際執行的實驗產生英文 `paper-results.md`，可用來對照初稿缺少的數據。先在 `audit.json` 確認批次標記、警示與缺漏，再從表內的條件回查各張 CSV。表中的 n 是該項有數值的輪數。機制推論須同時核對單輪方向和外部指標。

- `runs.csv` 保存每 trial 的數值。`summary.csv` 為各條件各組摘要。`paired.csv`、`paired_summary.csv` 先在同輪內做差或取比再跨輪統計。`delta_*` 的符號是處置減參考，`iops_loss_pct` 另改成正值表示損失。圖上的點是各輪或標明的相位，短橫線與曲線表示中位數。CSV 同時提供平均、中位數和樣本標準差。
- 完整數值達五輪才提供以輪為單位的平均值 95% Student t 區間 `low95`、`high95`。小樣本不使用百分位 bootstrap，模擬中五輪的實際涵蓋率只有約 85%。五輪屬初步估計，t 區間會偏寬。主要比較建議至少十輪。若關鍵比較方向跨輪反覆或跨零，事先指定獨立重複批次，例如 `--rounds 10`，保留原批結果。不能把同輪數十萬次 I/O 當作數十萬個獨立樣本。
- 不跨不同工作負載、計數器範圍、硬體版本、觀測單位或批次合併。先報所有預先指定的主比較，再將其他格標成敏感度分析。若有大幅度基線漂移，檢查 G0 隨輪次的趨勢、CPU 策略和背景活動。若無法解釋，另開完整重複批次，保留可疑資料與原因。
- 論文圖至少包含 E2 的 guest 損失和 CPU、E3 的兩深度事件比與 IRQ、E1 的相位對照、E4 的誤差及 E5 的絕對與相對成本。`FULL` 是命令模式，非發表保證。發表前應逐一核對版本、設定、訊號與缺值、分析單位、足夠重複次數和原始資料存取方式。`QUICK`、`SYNTHETIC TEST` 和 `PARTIAL` 僅供診斷。
