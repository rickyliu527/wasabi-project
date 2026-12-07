# Exp08 — Workload Correlation and Aggregation（spec §11）

**研究問題**：不同應用需求尖峰是否同步，會如何影響共享的資源效率與 tail latency？

## 實驗矩陣
N/W/S/F × {uniform, independent, correlated, azure}，20 apps，10 分鐘，autoscaling 設定與 quota 直接沿用 Exp04 config。

## 方法要點
- `make_traces.py`（固定 seed）：synthetic 每 app 恰 1200 請求（平均 2 RPS），60 s cycle / 10 s burst / 高低比 10；independent 以 seeded 相位分散，correlated 同相位。
- Azure Functions 2019（CC-BY，GitHub release asset；sha256 記錄於 `data/azure2019/SHA256SUMS.txt`）：day 1 第 0–10 分鐘，優先使用作者 HashApp list，函式按 HashApp 加總；每分鐘計數以 seeded uniform jitter 重建到達時間（**非原始毫秒時間戳**）；只允許降比例，實際窗口 2625 次（4.4 RPS），不放大。
- 驗證：各 app 總數、aggregate 平均/峰值、Σ峰值/峰值、Pearson（常數序列為 NA）、aggregate CV（1 s 與 60 s bin）→ `trace_metadata.json`、`results/csv/correlation_traces.csv`、`results/figures/exp08_correlation/trace_validation.png`。

## 執行
```bash
make exp08 ARGS=--dry-run          # 列出所有 case（不視為完成）
make exp08                         # 依目前 Knative flavor 執行對應 group 的全部 case（resume 支援）
make exp08 ARGS="--case <substring> --runs 1 --rerun"
python experiments/exp08_correlation/analyze.py   # 只從 results/raw/exp08_correlation/ 重建
```
參數：`config.yaml`（完整矩陣；config hash 寫入每個 run）。

## 輸出
原始資料：`results/raw/exp08_correlation/<case>/<run_id>/`；`correlation.csv`、`correlation_summary.csv`、`correlation_traces.csv`；`traces/*.csv`、`trace_metadata.json`；圖 `trace_validation`、`saving_vs_correlation`。

## 驗收（spec）
四種 workload 均有來源與驗證，N/W/S/F 使用相同 trace（checksum 於每 run 檢查）。
