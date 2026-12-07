# Exp06 — Resource Overbooking（spec §9）

**研究問題**：在不改變外層 memory limit 的前提下提高可同時 admission 的宣告 memory，能否提高效率？同步尖峰的風險？

## 實驗矩陣
固定 F 共享 Pod（4 cores / 4 GiB limit 不變），B = limit − pilot 量測 idle 開銷 − 512 MiB 保留。static r ∈ {1.0,1.25,1.5,2.0,3.0}（queue depth = 2×capacity），另一組 queue depth 固定 6B 的敏感度測試；dynamic policy（課程延伸）。三種情境：low_actual（宣告 256、touch 64）、staggered（64/128/224 錯開尖峰）、synchronized（224 同步尖峰）。

## 方法要點
- dynamic：每 5 s 依 memory.current/limit 的 EWMA、queue pressure（inflight > running）、OOM/restart 調整 r（+0.25 需連續 3 窗口且過 cooldown；>80% 或 OOM 立即 −0.5；範圍 1.0–3.0），經 **F1 admin API** 改 capacity，不 patch KService、不產生新 Revision；已 admitted 請求不取消（`policy_decisions.jsonl` 記錄每次決策與理由）。
- 單元測試：`tests/test_lib.py`（上下限、hysteresis、cooldown、EWMA）與 `patches/fork` 的 Go 測試（並行 capacity 變更下不超發）。
- host 安全：MemAvailable < 4 GiB 立即停止 generator（剩餘請求記為 dropped:safety_stop，run 標 partial），不刻意觸發 host OOM；container OOM 屬預期觀測。
- Wasm 線性記憶體需要餘裕：touch 256 MiB 在 256 MiB 限制下會 trap，故重負載 touch 224 MiB、宣告 256 MiB。

## 執行
```bash
make exp06 ARGS=--dry-run          # 列出所有 case（不視為完成）
make exp06                         # 依目前 Knative flavor 執行對應 group 的全部 case（resume 支援）
make exp06 ARGS="--case <substring> --runs 1 --rerun"
python experiments/exp06_overbooking/analyze.py   # 只從 results/raw/exp06_overbooking/ 重建
```
參數：`config.yaml`（完整矩陣；config hash 寫入每個 run）。

## 輸出
原始資料：`results/raw/exp06_overbooking/<case>/<run_id>/`；`overbooking.csv`、`overbooking_summary.csv`、`overbooking_max_slo_ratio.csv`、`overbooking_dynamic_decisions.csv`；圖 `ratio_sweep`、`dynamic_cap_timeline`。

## 驗收（spec）
五個 static ratio + dynamic 皆完成，涵蓋安全與風險負載。
