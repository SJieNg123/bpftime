#!/usr/bin/env bash
# Demo 1: inject disk faults into a RUNNING VM and take them away again.
# The bpftime program is attached once, before the VM starts; every rule change
# afterwards is one map write from the host (control/b1/rulectl.sh). QEMU keeps
# the same pid throughout.
#   bash vmm-ext/demo/demo1_fault.sh        set up, then wait for Enter, then play
#   bash vmm-ext/demo/demo1_fault.sh stop   remove the VM, loader and tmux session
# Panes: left guest | right top host | right bottom loader log ([b1] lines)
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"
LOG=/tmp/demo-b1-loader.log
RC=/tmp/demo1-host.rc

if [ "${1:-}" = stop ]; then stop_everything; echo "demo 1 stopped"; exit 0; fi

echo "== setup (not recorded)"
sudo -v || exit 1
stop_everything
bash "$CTRL/b1/build.sh" >/dev/null || exit 1
OFFS=$(bash "$CTRL/b1/offsets.sh" "$QEMU") || exit 1
setsid nohup $BT load "$BUILD/b1/b1" "$QEMU" $OFFS "$FIFO" >"$LOG" 2>&1 </dev/null &
sleep 2
grep -q '\[b1\] attached' "$LOG" || { echo "loader did not attach:"; tail -20 "$LOG"; exit 1; }
LAUNCHER=bpftime NAME=vm1 bash "$CTRL/vm/start_vm.sh" || exit 1
bash "$CTRL/vm/vmssh.sh" -w -- true || { echo "guest not reachable"; exit 1; }
bash "$CTRL/b1/rulectl.sh" off all >/dev/null
# a clean, unmounted ext4 on vdc and an empty kernel log
bash "$CTRL/vm/vmssh.sh" -- 'sudo umount /mnt/vdc 2>/dev/null; sudo fsck.ext4 -fy /dev/vdc >/dev/null 2>&1; sudo mkdir -p /mnt/vdc; sudo dmesg -C'
cat >"$RC" <<EOF
QPID=$(cat "$VMDIR/vm1.pid")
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
quiet_in "$L" "clear; tail -n 0 -f $LOG | grep --line-buffered -o '\[b1\].*'"
guest_pane "$G"
say "Demo 1: fault injection into a running VM"
tmux select-pane -t "$H" # the cursor starts in the pane that asks for the sudo password
ready_to_record "Nothing needs typing in the panes."

say "1. The VM is running. The bpftime program was attached once, all rules are off"
type_in "$H" 'ps -o pid,etime,comm -p $QPID'
step_done

say "2. The guest writes to its disk vdc: OK"
type_in "$G" 'sudo mount -o errors=remount-ro,commit=1 /dev/vdc /mnt/vdc'
type_in "$G" 'sudo dd if=/dev/zero of=/mnt/vdc/b bs=4k count=1 oflag=direct status=none && echo WRITE OK'
step_done

say "3. The host turns a fault rule ON: every write to vdc fails with EIO (one map write)"
type_in "$H" 'rule set 0 dev=vdc op=write permille=1000 err=5'
pause 1
step_done

say "4. The same write in the guest now fails, and the guest kernel logs I/O errors"
type_in "$G" 'sudo dd if=/dev/zero of=/mnt/vdc/b bs=4k count=1 oflag=direct status=none && echo WRITE OK'
type_in "$G" 'sudo dmesg | grep -i "I/O error" | tail -3'
step_done

say "5. Other disks are not affected (vdb)"
type_in "$G" 'sudo dd if=/dev/zero of=/dev/vdb bs=4k count=100 oflag=direct status=none && echo vdb WRITE OK'
step_done

say "6. The host turns the rule OFF"
type_in "$H" 'rule off all'
pause 1
step_done

say "7. The guest remounts vdc and writes again: OK"
type_in "$G" 'sudo umount /mnt/vdc; sudo fsck.ext4 -fy /dev/vdc >/dev/null; sudo mount /dev/vdc /mnt/vdc'
pause 2
type_in "$G" 'sudo dd if=/dev/zero of=/mnt/vdc/b bs=4k count=1 oflag=direct status=none && echo WRITE OK'
step_done

say "8. Same QEMU process the whole time: the VM never restarted"
type_in "$H" 'ps -o pid,etime,comm -p $QPID'
type_in "$H" 'rule stats'
pause 3
say "Demo 1 done.  (bash vmm-ext/demo/demo1_fault.sh stop  to clean up)"
echo "done. Stop recording, then: bash $0 stop"
