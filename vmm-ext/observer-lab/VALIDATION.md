# 驗證結果與適用範圍

**交付範圍為五組實驗程式和功能驗證。** Windows 端重算、離線 Linux 測試、兩套追蹤 runtime 與 guest fio 路徑分開驗證。下列次數只用來核對功能。還沒有在指定實體機上取得可用於投稿的 IOPS、p99、CPU、IRQ 或 VM exit 效應量。

## 第二版修改後的狀態（2026-12-22）

第二版改了排程、綁核與頻率設定、失敗重試、直方圖解析度和信賴區間。**下節的 Linux 紀錄屬於第一版，`validation/` 內的二進位雜湊與紀錄也未更新。** `common.h`、`probe.bpf.c`、`loader.c` 已改，第二版的 BPF 程式還沒有在 Linux 編譯或掛載。

| 第二版項目 | 目前驗證 | 尚待驗證 |
|---|---|---|
| 排程、重試、t 區間 | Windows 39/39 項測試通過，另有 1 項逾時保護只能在 Linux 執行，VM 以替身函式取代 | 實機過夜批次 |
| 直方圖 | 同一份 C 標頭以本機 gcc 編譯，201,444 個值與 Python 分桶全部一致。第一版擷取的 Linux 原始事件可用新分桶重播 | BPF verifier、bpftime JIT 及 fixture 掛載 |
| A 線包裝與單一腳本 | 用替身執行檔測過完整流程、接續、失敗與重跑。包裝層已載入 repo `fcfdde7` 的 `run_matrix.py` 核對 120 組設定與順序 | 真實 QEMU、sudo 與 tmux |
| 綁核與頻率 | 核心選擇以 i7-14700K 拓撲測試，設定與還原以暫存檔測試 | 真實 QEMU 執行緒與 sysfs |

正式批次會自動重新編譯並跑兩套 runtime 的 fixture，不通過就不會開 VM。請先跑 `fixture` 和 `quick --experiments 2,3`。

## 第一版實際驗證的內容

| 驗證層級 | 結果 | 核對方式 |
|---|---|---|
| 腳本與計畫 | 五個獨立入口及合併入口都能在 Bash 5.2.15 產生計畫 | [Linux 執行紀錄](validation/linux-suite.log)。E2、3、1、4、5 各自 full 為 420、270、50、20、100 次，合併共用對照後為 690 次，另加雙 queue 檢查共 695 次。這些是排程數 |
| 自動測試 | Windows Python 3.12 與 Linux Python 3.11.2 各 20/20 | [測試程式](test_lab.py) 涵蓋計畫、唯讀條件、計數、順序、相位、取樣、拒絕壞資料、檔案遭改動、續跑、舊版 A1 重算與缺輪次檢查。Linux 另用暫存檔驗證建立和拒絕覆寫 |
| 編譯與靜態檢查 | 19 個 BPF ELF 通過，8 支 shell 腳本通過 ShellCheck 0.10.0，Python 通過 Ruff 0.11.13 的 F、E9、B | [各程式的 hook 與 helper](validation/objects.json)、[原始碼和測試二進位雜湊](validation/build.json) |
| 核心 uprobe | 19/19 組掛載並完成已知事件流 | [核心紀錄](validation/kernel.log)、[擷取視窗](validation/kernel/after.txt) |
| bpftime userspace | 19/19 組，另加只有 agent 的對照通過 | [userspace 紀錄](validation/user.log)、[擷取視窗](validation/user/after.txt) |
| guest 實際讀取 | 5/5 組完成，讀取、合併、磁區與 IRQ 可回查 | [摘要](validation/guests.json) 及 [每次 fio 與 guest 快照](validation/guest/) |
| 分析與圖表 | 67 筆合成試次，0 缺漏。產生 15 份 CSV、1 份 audit JSON、英文結果表和 14 組 PNG/PDF 圖 | 兩深度、單輪，含雙 queue。每張圖和結果表標為 SYNTHETIC TEST。舊版 A1 稽核也只用合成紀錄測試 |

## 追蹤與重播

