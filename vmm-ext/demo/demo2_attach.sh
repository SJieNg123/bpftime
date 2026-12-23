#!/usr/bin/env bash
# Demo 2: live-attach bpftime to a QEMU that started WITHOUT bpftime, while the
# guest runs fio, then detach. fio prints its IOPS every second and keeps going.
#   bash vmm-ext/demo/demo2_attach.sh        set up, then wait for Enter, then play
#   bash vmm-ext/demo/demo2_attach.sh stop   remove the VM, loader and tmux session
# Panes: left guest (fio) | right top host | right bottom bpftime program log
# The host pane runs sudo: type your password there once, before you press Enter.
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"
LOG=/tmp/demo-b1-loader.log
RC=/tmp/demo2-host.rc
FIO_S=${FIO_S:-45}

if [ "${1:-}" = stop ]; then stop_everything; echo "demo 2 stopped"; exit 0; fi

echo "== setup (not recorded)"
sudo -v || exit 1
stop_everything
NAME=vm1 bash "$CTRL/vm/start_vm.sh" || exit 1 # plain QEMU, no agent
bash "$CTRL/vm/vmssh.sh" -w -- true || { echo "guest not reachable"; exit 1; }
bash "$CTRL/b1/build.sh" >/dev/null || exit 1
OFFS=$(bash "$CTRL/b1/offsets.sh" "$QEMU") || exit 1
# the program waits in bpftime's shared memory until a process is attached (as in c1/t5.sh)
setsid nohup $BT load "$BUILD/b1/b1" "$QEMU" $OFFS "$FIFO" >"$LOG" 2>&1 </dev/null &
sleep 2
cat >"$RC" <<EOF
QPID=$(cat "$VMDIR/vm1.pid")
BT="$BT"
rule() { bash "$CTRL/b1/rulectl.sh" "\$@"; }
export PS1='host\$ '
unset PROMPT_COMMAND
EOF

G=$(new_session)
H=$(split -h -t "$G")
L=$(split -v -t "$H")
title "$G" "guest (inside the VM)"
title "$H" "host"
title "$L" "bpftime program log"
host_pane "$H" "$RC"
quiet_in "$H" "sudo -v && clear"
quiet_in "$L" "clear; tail -n 0 -f $LOG | grep --line-buffered -o '\[b1\] stats global.*'"
guest_pane "$G"
say "Demo 2: live attach to a running VM"
tmux select-pane -t "$H" # the cursor starts in the pane that asks for the sudo password
ready_to_record "Type your sudo password in the host pane first (it asks once)."

say "1. QEMU started without bpftime: no agent in its memory"
type_in "$H" 'ps -o pid,etime,nlwp,comm -p $QPID'
type_in "$H" 'grep -c bpftime /proc/$QPID/maps'
step_done

say "2. The guest runs fio on vdb, IOPS printed every second"
type_in "$G" "sudo fio --name=demo --filename=/dev/vdb --rw=randread --bs=4k --direct=1 --ioengine=libaio --iodepth=1 --runtime=$FIO_S --time_based --eta=always --eta-newline=1"
T0=$SECONDS
pause 8

say "3. The host attaches bpftime to the RUNNING QEMU (fio keeps going)"
type_in "$H" 'time sudo $BT attach $QPID'
pause 2
type_in "$H" 'grep -c bpftime /proc/$QPID/maps'
pause 2
say "4. The program now sees every I/O of the VM (counter grows)"
type_in "$H" 'rule stats'
pause 4
type_in "$H" 'rule stats'
pause 4

say "5. Detach again, still while fio runs"
type_in "$H" 'time sudo $BT detach'
pause 2

left=$((FIO_S - (SECONDS - T0) + 3))
[ "$left" -gt 0 ] && pause "$left"
say "6. fio finished without errors. Same QEMU process, never restarted"
type_in "$H" 'ps -o pid,etime,nlwp,comm -p $QPID'
pause 3
say "Demo 2 done.  (bash vmm-ext/demo/demo2_attach.sh stop  to clean up)"
echo "done. Stop recording, then: bash $0 stop"
