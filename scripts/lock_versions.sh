#!/usr/bin/env bash
# Fill the [resolved-on-linux] section of docs/versions.lock from the live system (never by hand).
source "$(dirname "$0")/common.sh"
f="$ROOT/docs/versions.lock"
sedv() { sed -i "s|^$1 *=.*|$1 = $2|" "$f"; }
sedv "kernel                " "$(uname -r)"
sedv "kubeadm/kubelet       " "$(kubeadm version -o short 2>/dev/null || echo NA) / $(kubelet --version 2>/dev/null | awk '{print $2}')"
sedv "containerd            " "$(containerd --version 2>/dev/null | awk '{print $3}')"
sedv "images.digests        " "see docs/image-digests.txt and docs/fork-image-digests.txt"
sed -i "s|^k6 *=.*|k6                     = $(k6 version 2>/dev/null | head -1 | awk '{print $2}')|" "$f"
{
  echo "rustc: $(cd "$ROOT/workloads" && rustc --version 2>/dev/null)"
  echo "go: $(go version 2>/dev/null)"; echo "ko: $(ko version 2>/dev/null)"
  echo "wasmtime-cli: $(wasmtime --version 2>/dev/null)"; echo "docker: $(docker --version 2>/dev/null)"
  echo "kubectl: $(kubectl version --client -o json 2>/dev/null | jq -r .clientVersion.gitVersion)"
  echo "python: $(python3 --version)"; "$ROOT/.venv/bin/pip" freeze 2>/dev/null | sed 's/^/pip: /'
} > "$ROOT/docs/tool-versions.txt"
log "versions locked"