在 Windows 以 QEMU 11.2 開啟沒有網路介面的 x86-64 Linux 測試環境，採 TCG 軟體模擬、Debian kernel 6.1.0-50。使用 Zig 0.13.0 cc 交叉編譯、原專案 A1 標頭和 libbpf 標頭，執行時使用 Debian libbpf 1.1.2 與上游 [bpftime 容器](https://github.com/eunomia-bpf/bpftime/pkgs/container/bpftime) 的程式及函式庫。此處使用預先建好的 ELF。正式批次會在實驗機上使用當地的 clang、專案 libbpf.a 和已安裝的 bpftime 重建並重測。

兩套 runtime 都實際掛載至 [C 測試程式](fixture.c)。它產生 128 批、每批 4 筆請求，刻意反序完成。預期有 128 次 kick、640 次 pop 呼叫，含 128 次空回傳，512 次成功 pop 與 push、256 個讀取事件、256 個寫入事件及 128 次通知。此處的寫入事件只呼叫 C 測試函式，不對測試碟寫入。

| 檢查 | 核心與 userspace 均通過的條件 |
|---|---|
| 計數及配對 | 完整路徑 512 筆請求與 128 個通知。錯誤順序、無法完成配對、ring 掉事件、錯誤事件和 map 更新錯誤為 0 |
| 取樣 | 1/4 保留 128 筆請求和 32 個通知，1/16 為 32 和 8，1/64 為 8 和 2 |
| 原始資料 | 各自 640 筆 × 56 bytes，共 35,840 bytes。獨立檢查 request、notify 序號。依 pop 順序還原，6 個階段共 768 格直方圖逐格相等 |
| 雙 queue | 各 256 筆，按指標配對，跨 queue 錯配為 0。此測試不涵蓋多 IOThread |

[核心二進位資料](validation/kernel/window.bin) 和 [userspace 二進位資料](validation/user/window.bin) 均可用套件內的測試重播。微型探針依設計不增加計數器，通過條件為成功載入、掛載與未出現額外計數。ELF 靜態檢查及有計數器的伴隨組另行核對工作量。

## 主機啟停與視窗整合測試

[Linux 紀錄末段](validation/linux-suite.log) 的 10 組模擬流程均通過。實際呼叫 `hostio.trial`，涵蓋 G0、G2、agent、empty、counthit、G3、G4、hist32、G5_64 和 capture。測試會啟動與回收程序，檢查 runtime、共享記憶體、暖機與計時邊界、資料對帳和完成標記。可計數的組別各有 4,096 筆測試讀取、1,024 次 kick 和 1,024 次通知。capture 另通過回放。

這一層以產生已知函式呼叫的 C 程式扮演 QEMU，以本機測試通道模擬 SSH、fio 摘要和 IRQ 資料。kernel 與 bpftime loader、程序觀測、快照及驗證器使用實際程式。這層沒有驗證 SSH 連線、KVM exit 讀取或實體儲存。

## 另一次 Linux guest fio 測試

使用專案的 4 KiB randread 模板、fio 3.33、2 vCPU、單一 IOThread、8 GiB virtio-blk，停用 request merging 和 IOThread polling。每次暖機 1 秒，再固定讀 4,096 筆或依時間讀 2 秒。下表是各自一次功能測試的計數，不能跨列比較效能。沒有同時掛載 host 探針。

| 模擬後端 | QD | fio 讀取數 | guest block 讀取數 | request IRQ |
|---|---:|---:|---:|---:|
| null-co 0 µs，固定筆數 | 32 | 4,096 | 4,096 | 4,077 |
| null-co 100 µs | 1 | 1,254 | 1,254 | 1,254 |
| null-co 10 µs | 32 | 8,607 | 8,607 | 7,139 |
| 唯讀 raw 疊在 null-co | 32 | 6,164 | 6,164 | 6,075 |
| 唯讀 raw 疊在 null-co，雙 queue | 2 × 16 | 15,930 | 15,930 | 15,354 |

五個視窗都無合併，磁區增量等於讀取數乘以 8。最後一列兩個 IRQ 向量分別增加 8,382 與 6,972。唯讀模擬驗證裝置、queue 和 guest 行為。E5 的實體 SSD、host direct I/O 與 native AIO 路徑仍待測。

## 如何複驗

在 repo 根目錄，以一般帳號執行下列命令。前四行在不開 VM 的情況下驗證封裝、Python 測試與正式排程。最後一行會在目標 Linux 主機編譯，透過 sudo 於兩種 runtime 重新掛載至 C 測試程式。

```bash
L=vmm-ext/observer-lab
(cd "$L" && sha256sum -c SHA256SUMS)
bash "$L/run.sh" test
bash "$L/run.sh" full --experiments all --mq-check --plan
bash "$L/run.sh" fixture --out "$HOME/observer-results/fixture"
```

## 實體機尚待驗證的項目

1. 指定版本的 Ubuntu、專案 LLVM 18 組態、A1 Makefile、QEMU 11.1.4 符號、KVM 與 debugfs。需確定 exits 是該 VM、全 host 或缺值。
2. 用實際 SSH 金鑰、snapshot 映像和 QEMU 同時執行 tracer、guest fio 與 host 快照。先跑 [E2、E3 短測](README.md#已有專案與實驗機)，比對 CPU、事件比和 IRQ，確保正式時段有足夠資源。TCG 離線結果不能代替此步驟。
3. E1、E4 正式筆數下的 ring 容量、取樣尾端數量與 capture 額外負擔。E5 需核對 SSD 型號、儲存拓撲和溫度。舊 A1 批次的逐輪追溯仍缺原始紀錄。
