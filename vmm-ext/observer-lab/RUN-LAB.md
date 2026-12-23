# 在實驗機上跑論文實驗

給代跑的組員：照順序執行就能跑完全部實驗，不需要看懂程式。跑完把一個 `tar.gz` 傳回給 A 線負責人即可。

| 階段 | 時間 | 需要人在場嗎 |
|---|---|---|
| 建環境（機器上已經有就跳過） | 約 2–3 小時 | 偶爾看一下 |
| 短測 `quick` | 約 40 分鐘 | 開始時輸入 sudo 密碼 |
| 正式 `full` | 約 37 小時，建議借 2 天 | 開始時輸入 sudo 密碼，之後自己跑 |

時間是估計值。正式批次的組成是短測 40 分鐘、E2 和 E3 約 21 小時、A 線矩陣約 12 小時、E1 和 E4 約 1 小時、E5 約 2 小時。

> 這套程式做過離線測試和流程模擬，**還沒有在真的 KVM 機器上跑過**。所以一定要先跑 `quick`，把結果傳回來確認後再跑 `full`。

## 0. 機器條件

| 條件 | 怎麼確認 |
|---|---|
| 實體機，不是 VM | `systemd-detect-virt` 印出 `none` |
| Ubuntu 24.04、x86-64 | `lsb_release -a`、`uname -m` |
| 能用 KVM | `ls -l /dev/kvm`，而且 `groups` 裡有 `kvm`。沒有就執行 `sudo usermod -aG kvm $USER`，登出再登入 |
| 有 sudo | `sudo -v` |
| 空間 | `df -h ~` 至少 20 GB 可用。還沒建環境的話要 80 GB。E5 的 SSD 另外要 9 GB |
| 期間沒有別人在用 | `who`、`uptime`。別人的工作會讓數字失真 |

最好用原本跑 A 線的那台機器（i7-14700K）。不要用學校的共用伺服器，也不要和 `run_batch.sh` 或 B 線實驗同時跑。

## 1. 取得程式碼

機器上還沒有這個 repo：

```bash
mkdir -p ~/src && cd ~/src
git clone -b feat/observer-lab https://github.com/SJieNg123/bpftime.git
cd bpftime
```

已經有 repo：

```bash
cd ~/src/bpftime
git status --short          # 有自己改過的檔案，先處理好
git fetch origin
git checkout feat/observer-lab
git pull
```

之後的指令都在 repo 根目錄執行。repo 放在別的路徑也可以，腳本會自己找到。

## 2. 檢查環境

```bash
bash vmm-ext/observer-lab/run_paper.sh check
```

這一步不會改任何東西。最後印出「環境齊全」就跳到第 3 步。有「缺少」的項目就執行：

```bash
bash vmm-ext/observer-lab/run_paper.sh setup
```

`setup` 會安裝套件、編譯 QEMU 和 bpftime、建立 guest 映像。已經有的部分不會重做。中途失敗的話，排除原因後重跑同一行即可。

## 3. 短測

用 SSH 連線的話，先開 tmux，斷線才不會中斷：

```bash
tmux new -s quick
```

```bash
bash vmm-ext/observer-lab/run_paper.sh quick
```

一開始會問 sudo 密碼。跑完看到「全部完成」後，**把 `~/paper-results/quick.tar.gz` 傳回來，等確認沒問題再跑正式批次。**

想連 E5 一起測，就先看第 4 步，並在指令後面加上 `--ssd`。

## 4. 準備 SSD 路徑（E5 用）

E5 需要在 SSD 上放一個 8 GiB 的測試檔，腳本會自己建立。先找出哪個目錄在 SSD 上：

```bash
lsblk -o NAME,TYPE,MODEL,ROTA,TRAN,SIZE,MOUNTPOINTS
```

`ROTA` 是 0 的就是 SSD。選一個掛載在上面、自己可以寫入的目錄，例如家目錄就在 SSD 上時可以用 `$HOME/observer-lab.raw`。

