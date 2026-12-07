# Exp04 — Burst Traffic and Autoscaling（spec §7）

**研究問題**：資源共享與 resource-aware scaling 能否降低突發流量的 Pod churn 及配置量？

## 實驗矩陣
N/W/S/F × {simultaneous, staggered（每 app 偏移 2 s）} + repeated（5 個循環），20 apps，minScale 0，同一 ResourceQuota（requests 8 cores / 8 GiB）。總流量 10 → 200 → 20 → 0 RPS（各 60 s），之後監控至 scale-to-zero 或 10 分鐘（censored）。

## 方法要點
- N/W/S 依 concurrency；F 依 memory（fork）。stable/panic window 一致（60 s / 10% / 200%）。
- Pod creation = 唯一 UID（watch 事件），非快照差值。
- 指標：首個新 Ready 時間、穩定 goodput 時間（連續 10 s ≥ 95%）、scale-to-zero 時間、core·s 與 MiB·s 配置積分。

## 執行
```bash
make exp04 ARGS=--dry-run          # 列出所有 case（不視為完成）
make exp04                         # 依目前 Knative flavor 執行對應 group 的全部 case（resume 支援）
make exp04 ARGS="--case <substring> --runs 1 --rerun"
python experiments/exp04_autoscaling/analyze.py   # 只從 results/raw/exp04_autoscaling/ 重建
```
參數：`config.yaml`（完整矩陣；config hash 寫入每個 run）。

## 輸出
原始資料：`results/raw/exp04_autoscaling/<case>/<run_id>/`；`autoscaling.csv`、`autoscaling_summary.csv`、`autoscaling_timeseries.csv`；圖 `timeseries_*`、`summary_bars`。

## 驗收（spec）
有實際 scale-up/down 證據；同時報告時間積分與 SLO。
