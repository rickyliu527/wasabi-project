# Exp05 — Resource-aware Queuing（spec §8）

**研究問題**：memory-request admission 與 CPU utilization gate 能否改善異質 workload 下的排隊與資源競爭？

## 實驗矩陣
單一共享 WasmBox replica（4 cores / 1 GiB）。S（count-based，C=8）、S-fair（C = floor(B / 該 mix 平均宣告 MiB)，相同總資源的公平對照）、F（memory admission B=768 MiB + CPU gate 3 cores）、F-abl（同 F，gate 關閉 = threshold 10000，即 fork 預設，無需 patch）。mix 80/10/10、33/34/33、10/10/80（light/cpu_heavy/mem_heavy）× 3 負載等級 × 3 repetitions。微測：admission（12 個 256 MiB 重疊請求，輪詢 /sp-capacity 驗證 running ≤ capacity、超過 queue depth 回 503）、CPU gate on/off、head-of-line。

## 方法要點
- 參數來源（pinned fork）：`pkg/queue/sp_handler.go:47`（Memory-Request，MB，預設 200）、`sp_breaker.go:178`（admission 條件）、`revision_types.go:86-88`（RevisionSpec 欄位）、`queue.go:383`（threshold 被截成整數 → F2 patch）。
- queue 狀態：F 由 F1 `/sp-capacity`；S 由 queue-proxy :9091 metrics（原始文字保存）。
- 每請求 pre-execution wait = WasmBox 接收時間 − client 送出時間（同機同時鐘）。

## 執行
```bash
make exp05 ARGS=--dry-run          # 列出所有 case（不視為完成）
make exp05                         # 依目前 Knative flavor 執行對應 group 的全部 case（resume 支援）
make exp05 ARGS="--case <substring> --runs 1 --rerun"
python experiments/exp05_queuing/analyze.py   # 只從 results/raw/exp05_queuing/ 重建
```
參數：`config.yaml`（完整矩陣；config hash 寫入每個 run）。

## 輸出
原始資料：`results/raw/exp05_queuing/<case>/<run_id>/`；`queuing.csv`、`queuing_class.csv`、`queuing_class_summary.csv`、`queuing_micro.csv`、`queuing_timeline_*.csv`；圖 `p99_by_class`。

## 驗收（spec）
至少一項微測證明 resource-aware 機制生效；含 count-based 對照與 CPU gate ablation；無改善也完整呈現。
