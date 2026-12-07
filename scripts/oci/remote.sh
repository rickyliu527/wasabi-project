#!/usr/bin/env bash
# Run / wait for long jobs on the experiment VM inside tmux (survives SSH drops).
#   remote.sh start NAME 'command'   -> tmux session NAME, log ~/w/logs/NAME.log, exit code ~/w/logs/NAME.rc
#   remote.sh wait NAME [LINES]      -> blocks until NAME.rc exists, prints tail of log and rc (exit = job rc)
#   remote.sh sh 'command'           -> one-shot command in the project dir
#   remote.sh push FILE...           -> copy project-relative files to the VM (small edits only)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
IP=$(grep ^PUBLIC_IP= "$ROOT/deployment/oci-state.env" | cut -d= -f2)
KEY="$HOME/.ssh/wasabi_oci"
SSH=(ssh -i "$KEY" -o BatchMode=yes -o ServerAliveInterval=30 "ubuntu@$IP")
case "$1" in
  start)
    # job body goes into a script file so quoting and $? are evaluated on the VM, not here
    printf '#!/usr/bin/env bash\ncd ~/w/wasabi-project\nsource ~/.cargo/env 2>/dev/null || true\nexport PATH=/usr/local/go/bin:$HOME/go/bin:$PATH\n( %s ) > ~/w/logs/%s.log 2>&1\necho $? > ~/w/logs/%s.rc\n' "$3" "$2" "$2" \
      | "${SSH[@]}" "mkdir -p ~/w/logs ~/w/jobs; cat > ~/w/jobs/$2.sh; chmod +x ~/w/jobs/$2.sh; rm -f ~/w/logs/$2.rc; tmux new-session -d -s '$2' ~/w/jobs/$2.sh"
    echo "started $2";;
  wait)
    "${SSH[@]}" "while [ ! -f ~/w/logs/$2.rc ]; do sleep 20; done; tail -n ${3:-25} ~/w/logs/$2.log; echo RC=\$(cat ~/w/logs/$2.rc); exit \$(cat ~/w/logs/$2.rc)";;
  sh) "${SSH[@]}" "cd ~/w/wasabi-project && $2";;
  push) shift; cd "$ROOT"; for f in "$@"; do scp -q -i "$KEY" "$f" "ubuntu@$IP:w/wasabi-project/$f"; echo "pushed $f"; done;;
esac
