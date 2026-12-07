# 叢集前驗證紀錄（Windows 主機，2026-12-03）

以下是在沒有 Linux/Kubernetes 的情況下**實際執行**的檢查。它們驗證程式碼與工具鏈的正確性，**不是實驗數據**，
不進入 results/csv 或任何圖表（時間含 wasmtime CLI JIT 編譯，且為 Windows 主機，無參考價值）。

| 檢查 | 工具 | 結果 |
|---|---|---|
| 分析/trace/policy/manifest 單元測試 | pytest（Python 3.13） | 20 passed |
| load generator 整合測試（假 WasmBox server：open-loop 不受慢回應拖累、正確性分類、timeout、503、守恆、lag drop、safety stop） | pytest | 4 passed（共 24） |
| 8 個 runner `--dry-run` | Python | 626 個 planned runs，無執行、無狀態變為完成 |
| `make analyze` / `make report` 無資料時 | Python | 8 項均 BLOCKED、無任何數字；僅輸出由真實 trace 產生的 Exp08 驗證圖 |
| Exp08 trace 產生與驗證 | make_traces.py | uniform/independent/correlated 每 app 1200 請求；Pearson NA/−0.004/0.982；CV 0/0.29/1.34；Azure 2625 次（4.4 RPS），Pearson 0.001，CV 0.86 |
| **Bug 修正**：trace 分配的 largest-remainder 在餘數相同時使最後 100 個低速 bin 無請求 | 驗證圖發現 | 改為 systematic rounding；新增回歸測試 `test_rates_to_arrivals_no_tail_starvation` |
| Rust workloads → wasm32-wasip1（rustc 1.83.0） | cargo | build OK；`cargo test` 在 wasmtime 24 內執行：2 passed |
| 全部輸入以 wasmtime 24.0.0 CLI 執行 | wasm_check | 17/17 rc=0；prime 5 組與獨立 Python 篩法 oracle 完全一致；hello 一致 |
| Wasm 線性記憶體上限 256 MiB | wasmtime `-W max-memory-size=268435456` | touch 224 MiB → OK；256 MiB → trap；300 MiB → trap（證實 mem_heavy 宣告 256/touch 224 的設計） |
| fork patch F1/F2：gofmt、`GOOS=linux go vet`（queue、sharedmain、reconciler） | Go 1.22.8 | 無錯誤 |
| fork queue 測試（patched） | `go test ./pkg/queue/` | 新增 3 個 F1 測試 PASS；23 個上游 breaker/semaphore 測試 PASS；5 個上游 ResourceBreaker 測試在**未修改的 pinned commit 上同樣 panic**（缺 MetricValue，K10），屬上游測試缺陷 |
| WasmBox patch P1–P4 | gofmt / 人工審閱 | 無法在 Windows 編譯（需 cgo + Linux 版 wasmtime/WasmEdge 函式庫）；將由 `make build` 的 docker build 實際編譯 |
| 下載 URL（Knative、Kourier、flannel、k8s apt、ko、Go、k6、wasmtime、Docker） | curl -I | 全部 HTTP 200 |

原始輸出：本次 session 的命令輸出；可用以下指令重跑：
```bash
python -m pytest -q tests
python experiments/exp08_correlation/make_traces.py
for e in experiments/exp0*/; do python $e/run.py --dry-run; done
```
