# baseline：在我們的機器上重現論文 Table 3

用 bpftime 自帶的三個 microbenchmark（`benchmark/uprobe`、`benchmark/syscall`、`benchmark/mpk`）量每次觸發的成本，跟論文 Table 3 對照，也當作 A、B 實驗的預期值。正式數字一律由 `vmm-ext/run_batch.sh` 產生，跟 A、B 同一個 build、同一批次。

| 檔案 | 用途 |
|---|---|
| `run_rounds.sh` | 分輪跑三個 benchmark，釘在 P-core，奇數輪正序、偶數輪反序（`BENCH_ORDER=reverse`） |
| `summarize_results.py` | 把一次執行整理成跟 Table 3 對照的 Markdown 表 |
| `plot_baseline.py` | 畫 `fig_table3.pdf` 和 `fig_mpk.pdf`（SciencePlots IEEE 樣式） |
| `drift.py` | 比較同一批次前後兩次基線，差距超過 5% 標記為 DRIFT |

## 單獨執行

```bash
sudo ROUNDS=6 ./vmm-ext/baseline/run_rounds.sh          # 結果在 results/baseline/<時間>/
python3 vmm-ext/baseline/plot_baseline.py results/baseline/<時間>
```

需要先編好 `build/`、`build-mpk/`（同一組 cmake 參數，`build-mpk` 多加 `-DBPFTIME_ENABLE_MPK=1`），以及 `make -C benchmark test`、`make -C benchmark/uprobe`、`make -C benchmark/syscall`。

## Table 3 的換算方式

| Table 3 的列 | 換算 |
|---|---|
| Uprobe、Uretprobe | 直接使用 |
| 記憶體讀寫、hash map 操作 | （該函式時間 − 一次 uprobe）÷ 1000，因為每次觸發會呼叫 helper 1000 次 |
| Syscall tracepoint | 有追蹤的 syscall 時間 − 沒追蹤的 syscall 時間 |

把 repo 的 `benchmark/uprobe/example_results.md` 和 `benchmark/syscall/README.md` 的數字代入這些換算，可以得到論文 Table 3 的每一列，所以論文的數字應該是那兩次執行（筆電和 i7-11800H）算出來的。比較時只看方向和倍數。

## 對 benchmark 的修改

- `benchmark/syscall/benchmark.py`：清理時只砍 benchmark 自己的 process。原本會以 root 對全機符合 `victim`、`syscall`、`bpftime` 的 process 送 `kill -9`。
- 三個 `benchmark.py`：`BENCH_ORDER=reverse` 時交換比較組的先後順序，沒設定時行為不變。
