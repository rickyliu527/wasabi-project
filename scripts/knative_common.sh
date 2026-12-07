#!/usr/bin/env bash
# Configuration shared by stock and fork Knative installs (identical for both flavors).
source "$(dirname "$0")/common.sh"

knative_configure() {
  local flavor="$1"
  run kc apply -f "https://github.com/knative/net-kourier/releases/download/${KOURIER_VERSION}/kourier.yaml"
  run kc patch configmap/config-network -n knative-serving --type merge -p '{"data":{"ingress-class":"kourier.ingress.networking.knative.dev"}}'
  run kc patch configmap/config-domain -n knative-serving --type merge -p '{"data":{"wasabi.local":""}}'
  # PVC volumes (module store, cgroup tree) + fieldRef (POD_UID) are needed by WasmBox (upstream manifests)
  run kc patch configmap/config-features -n knative-serving --type merge -p '{"data":{
    "kubernetes.podspec-persistent-volume-claim":"enabled","kubernetes.podspec-persistent-volume-write":"enabled",
    "kubernetes.podspec-fieldref":"enabled","kubernetes.podspec-volumes-emptydir":"enabled"}}'
  # zero-initial-scale for cold-start/burst experiments; grace period recorded in docs/environment.md
  run kc patch configmap/config-autoscaler -n knative-serving --type merge -p '{"data":{
    "allow-zero-initial-scale":"true","scale-to-zero-grace-period":"10s","enable-scale-to-zero":"true"}}'
  # fixed ingress NodePort used by every group (deployment/env.yaml ingress_url)
  run kc -n kourier-system patch svc kourier --type merge -p '{"spec":{"type":"NodePort","ports":[{"name":"http2","port":80,"targetPort":8080,"nodePort":31080,"protocol":"TCP"}]}}'
  log "+ create/update configmap knative-serving/wasabi-flavor flavor=$flavor"
  kc create configmap wasabi-flavor -n knative-serving --from-literal=flavor="$flavor" --from-literal=installed="$(date -Is)" \
      --dry-run=client -o yaml | kc apply -f - >>"$LOG" 2>&1
  run kc wait --for=condition=Available deployment --all -n knative-serving --timeout=600s
  run kc wait --for=condition=Available deployment --all -n kourier-system --timeout=600s
  # record installed images (runner verifies these before every case)
  {
    for d in controller autoscaler activator webhook; do
      echo "$d: $(kc -n knative-serving get deploy $d -o jsonpath='{.spec.template.spec.containers[0].image}')"
    done
    echo "queue-proxy: $(kc -n knative-serving get cm config-deployment -o jsonpath='{.data.queue-sidecar-image}')"
  } > "$ROOT/deployment/knative-${flavor}.images.yaml"
  cat "$ROOT/deployment/knative-${flavor}.images.yaml" | tee -a "$LOG"
}

knative_teardown() {
  # only Knative system namespaces + our namespace's ksvcs; never other workloads
  run kc -n "$NS" delete ksvc --all --wait=true --timeout=300s || true
  for f in "$ROOT"/deployment/knative-installed/*.yaml; do [[ -f "$f" ]] && kc delete -f "$f" --ignore-not-found --wait=true --timeout=300s >>"$LOG" 2>&1 || true; done
  kc delete -f "https://github.com/knative/net-kourier/releases/download/${KOURIER_VERSION}/kourier.yaml" --ignore-not-found >>"$LOG" 2>&1 || true
  for ns in knative-serving kourier-system; do
    kc wait --for=delete "namespace/$ns" --timeout=300s >>"$LOG" 2>&1 || true
  done
  rm -f "$ROOT"/deployment/knative-installed/*.yaml
}

knative_current() { kc -n knative-serving get cm wasabi-flavor -o jsonpath='{.data.flavor}' 2>/dev/null || echo none; }
