#!/usr/bin/env bash
# Demo 3 (A's T3): bpftime counts every call of 8 functions on QEMU's virtio-blk
# path while the guest runs fio; Ctrl+C prints the counts. Each I/O passes pop,
# done, push and notify once, so those counts match. The counts also include the
# guest's boot I/O, because the program must be loaded before QEMU starts.
# As in observe/README.md (T3), the counter (bpftrace) and QEMU run as root.
#   bash vmm-ext/demo/demo3_count.sh        set up, then wait for Enter, then play
#   bash vmm-ext/demo/demo3_count.sh stop   remove the VM and tmux session
# Panes: left counter | right top host (starts the VM) | right bottom guest
# Both host panes run sudo: type your password in each once, before you press Enter.
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"
RC=/tmp/demo3-host.rc
FIO_S=${FIO_S:-20}

if [ "${1:-}" = stop ]; then stop_everything; echo "demo 3 stopped"; exit 0; fi

echo "== setup (not recorded)"
sudo -v || exit 1
stop_everything
cat >"$RC" <<EOF
export PS1='host\$ '
unset PROMPT_COMMAND
EOF

C=$(new_session)
H=$(split -h -t "$C")
G=$(split -v -t "$H")
title "$C" "bpftime: counter on 8 QEMU functions"
title "$H" "host"
title "$G" "guest (inside the VM)"
host_pane "$C" "$RC"
host_pane "$H" "$RC"
quiet_in "$C" "sudo -v && clear"
quiet_in "$H" "sudo -v && clear"
say "Demo 3: bpftime sees every I/O in QEMU"
tmux select-pane -t "$C" # the cursor starts in the pane that asks for the sudo password
ready_to_record "Type your sudo password in the left pane, then press Ctrl+b and the right arrow and type it in the host pane too."

say "1. bpftime loads a counter on 8 functions of QEMU's virtio-blk I/O path"
type_in "$C" 'sudo vmm-ext/observe/scripts/t2_count.sh bpftime'
pause 4
say "2. Start the VM under bpftime (the agent is preloaded into QEMU)"
type_in "$H" 'sudo env LAUNCHER=bpftime NAME=vm1 bash vmm-ext/control/vm/start_vm.sh'
say "2. Start the VM under bpftime (the agent is preloaded into QEMU)   ... booting"
bash "$CTRL/vm/vmssh.sh" -w -- true || { echo "guest not reachable"; exit 1; }
guest_pane "$G"

say "3. The guest runs fio on vdb for $FIO_S s"
type_in "$G" "sudo fio --name=demo --filename=/dev/vdb --rw=randread --bs=4k --direct=1 --ioengine=libaio --iodepth=1 --runtime=$FIO_S --time_based"
pause $((FIO_S + 4))
step_done

say "4. Ctrl+C on the counter: calls per function (boot I/O included)"
tmux send-keys -t "$C" C-c
pause 4
say "Demo 3 done.  (bash vmm-ext/demo/demo3_count.sh stop  to clean up)"
echo "done. Stop recording, then: bash $0 stop"
