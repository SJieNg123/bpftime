# vmm-ext：在一台全新的 Ubuntu 上從零重現

這份文件給**實體機**用：照著做，就能從一台乾淨的 Ubuntu 24.04 跑出 A 觀測線的正式結果。VMware 裡的數字只能拿來驗證功能，不能當結論。

| 目錄 | 內容 |
|---|---|
| `VERSIONS.md` | QEMU、bpftime、kernel 的版本，正式結果一律使用這些版本 |
| `common/` | A、B 共用：編 QEMU、做 guest 映像、開關 VM、跑 fio |
| `observe/` | A 觀測線：A1 追蹤程式和實驗腳本，說明見 `observe/README.md` |
| `control/` | B 控制與部署線：fault injection、live attach、多 VM 實驗，說明見 `control/RUN-LAB.md` |
| `baseline/` | 重現論文 Table 3 的 microbenchmark，說明見 `baseline/README.md` |
| `observer-lab/` | 論文用的實驗：A 的矩陣加上 E1–E5，一個指令跑完。代跑說明見 `observer-lab/RUN-LAB.md` |
| `run_batch.sh` | 用同一個 build 把基線、A、B 跑成一個批次，見下方「正式批次」 |

整個流程大約需要 2 到 3 小時（主要是編譯 bpftime 和第一次做 guest 映像），正式矩陣另外需要約 12 小時。

## 0. 硬體和系統

| 項目 | 需求 |
|---|---|
| OS | Ubuntu 24.04 LTS（kernel 6.8 以上，需要 BTF 和 uprobe） |
| CPU | 支援 VT-x 或 AMD-V，BIOS 裡要開啟；建議 8 核以上 |
| RAM | 16 GB 以上（編 bpftime 很吃記憶體） |
| 硬碟 | 80 GB 以上 |

確認 KVM 可以用：

```bash
grep -cE 'vmx|svm' /proc/cpuinfo        # 要大於 0
sudo apt install -y cpu-checker && sudo kvm-ok
ls -l /dev/kvm
sudo usermod -aG kvm $USER              # 重新登入後生效
```

## 1. 安裝套件

```bash
sudo apt update
sudo apt install -y build-essential git cmake ninja-build pkg-config python3-venv python3-pip \
  clang llvm llvm-dev libelf1 libelf-dev zlib1g-dev libssl-dev libboost-all-dev \
  binutils-dev libyaml-cpp-dev libbpf-dev bpftrace \
  fio sysstat systemtap-sdt-dev libglib2.0-dev libpixman-1-dev libslirp-dev \
  cloud-image-utils qemu-utils python3-yaml python3-matplotlib
pip install --user --break-system-packages SciencePlots
```

- 不要用 apt 裝 QEMU，它的 symbol 被 strip 掉了，uprobe 掛不上去。
- 不用裝 `bpftool`：Ubuntu 24.04 的 `bpftool` 是虛擬套件，apt 會失敗。A1 用 bpftime 自帶的 bpftool。
- `libslirp-dev` 是 QEMU `-netdev user`（ssh 轉發）需要的。

## 2. 取得程式碼

```bash
mkdir -p ~/src && cd ~/src
git clone --recursive https://github.com/SJieNg123/bpftime.git
cd bpftime
git checkout a-vmware-ok                 # VMware 驗收通過的版本
git submodule update --init --recursive
```

預設 branch 是 `master`。正式實驗一律使用 `a-vmware-ok` 這個 tag，確保跑的是驗收過的程式。

## 3. 編譯 QEMU v11.1.4

```bash
cd ~/src/bpftime
./vmm-ext/common/build_qemu.sh
```

腳本會 clone QEMU 到 `~/src/qemu`、檢查 commit 是否和 `VERSIONS.md` 一致，然後用固定的 configure 參數編譯（trace backend `simple,dtrace`、`-g -fno-omit-frame-pointer`）。結束時會印出 `qemu-system-x86_64 --version`。

## 4. 編譯並安裝 bpftime

在 repo 根目錄執行。VMware 開發機用的就是下面這組設定（`RelWithDebInfo`，LLVM JIT 和 ubpf JIT 都開啟）。**實體機一定要用同一組設定**，JIT 的種類會直接影響 G3 到 G5 的數字：

```bash
cd ~/src/bpftime
cmake -Bbuild -DCMAKE_BUILD_TYPE:STRING=RelWithDebInfo \
      -DBPFTIME_LLVM_JIT=1 -DBUILD_BPFTIME_DAEMON=1
cmake --build build --config RelWithDebInfo --target install -j$(nproc)
```

這等同於 `make release-with-llvm-jit`。安裝完成後，`~/.bpftime/` 底下會有 `bpftime`、`libbpftime-agent.so`、`libbpftime-syscall-server.so` 等檔案。

```bash
echo 'export PATH=$PATH:$HOME/.bpftime' >> ~/.bashrc && source ~/.bashrc
grep -E "^(CMAKE_BUILD_TYPE|BPFTIME_LLVM_JIT|BPFTIME_UBPF_JIT)[:=]" build/CMakeCache.txt
```

最後一行應該印出 `BPFTIME_LLVM_JIT:BOOL=ON`、`BPFTIME_UBPF_JIT:BOOL=ON`、`CMAKE_BUILD_TYPE:STRING=RelWithDebInfo`。

## 5. 建立 L2 guest 映像

```bash
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
cd ~/src/bpftime
./vmm-ext/common/make_guest_image.sh
```

腳本會下載 Ubuntu 24.04 cloud image，建立 `~/vmm-images/guest.qcow2`，第一次開機用 cloud-init 裝好 fio、放進 ssh 公鑰。大約需要 5 到 15 分鐘，看到「完成」才算成功。

