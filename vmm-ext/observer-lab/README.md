# QEMU Observer Effect 實驗套件

**只要代跑的話，請看 [RUN-LAB.md](RUN-LAB.md)，照順序執行即可。** 這份文件說明套件內容和各實驗的單獨執行方式。

包含 E1 到 E5 五個實驗。以 [SJieNg123/bpftime fcfdde74](https://github.com/SJieNg123/bpftime/tree/fcfdde74a91bbb03f81480ce8489f3cf946b6fbf/vmm-ext) 為基準。使用同一個 repo 裡 A1 的事件定義、libbpf、vmlinux.h、SSH helper 和 fio job。程式不會改寫 A1 原始碼、QEMU 或 runtime。

## 一個指令跑完全部

[run_paper.sh](run_paper.sh) 會依序執行 E2、E3、A 線原本的 G0–G5 矩陣（含 G1）、E1、E4 與 E5，最後把結果打包成一個 `tar.gz`。在 repo 根目錄執行：

```bash
bash vmm-ext/observer-lab/run_paper.sh check
bash vmm-ext/observer-lab/run_paper.sh setup      # 環境不齊才需要
bash vmm-ext/observer-lab/run_paper.sh quick
bash vmm-ext/observer-lab/run_paper.sh full --ssd /mnt/ssd/observer-lab.raw
```

`full` 會自己開一個名為 `paper` 的 tmux，SSH 斷線不影響執行。輸入一次 sudo 密碼後就不需要再操作。

任何步驟出錯都只記錄，不會終止整批。單次試驗失敗會重試，仍失敗就跑下一個。某一項連續 20 次失敗、磁碟已滿或 SSD 映像被改動時，跳到下一項。全部跑過一遍後，再自動補跑不完整的步驟一次。斷電或重開機後，重跑同一個指令就會接續。沒有 `--ssd` 會略過 E5。

結果目錄必須是新的，或由同一版腳本建立。第一次執行會把腳本版本、輪數、SSD 路徑、QEMU 與 bpftime 的雜湊記在 `run-paper.settings`，之後不符就在開跑前拒絕。步驟標記為完成時，仍會由 [check_done.py](check_done.py) 核對每筆結果是否存在且未被改動，不符就重跑。腳本只修改自己建立的檔案與目錄。CPU 設定若無法還原，結束時會列出手動還原的指令。

A 線由 [run_a1.py](run_a1.py) 執行。它載入 repo 原本的 `observe/scripts/run_matrix.py`，不改原始碼，只加上和 E1–E5 相同的綁核、頻率設定、分塊順序與失敗重試。這批結果不應與舊的 A1 批次合併。A 的直方圖仍是原本的 128 格，窗口也包含暖機，階段延遲請以 E1–E5 為準。每次重試前，前一次的目錄會移到 `attempts/`，因為原程式會沿用失敗留下的 `hist.csv`。每次執行使用專屬的共享記憶體名稱，不再清除整台機器的 bpftime 暫存檔。續跑前核對核心、QEMU、bpftime、`a1_trace`、guest、矩陣與綁核是否和第一次相同。`a-summary` 的平均仍包含檢查未通過的執行，論文請使用 `a-audit` 中過濾後的數值。

以下各節說明套件內部的單獨執行方式。

- [實驗流程](PROTOCOL.md) 包含各組處置、分析公式、排除條件與可以支持的論點。
- [驗證紀錄](VALIDATION.md) 區分離線測試、Linux 功能測試與待完成的實體機量測。

## 已有專案與實驗機

預期 Ubuntu 24.04 x86-64、KVM、Python 3.10+、未移除符號的 QEMU 11.1.4、bpftime 已安裝到 `~/.bpftime`，且專案 guest 映像已有 fio。請使用專用實驗時段，關掉同機其他 VM，避免和原本的 `run_batch.sh` 同時執行。以下假設 repo 位於 `~/src/bpftime`，請依現有位置替換。

```bash
cd ~/src/bpftime
sudo apt-get install -y python3-numpy python3-matplotlib
L=vmm-ext/observer-lab
(cd "$L" && sha256sum -c SHA256SUMS)
R="$HOME/observer-results"
mkdir -p "$R"
bash "$L/run.sh" test
bash "$L/run.sh" full --experiments 2,3 --plan
bash "$L/run.sh" quick --experiments 2,3 --out "$R/quick23"
```

`test` 會執行 40 項檢查，包含暫存合成資料、封裝的 Linux 追蹤紀錄與 fio JSON 回放。`--plan` 僅列出工作量與執行順序。兩者都不用 sudo，也不會啟動 VM。若雜湊不符，表示有檔案被改過，請用 `git restore vmm-ext/observer-lab` 還原。

`quick` 與 `full` 會先以一般帳號編譯、檢查 ELF 內的 helper 呼叫，再透過 sudo 以一致權限執行所有組別。先確認 checkout、binary 與 VM 可信。每個批次啟動前，核心 uprobe 與 bpftime userspace 的合成掛載測試都必須通過。`quick23` 會跑 QD32、0 ns、一輪，每組暖機 2 秒再量 4 秒，合計 18 次開機。完成後先讀 `reports/<時間>/audit.json`，接著檢查 `runs.csv`、`paired.csv`、`sampling_cost.csv` 及 E2、E3 圖。單輪結果只適合驗收。

| 需求 | 指令或旗標 |
|---|---|
| 不開 VM，獨立測試兩個 runtime | `bash "$L/run.sh" fixture --out "$R/fixture"` |
| 預檢整批配置 | 在 quick 或 full 加 `--preflight-only`。準備好之後用相同參數去掉此旗標並加 `--resume` |
| 調整預設路徑 | `--qemu`、`--bpftime-dir`、`--guest`、`--ssh-key`、`--port`，建議使用 shell 展開過的絕對路徑 |
| 巢狀 KVM 開發機 | 只能執行 `quick --nested-smoke`。full 會拒絕系統報告的虛擬化環境 |
| 指定核心 | `--pin 2,4,6,8,10` 依序為 IOThread、vCPU 0、vCPU 1、loader、QEMU 主迴圈，須在不同實體核心。`--no-pin` 交給系統排程 |
| 自行管理頻率 | `--keep-cpu-policy` 不更動 governor 與 turbo |
| 失敗重試次數 | `--attempts 3` 為預設值 |
| 缺少 exits 計數器 | 先確認 `sudo ls /sys/kernel/debug/kvm`。E3 預設要求可讀資料。接受缺值才用 `--allow-no-exits` |
| 查看參數 | `bash "$L/run.sh" full --help` |

預設使用 `~/src/qemu/build/qemu-system-x86_64`、`~/.bpftime`、`~/vmm-images/guest.qcow2`、`~/.ssh/id_ed25519` 和 localhost TCP 2222。SSH 沿用專案的本機 snapshot helper。實驗機要有足夠的 `/dev/shm` 空間、可用的 SSH 金鑰、kernel BTF、debugfs、uprobe 權限和 KVM。

### 只跑其中一個實驗

五支入口都接受 `quick`、`full`、`--plan`、`--out` 等參數。省略模式會使用 quick。下列命令用於獨立驗收。正式測量若要共用相同對照組，請用後面的合併批次。

```bash
bash "$L/exp2.sh" quick --out "$R/q2"
bash "$L/exp3.sh" quick --depths 1,32 --out "$R/q3"
bash "$L/exp1.sh" quick --out "$R/q1"
bash "$L/exp4.sh" quick --out "$R/q4"
# 準備好下節的專用唯讀測試檔才執行
bash "$L/exp5.sh" quick --raw-image "$SSD" --mq-check --out "$R/q5"
```

## 全新實體機

已有環境可跳過。先依 [專案安裝文件第 0–1 節](https://github.com/SJieNg123/bpftime/blob/fcfdde74a91bbb03f81480ce8489f3cf946b6fbf/vmm-ext/README.md) 安裝編譯相依套件並確認 `kvm-ok`。額外安裝 `python3-numpy python3-matplotlib`。下列指令假設 `~/src/bpftime`、`~/src/qemu`、guest 與 bpftime 安裝位置可供這次新建。在共用機器請先確認不會動到其他人的安裝。

```bash
mkdir -p ~/src
cd ~/src
git clone https://github.com/SJieNg123/bpftime.git
cd bpftime
git submodule update --init --recursive
bash vmm-ext/common/build_qemu.sh
cmake -Bbuild -DCMAKE_BUILD_TYPE:STRING=RelWithDebInfo \
  -DBPFTIME_LLVM_JIT=1 -DBUILD_BPFTIME_DAEMON=1 \
  -DLLVM_DIR=/usr/lib/llvm-18/lib/cmake/llvm
cmake --build build --config RelWithDebInfo --target install -j8
# 確認已準備實驗專用 SSH 金鑰。以下腳本預設讀 ~/.ssh/id_ed25519.pub
bash vmm-ext/common/make_guest_image.sh
```

回到上節執行短測。這份套件以 `fcfdde74` 的 `observe/` 和 `common/` 核對過，兩者若有不同，`check` 會提示。原專案 [VERSIONS.md](https://github.com/SJieNg123/bpftime/blob/fcfdde74a91bbb03f81480ce8489f3cf946b6fbf/vmm-ext/VERSIONS.md) 另列 `batch-1`，舊版安裝說明又提到 `a-vmware-ok`。已確認 `batch-1` 為 `944aa4d1`，與本次基準相差六個提交，觀測線與共用目錄無檔案差異。重算舊批次以當時的 `env.txt` 為準，不應直接假設這三個版本相同。

## 正式執行

建議在 tmux 中執行。每次使用新的輸出路徑，結果放到獨立於程式與測試 SSD 的磁碟。記下 NUMA 與背景負載。

**程式會在整批期間把所有 CPU 的 governor 設為 performance 並關閉 turbo，結束、Ctrl+C 或終端機斷線時還原。** 原值先寫入 `cpu-policy.json`。若程序被 `kill -9` 或斷電，用 `--resume` 續跑，結束時會還原該檔記錄的原值。批次中途若設定被改動，該次作廢，程式重新設定後繼續。

程式也會把 IOThread、兩個 vCPU、loader 和 QEMU 主迴圈各綁在一顆獨立實體核心。混合架構只選 P-core，i7-14700K 預設為 CPU 2、4、6、8、10。SSH 與排程程式使用其餘 CPU。計時窗口前後都會核對所有 QEMU 執行緒與 loader 的綁核結果，選用的 CPU 記在 `environment.json` 的 `pinning`。預設順序為 2、3，再 1、4，最後 5。每組也可以單獨執行，如 `--experiments 3`。

```bash
cd ~/src/bpftime
L=vmm-ext/observer-lab
R="$HOME/observer-results"
bash "$L/run.sh" full --experiments 2,3 --rounds 10 --out "$R/main23"
bash "$L/run.sh" quick --experiments 1,4 --out "$R/quick14"
bash "$L/run.sh" full --experiments 1,4 --out "$R/main14"
```

E2、E3 是主要比較，建議如上跑 10 輪，共 1,080 次。省略 `--rounds` 為五輪 540 次。若要先驗證研究方向，可跑 `full --experiments 2,3 --lat-ns 0 --out "$R/pilot23"`，含兩深度、五輪，共 180 次。這是五輪 540 次的一部分。使用者自行決定是否用其他延遲做後續驗證，避免把同一批樣本重複計入。

### E5 的唯讀 SSD

先選一個確實位於 SSD 的已掛載檔案系統，核對剩餘空間、寫入預算與使用權。`/mnt/ssd` 是示例。請勿傳入 `/dev/nvme*` 或任何 block device。

```bash
SSD=/mnt/ssd/observer-lab.raw
findmnt -T "$(dirname "$SSD")"
lsblk -o NAME,TYPE,MODEL,ROTA,TRAN,SIZE,MOUNTPOINTS
python3 "$L/prepare_ssd.py" "$SSD"
# 等 SSD 溫度回穩再開始
bash "$L/run.sh" quick --experiments 5 --raw-image "$SSD" --mq-check --out "$R/quick5"
bash "$L/run.sh" full --experiments 5 --raw-image "$SSD" --mq-check --out "$R/main5"
```

只有 `prepare_ssd.py` 會寫入測試檔，且只建立全新檔案，使用隨機內容寫滿 8 GiB 並同步至磁碟。有既有、已完整初始化的專用 8 GiB 普通檔案可跳過建立步驟。E5 的 file 與 raw node 都以唯讀開啟，guest 檢查裝置唯讀、容量和 serial，所有 fio 都用 `--readonly`。批次前後比對檔案 SHA-256。檔案配置檢查無法單獨證明下層是實體 SSD，需核對掛載及裝置拓撲。`--mq-check` 增加兩個 queue 共用一個 IOThread 的指標對帳測試。

### 一次排完五組

若 SSD 已備妥，以下整批命令可取代上述三段，不用重複跑。若缺 SSD，2、3 與 1、4 可獨立完成。

```bash
bash "$L/run.sh" quick --experiments all --raw-image "$SSD" --mq-check --out "$R/quick-all"
bash "$L/run.sh" full --experiments all --raw-image "$SSD" --mq-check --out "$R/main-all"
```

| 批次 | quick | full | full 的組成 |
|---|---:|---:|---|
| 2、3 | 18 | 540 | 18 組共用基線 × 2 深度 × 3 延遲 × 5 輪 |
| 1、4 | 5 | 50 | 5 組 × 2 深度 × 5 輪，固定讀取筆數 |
| 5 | 10 | 100 | 5 組 × 2 後端 × 2 深度 × 5 輪 |
| 5 額外雙佇列驗收 | 1 | 5 | 僅 raw、QD32 |
| 合計含雙佇列 | 34 | 695 | 每格重開 snapshot VM |

full 預設每格暖機 10 秒。E2、3、5 正式量測 30 秒，E1、4 每次讀 262,144 筆。完整批次含雙佇列的固定計時部分為 7 小時 18 分 20 秒，還要加 695 次開關機、固定筆數讀取、編譯、驗收與分析。請用 quick 的牆鐘時間估計實機時段。E1、4 的 `window.bin` 總上限約 281 MiB，另預留 log、套件與 VM 暫存空間。

## 讀取結果

每個完成批次的 `reports/<時間>/` 內先讀 `audit.json`，確認試次完整、計數器範圍與所有警示。接著開啟 `paper-results.md`，這是根據該批次 CSV 產生的英文表格，包含絕對量測、配對差、實際輪數與可估計的區間。圖檔提供 PNG 與 PDF。依實驗組合只會輸出有資料的部分。缺值不能解讀為零。正式引用前須逐項核對原始結果、硬體和設定。

## 停止、續跑與重算

Ctrl+C 停止本批建立的 process group。每次使用不同 `BPFTIME_GLOBAL_SHM_NAME`，沒有全機 pkill 或共用目錄萬用字元清除。完成的 trial 附資料雜湊。

單次失敗會把整個目錄連同 `failure.json` 移到 `attempts/`，等 10 秒後重試，最多三次。仍失敗就記為缺漏，繼續跑下一個。重試只看有效性檢查，不看效能數值。各組失敗次數列在 `audit.json` 的 `failed_attempts`，論文要一併報告。最後若有缺漏，報表標為 PARTIAL，用相同參數加 `--resume` 只會補跑缺的 trial。CPU 設定被其他程式改掉時，該次作廢並重新設定。連續三個 trial 失敗後，每個只試一次並拉長間隔。連續 20 個失敗、磁碟已滿或 SSD 映像被改動時，這個批次才停止。續跑時先跑還沒試過的 trial。

續跑只跳過通過驗證的 trial。硬體、版本、套件或參數改變時使用新批次。

```bash
bash "$L/run.sh" full --experiments 2,3 --rounds 10 --out "$R/main23" --resume
bash "$L/run.sh" analyze "$R/main23" --report "$R/reanalysis23"
# 僅供除錯，缺輪次的報表標註 PARTIAL
bash "$L/run.sh" analyze "$R/main23" --partial --report "$R/diagnostic23"
```

重算採用一般帳號，也可以在 Windows 用 `python analyze.py <batch> --report <新目錄>`。`--plan --out` 只會寫計畫，實跑請另指定新資料夾。不可從 quick 續成 full。

## 追溯舊簡報

舊 A1 資料與本套件分開處理。取得 `a_raw` 後先用與該批相同版本的 A1 parser 產生 `runs.csv`，再執行以下指令。若只有舊 `a_summary/runs.csv`，可省略 `--raw`，報表將記錄未複核原始資料。

```bash
B="$HOME/batch/實際批次目錄"
python3 vmm-ext/observe/scripts/parse.py "$B/a_raw" --out "$R/old-parsed"
bash "$L/run.sh" audit-a1 "$R/old-parsed/runs.csv" --raw "$B/a_raw" --report "$R/old-audit"
```

`a1_trials.csv` 列出 600 個預期試次及剔除原因，`a1_cells.csv` 同時列出依 status、依檢查結果過濾的比值及逐輪配對值，`a1_paired.csv` 保留可配對試次。若同層有 `stages.csv`，`a1_sampling_pooled.csv` 可回查舊圖中的 G5 與 G4 p99 差異。若提供原始批次，`a1_sampling_pairs.csv` 將以通過檢查的逐輪 `hist.csv` 分別重算。兩者都可能包含暖機和開關機流量。版本、漂移、舊啟動流量設定與投影片對應仍需用 `env.txt`、`blocks.tsv`、`drift.md` 和原圖來源確認。這個工具不會從合併直方圖推測事件順序。

## 常見問題

| 症狀 | 檢查 |
|---|---|
| Kernel 或 user fixture 中止 | `fixtures/<時間>/<runtime>/test.log` 及各組 `loader.log`、`target.log`。確認 bpftime 安裝、clang、libbpf、共享記憶體與 kernel 權限。獨立 fixture 的路徑直接從 runtime 開始。 |
| SSH 或 VM 不通 | 檢查 `qemu.log`、`serial.log`、`guest.log`，核對映像、金鑰、轉發埠、slirp、KVM。 |
| 探針、計數或相位不符 | 比對 `before.txt`、`after.txt`、`measurement.json`。排查背景讀取、queue 數、agent 掛載、ring 掉事件，修正原因再跑。 |
| 缺少 VM exits | 檢查 debugfs。若保留缺值，論文中不推論 VM exit 的變化。 |
| E5 MQ 驗收失敗 | 查 `q0pop/q1pop`、`wrong_q`、guest CPU 與 IRQ。單佇列可另建未帶 `--mq-check` 的批次。 |
| `CPU pinning lost` 或找不到執行緒 | 確認 QEMU 為 11.1.4。查 `/proc/<pid>/task/*/comm` 應有 `CPU 0/KVM`、`CPU 1/KVM`、`IO io0`，並確認沒有其他服務改動 affinity 或 cpuset。 |
| 部分 p99 空白 | 查 `timed_n`、`top_bucket`、`tail_small`。沒有樣本或 p99 落入無上限尾格時保留缺值。 |
| 版本警告 | `environment.json` 記錄實際 commit 和雜湊。不同版本不要與既有批次合併。 |
