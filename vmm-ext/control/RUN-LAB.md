# 在實驗室機器上跑 B 的實驗

給代跑的組員：照著做就能跑完 B（控制與部署線）的全部正式實驗，跑完把結果打包回傳給 B 即可，不需要看懂腳本內容。全程約需 **1 個工作天**：建環境 2–3 小時，實驗約 8 小時，可以放著跑。

## 0. 機器條件（開始前先確認）

| 條件 | 怎麼確認 | 說明 |
|---|---|---|
| 實體 Linux，不是 VM | `systemd-detect-virt` 印出 `none` | 規格 1.1：VM 裡的數字不能用 |
| 能用 KVM | `ls -l /dev/kvm`，且自己在 `kvm` 群組（`groups`） | 不在群組就請管理員 `sudo usermod -aG kvm <帳號>`，重新登入 |
| 有 sudo | `sudo -v` | 腳本會用 sudo 跑 `bpftime attach`、bpftrace、apt |
| Ubuntu 22.04 / 24.04，x86-64 | `lsb_release -a`、`uname -m` | 其他發行版要自己換套件名稱 |
| 空間與記憶體 | `df -h ~`、`free -g` | 家目錄至少 20 GB 可用；記憶體至少 16 GB（C2 同時開 4 台 VM） |
| 能連外 | `curl -I https://cloud-images.ubuntu.com` | 要下載 Ubuntu cloud image、guest 第一次開機要裝 fio |
| 跑的時候沒有別人在用 | `who`、`uptime`、`top` | 別人的工作會讓數字失真，最好先跟管理員約好時段 |

## 1. 建環境（只做一次，約 2–3 小時）

```bash
# 1-1 套件
sudo apt-get update
sudo apt-get install -y git build-essential ninja-build python3-venv flex bison \
    libglib2.0-dev libpixman-1-dev libslirp-dev systemtap-sdt-dev \
    libelf1 libelf-dev libssl-dev zlib1g-dev cmake libboost-all-dev binutils-dev \
    libyaml-cpp-dev ca-certificates clang llvm llvm-dev pkg-config \
    fio gdb socat bpftrace cloud-image-utils qemu-utils python3-matplotlib tmux

# 1-2 取得組內 repo（B 的分支）
git clone -b feat/b-control https://github.com/SJieNg123/bpftime.git ~/bpftime
cd ~/bpftime
git submodule update --init --recursive

# 1-3 編 QEMU v11.1.4（裝到 ~/src/qemu/build，約 20–40 分鐘）
bash vmm-ext/common/build_qemu.sh

# 1-4 編 bpftime 並裝到 ~/.bpftime（約 30–60 分鐘）
make release JOBS=$(nproc)

# 1-5 建 B 的 4 台 guest（第一次開機會裝 fio，要等幾分鐘）
bash vmm-ext/control/vm/prepare_guest.sh vm1 vm2 vm3 vm4
```

repo 放在別的路徑也可以，腳本會自己找到；其他路徑要改的話見 `vmm-ext/control/env.sh`。

## 2. 跑之前（每次開跑都要做）

```bash
tmux new -s b            # 用 ssh 連進去的話一定要開 tmux，斷線才不會中斷實驗
sudo -v                  # 先輸入一次密碼
while true; do sudo -n true; sleep 60; done 2>/dev/null &   # 讓 sudo 幾小時內都不會再問密碼
# 降低雜訊
sudo cpupower frequency-set -g performance 2>/dev/null || \
  echo performance | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor
echo 1 | sudo tee /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null   # Intel 關 turbo
echo 0 | sudo tee /sys/devices/system/cpu/cpufreq/boost 2>/dev/null           # AMD 關 boost
cd ~/bpftime/vmm-ext/control
```

`sudo` 的 keep-alive 是必要的：實驗中途 sudo 要求重打密碼的話，腳本會卡住不動。

## 3. 先跑 smoke test（約 15 分鐘）

確認環境沒問題再跑長實驗。每一項看最後一行：

```bash
bash t6/run_t6.sh override      # 要看到 T6 PASS
bash b1/demo.sh                 # 要看到 BASELINE_OK、READ-ONLY、RECOVERED_OK、VDB_OK、VDA_OK
bash b1/accuracy.sh             # 每一列最後是 OK
bash c1/t5.sh                   # QEMU alive: yes
bash t7/t7.sh                   # 最後印出 results in ... 即可
```

有任何一項失敗，**先不要跑後面的**，把終端機輸出整段傳給 B。

## 4. 正式實驗（約 8 小時，可整段貼上後放著跑）

`PIN` 是把 QEMU 釘在哪幾顆 CPU 上，請選 0 號以外、同一個 CPU socket 的 4 顆（`lscpu` 看）。下面以 `2-5` 為例。

```bash
ROUNDS=5  PIN=2-5 bash b1-exp/run.sh           2>&1 | tee ~/b1exp.log    # B-1，約 4 小時
ROUNDS=20 K=10 PIN=2-5 bash c1/c1.sh           2>&1 | tee ~/c1.log       # B-2，約 1.5 小時
IOTHREADS=0 ROUNDS=20 K=10 PIN=2-5 bash c1/c1.sh 2>&1 | tee ~/c1-noiot.log  # B-2 對照，約 1.5 小時
VCPUS=4 bash c1/who_stops.sh                   2>&1 | tee ~/who_stops.log
N=30 bash c1/mainstop.sh                       2>&1 | tee ~/mainstop.log
ROUNDS=5  PIN=1 bash c2/c2.sh                  2>&1 | tee ~/c2.log       # B-3，約 30 分鐘
```

中途某一項失敗不影響後面的項目，最後一起回報即可。結果都在 `~/results/` 底下，每次執行一個時間戳記目錄。

## 5. 回傳結果

```bash
{ lscpu; uname -a; grep -o -w pku /proc/cpuinfo | head -1; bpftrace --version; } > ~/machine.txt
tar czf ~/b-results.tgz -C ~ results b1exp.log c1.log c1-noiot.log who_stops.log mainstop.log c2.log machine.txt
```

把 `~/b-results.tgz` 傳給 B。`machine.txt` 是要填進 `vmm-ext/VERSIONS.md` 的機器資訊。

## 常見問題

- **`Could not access KVM kernel module`**：不在 `kvm` 群組，或 BIOS 沒開虛擬化。
- **卡在 `waiting for ssh`** 超過 10 分鐘：guest 第一次開機在裝 fio，網路慢會久一點；一直不動就檢查機器能不能連外。
- **連接埠被占用**：腳本用 TCP 2222–2225（ssh）和 UDP 5555–5557，有人占用的話要錯開時段。
- **實驗中斷想重跑**：直接重跑該行即可，會開新的結果目錄；先執行 `for i in 1 2 3 4; do NAME=vm$i bash vm/stop_vm.sh; done` 把殘留的 VM 關掉。
