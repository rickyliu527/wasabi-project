#!/usr/bin/env bash
# Install pinned toolchain on the Linux node (run with sudo). Idempotent.
source "$(dirname "$0")/common.sh"
require_linux
[[ $EUID -eq 0 ]] || die "run with sudo"
TARGET_USER="${SUDO_USER:-root}"

if [[ -f /proc/sys/fs/binfmt_misc/WSLInterop ]] || grep -qi microsoft /proc/version; then
  log "WSL2 detected — ensure /etc/wsl.conf has [boot] systemd=true"
  grep -q "systemd=true" /etc/wsl.conf 2>/dev/null || printf '[boot]\nsystemd=true\n' >> /etc/wsl.conf
fi

run apt-get update
run apt-get install -y ca-certificates curl gnupg jq git make build-essential pkg-config libssl-dev \
  python3 python3-venv python3-pip sysstat linux-tools-common socat conntrack ebtables ethtool ipset xz-utils
apt-get install -y "linux-tools-$(uname -r)" >>"$LOG" 2>&1 || log "perf for kernel $(uname -r) unavailable (recorded; Exp07 falls back to cpu.stat)"

# Docker CE + containerd.io (Docker's apt repo)
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release; echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list
# Kubernetes 1.30 (pkgs.k8s.io)
curl -fsSL "https://pkgs.k8s.io/core:/stable:/${K8S_MINOR}/deb/Release.key" | gpg --dearmor --yes -o /etc/apt/keyrings/kubernetes-apt-keyring.gpg
echo "deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/${K8S_MINOR}/deb/ /" > /etc/apt/sources.list.d/kubernetes.list
run apt-get update
CTD_VER=$(apt-cache madison containerd.io | awk '{print $3}' | grep '^1\.7\.' | head -1)
[[ -n "$CTD_VER" ]] || die "no containerd.io 1.7.x in Docker repo"
# docker-ce >= 29 requires containerd.io >= 2.1; the spec pins containerd 1.7.x → newest docker-ce 28.x
DOCKER_VER=$(apt-cache madison docker-ce | awk '{print $3}' | grep '^5:28\.' | head -1)
[[ -n "$DOCKER_VER" ]] || die "no docker-ce 28.x (compatible with containerd 1.7) in Docker repo"
run apt-get install -y "containerd.io=$CTD_VER" "docker-ce=$DOCKER_VER" "docker-ce-cli=$DOCKER_VER" docker-buildx-plugin kubelet kubeadm kubectl
run apt-mark hold containerd.io docker-ce docker-ce-cli kubelet kubeadm kubectl
usermod -aG docker "$TARGET_USER"

# Go (WasmBox/fork need go1.22), ko, k6, wasmtime CLI (cross-check only; modules are serialized by wasmtime-go)
cd /tmp
curl -fsSLO "https://go.dev/dl/go${GO_VERSION}.linux-amd64.tar.gz" && rm -rf /usr/local/go && tar -C /usr/local -xzf "go${GO_VERSION}.linux-amd64.tar.gz"
ln -sf /usr/local/go/bin/go /usr/local/bin/go
curl -fsSL "https://github.com/ko-build/ko/releases/download/v${KO_VERSION}/ko_${KO_VERSION}_Linux_x86_64.tar.gz" | tar -xz -C /usr/local/bin ko
curl -fsSL "https://github.com/grafana/k6/releases/download/${K6_VERSION}/k6-${K6_VERSION}-linux-amd64.tar.gz" | tar -xz --strip-components=1 -C /usr/local/bin "k6-${K6_VERSION}-linux-amd64/k6"
curl -fsSL "https://github.com/bytecodealliance/wasmtime/releases/download/${WASMTIME_VERSION}/wasmtime-${WASMTIME_VERSION}-x86_64-linux.tar.xz" | tar -xJ --strip-components=1 -C /usr/local/bin "wasmtime-${WASMTIME_VERSION}-x86_64-linux/wasmtime"

# Rust (pinned by workloads/rust-toolchain.toml) for the target user
sudo -u "$TARGET_USER" bash -c 'command -v rustup >/dev/null || curl -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain none'

# Python venv with pinned requirements
sudo -u "$TARGET_USER" bash -c "cd '$ROOT' && python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt"

mkdir -p "$MODULES_DIR"/{kinds,all,per-app} && chown -R "$TARGET_USER" /var/lib/wasabi
log "tools installed: $(go version) | ko $(ko version) | $(k6 version | head -1) | $(wasmtime --version) | containerd $CTD_VER | $(kubeadm version -o short)"
