# Wasabi (NSDI 2026) — 重現與延伸實驗專案

論文：*Hierarchical Integration of WebAssembly in Serverless for Efficiency and Interoperability*（Baqershahi et al., NSDI '26）。
本專案依 `../Wasabi_AGENT_SPEC.md` 建立：pinned 上游原始碼、四組對照（N/W/S/F + F-abl）、八項實驗的獨立腳本、
真實資料採集與分析流程。**所有數字只來自 `results/raw/` 的實測原始資料**；目前執行狀態見 `docs/status.json`
與 `docs/results_summary.md`（`make report` 產生），阻礙見 `docs/blockers.md`。

## 目錄
```
upstream/wasabi/        pinned 上游（wasabi 2013085 / WasmBox 153a705 / fork 3b9d00f），不修改
patches/wasmbox/        P1–P4 最小可逆 patch（Dockerfile、nil-conn、resource headers/cgroup 開關、計時 header）
patches/fork/           F1（/sp-capacity runtime admission API + Go 測試）、F2（threshold 不截斷）
workloads/              同一份 Rust 原始碼 → native 與 wasm32-wasip1（hello/prime/memory/matrix/realistic）
tools/precompile/       以 wasmtime-go v24（與 WasmBox 相同 engine）序列化 AOT 模組
deployment/             env.yaml（cluster 綁定）、storage.yaml（PV/PVC）、images.yaml（build 產生 digest）
lib/wasabi_exp/         共用框架：harness、manifests、loadgen（open-loop）、collector（cgroup v2）、stats、traces、policy
experiments/expNN_*/    每項實驗：README、config.yaml、run.py、analyze.py
scripts/                setup_* / switch_knative / build / preflight / smoke / pilot / analyze / report
tests/                  單元與整合測試（無需 cluster）
data/azure2019/         Azure Functions 2019 trace（CC-BY；SOURCE_URL、SHA256SUMS）
results/{raw,csv,figures}/  原始資料、CSV、圖（PNG 150 dpi + SVG）
docs/                   versions.lock、upstream_analysis、environment、runbook、report、blockers、status
```

## 統一操作介面
| 指令 | 作用 |
|---|---|
| `make preflight` | 硬體、版本、cgroup v2 threaded 委派實測、registry、cluster、Knative flavor |
| `make build` | Rust → native + Wasm、AOT 序列化、golden 輸出（native 與 Wasm 交叉比對）、image、模組庫 |
| `make smoke` | 正確性、同 Pod 多 app、threaded cgroup + quota 實際限速、Wasm 記憶體 trap、W 單模組、F1 API、metrics |
| `make exp01` … `make exp08` | 依 config 執行並保存原始資料（`ARGS="--dry-run|--case X|--runs N|--rerun|--group G"`） |
| `make analyze` | 只從 raw results 重建 CSV 與圖 |
| `make report` | 狀態表、圖表索引、結果摘要（`docs/results_summary.md`） |
| `make test` / `make traces` / `make pilot` | 單元測試／Exp08 trace 產生驗證／正式實驗前校準 |

stock（N/W/S）與 fork（F/F-abl）Knative **不同時安裝**：`make knative-stock` / `make knative-fork` 切換並驗證 image；
runner 在每個 case 前檢查 context、namespace 與 flavor，不符即拒絕執行。

## 從新機器重現
完整步驟見 `docs/runbook.md`。摘要：
1. Linux（建議 Ubuntu 24.04 VM；或 Windows 上以 `scripts/setup_wsl.ps1` 啟用 WSL2 + cgroup v2）
2. `sudo bash scripts/setup_tools.sh && sudo bash scripts/setup_cluster.sh`
3. `make knative-stock && make build && make preflight && make smoke && make pilot`
4. `make all-stock`（N/W/S 全部實驗）→ `make all-fork`（F/F-abl）→ `make analyze && make report`

## 驗證輸出
- 每個 run：`results/raw/<exp>/<case>/<run_id>/{metadata.json,requests.csv,resources.csv,events.jsonl,config.yaml,logs/,manifests/,state/}`
- `metadata.json.validity` 只有 `valid` 會進入分析；invalid/partial 保留並列於報告。
- `requests.csv` 守恆：offered = sent + dropped；sent = 成功 + 錯誤輸出 + HTTP 錯誤 + timeout + transport。