## 6. 確認環境可以跑

```bash
cd ~/src/bpftime
./vmm-ext/common/run_vm.sh                  # 印出「VM 已開機」
./vmm-ext/common/run_fio.sh /tmp/t.json 10 32
./vmm-ext/common/stop_vm.sh
python3 -c "import json;print(json.load(open('/tmp/t.json'))['jobs'][0]['read']['iops'])"
```

最後一行要印出一個 IOPS 數字。接著編譯 A1：

```bash
make -C vmm-ext/observe
ls -l vmm-ext/observe/a1_trace
```

## 7. 跑實驗

所有實驗腳本都在 `vmm-ext/observe/`。`run_matrix.py` 要用 sudo，`parse.py` 和 `plot.py` 用一般身分。

```bash
cd ~/src/bpftime/vmm-ext/observe

# 先跑短版，確認整條流程沒問題（10 次，約 7 分鐘）
sudo ./scripts/run_matrix.py configs/matrix_quick.yaml

# 正式矩陣（600 次，約 12 小時）
sudo ./scripts/run_matrix.py configs/matrix.yaml
# 如果中途中斷，指定同一個資料夾接著跑，已完成的會自動跳過
sudo ./scripts/run_matrix.py configs/matrix.yaml --out results/raw/<資料夾>

# 整理數據並畫圖
./scripts/parse.py results/raw/<資料夾>
./scripts/plot.py results/summary/<資料夾>
```

`parse.py` 最後要印出 `all checks ok`。如果有 `runs with problems`，代表那幾次執行的 A1 計數和 fio 對不上，要先查原因再使用那批數據。

時間不夠的話，先跑 `lat_ns: [0]`、`iodepth: [32]` 的子集合（複製一份 `matrix.yaml` 修改即可），最重要的主圖一定交得出來。

### 實體機上建議的設定

量測期間讓機器保持安靜，並固定 CPU 頻率，減少雜訊：

```bash
sudo apt install -y linux-tools-common linux-tools-$(uname -r)
sudo cpupower frequency-set -g performance
```

量測期間不要開瀏覽器、不要編譯其他東西，也不要讓系統自動更新。

## 正式批次（基線、A、B 一起跑）

報告裡要互相比較的數字，必須來自同一個 build、同一批次。`run_batch.sh` 依序跑基線、A 的矩陣、B 的實驗、再跑一次基線，前後兩次基線用來檢查機器有沒有漂移。整批約 21 小時，開跑前先跟管理員約好時段。

```bash
git checkout batch-1                     # 編譯設定見 VERSIONS.md
tmux new -s batch
./vmm-ext/run_batch.sh quick             # 約 30 分鐘，所有 block 的 rc 都是 0 再跑正式的
./vmm-ext/run_batch.sh full
```

用自己的帳號執行，腳本會在需要的地方呼叫 sudo，並在整批期間把所有核心設成 performance、關掉 turbo，結束或中斷時自動還原。結果都在 `~/batch/<時間>-<模式>/`：`env.txt`（版本和機器設定）、`blocks.tsv`（每一塊的起訖和 rc）、`logs/`、`baseline_pre/`、`a_raw/`、`a_summary/`、`b/`、`baseline_post/`、`drift.md`。某一塊失敗時，用 `BATCH=<同一個資料夾> SKIP="<已完成的 block>" ./vmm-ext/run_batch.sh full` 補跑。

## 8. 結果和版本紀錄

- `results/raw/` 已經寫進 `.gitignore`，原始資料另外打包備份。只把 `results/summary/<資料夾>/` 的 CSV 和圖 commit 進 repo，用新的 PR 合併。
- 在 `VERSIONS.md` 填上實體機的 kernel 版本（`uname -r`）。`run_matrix.py` 也會把 QEMU commit、repo commit、kernel、CPU 型號記錄在每個結果資料夾的 `plan.json` 裡。

## 常見問題

| 狀況 | 原因和解法 |
|---|---|
| bpftime 模式下 probe 完全不觸發，也沒有錯誤訊息 | `/tmp/bpftime-shm-*.lock` 是別的使用者建立的。執行 `sudo rm -f /tmp/bpftime-shm-*.lock /dev/shm/bpftime*`。`run_matrix.py` 每次執行前都會自動清理 |
| bpftime 模式下 QEMU 連不到 shared memory | loader 是 root，所以 QEMU 也要用 sudo 開（`run_matrix.py` 所有組別都用 root 執行） |
| 一定要先 `bpftime load` 再 `bpftime start` | 順序反了 agent 不會掛上。`run_matrix.py` 會先等 loader 印出 `waiting for I/O` 才開 VM |
| `run_vm.sh` 說已經有一台 VM 在跑 | 上一次沒有關乾淨，執行 `sudo ./vmm-ext/common/stop_vm.sh` |
| `plot.py` 說找不到 scienceplots | 第 1 步的 `pip install --user` 只裝在自己的帳號底下，`plot.py` 不要加 sudo；或改用 `--plain` |
| bpftime 的 log 在哪裡 | `~/.bpftime/runtime.log`，root 身分執行時在 `/root/.bpftime/runtime.log` |

## VMware 開發環境（參考）

| 項目 | 版本 |
|---|---|
| L1 OS | Ubuntu 24.04.5 LTS，kernel 7.0.0-44-generic |
| L1 規格 | 8 vCPU、9 GB RAM |
| 編譯器 | gcc 13.3.0、clang 18.1.3、cmake 3.28.3 |
| 工具 | fio 3.36、sysstat 12.6.1、bpftrace 0.20.2、matplotlib 3.6.3 |
| bpftime | `RelWithDebInfo`、LLVM JIT ON、ubpf JIT ON |