- 要給**一般檔案的完整路徑**，不能給 `/dev/nvme0n1` 這種裝置。
- 檔案不存在才會建立，不會覆寫既有檔案。
- 沒有 SSD 就不要加 `--ssd`，E5 會略過，其他照跑。

## 5. 正式批次

把路徑換成第 4 步選的位置：

```bash
bash vmm-ext/observer-lab/run_paper.sh full --ssd $HOME/observer-lab.raw
```

腳本會自己開一個叫 `paper` 的 tmux，並在裡面問一次 sudo 密碼。看到 `selftest 開始` 之後，按 `Ctrl+b` 再按 `d` 就可以離開，也可以關掉 SSH。

時間不夠的話加 `--rounds 5`，總共約 26 小時。輪數要在第一次就決定，中途不能改。

## 6. 看進度

```bash
bash vmm-ext/observer-lab/run_paper.sh status
```

```bash
tmux attach -t paper
```

中間有錯誤是正常的，腳本會記錄下來、重試，然後繼續跑剩下的，不需要處理。

**跑的期間請不要：**

- 執行 `git pull`、切換分支或修改 repo 裡的檔案
- 更新系統、QEMU 或 bpftime
- 開其他 VM 或跑其他吃 CPU 的工作

## 7. 停止和接續

要停下來就 `tmux attach -t paper`，按 `Ctrl+C`。腳本會把 CPU 設定還原。

不管是自己停的、斷電還是重開機，**重跑一模一樣的指令就會接續**，已完成的不會重跑。如果 `paper` 這個 tmux 還在，先用 `tmux kill-session -t paper` 關掉，再重跑。

## 8. 回傳結果

跑完會印出每一項的完成數量和結果位置：

```text
~/paper-results/quick.tar.gz    短測
~/paper-results/full.tar.gz     正式
```

- 顯示「這些步驟仍不完整」：重跑同一個指令一次，只會補缺少的部分。仍然不完整就直接把 `tar.gz` 傳回來。
- **結果請不要 commit 進這個 repo**，repo 是公開的，檔案也很大。用雲端硬碟傳。

## 9. 會動到機器的什麼

| 項目 | 跑完之後 |
|---|---|
| CPU governor 設成 performance、關閉 turbo | 自動還原。無法還原時，最後會列出手動還原的指令 |
| `setup` 裝的套件、`~/src/qemu`、`~/.bpftime`、`~/vmm-images` | 留著 |
| `~/paper-results`、SSD 測試檔 | 留著，結果傳回並確認後可以自己刪除 |

如果是斷電造成中斷，重開機後 CPU 設定本來就會回到系統預設。

## 10. 常見問題

| 訊息 | 怎麼辦 |
|---|---|
| 請用自己的帳號執行 | 指令前面不要加 `sudo` |
| 你的帳號不能使用 /dev/kvm | `sudo usermod -aG kvm $USER`，登出再登入，重跑 `setup` |
| 已經有一個叫 paper 的 tmux | `tmux attach -t paper` 看是不是還在跑。確定已經結束才用 `tmux kill-session -t paper` |
| 已經有內容，而且不是這一版腳本建立的 | 把舊的 `~/paper-results/full` 改名，或加 `--out 新目錄` |
| 開始時的 …… 現在是 …… | 中途換了版本、輪數或 SSD 路徑。改回原本的設定，或用 `--out 新目錄` 重新開始 |
| 上面列出的程式和 repo 發佈的版本不同 | 有檔案被改過，照訊息裡的 `git restore` 指令還原 |
| 警告：有 N 項 CPU 設定沒有還原 | 把它列出的指令貼上執行 |
| 每次 sudo 都要密碼 | 請管理員把 sudo 的 `timestamp_timeout` 改成大於 1 |
| 其他錯誤 | 把畫面和 `~/paper-results/quick/logs/`（正式批次是 `full/logs/`）傳回來 |

各實驗的內容和單獨執行方式見 [README.md](README.md)，量測方法見 [PROTOCOL.md](PROTOCOL.md)。
