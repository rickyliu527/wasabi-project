#!/usr/bin/env bash
# make preflight: hardware, OS, cgroup v2 + threaded cpu delegation, tools, registry, cluster, flavor.
# Writes results/environment.txt (raw) and prints a PASS/FAIL table. Non-destructive.
source "$(dirname "$0")/common.sh"
OUT="$ROOT/results/environment.txt"
fails=0
check() { local name="$1"; shift; if "$@" >/dev/null 2>&1; then echo "PASS  $name"; else echo "FAIL  $name"; fails=$((fails+1)); fi; }

{
  echo "# preflight $(date -Is) on $(hostname)"
  echo "== uname =="; uname -a
  echo "== os =="; cat /etc/os-release 2>/dev/null | head -4
  echo "== wsl =="; grep -qi microsoft /proc/version && echo "WSL2 kernel: $(cat /proc/version)" || echo "not WSL"
  echo "== cpu =="; lscpu | head -20
  echo "== mem =="; free -h
  echo "== disk =="; df -h / /var/lib 2>/dev/null
  echo "== cgroup =="; stat -fc %T /sys/fs/cgroup; cat /sys/fs/cgroup/cgroup.controllers; cat /sys/fs/cgroup/cgroup.subtree_control
  echo "== tools =="; for t in docker kubectl kubeadm containerd go ko k6 cargo rustup wasmtime python3 perf jq; do printf '%-10s %s\n' "$t" "$(command -v $t || echo MISSING)"; done
  echo "== versions =="; kubectl version --client 2>&1 | head -1; containerd --version 2>&1; go version 2>&1; k6 version 2>&1 | head -1; wasmtime --version 2>&1; docker --version 2>&1
  echo "== cluster =="; kubectl config current-context 2>&1; kubectl get nodes -o wide 2>&1; kubectl get pods -A 2>&1 | head -40
  echo "== knative flavor =="; kubectl -n knative-serving get cm wasabi-flavor -o jsonpath='{.data}' 2>&1; echo
} > "$OUT" 2>&1

echo "== preflight checks =="
check "Linux"                         test "$(uname -s)" = Linux
check "cgroup v2 unified"             test "$(stat -fc %T /sys/fs/cgroup 2>/dev/null)" = cgroup2fs
check "cpu controller available"      grep -qw cpu /sys/fs/cgroup/cgroup.controllers
check "systemd PID1"                  test "$(ps -p 1 -o comm=)" = systemd
check ">= 8 CPUs"                     test "$(nproc)" -ge 8
check ">= 15 GiB RAM"                 test "$(awk '/MemTotal/{print int($2/1048576)}' /proc/meminfo)" -ge 15
check ">= 60 GiB free on /var/lib"    test "$(df -BG --output=avail /var/lib | tail -1 | tr -dc 0-9)" -ge 60
for t in docker kubectl kubeadm go ko k6 cargo wasmtime python3 jq; do check "tool $t" command -v $t; done
check "python venv deps"              "$ROOT/.venv/bin/python" -c "import pandas,numpy,matplotlib,scipy,aiohttp,yaml,requests"
# threaded cgroup delegation test (what WasmBox does per request), in a throwaway cgroup
cg_test() {
  local d=/sys/fs/cgroup/wasabi-preflight
  sudo -n true 2>/dev/null || return 1
  sudo mkdir -p $d && echo "+cpu" | sudo tee $d/cgroup.subtree_control >/dev/null &&
  sudo mkdir -p $d/t1 && echo threaded | sudo tee $d/t1/cgroup.type >/dev/null &&
  echo "25000 100000" | sudo tee $d/t1/cpu.max >/dev/null && test "$(cat $d/t1/cgroup.type)" = threaded
  local rc=$?; sudo rmdir $d/t1 $d 2>/dev/null; return $rc
}
check "threaded cpu cgroup delegation" cg_test
check "registry reachable"            curl -fsS "http://${REGISTRY}/v2/"
check "kube context ${KCTX}"          test "$(kubectl config current-context 2>/dev/null)" = "$KCTX"
check "node Ready"                    kubectl --context "$KCTX" wait --for=condition=Ready node --all --timeout=5s
check "namespace ${NS}"               kubectl --context "$KCTX" get ns "$NS"
check "PVCs Bound"                    bash -c "test -z \"\$(kubectl --context $KCTX -n $NS get pvc -o jsonpath='{.items[?(@.status.phase!=\"Bound\")].metadata.name}')\" && kubectl --context $KCTX -n $NS get pvc wasmws-wasm-pvc"
check "Knative installed (flavor cm)" kubectl --context "$KCTX" -n knative-serving get cm wasabi-flavor
check "perf available (optional)"     command -v perf
echo "raw environment: $OUT"
echo "failures: $fails (perf is optional)"
[[ $fails -le 1 ]] || exit 1
