# 版本紀錄

所有正式結果都必須使用下列版本。基線、A、B 用同一個 bpftime build，在同一批次（`vmm-ext/run_batch.sh full`）裡跑。

| 元件 | 版本 | commit |
|---|---|---|
| QEMU | v11.1.4 | d82d183997549b1c62836a19621dad1cb48fbaf5 |
| bpftime | master（fork），tag `batch-1` | 以 `git rev-parse batch-1` 為準，每個批次的 `env.txt` 也會記錄 |
| 實體機 kernel | 6.11.0-29-generic（Ubuntu 24.04.3，i7-14700K） | - |

## bpftime 編譯設定

`make release` 的設定，`build/` 安裝到 `~/.bpftime`。`build-mpk/` 只多加 `-DBPFTIME_ENABLE_MPK=1`，不安裝。

```bash
cmake -Bbuild -DCMAKE_BUILD_TYPE:STRING=RelWithDebInfo -DBPFTIME_LLVM_JIT=1 -DBUILD_BPFTIME_DAEMON=1 \
      -DLLVM_DIR=/usr/lib/llvm-18/lib/cmake/llvm
cmake --build build --config RelWithDebInfo --target install -j8
cmake -Bbuild-mpk -DCMAKE_BUILD_TYPE:STRING=RelWithDebInfo -DBPFTIME_LLVM_JIT=1 -DBUILD_BPFTIME_DAEMON=1 \
      -DLLVM_DIR=/usr/lib/llvm-18/lib/cmake/llvm -DBPFTIME_ENABLE_MPK=1
cmake --build build-mpk --config RelWithDebInfo -j8
```

編譯器用系統預設（gcc 13），LLVM JIT 固定用 LLVM 18（機器上同時裝了其他版本時 cmake 可能挑錯），eBPF 程式用 clang 18 編，不開 LTO，probe read/write check 維持預設的開啟。`run_batch.sh` 開跑前會檢查 `build/` 和 `build-mpk/` 的設定一致。
