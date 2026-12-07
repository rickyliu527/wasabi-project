# Exp01 — Cold Start Latency（spec §4）

**研究問題**：共享已啟動的 WasmBox 能否降低新應用首次 invocation latency？區分外層 Pod 冷啟動、內層 module cold 與 warm。

## 實驗矩陣
N/W/S/F × {hello-0, prime-low} × {pod_cold, warm}；S/F 另加 new_module（warm box、從未載入的新模組 ID、page cache 已以 posix_fadvise 驅逐）。每類 100 樣本 = 4 batches × 25。

## 方法要點
- pod_cold：每個樣本前等待該 service **無任何 Pod 物件**（`cold_evidence.jsonl` 記錄等待時間與 Pod 清單），image 已預拉。
- warm：同一 Ready Pod 連續呼叫，驗證 Pod UID 不變且無 restart，否則 run invalid。
- new_module：每樣本建立新模組檔並驗證由同一 Pod UID 服務。
- 時間戳：Pod created/scheduled/ready（watch）、WasmBox process start、module load / instantiate / call（P4 header）。pinned WasmBox **無模組快取**（每次呼叫皆重新 deserialize），new_module 與 warm 的差異主要來自 page cache。

## 執行
```bash
make exp01 ARGS=--dry-run          # 列出所有 case（不視為完成）
make exp01                         # 依目前 Knative flavor 執行對應 group 的全部 case（resume 支援）
make exp01 ARGS="--case <substring> --runs 1 --rerun"
python experiments/exp01_cold_start/analyze.py   # 只從 results/raw/exp01_cold_start/ 重建
```
參數：`config.yaml`（完整矩陣；config hash 寫入每個 run）。

## 輸出
原始資料：`results/raw/exp01_cold_start/<case>/<run_id>/`；`results/csv/cold_start.csv`、`cold_start_summary.csv`；圖 `ecdf_*`、`quantiles_*`、`timeline_pod_cold`。

## 驗收（spec）
每個 cold 類別有客觀狀態證據及完整樣本數。
