#!/usr/bin/env bash
# make build: workloads (native + Wasm AOT), golden outputs, images (native, patched WasmBox), module store.
source "$(dirname "$0")/common.sh"
require_linux
cd "$ROOT"
SHA=$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M)
mkdir -p build

# 1. workloads: same Rust source → native + wasm32-wasip1
( cd workloads && run cargo test --release -p wfuncs )
( cd workloads && run cargo build --release --bins -p wfuncs -p native-server )
( cd workloads && run cargo build --release --bins -p wfuncs --target wasm32-wasip1 )

# 2. AOT serialize with wasmtime-go v24 (== WasmBox engine)
( cd tools/precompile && run go mod tidy && run go build -o "$ROOT/build/precompile" . )
for k in hello prime memory matrix realistic; do
  run build/precompile "workloads/target/wasm32-wasip1/release/${k}.wasm" "build/${k}.cwasm"
  install -m 0644 "build/${k}.cwasm" "${MODULES_DIR}/kinds/${k}.cwasm"
done
sha256sum build/*.cwasm "${MODULES_DIR}"/kinds/*.cwasm | tee build/modules.sha256 >> "$LOG"

# 3. golden outputs from the native build; cross-check Wasm (wasmtime 24 CLI) gives identical output
"$ROOT/.venv/bin/python" - <<'PY' | tee -a "$LOG"
import json, subprocess, yaml, sys
inp = yaml.safe_load(open("workloads/inputs.yaml"))["inputs"]
gold, bad = {}, []
for iid, d in inp.items():
    if d["kind"] == "memory" and "mib=300" in d["param"]:
        continue   # limit probe, not a correctness input
    nat = subprocess.run([f"workloads/target/release/{d['kind']}"], input=d["param"], capture_output=True, text=True, timeout=600)
    was = subprocess.run(["wasmtime", "run", f"workloads/target/wasm32-wasip1/release/{d['kind']}.wasm"],
                         input=d["param"], capture_output=True, text=True, timeout=600)
    gold[iid] = nat.stdout.strip()
    if nat.returncode or was.returncode or nat.stdout.strip() != was.stdout.strip():
        bad.append((iid, nat.stdout.strip(), was.stdout.strip(), was.stderr[-200:]))
json.dump(gold, open("workloads/golden.json", "w"), indent=1, sort_keys=True)
print(f"golden outputs: {len(gold)}; native/wasm mismatches: {len(bad)}")
for b in bad: print("MISMATCH", b)
sys.exit(1 if bad else 0)
PY

# 4. images
run docker build -f workloads/Dockerfile.native -t "${REGISTRY}/wasabi-native:${SHA}" workloads
run docker push "${REGISTRY}/wasabi-native:${SHA}"
rm -rf build/wasmbox-src
run git clone --quiet --shared --no-checkout upstream/wasabi/wasmbox build/wasmbox-src
run git -C build/wasmbox-src checkout --quiet "$(git -C upstream/wasabi/wasmbox rev-parse HEAD)"
for p in "$ROOT"/patches/wasmbox/*.patch; do run git -C build/wasmbox-src apply --index "$p"; done
run docker buildx build --load -t "${REGISTRY}/wasmbox:${SHA}" build/wasmbox-src
run docker push "${REGISTRY}/wasmbox:${SHA}"
NATIVE_DIGEST=$(docker inspect --format '{{index .RepoDigests 0}}' "${REGISTRY}/wasabi-native:${SHA}")
WASMBOX_DIGEST=$(docker inspect --format '{{index .RepoDigests 0}}' "${REGISTRY}/wasmbox:${SHA}")
cat > deployment/images.yaml <<EOF
# written by scripts/build.sh — images referenced by digest for reproducibility
native: ${NATIVE_DIGEST}
wasmbox: ${WASMBOX_DIGEST}
EOF
{ echo "native  ${NATIVE_DIGEST}"; echo "wasmbox ${WASMBOX_DIGEST}"; } > docs/image-digests.txt
# pre-pull on the node so 'pod cold' excludes image download (spec Exp01)
run sudo crictl pull "${NATIVE_DIGEST}"
run sudo crictl pull "${WASMBOX_DIGEST}"
bash scripts/lock_versions.sh
log "build complete: $(cat deployment/images.yaml | tail -2 | tr '\n' ' ')"
