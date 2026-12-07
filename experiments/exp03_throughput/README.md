# Exp03 — Throughput and Tail Latency（spec §6）

**研究問題**：共享 runtime 的效能與資源競爭何時造成 saturation？

## 實驗矩陣
N/W/S/F × {cpu, mixed} × 總 offered RPS {10,50,100,200,500}，10 apps，固定 limits 預算 4 cores / 4 GiB **含 queue-proxy**（N/W 每 Pod =（預算 − 10×sidecar）/10）。30 s warmup + 120 s 量測，3 repetitions。

## 方法要點
- open-loop constant arrival（round-robin 分配至 10 apps）。
- saturation 預先定義：goodput < 0.9 × offered，或 P99 > 500 ms，或失敗率 > 1%。
- client 瓶頸：generator lag > 200 ms 且有 drop → run invalid 並需重測。
- pilot 若 500 RPS 仍未飽和，追加 `extra_rps_if_not_saturated`。

## 執行
```bash
make exp03 ARGS=--dry-run          # 列出所有 case（不視為完成）
make exp03                         # 依目前 Knative flavor 執行對應 group 的全部 case（resume 支援）
make exp03 ARGS="--case <substring> --runs 1 --rerun"
python experiments/exp03_throughput/analyze.py   # 只從 results/raw/exp03_throughput/ 重建
```
參數：`config.yaml`（完整矩陣；config hash 寫入每個 run）。

## 輸出
原始資料：`results/raw/exp03_throughput/<case>/<run_id>/`；`throughput.csv`、`throughput_summary.csv`；圖 `throughput_{cpu,mixed}`（goodput、P99、CPU 使用率、失敗+drop 率）。

## 驗收（spec）
圖表含過載與未過載點；失敗/drop 以全部 offered 為分母。
