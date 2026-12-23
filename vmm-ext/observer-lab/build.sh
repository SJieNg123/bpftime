#!/usr/bin/env bash
# Build against the same libbpf, vmlinux.h and bucket code as A1.
set -euo pipefail
cd "$(dirname "$0")"
[[ $(uname -m) == x86_64 && $(uname -s) == Linux ]] || { echo 'Linux x86-64 required' >&2; exit 2; }
[[ -f ../observe/a1_trace.h && -f ../../third_party/libbpf/src/Makefile ]] || {
  echo 'Extract into bpftime/, then run git submodule update --init --recursive' >&2; exit 2; }
# Keep a current build. --resume compares hashes, and a compiler updated by the system during
# a long batch would otherwise end it. Remove .build to force a new one.
if [[ -x .build/loader && -x .build/fixture && -f ../observe/.output/libbpf.a ]] \
  && sha256sum --status -c .build/SHA256SUMS 2>/dev/null \
  && [[ -z $(find ./*.c ./*.h profiles.tsv build.sh ../observe/a1_trace.h -newer .build/SHA256SUMS) ]]; then
  echo 'Build is current.'
  exit 0
fi
# Preserve a prebuilt A1 tree. No sudo is necessary for compilation.
export CLANG=${CLANG:-clang}
make -C ../observe -j"${JOBS:-4}" a1_trace
mkdir -p .build
inc=(-I../observe -I../observe/.output -I../../third_party/libbpf/include/uapi)
"$CLANG" --version > .build/compiler.txt
while read -r name kind n extra; do
  [[ -n "$name" && "$name" != '#'* ]] || continue
  echo "BPF: $name ($kind N=$n +$extra clocks)"
  "$CLANG" -g -O2 -target bpf -D__TARGET_ARCH_x86 -DOE_PROFILE="$kind" \
    -DOE_SAMPLE="$n" -DOE_EXTRA="$extra" "${inc[@]}" -I../../third_party/vmlinux/x86 \
    -c probe.bpf.c -o ".build/$name.bpf.o.tmp"
  mv ".build/$name.bpf.o.tmp" ".build/$name.bpf.o"
done < profiles.tsv
"${CC:-cc}" -g -O2 -Wall -Wextra "${inc[@]}" loader.c ../observe/.output/libbpf.a \
  -lelf -lz -lpthread -ldl -lm -o .build/loader.tmp
mv .build/loader.tmp .build/loader
"${CC:-cc}" -g -O0 -fno-omit-frame-pointer -I../observe -rdynamic fixture.c -o .build/fixture
python3 verify_objects.py .build
sha256sum .build/loader .build/*.bpf.o > .build/SHA256SUMS
echo 'Build and BPF checks complete.'
