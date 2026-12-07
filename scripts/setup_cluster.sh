#!/usr/bin/env bash
# Single-node kubeadm cluster dedicated to the experiments (run with sudo on the dedicated node/WSL distro).
# Refuses to run if a kubelet/cluster already exists (never touches an existing cluster).
source "$(dirname "$0")/common.sh"
require_linux
[[ $EUID -eq 0 ]] || die "run with sudo"
TARGET_USER="${SUDO_USER:-root}"
TARGET_HOME=$(getent passwd "$TARGET_USER" | cut -d: -f6)

if [[ -f /etc/kubernetes/admin.conf ]]; then
  die "/etc/kubernetes/admin.conf exists — a cluster is already initialised here. Not touching it. (To rebuild deliberately: sudo kubeadm reset)"
fi

# Oracle-provided images end INPUT/FORWARD with "REJECT icmp-host-prohibited", which drops pod<->pod and
# pod->apiserver (10.96.0.1 DNAT to node IP) traffic. Keep the rejects; only allow the cluster's own CIDRs
# in front of them (runtime + /etc/iptables/rules.v4). Exposure is unchanged: the VCN security list only
# admits TCP/22 from the operator IP.
SVC_CIDR="10.96.0.0/12"
if [[ -f /etc/iptables/rules.v4 ]] && grep -q 'icmp-host-prohibited' /etc/iptables/rules.v4; then
  log "Oracle image iptables detected — allowing ${POD_CIDR} and ${SVC_CIDR} before the default REJECTs"
  cp -n /etc/iptables/rules.v4 /etc/iptables/rules.v4.orig-wasabi
  for rule in "INPUT -s ${POD_CIDR} -j ACCEPT" "INPUT -s ${SVC_CIDR} -j ACCEPT" \
              "FORWARD -s ${POD_CIDR} -j ACCEPT" "FORWARD -d ${POD_CIDR} -j ACCEPT"; do
    chain=${rule%% *}
    iptables -C $rule 2>/dev/null || iptables -I $chain $(iptables -S $chain | grep -n 'icmp-host-prohibited' | head -1 | cut -d: -f1 | awk '{print $1-1}') ${rule#* }
    grep -qF -- "-A $rule" /etc/iptables/rules.v4 || \
      sed -i "0,/^-A $chain -j REJECT --reject-with icmp-host-prohibited/s##-A $rule\n&#" /etc/iptables/rules.v4
  done
  run iptables -S INPUT
  run iptables -S FORWARD
fi

# kernel prerequisites
run swapoff -a
sed -i.bak '/\sswap\s/s/^/#/' /etc/fstab || true
printf 'overlay\nbr_netfilter\n' > /etc/modules-load.d/k8s.conf
modprobe overlay; modprobe br_netfilter
cat > /etc/sysctl.d/99-k8s.conf <<EOF
net.bridge.bridge-nf-call-iptables=1
net.bridge.bridge-nf-call-ip6tables=1
net.ipv4.ip_forward=1
EOF
run sysctl --system

# containerd: systemd cgroup driver + local registry via certs.d
mkdir -p /etc/containerd
containerd config default > /etc/containerd/config.toml
sed -i 's/SystemdCgroup = false/SystemdCgroup = true/' /etc/containerd/config.toml
sed -i 's#config_path = ""#config_path = "/etc/containerd/certs.d"#' /etc/containerd/config.toml
mkdir -p "/etc/containerd/certs.d/${REGISTRY}"
printf 'server = "http://%s"\n[host."http://%s"]\n  capabilities = ["pull","resolve","push"]\n  skip_verify = true\n' "$REGISTRY" "$REGISTRY" > "/etc/containerd/certs.d/${REGISTRY}/hosts.toml"
run systemctl restart containerd
run systemctl enable --now docker

# local registry (bound to localhost only)
docker inspect wasabi-registry >/dev/null 2>&1 || run docker run -d --restart=always -p 127.0.0.1:5000:5000 --name wasabi-registry registry:2

NCPU=$(nproc)
RESERVED="$((NCPU-2))-$((NCPU-1))"     # last two CPUs for client/collector (deployment/env.yaml client_cpus)
cat > /tmp/kubeadm.yaml <<EOF
apiVersion: kubeadm.k8s.io/v1beta3
kind: InitConfiguration
nodeRegistration:
  criSocket: unix:///run/containerd/containerd.sock
---
apiVersion: kubeadm.k8s.io/v1beta3
kind: ClusterConfiguration
clusterName: ${CLUSTER_NAME}
networking:
  podSubnet: ${POD_CIDR}
---
apiVersion: kubelet.config.k8s.io/v1beta1
kind: KubeletConfiguration
cgroupDriver: systemd
cpuManagerPolicy: static
reservedSystemCPUs: "${RESERVED}"
maxPods: 400
evictionHard: {memory.available: "1Gi"}
EOF
cp /tmp/kubeadm.yaml "$LOGDIR/kubeadm.yaml"
run kubeadm init --config /tmp/kubeadm.yaml
mkdir -p "$TARGET_HOME/.kube"
cp /etc/kubernetes/admin.conf "$TARGET_HOME/.kube/config"
chown -R "$TARGET_USER" "$TARGET_HOME/.kube"
export KUBECONFIG=/etc/kubernetes/admin.conf
run kubectl taint nodes --all node-role.kubernetes.io/control-plane- || true   # dedicated single node only
run kubectl apply -f "https://github.com/flannel-io/flannel/releases/download/${FLANNEL_VERSION}/kube-flannel.yml"
run kubectl wait --for=condition=Ready node --all --timeout=300s
run kubectl create namespace "$NS"

# experiment PVs/PVCs: host cgroup2 tree (WasmBox) and the module store
run kubectl apply -f "$ROOT/deployment/base/storage.yaml"
run kubectl -n "$NS" wait --for=jsonpath='{.status.phase}'=Bound pvc --all --timeout=120s
sed -i "s/^client_cpus:.*/client_cpus: \"${RESERVED}\"/" "$ROOT/deployment/env.yaml"
run kubectl get nodes -o wide
run kubectl get pods -A
log "cluster ready: context ${KCTX}, namespace ${NS}, reserved CPUs ${RESERVED} for client"
