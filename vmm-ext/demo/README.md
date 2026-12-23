# demo：錄影用腳本

三段 demo，每段由一支腳本在 tmux 的各個 pane 裡依序「打字」執行，錄影時不用手動輸入指令。這些腳本只用來展示功能可行；效能數字一律以 batch 的結果為準，不要拿錄影當下量到的 IOPS 或延遲當證據。

| 腳本 | 內容 | 錄影長度 |
|---|---|---|
| `demo1_fault.sh` | VM 執行中，host 寫一筆 map 打開 fault 規則，guest 對 vdc 的寫入立刻變成 EIO；關掉規則後恢復。vdb 不受影響，QEMU 的 pid 從頭到尾不變 | 約 1.5 分鐘 |
| `demo2_attach.sh` | QEMU 用一般方式啟動（沒有 bpftime），guest 跑 fio、每秒印 IOPS；host 對執行中的 QEMU 做 `bpftime attach`，程式開始計數，再 `detach`；fio 沒有中斷、沒有錯誤 | 約 1 分鐘 |
| `demo3_count.sh` | A 的 T3：bpftime 在 QEMU virtio-blk 路徑的 8 個函式計數，guest 跑 fio，Ctrl+C 後印出各函式被呼叫幾次。計數包含開機時的 I/O，因為程式必須在 QEMU 啟動前載入 | 約 1.5 分鐘（開機可剪掉） |

## 怎麼錄

需要兩個終端機，都 ssh 到 workstation：

1. **終端機 1（不錄）**：執行腳本，例如 `bash vmm-ext/demo/demo1_fault.sh`。腳本會先準備 VM 和 bpftime（可能要 sudo 密碼），然後建好 tmux session `demo`，停下來等你按 Enter。
2. **終端機 2（要錄）**：調好字體大小和視窗大小，執行 `tmux attach -t demo`。demo 2 和 demo 3 的 host pane 會要求 sudo 密碼，先在這裡輸入。
3. 開始錄影，回到終端機 1 按 Enter。畫面下方的狀態列會顯示目前的步驟。
4. 錄完後在終端機 1 執行 `bash vmm-ext/demo/demoN_xxx.sh stop`，關掉 VM、loader 和 tmux session。下一段 demo 開始前也會自動清一次。

可調的環境變數：`TYPE_DELAY=0.03`（打字速度，0 表示一次貼上）、`STEP_PAUSE=2`（每步之後多停幾秒）、`FIO_S`（demo 2 預設 45 秒、demo 3 預設 20 秒）。

## 注意

- 畫面上的提示字元只會顯示 `host$` 和 `guest$`，不會出現帳號和主機名稱。錄影時不要另外執行 `ps aux`、`top` 這類會列出其他使用者程式的指令。
- demo 3 照 `observe/README.md`（T3）的做法，用 root 執行計數程式和 QEMU。`stop` 會把 VMDIR 裡 vm1 的檔案擁有者改回自己，並清掉 bpftime 的 shared memory，之後 demo 1、demo 2 和 B 的實驗才能照常以一般使用者執行。
- 選負載低的時段錄。共用機器負載高時，fio 的 IOPS 會跳動，demo 2 的畫面會比較難看。
