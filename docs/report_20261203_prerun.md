# 專題報告：Wasabi（NSDI 2026）階層式 WebAssembly Serverless 之重現與延伸

> 文件狀態（2026-12-03）：系統、八項實驗腳本、分析與報告流程已完成並通過叢集前驗證；**正式實驗尚未執行**，
> 因主機缺少可用的 Linux／cgroup v2 環境（docs/blockers.md B1）。本報告不含任何效能數字；
> 實驗完成後，結果與分析由 `make analyze && make report` 產生於 `docs/results_summary.md`，
> 並補入本報告第 6 節。

## 1. 研究背景與目標
Wasabi 將多個 WebAssembly 應用放進同一個外層 Container（WasmBox），形成「Container 外層 + Wasm sandbox 內層」的階層式隔離，
並以修改版 Knative 依 **memory request** 做 admission/scaling、以 **CPU utilization gate** 控制進入。
本專題依規格以八項實驗量化：冷啟動、記憶體密度、吞吐與尾延遲、突發擴縮、資源感知排隊、超額預訂、吵鬧鄰居隔離、負載相關性。

## 2. 系統與對照組
| 組 | 定義 | 實作 |
|---|---|---|
| N | 原版 Knative + 每 app 一個 native container | `workloads/native-server`（std-only Rust HTTP，與 Wasm 共用同一份函式原始碼、同一 HTTP 介面） |
| W | 原版 Knative + 每 app 一個 Wasm container | 同一 WasmBox image，PVC `subPath` 只暴露一個模組（smoke 驗證） |
| S | 原版 Knative + 共享 WasmBox | 單一 KService 承載所有模組，count-based concurrency |
| F | fork Knative + 共享 WasmBox + resource-aware | `features.knative.dev/superpod`、`metric: memory`、RevisionSpec 欄位 |
| F-abl | F 關閉 CPU gate | `resourceUtilizationThreshold: 10000`（fork 預設＝不設限，無需 patch） |

所有組：Burstable QoS、相同 ingress（Kourier NodePort）、相同 payload/演算法/編譯最佳化、queue-proxy 資源以 annotation 固定並計入預算。
Wasm 一律 wasmtime 24 AOT（由 wasmtime-go v24 序列化，與 WasmBox engine 一致）。

## 3. 上游原始碼分析的關鍵發現（docs/upstream_analysis.md）
1. **WasmBox 不讀 `cpu_quota`/`Memory-Request` header**：每請求固定 1 core 與 1000 MiB；且兩參數位置對調。P3 以 opt-in 方式修正。
2. **無模組快取**：每次呼叫都重新建立 engine 並 deserialize 模組 → 「warm box 新模組」與 warm 的差距主要是 page cache，Exp01 以 P4 計時 header 拆解。
3. **CPU quota 是 per-invocation threaded cgroup**，不是 per-app；同一 app 的並行請求可取得多倍 quota（Exp07 明確區分）。
4. **作者論文所用 image 與 pinned 原始碼不一致**（WasmEdge + 預配置路徑在原始碼中未被呼叫），本專題以 pinned 原始碼建置。
5. fork 將 `resourceUtilizationThreshold` 截成整數（6.5→6），F2 修正；`ResourceBreaker.UpdateConcurrency` 未對外暴露，F1 新增 runtime API 供 Exp06 動態策略使用（不產生新 Revision）。
6. Dockerfile 引用不存在的目錄、stock Knative 下 metrics reporter 會 nil-pointer 崩潰：P1、P2 修正。
7. fork 有 5 個上游單元測試在未修改的 commit 上即 panic（測試未設定 MetricValue），已記錄，非 admission 邏輯錯誤。

## 4. 實驗方法摘要
- **共用 protocol**：open-loop 定速到達（不以 closed-loop 隱藏排隊）、預熱 30 s + 量測 120 s、≥3 次獨立 repetition、固定 seed 隨機化順序、
  run-level 分位數取中位數與 IQR、以 run 為單位 bootstrap CI；延遲只計成功請求，失敗/drop/timeout 以全部 offered 為分母，並檢查請求守恆。
- **資源**：直接讀 cgroup v2（1 s），Pod 層級與 container 層級分開；allocation＝requests 總和（含 sidecar），時間積分為 core·s / MiB·s。
- **安全**：runner 每個 case 前檢查 context/namespace/Knative flavor/殘留；只刪除帶 label 的資源；Exp06 以 host MemAvailable 保護並保留 partial run。
- 各實驗矩陣、判準與輸出見 `experiments/expNN_*/README.md`。

## 5. 延伸工作（課程延伸，非宣稱論文缺少）
- **動態 overbooking 策略**（Exp06）：EWMA 記憶體使用率 + queue pressure + OOM/restart，hysteresis 與 cooldown，經 F1 API 調整 admission cap；Python 單元測試與 Go 並行不超發測試皆通過。
- **公平對照 S-fair**（Exp05）：count-based 上限依 mix 平均宣告記憶體換算為相同總資源。
- **真實 trace**（Exp08）：Azure Functions 2019，優先使用作者 HashApp list，記錄重建方式與資料時間粒度限制。

## 6. 結果與分析
尚未執行（BLOCKED，見第 7 節）。執行後依下列預先登記的問題撰寫，並引用 `results/csv` 與 `results/figures`：
- Exp01：pod-cold vs warm-box/new-module vs warm 的 P50/P95/P99；啟動事件時間線中 WasmBox 的節省出現在哪個階段。
- Exp02：每 app 平均記憶體（含分攤 overhead）隨 app 數的變化；sustainable density 與其失敗模式。
- Exp03：各組 saturation 點、goodput/core、尾延遲；共享是否在高負載下放大干擾。
- Exp04：Pod creations、配置積分、到達穩定 goodput 時間；區分「共享」與「memory-based scaling」各自的貢獻（S vs F）。
- Exp05：各 class P99 與 goodput；admission 不變式微測；CPU gate on/off；head-of-line 與 starvation。
- Exp06：滿足 SLO 的最大 static ratio；同步尖峰的 OOM 風險；dynamic 與 static 的比較。
- Exp07：B 的 P99 slowdown 在 II/III/IV 的差異；quota 生效證據與代價。
- Exp08：Σ峰值/峰值、aggregate CV 與資源節省的關係；真實 trace 是否有相同現象。

## 7. 限制與阻礙
- **B1**：主機 Windows 11 未啟用「虛擬機器平台」，WSL2/Docker 無法啟動，且本 session 無系統管理員權限 → 所有需要 Linux/K8s 的步驟未執行。解法見 runbook §1。
- 單機部署：client 與 server 同機（以 reservedSystemCPUs + taskset 隔離 CPU，仍共用記憶體頻寬）；每 run 記錄 generator lag/drop。
- WSL2 與專用 VM 的 cgroup 委派可能不同；`make preflight` 以實際 threaded cgroup 建立測試驗證。
- Azure trace 只有每分鐘計數，到達時間為重建；所選窗口速率（4.4 RPS）低於 synthetic（40 RPS），只比較正規化指標。
- 論文原 image 與 pinned 原始碼不同（第 3 節第 4 點），結果不等同論文數字。

## 8. 重現
見 `docs/runbook.md`；統一介面 `make preflight / build / smoke / exp01…exp08 / analyze / report`。
