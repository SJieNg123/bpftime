# Shared helpers for the recording scripts in vmm-ext/demo (source it, don't run it).
# A driver script runs in one terminal and types commands into the panes of a tmux
# session ($DEMO_SESSION, default "demo") that a second, recorded terminal shows.
#   TYPE_DELAY=0.03   seconds between typed characters (0 = paste at once)
#   STEP_PAUSE=2      extra seconds after each step, for the viewer
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../control/env.sh"
DEMO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S=${DEMO_SESSION:-demo}
TYPE_DELAY=${TYPE_DELAY:-0.03}
STEP_PAUSE=${STEP_PAUSE:-2}
GUEST_SSH="ssh -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR ubuntu@127.0.0.1"

# new_session: an empty session, captions in the status bar, pane names on the borders.
# Prints the id of its first pane.
new_session() {
	tmux kill-session -t "$S" 2>/dev/null || true
	tmux new-session -d -s "$S" -x 200 -y 50 -c "$REPO"
	tmux set -t "$S" status-left-length 180
	tmux set -t "$S" status-right ""
	tmux set -t "$S" status-style "bg=colour24,fg=white"
	tmux set -t "$S" pane-border-status top
	tmux set -t "$S" pane-border-format " #{pane_title} "
	tmux set -t "$S" allow-set-title off 2>/dev/null || true
	tmux display -p -t "$S" '#{pane_id}'
}
split() { tmux split-window "$@" -c "$REPO" -P -F '#{pane_id}'; } # split -h|-v -t PANE
title() { tmux select-pane -t "$1" -T "$2"; }
say() { tmux set -t "$S" status-left "#[bold] $* " >/dev/null; }

# type_in PANE CMD: type CMD so that it shows as typed, then press Enter
type_in() {
	local p=$1 s=$2 i
	if [ "$TYPE_DELAY" = 0 ]; then
		tmux send-keys -t "$p" -l -- "$s"
	else
		for ((i = 0; i < ${#s}; i++)); do
			tmux send-keys -t "$p" -l -- "${s:i:1}"
			sleep "$TYPE_DELAY"
		done
	fi
	sleep 0.4
	tmux send-keys -t "$p" Enter
}
# quiet_in PANE CMD: setup command, sent at once (run it before recording starts)
quiet_in() { tmux send-keys -t "$1" -l -- "$2"; tmux send-keys -t "$1" Enter; }
pause() { sleep "$1"; }
step_done() { sleep "$STEP_PAUSE"; }

# host_pane PANE RCFILE: plain prompt "host$ " (no user or host name on screen)
host_pane() { quiet_in "$1" "source $2 && clear"; }
# guest_pane PANE: log in to vm1 over ssh, prompt "guest$ "
guest_pane() {
	quiet_in "$1" "$GUEST_SSH"
	sleep 3
	quiet_in "$1" "export PS1='guest\$ '; unset PROMPT_COMMAND; clear"
}

# clean_shm: bpftime shared memory and lock files left by an earlier run (any user)
clean_shm() { sudo rm -f /tmp/bpftime-shm-*.lock /dev/shm/bpftime*; }

# stop_everything: no VM, loader or demo session left from an earlier demo
stop_everything() {
	tmux kill-session -t "$S" 2>/dev/null || true
	# with sudo, so that a root-owned QEMU from demo 3 stops too
	sudo env NAME=vm1 bash "$CTRL/vm/stop_vm.sh" >/dev/null 2>&1 || true
	pkill -INT -f "$BUILD/b1" 2>/dev/null || true
	sudo pkill -INT -f "bpftime.* load .*bpftrace" 2>/dev/null || true
	sleep 1
	# files demo 3 (root) left in VMDIR would stop a normal-user QEMU from starting
	sudo chown "$(id -u):$(id -g)" "$VMDIR"/vm1.* 2>/dev/null || true
	clean_shm
}

ready_to_record() {
	echo
	echo "In the terminal you record:  tmux attach -t $S"
	echo "$*"
	read -rp "Press Enter here to start the demo... " _
}
