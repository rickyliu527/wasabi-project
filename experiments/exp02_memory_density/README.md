# Exp02 — Memory Overhead and Density（spec §5）

**研究問題**：共享外層 runtime 是否節省固定開銷並提高同等 SLO 下可服務的 app 數量？

## 實驗矩陣
residency：N/W/S/F × app 數 {1,10,20,50,100}（N/W 每 app 1 replica；S/F 1 個共享 Pod），idle 60 s + active 120 s（每 app 1 RPS）。sustainable：namespace ResourceQuota（requests 4 cores / 8 GiB，含 sidecar）下倍增再二分搜尋最大 app 數（SLO：P99 ≤ 500 ms、成功率 ≥ 99%）。

## 方法要點
- 兩種密度定義分開回報；無法部署（quota 拒絕 / Pending）記為容量失敗，不填零、不外推。
- WasmBox 無常駐模組快取 → 模組為 on-demand 載入，不宣稱常駐密度。
- 記憶體：Pod cgroup working set / RSS（Pod 列）與 user / queue-proxy 分項；allocation = requests 總和。

## 執行
```bash
make exp02 ARGS=--dry-run          # 列出所有 case（不視為完成）
make exp02                         # 依目前 Knative flavor 執行對應 group 的全部 case（resume 支援）
make exp02 ARGS="--case <substring> --runs 1 --rerun"
python experiments/exp02_memory_density/analyze.py   # 只從 results/raw/exp02_memory_density/ 重建
```
參數：`config.yaml`（完整矩陣；config hash 寫入每個 run）。

## 輸出
原始資料：`results/raw/exp02_memory_density/<case>/<run_id>/`；`density.csv`、`density_summary.csv`、`density_sustainable.csv`；圖 `memory_vs_apps`。

## 驗收（spec）
resident 與 sustainable 兩種定義都有資料。
