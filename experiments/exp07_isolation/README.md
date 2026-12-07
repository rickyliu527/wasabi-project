# Exp07 — Noisy Neighbor and CPU Isolation（spec §10）

**研究問題**：多個 Wasm app 共用外層 Container 時，threaded cgroups 能保護 latency-sensitive app 到何種程度？

## 實驗矩陣
外層 2 cores。B：prime-low 20 RPS open-loop；A：prime-high，需求 0/50/100/200%（ceil(L/100) 條 closed-loop stream，duty = L/100/k，以實測服務時間換算 think time）。情境 I（B 單獨）、II（同 WasmBox，`PER_REQUEST_CGROUP=false`，P3）、III（同 WasmBox，每請求 threaded cgroup，quota A=B=1000m）、IV（W：兩個獨立 container 各 limit 1 core）。另有 quota microbench（250/500/1000m）與 memory aggressor 補充。

## 方法要點
- **WasmBox quota 是每個 invocation 一個 threaded cgroup**（非每 app）：A 兩個並行請求合計可得 2 × quota。IV 是 per-container 上限。報告會明確區分。
- 證據：`quota_verification.jsonl`（cgroup.type、cgroup.threads、cpu.max、cpu.stat，0.5 s 快照）、Pod cgroup throttled_usec/nr_throttled、perf（若可用；否則記錄 unavailable）。
- 不宣稱形式化安全證明。

## 執行
```bash
make exp07 ARGS=--dry-run          # 列出所有 case（不視為完成）
make exp07                         # 依目前 Knative flavor 執行對應 group 的全部 case（resume 支援）
make exp07 ARGS="--case <substring> --runs 1 --rerun"
python experiments/exp07_isolation/analyze.py   # 只從 results/raw/exp07_isolation/ 重建
```
參數：`config.yaml`（完整矩陣；config hash 寫入每個 run）。

## 輸出
原始資料：`results/raw/exp07_isolation/<case>/<run_id>/`；`isolation.csv`、`isolation_summary.csv`、`isolation_quota_check.csv`、`isolation_quota_microbench.csv`；圖 `noisy_neighbor`。

## 驗收（spec）
四情境均有數據，啟用/停用 per-request quota 有實際證據。
