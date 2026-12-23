#!/bin/sh
# Synthetic attach test. Called from a fresh private cwd with absolute paths.
# Per-target results and logs remain in cwd. No broad pkill or shm cleanup.
set -eu
export BPFTIME_LOG_OUTPUT=console SPDLOG_LEVEL=info
build=$1
runtime=$2
bt=$3
manifest=$4
wait_marker(){
    retries=0
    while [ ! -f "$1" ]; do
        if ! kill -0 "$pid" 2>/dev/null || [ "$retries" -ge 300 ]; then
            echo "missing $1" >&2
            tail -30 loader.log >&2
            return 1
        fi
        sleep 0.1
        retries=$((retries+1))
    done
}
one(){
    mode=$1
    n=$2
    mkdir "$mode"
    cd "$mode"
    export BPFTIME_GLOBAL_SHM_NAME="oe_fix_${OE_TEST_TOKEN:-$$}_$mode"
    obj=$mode
    if [ "$mode" = agent ]; then obj=empty; fi
    if [ "$runtime" = kernel ]; then
        "$build/loader" "$build/$obj.bpf.o" "$build/fixture" "$mode" 4096 >loader.log 2>&1 &
    else
        "$bt/bpftime" -i "$bt" load "$build/loader" "$build/$obj.bpf.o" "$build/fixture" "$mode" 4096 >loader.log 2>&1 &
    fi
    pid=$!
    trap 'kill "$pid" 2>/dev/null || true' EXIT
    wait_marker ready
    touch begin.req
    wait_marker begin.ok
    if [ "$runtime" = kernel ]; then
        "$build/fixture"
    else
        "$bt/bpftime" -i "$bt" start "$build/fixture" >target.log 2>&1
        grep -q 'Attach successfully' target.log || { echo "agent attach unconfirmed, see $mode/target.log"; return 1; }
    fi
    touch end.req
    wait_marker end.ok
    touch finish.req
    wait_marker finish.ok
    wait "$pid"
    trap - EXIT
    awk -v m="$mode" -v n="$n" '
        { a[$1]=$2 }
        END {
            if (a["drop"]+a["bad"]+a["insert_err"]+a["delete_err"]+a["partial"]+a["wrong_q"]+a["ev_bad"]>0) exit 1
            if (m=="empty" || m=="agent" || m=="clock" || m=="hit" || m=="miss") exit (a["pop"]!=0)
            if (a["pop"]!=512 || a["push"]!=512) exit 1
            if (m=="mq") exit (a["matched"]!=512 || a["q0push"]!=256 || a["q1push"]!=256)
            if (a["kick"]!=128 || a["notify"]!=128 || a["pop_calls"]!=640 || a["sub_w"]!=256 || a["sub_r"]!=256 || a["done"]!=512) exit 1
            if (m ~ /^count/) exit 0
            for (k in a) if (k ~ /^h[0-5]_/) cnt[substr(k,2,1)]+=a[k]
            for(i=0;i<6;i++) if(cnt[i]!=(i==4?128:512)/n) exit 1
            if(m=="capture" && a["written"]!=640) exit 1
            exit (a["matched"]!=512/n || a["nsample"]!=128/n)
        }' after.txt || { echo "counts failed $mode"; head -32 after.txt; return 1; }
    if [ "$mode" = capture ]; then
        "$build/fixture" --check window.bin
    fi
    echo "PASS $runtime $mode"
    cd ..
}
case "$runtime" in
    user) one agent 1 ;;
    kernel) ;;
    *) exit 2 ;;
esac
while read -r name _kind n _extra; do
    case "$name" in ""|\#*) continue ;; esac
    one "$name" "$n" </dev/null
done < "$manifest"
echo "FIXTURE PASS $runtime"
