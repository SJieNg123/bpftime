# B 的 WSL2 開發數據（暫用）

**這裡的數字全部來自 WSL2 巢狀虛擬化，樣本也很少，只能拿來寫草稿、看圖的樣子，不能放進最終報告**（規格 1.1）。實體機的正式批次結果出來後，要整批換掉。整理過的說明與表格見 `../../REPORT-B-wsl-data.docx`。

共同環境：WSL2 kernel 6.6.87.2、AMD Ryzen 9 8940HX（無 pku）、bpftime a0afcb8 加參數改寫的修改、guest 內 fio 4 KiB randread、direct I/O、iodepth 1。每個子目錄的 `env.txt` 有完整設定，圖下方的小字也記錄了環境。

| 目錄 | QEMU | 內容 | 規模 |
|---|---|---|---|
| `qemu-9.2/b1exp-r1r3/` | v9.2.0 | B-1，R1–R3 交錯執行 | 1 輪，每段 150 秒，每 15 秒改一次；每種 8 次 |
| `qemu-9.2/b1exp-r4/` | v9.2.0 | B-1，R4 | 同上，但是另外一次執行，沒有和 R1–R3 交錯 |
| `qemu-9.2/c1-iothreads/`、`c1-no-iothreads/` | v9.2.0 | C1，有／無 iothread | 1 輪；vCPU 1、4、8 各一段，每段 attach、detach 各 5 次 |
| `qemu-9.2/c2/` | v9.2.0 | C2 | 4 台 VM，2 輪，每組 15 秒 |
| `qemu-11.1.4/` | v11.1.4 | 每支腳本的短版驗證 | B-1 每種 2 次；C1 只測 2 vCPU；C2 只有 2 台 VM、1 輪、每組 10 秒 |
| `smoke.md`、`t7*` | v9.2.0 | 正確性、機制、T7 | 見 `smoke.md` |

不能用的兩筆：

- `qemu-9.2/b1exp-*` 的殘餘開銷（`residual.csv`）：各段的基準 IOPS 從 576 到 3,709 不等，雜訊遠大於要量的差異。
- `qemu-9.2/c2/` 第 2 輪的 N2：四台 VM 同時掉約 63%，包括沒被追蹤的 VM，比較像 WSL 主機當時的干擾。

每段的原始延遲 log（`lat.log`、`fio.json`）沒有放進 repo，留在開發機的 `~/results/`。
