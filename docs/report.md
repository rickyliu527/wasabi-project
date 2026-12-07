# 專題報告：Wasabi（NSDI 2026）階層式 WebAssembly Serverless 之重現、量測與延伸

> 文件版本：2026-12-07（正式實驗全部完成後撰寫）。
> 所有數字皆來自 `results/csv/*.csv`（由 `make analyze` 從 `results/raw/` 重建），以及本報告新增的逐 run 失敗診斷
> `results/csv/run_failure_diagnosis.csv`。沒有任何數字是推估或手填的。自動產生的完整表格見 `docs/results_summary.md`。
> 舊版（實驗前）報告保留為 `docs/report_20261203_prerun.md`。第 1 章整理原論文內容（依 USENIX 官方 PDF），其餘各章為本專題的實作與量測。

## 摘要

Wasabi 把多個 WebAssembly 應用放進同一個外層 Container（WasmBox），形成「Container 外層 + Wasm sandbox 內層」的階層式隔離，
並以修改版 Knative 依 **memory request** 做 admission 與 scaling。本專題在一台 8 vCPU / 32 GB 的 Oracle Cloud VM 上，以單節點
Kubernetes 1.30 + Knative 1.15.2 建置四個對照組（N：每 app 一個 native container；W：每 app 一個 Wasm container；
S：原版 Knative + 共享 WasmBox；F：fork Knative + 共享 WasmBox + resource-aware admission），完成全部 8 項實驗，
共 **626 個正式 run，全部有效（validity = valid），所有實驗狀態 PASS**，client 端連線錯誤為 0。

原論文在 8 節點叢集上以 300 個 Azure app 測得記憶體配置低 8–11 倍、CPU 配置低 10–14 倍、Pod 建立數減少超過 98%（第 1 章）。
本專題在單節點上**重現了這些趨勢**（真實 trace 下記憶體配置低 3.6 倍、CPU 低 5.7 倍、Pod 建立數減少 98.7%），
但倍數較小；multiplexer 開銷與超額配置的安全性則與論文不同，原因見 1.8 節。

主要發現：

1. **記憶體密度是最明確的收益**：100 個 app 閒置時，共享 WasmBox（S）Pod working set 僅 18.8 MiB，N 為 790 MiB、W 為 1,360 MiB
   （42× / 72×）。在相同 ResourceQuota 下，可持續服務的 app 數由 40（N/W）提升到 293（S）/ 307（F）。
2. **突發流量下大幅減少 Pod churn 與配置量**：20 個 app 同時突發時，S/F 只建立 1 個 Pod（N/W 20 個），CPU 配置積分少約 78–79%、
   記憶體配置積分少約 66–67%，且 0 失敗；代價是 P99 由 17 ms（N）升到 40–48 ms。
3. **冷啟動**：pinned WasmBox **沒有模組快取**，「warm box 載入新模組」（12 ms）與 warm（11 ms）幾乎相同，均約為 Pod 冷啟動
   （1.0–1.5 s）的 1/100；但 Wasm 的 warm 延遲比 native（1.8 ms）高約 6 倍。
4. **resource-aware admission（F）的主要價值是「過載保護」**，不是提升吞吐：過載時 F 以 503 快速拒絕，維持約 49–130 RPS goodput、
   0 次 OOM；S（無並行上限）在過載時 queue-proxy sidecar 被 OOM kill、進入 CrashLoop，goodput 掉到 2–10 RPS。
   Exp05 的異質負載下，F 在所有 mix 都避免了 S/S-fair 的 user-container OOM。
5. **CPU utilization gate 在本實驗中有害**：gate 開啟（3 cores）時，light 探針的排隊 P50 從約 1 ms 升到約 2.4 s；
   異質負載的 light 類 P99，F（有 gate）普遍不優於、甚至差於 F-abl（無 gate）。
6. **超額預訂（Exp06）**：宣告遠大於實際用量時，r 到 3.0 仍滿足 SLO，且 r=1.0 在 staggered 情境反而違反 SLO（admission 過嚴）；
   同步尖峰時，所有 r 都無法滿足 SLO，r ≥ 1.5 每個 run 都發生 user-container OOM kill。我們的動態策略（延伸）在前兩種情境
   達到接近最佳 static 的 P99，但在同步尖峰屬「事後反應」，仍發生 OOM。
7. **CPU 隔離**：per-request threaded cgroup 能把吵鬧鄰居造成的 P99 惡化限制在 +11%（獨立 container 為 +4%），quota 生效
   （250/500/1000 m → 1,359/658/351 ms，近乎線性）；但建立 cgroup 本身在短請求上的 P99 成本約 11 ms。
8. **負載相關性**：真實 Azure trace（低速、尖峰不同步）下共享節省 72% 記憶體配置；合成 trace（40 RPS）下共享組會擴到 7–8 個
   大 Pod，配置量反而比 N/W 多 22–42%，但失敗率遠低於 N/W（N/W 受 quota 上限 32 Pod 限制而大量逾時）。

另外，我們在上游原始碼中找到並記錄了 **13 項 WasmBox 與 11 項 fork 的行為/缺陷**，其中包含一個新的
**上游喚醒（liveness）缺陷 K11**（以決定性測試重現 5/5），以及一個會讓所有記憶體量測失真的 **WasmBox 線性記憶體洩漏（W13）**。

---

## 1. 原論文說明

> 本章依原論文全文整理（USENIX 官方 PDF；節號、圖號、式號皆對應原文）。數字均為論文作者在其環境中的結果，
> 不是本專題的量測；本專題的結果見第 4 章，兩者的對照見 1.8 節。

### 1.1 書目資料

- 標題：*Hierarchical Integration of WebAssembly in Serverless for Efficiency and Interoperability*
- 作者：Mohammadamin Baqershahi、Changyuan Lin、Visal Saosuo（University of British Columbia）、Paul Chen（Huawei Technologies Canada）、
  Mohammad Shahrad（University of British Columbia）
- 發表：23rd USENIX Symposium on Networked Systems Design and Implementation（NSDI '26），2026 年 5 月 4–6 日，Renton, WA，pp. 2481–2498
- 系統名稱：**Wasabi**；開源：<https://github.com/ubc-cirrus-lab/wasabi>（WasmBox 與 resource-aware-knative-serving 兩個子模組）
- 論文頁面：<https://www.usenix.org/conference/nsdi26/presentation/baqershahi>

### 1.2 問題與動機（論文 §1、§2）

**Serverless 並不便宜。** 論文引用的研究指出 AWS Lambda 的單位成本是 AWS Fargate 的 2.43 倍、EC2 的 2.09 倍；
AWS Prime Video 從 Lambda 改回單體架構後成本降低 90%。論文把原因歸納為兩類：

1. **隔離開銷高**：serverless 函式執行時間短、每次呼叫用量小，co-tenancy 很高。在空間上，隔離機制本身的資源占比變大；
   在時間上，隔離環境的建立時間（冷啟動）相對於執行時間被放大。
2. **保守的擴縮造成浪費**：為了避免冷啟動，平台在執行後讓 container 保持存活（keep-alive）。這些保留的資源無法給其他 app 使用，
   而且成本最終會轉嫁到使用者。

**關鍵觀察（論文 Fig. 1）**：作者計算 Azure Functions、IBM Cloud Code Engine、Huawei FaaS 三組 trace 的呼叫量變異係數（CV），
發現**把越多 app 合併在一起，負載變異越小**。如果不同 app 能安全地共享資源配置，會有兩個好處：warm container 被重用的機率提高，
而且合併後的流量較平穩，需要的擴縮次數也較少。

**WebAssembly 的機會與既有做法的不足（§1、§2.2）**：Wasm 啟動比 container/VM 快、記憶體占用小，並透過線性記憶體與控制流完整性提供
軟體式隔離（SFI）。但既有的 Wasm serverless 做法各有缺點：

- **打造 Wasm 專用平台**（如 Faasm）：無法執行既有的 container 應用；要重做 HA 控制面、sidecar 提供的網路/安全/監控等能力，成本太高。
- **直接把 Wasm runtime 接到 container 平台**（如 Knative + WasmEdge via crun、SpinKube）：每個 Wasm sandbox 仍配一組 sidecar、
  仍以「每個 app 一個 Pod」擴縮，論文認為這種做法「太粗糙」，抵消了 Wasm 大部分的資源效率與啟動速度優勢。

Wasabi 走第三條路：在**不重新設計平台**的前提下，盡量發揮 Wasm 的密度優勢，同時與既有的 container 工作負載共存。

### 1.3 核心設計：階層式兩層隔離（論文 §3.1，Fig. 2）

- **外層（粗粒度）**：由 container runtime（containerd）提供。多個來自**不同 app、不同使用者**的 Wasm 模組共用同一個 container。
  論文把這個粗粒度的擴縮單位稱為 **WasmBox**：一個 Pod，內含一個執行多個 Wasm 模組的 **multiplexer container** 與一個 sidecar container。
  因為控制面看到的仍然是 container，所以不需改造平台，也能與非 Wasm 工作負載跑在同一個叢集。
- **內層（細粒度）**：每個函式是一個獨立的 Wasm 模組，在 WasmBox 內以 SFI 隔離，具有預先定義的記憶體邊界；multiplexer 另外把每個
  Wasm 執行放進一個 **threaded cgroup** 以強制 CPU 上限，用來抑制吵鬧鄰居並提供便宜的 sub-core 配置。不需修改函式原始碼。
- **帶來的好處**（§1 列出四點）：(1) 無縫整合既有 container 平台；(2) container 化開銷由許多 Wasm 模組分攤（也不必每個函式配 sidecar）；
  (3) 跨 app 的需求波動互相抵銷，提高效率；(4) 大多數呼叫不必承受 container 冷啟動。
- **WasmBox 大小是可調參數**：太小則擴縮頻繁、sidecar 相對開銷高；太大則資源碎片化。論文建議以代表性 trace 離線模擬來定期調整。

### 1.4 三項配套技術（論文 §3.2–§3.4）

1. **資源感知自動擴縮（§3.2）**：WasmBox 內各函式的資源需求差異很大，以 concurrency 擴縮沒有意義；而 Kubernetes HPA 不支援縮到 0，
   Metrics Server 最短 10 s 的取樣間隔也太慢。Wasabi 改用**請求宣告的資源需求**擴縮：每個 WasmBox 的佇列即時記錄執行中（R_Running）
   與排隊中（R_Queued）請求的宣告資源總和，autoscaler 每秒輪詢並取移動平均，依式 (1) 計算需要的 WasmBox 數：
   n = Σ(R_Running + R_Queued) / (R_WB × (1 + r_OC))，其中 R_WB 是每個 WasmBox 的配置、r_OC 是超額配置程度。
   沒有在途請求時需求計數歸零，WasmBox 就被縮掉。
2. **請求佇列與安全的超額配置（§3.3）**：每個 WasmBox 的佇列是一個反向代理，同時追蹤在途請求的宣告資源與 multiplexer 的實際用量，
   資源不足時暫緩或節流請求。admission 需同時滿足式 (2)：
   (a) 請求記憶體 < (1 + r_OC) × 容量 − 已配置記憶體；(b) 實際 CPU 使用 < (1 + r_OC) × CPU 容量。
   由於式 (2) 看的是「已配置」而非「實際使用」的記憶體，已在執行的函式之後可能用更多記憶體；為此 Wasabi **允許 multiplexer 使用 swap**
   作為暫時性尖峰的安全閥（論文表示實驗中沒有觀察到 swap 被觸發）。
3. **記憶體預配置（§3.4）**：Wasm 的記憶體配置比 native 更耗 CPU，在 sub-core 的 CPU 上限下效能衰退會不成比例。每個 WasmBox 維護記憶體池，
   在模組啟動時預配置約 **20%** 的記憶體上限（§6.4 的實驗結果），在效能與資源利用之間取得平衡。

### 1.5 安全模型（論文 §4）

- 威脅模型：攻擊者可提交任意不受信任的函式，目標是破壞租戶隔離或存取未授權的主機資源；host OS/kernel 與 Wasm runtime 屬於 TCB。
- 機制：Wasm SFI + WASI 的 capability-based、deny-by-default 介面；外加 container 層級與 thread 層級兩層 cgroup；
  **每個請求建立獨立的 runtime 實例**（Wasmtime Engine / WasmEdge VM 與 threaded cgroup 在請求結束後銷毀，避免狀態洩漏）；
  WasmBox 的 HTTP endpoint 不直接暴露，請求一律經 queue-proxy / activator。
- 四種部署隔離等級：Model-1 不同使用者共享 WasmBox；Model-2 限同一組織；Model-3 限同一應用；Model-4 只允許同一函式的實例共享。

### 1.6 實作（論文 §5，Fig. 3）

- **WasmBox**（約 1.55k SLOC Go）：以 Knative service 的 Pod 部署，包含 HTTP 請求 multiplexer、cgroup manager、資源監控器。
  每個請求開一個 goroutine 並 `runtime.LockOSThread` 固定在 OS thread 上（cgroup 需要固定的 TID）；從 header 取出記憶體與 vCPU 需求、
  預配置記憶體、建立 threaded cgroup 並寫入 TID；從 **Ceph** 共享檔案系統載入 Wasm 檔，以 **WasmEdge** 執行（設計上不綁定特定 runtime）；
  從 stdout 取得輸出，刪除 cgroup 後回應。資源監控器定期讀取 cgroup 介面檔，把實際用量送給 queue-proxy。
- **Knative 修改**（約 1.7k SLOC，不到 Knative Serving 約 2M SLOC 的 0.1%）：以 feature gate 控制，未啟用的服務完全不受影響。
  - Queue-Proxy：在反向代理前加入 middleware，從 header 讀取資源需求，用代表資源單位的 semaphore 做 breaker（例如 1 單位 = 1 MB 記憶體
    或 0.1 vCPU），依硬上限暫緩或節流請求，並把在途資源需求提供給 autoscaler。
  - Autoscaler：新增「在途資源需求」擴縮指標（每秒取樣、windowed average、除以 scaling target）。
  - Activator：在 proxy mode（例如從 0 擴起來時）同樣追蹤資源需求。
  - CRD：新增在途資源需求、擴縮目標、container 在途資源硬上限等欄位。
- **網路**：Istio 作為 ingress gateway；kube-proxy 使用 IPVS 模式並設定 least-connections 負載平衡。
- **Workflow**：透過 Knative Eventing 支援 Wasm 與 container 混合的 DAG（`/event` endpoint、CloudEvents JSON 格式）。

### 1.7 論文的評估與結果（論文 §6）

**環境**：1 個 controller（8 vCPU Xeon Gold 6248、30 GB）+ 7 個 worker（各 16 vCPU Xeon E5-2680 v4、32 GB；約 5 GB 保留給節點程序），
另有一台獨立的流量產生機。多 app 情境使用 Azure Functions trace 隨機抽樣子集，以 FaaSProfiler 重放，並用模擬函式重現 trace 中的
CPU、記憶體與執行時間；受控實驗使用 RSA-keygen、JSON-compression、Scrypt、Image-blur、Genpdf 五個函式與一個五階段影像處理 workflow。
**比較對象**：Knative（每 Pod concurrency 1 與 2）、Knative + WasmEdge（crun）、Spin（SpinKube + KEDA）。Faasm 因不支援細粒度資源配置，
在兩種設定下分別約有 98% 與 94% 的請求失敗，未能完整比較。

| 實驗（論文節次） | 主要結果 |
|---|---|
| 端到端比較（§6.2，300 個 app、超過 12.5 萬次呼叫、2 小時） | 相對 Knative[conc=1]、Knative[conc=2]、Knative+WasmEdge、Spin，**記憶體配置（GB·s）低 10.47×、11.55×、9.75×、8.15×；CPU 配置低 13.54×、13.73×、12.62×、9.67×**；記憶體實際用量低 9.91×、7.88×、19.89×、12.7×；**Pod 建立數減少超過 98%**；服務時間分布幾乎全面改善；Spin 約 10% 請求失敗 |
| 異質負載（§6.2） | 工作負載一半跑 Knative container、一半跑 Wasabi，相對全部跑 Knative[conc=2]：記憶體·秒 −13.7%、CPU·秒 −15.2%、平均服務時間快 1.63×（全部跑 Wasabi 時記憶體·秒 −87.3%） |
| 冷/暖啟動（§6.3，Fig. 6） | 低流量下 Knative+WasmEdge 與 Wasabi 的服務時間幾乎相同（兩者都用 WasmEdge）；workflow 中 Wasabi 重用既有 WasmBox，避免連鎖冷啟動 |
| 接近飽和的吞吐（§6.3，Fig. 7–8） | 每個 benchmark 單獨占用整個叢集、Pod 不擴縮時，Wasabi 的吞吐（＝密度）幾何平均高 **19.31%**，服務時間不變差；每 RPS 所需記憶體低 1.95×。作者據此推論：**1.19× 來自分攤 container 開銷，而端到端 8.98× 的大部分收益來自跨租戶共享、減少 keep-alive 浪費** |
| WasmBox 大小（§6.4，500 個 app、超過 16.4 萬次呼叫） | 太小則 Pod 建立多、keep-alive 浪費多；超過約 6.5 GB 後 Wasm 的大量記憶體配置/釋放 syscall 拖慢執行；預設 6.5 GB |
| 資源感知 autoscaler（§6.4，Fig. 10） | 相對 Knative 原本的 concurrency autoscaler 明顯改善服務時間（原本的擴得不夠，造成資源爭用） |
| 超額配置（§6.4，Fig. 11） | r_OC 從 0% 到 200%：比例越高配置越少、服務時間越長；**中等程度（約 40%）可大幅降低資源用量而幾乎不影響服務時間**，系統預設 40% |
| 記憶體預配置（§6.4，Fig. 12） | 預配置能明顯改善服務時間並降低配置積分，過多則浪費；預設比例 0.2 |
| 資源感知佇列（§6.4） | 從 0 擴起來的前 5 秒突發中，原本的 queue-proxy 有 **193/450（42%）** 請求因資源不足失敗；Wasabi 的資源感知佇列 **0 失敗** |
| multiplexer 開銷（§6.5，Table 1） | cgroup 操作（建立、設為 threaded、套用 CPU 上限、刪除）、thread pinning 與 Wasm 操作合計，**中位數約 1 ms** |

**結論（§8）**：兩層隔離架構能在 container 平台中高密度地放置 Wasm 模組，並減少冷啟動；部分成果自 2025 年底起已部署於
Huawei Cloud 的 CDN serverless 邊緣運算服務。

### 1.8 原論文與本專題的對照

本專題以作者開源的 pinned 原始碼在**單一 8 vCPU 節點**上重現；論文用的是 8 節點叢集、作者自建的 WasmEdge + 記憶體預配置 image、
Istio、Ceph 與 swap。因此本專題比較的是**機制與趨勢是否成立**，不是重現論文的絕對數字。

| 論文主張 | 本專題對應實驗與結果 | 是否一致 |
|---|---|---|
| 跨 app 共享大幅降低配置量（真實 trace：記憶體 8–11×、CPU 10–14×） | Exp08 Azure trace（20 個 app）：相對 N 記憶體配置低 3.6×、CPU 低 5.7×；Exp04 突發：記憶體 3.0×、CPU 4.8× | **趨勢一致**，倍數較小（app 數 20 vs 300、單節點） |
| Pod 建立數減少超過 98% | Exp08 Azure：N 78 個 → S/F 1 個（−98.7%）；Exp04：20 → 1（−95%） | 一致 |
| 收益主要來自共享與減少 keep-alive，分攤 container 開銷只占約 1.19× | Exp02：閒置時每 app 記憶體 N 7.9 MiB、W 13.4 MiB、共享 < 0.05 MiB；Exp04 F 與 S 結果相近，節省幾乎全部來自共享 | 一致 |
| 合併 app 降低負載變異（Fig. 1） | Exp08 trace 驗證：independent 多工增益 2.91、Azure 2.61；correlated 為 1.00，共享沒有好處 | 一致；本專題另外量化了**尖峰同步時的反例** |
| 資源感知佇列避免從 0 擴起時的失敗（42% → 0） | Exp03/05：F 以 503 有界拒絕，0 次 OOM；S（concurrency 佇列）在過載時 queue-proxy 或 user-container 被 OOM kill | **一致**（失敗型態從崩潰變成可控拒絕） |
| 約 40% 的超額配置幾乎不影響效能 | Exp06：宣告 ≫ 實際時 r = 3.0（+200%）仍滿足 SLO；但同步尖峰下 r ≥ 1.5 每個 run 都 OOM | **部分一致**。論文用 swap 作為安全閥，**本專題依 Kubernetes 慣例關閉 swap**（`swapoff -a`），所以尖峰直接造成 OOM |
| multiplexer 開銷中位數約 1 ms | Exp01：Wasm warm 約 11 ms vs native 1.8 ms；Exp07：每請求 cgroup 的 P99 成本約 11 ms | **不一致**。可能原因：本專題用 pinned 原始碼（wasmtime、無記憶體預配置、每請求重建 engine 與 deserialize 模組，W6/W10），以及不同的硬體與 VM |
| 低流量下 warm 服務時間與 Knative+WasmEdge 相近 | Exp01：S/F warm（11 ms）與 W（11 ms）相近 | 一致（本專題的 W 相當於論文的「Wasm 直接接到 container 平台」） |
| 資源感知 autoscaler 優於 concurrency autoscaler | Exp04：突發都落在一個共享 Pod 內，F 與 S 都只用 1 個 Pod，**無法驗證**；Exp08 uniform 下 F 反而建立較多 Pod（37 vs 11） | 未能驗證 |
| （論文未特別評估）CPU utilization gate、FIFO 喚醒 | Exp05：gate 增加小請求延遲；head-of-line 阻塞；新發現上游喚醒缺陷 K11 | 本專題的補充發現 |

## 2. 研究背景與目標

原論文的動機與設計見第 1 章。本專題重現的是作者開源的 pinned 原始碼，其實際行為與論文描述有幾處不同（詳見 `docs/upstream_analysis.md`）：

- **外層**：一個 Kubernetes Pod（WasmBox）承載多個 app，與論文相同；
- **內層**：每次請求在 Wasm sandbox 中執行並建立 threaded cgroup。pinned 原始碼中作者 image 使用的 WasmEdge 預配置路徑沒有被呼叫，本專題改用 **wasmtime 24**，且**沒有記憶體預配置**（W10）；
- **控制面**：resource-aware fork 以請求的 `Memory-Request` 做 admission（ResourceBreaker）、以 memory 指標擴縮，並可加上 CPU utilization gate，對應論文 §3.2–§3.3 與式 (1)、(2)。

本專題目標：依規格以八項實驗量化上述設計的效益與代價，所有結論只來自實測資料，並明確記錄與論文環境的差異。

| 實驗 | 研究問題 |
|---|---|
| Exp01 冷啟動 | 共享已啟動的 WasmBox 能否降低新 app 首次呼叫延遲？ |
| Exp02 記憶體密度 | 共享外層 runtime 能否節省固定開銷、提高同 SLO 下的 app 數？ |
| Exp03 吞吐與尾延遲 | 共享時何時飽和？過載時的失敗模式？ |
| Exp04 突發擴縮 | 共享與 resource-aware scaling 能否降低 Pod churn 與配置量？ |
| Exp05 資源感知排隊 | memory admission 與 CPU gate 能否改善異質負載？ |
| Exp06 超額預訂 | 提高 admission 宣告上限能否提高效率？同步尖峰的風險？ |
| Exp07 吵鬧鄰居 | threaded cgroup 能保護延遲敏感 app 到什麼程度？ |
| Exp08 負載相關性 | 尖峰是否同步如何影響共享的資源效率？ |

---

## 3. 實驗環境

### 3.1 硬體與作業系統

| 項目 | 值 |
|---|---|
| 平台 | Oracle Cloud Infrastructure（ap-singapore-1），專用 compartment，`scripts/oci/provision.sh` 建立 |
| Shape | VM.Standard.E5.Flex：4 OCPU = 8 vCPU（AMD EPYC 9J14，SMT 2）、32 GB RAM、100 GB boot volume |
| OS / kernel | Ubuntu 24.04.5 LTS，kernel 7.0.0-1013-oracle，**cgroup v2**（cpuset/cpu/io/memory/pids 控制器） |
| 網路 | 只開放 SSH（金鑰驗證）；Kourier NodePort 與本機 registry 只在 VM 內使用 |


### 3.2 軟體堆疊（版本鎖定於 `docs/versions.lock`）

| 元件 | 版本 |
|---|---|
| Kubernetes | kubeadm / kubelet 1.30.14，單節點，systemd cgroup driver，**static CPU manager** |
| Container runtime | containerd 1.7.29（Docker 28.5.2 僅用於建置 image，D6） |
| Knative Serving | stock v1.15.2（N/W/S）；fork `3b9d00f` + 本專題 patch F1/F2（F），以 ko 0.15.4 建置所有元件 |
| Ingress | Kourier knative-v1.15.1（所有組一致） |
| WasmBox | pinned `153a705` + 本專題 patch P1–P5 |
| Wasm runtime | wasmtime 24.0.0（AOT `.cwasm`，由 wasmtime-go v24 序列化） |
| 工作負載 | Rust（wasm32-wasip1 與 native 共用同一份函式原始碼、相同 HTTP 介面） |
| 量測工具 | 自寫 open-loop load generator（Python aiohttp）、cgroup v2 直接取樣（1 s）、k6 0.54.0、Go 1.22.8 |

### 3.3 叢集配置與 CPU 隔離

- 節點 8 vCPU：kubelet `reservedSystemCPUs=6-7`，**load generator 與 collector 以 `taskset -c 6-7` 綁在保留核心**，
  實驗 Pod 只能使用 CPU 0–5（allocatable 6 CPU，扣除系統 Pod 後約 4.05 CPU 可供 requests）。
- 所有組皆為 **Burstable QoS**（WasmBox 的 cgroup 路徑寫死 `kubepods-burstable`，W5）。
- queue-proxy sidecar 資源以 annotation 固定並計入預算（各實驗 `config.yaml`；例如 Exp03 為 request 50m/32Mi、limit 100m/64Mi）。
- Autoscaler：`scale-to-zero-grace-period=10s`、`allow-zero-initial-scale=true`，stable/panic window 由各實驗統一指定。

### 3.4 對照組

| 組 | 定義 | 實作 |
|---|---|---|
| **N** | 原版 Knative + 每 app 一個 native container | `workloads/native-server`（std-only Rust HTTP） |
| **W** | 原版 Knative + 每 app 一個 Wasm container | 同一 WasmBox image，PVC `subPath` 只暴露一個模組 |
| **S** | 原版 Knative + 共享 WasmBox | 單一 KService 承載所有模組，count-based concurrency |
| **F** | fork Knative + 共享 WasmBox + resource-aware | superpod feature gate、`metric: memory`、RevisionSpec admission 欄位 |
| F-abl | F 關閉 CPU gate | `resourceUtilizationThreshold: 10000`（fork 預設＝不設限） |
| S-fair | S 的公平對照（Exp05） | count 上限 = floor(B / 該 mix 平均宣告 MiB)，與 F 相同總資源 |

stock 與 fork Knative **從不同時安裝**；切換時整個 Knative 卸載重裝並驗證映像版本（`scripts/switch_knative.sh`）。

### 3.5 量測協定

- **Open-loop 定速到達**（不以 closed-loop 隱藏排隊）；預熱後量測（多數實驗 warmup 20–30 s、量測 120–180 s）；每 case ≥ 3 次獨立 repetition，
  以固定 seed 隨機化順序。
- 延遲只計成功請求；失敗／drop／timeout 以**全部 offered** 為分母；每 run 檢查請求守恆（offered = sent + dropped）。
- run 層級分位數取中位數，並以 run 為單位 bootstrap 95% CI（CSV 中 `_ci_lo/_ci_hi`）。
- 資源：直接讀 cgroup v2（1 s），Pod 層級與 container 層級分開；配置量 = requests 總和（含 sidecar）的時間積分。
- 每個 run 保存：requests.csv（每請求）、resources.csv、Pod 事件、Pod/Revision/KService 狀態快照、容器日誌、所有命令與輸出、
  config hash 與上游 commit。
- 規模：8 項實驗共 **626 個正式 run**、量測期間超過 **540 萬筆請求**（不含 warmup 與被取代的舊 attempt）。

| 實驗 | stock 組（N/W/S） | fork 組（F/F-abl） | 合計 |
|---|---|---|---|
| Exp01 | 56 | 24 | 80 |
| Exp02 | 54 | 18 | 72 |
| Exp03 | 90 | 30 | 120 |
| Exp04 | 27 | 9 | 36 |
| Exp05 | 57 | 66 | 123 |
| Exp06 | 0（僅 F） | 99 | 99 |
| Exp07 | 48 | 0（僅 S/W） | 48 |
| Exp08 | 36 | 12 | 48 |
| **合計** | **368** | **258** | **626** |

---

## 4. 實驗內容與結果

### 4.1 Exp01 冷啟動延遲

**設計**：N/W/S/F × {hello-0, prime-low} × {pod_cold, warm}；S/F 另加 new_module（warm box、從未載入的新模組、
已用 `posix_fadvise` 驅逐 page cache）。每類 100 個獨立樣本。pod_cold 樣本前確認該 service **沒有任何 Pod 物件**（證據寫入
`cold_evidence.jsonl`），warm 驗證 Pod UID 不變且無 restart。

**結果**（hello-0；prime-low 趨勢相同，見 `results/csv/cold_start_summary.csv`）：

| 組 | pod_cold P50 / P99 (ms) | Pod Ready 中位數 (s) | new_module P50 / P99 (ms) | warm P50 / P99 (ms) |
|:--|:--|--:|:--|:--|
| N | 1,491 / 2,858 | 0.92 | – | 1.77 / 3.77 |
| W | 1,530 / 2,660 | 0.99 | – | 11.05 / 16.20 |
| S | 1,532 / 2,644 | 1.08 | 12.2 / 17.2 | 11.22 / 17.38 |
| F | 1,021 / 2,946 | 0.55 | 12.0 / 16.9 | 10.85 / 17.20 |

**分析**：
- 在已啟動的 WasmBox 中呼叫**新模組**只比 warm 多約 1 ms（模組載入中位數 1.26–1.30 ms vs 0.15 ms），
  比 Pod 冷啟動快約 **100 倍**。這是共享外層 runtime 最直接的冷啟動收益。
- 但 pinned WasmBox **每次請求都重新建立 engine 並 deserialize 模組，且每次建立 threaded cgroup**（W6），
  所以 Wasm 的 warm 延遲（約 11 ms）比 native（1.8 ms）高約 6 倍；「warm」與「new_module」的差異只剩 page cache。
- F 的 pod_cold P50 較低（1.02 s vs 1.5 s），Pod Ready 也較快（0.55 s），但 P99 相近。
  fork 的所有控制面元件都是重新建置的 image，我們沒有足夠證據把差異歸因到特定機制，僅作為觀察記錄。

圖：`results/figures/exp01_cold_start/ecdf_*.png`、`quantiles_*.png`、`timeline_pod_cold.png`。

### 4.2 Exp02 記憶體開銷與密度

**設計**：residency：N/W/S/F × app 數 {1,10,20,50,100}，idle 60 s + active 120 s（每 app 1 RPS）。
sustainable：在 namespace ResourceQuota（requests 4 cores / 8 GiB，含 sidecar）下倍增再二分搜尋最大 app 數，
SLO：P99 ≤ 500 ms、成功率 ≥ 99%。

**結果**：

| app 數 | N idle WS | W idle WS | S idle WS | F idle WS | N requests | W requests | S/F requests |
|--:|--:|--:|--:|--:|--:|--:|--:|
| 1 | 8.7 | 13.8 | 14.4 | 19.4 | 64 | 96 | 2,080 |
| 10 | 80.1 | 134.4 | 15.1 | 20.1 | 640 | 960 | 2,080 |
| 20 | 159.0 | 266.5 | 15.4 | 20.3 | 1,280 | 1,920 | 2,080 |
| 50 | 395.0 | 669.3 | 17.2 | 20.9 | 3,200 | 4,800 | 2,080 |
| 100 | 790.5 | 1,360.3 | 18.8 | 21.5 | 6,400 | 9,600 | 2,080 |

（單位 MiB；WS = Pod cgroup working set 中位數；requests = 宣告配置量。）

| 組 | 最大可持續 app 數（中位數，範圍） | 首個失敗原因 |
|:--|:--|:--|
| N | 40（40–40） | 部署失敗（quota 耗盡，Pod 無法建立） |
| W | 40（40–40） | 部署失敗（同上） |
| S | 293（278–297） | 違反 SLO |
| F | 307（298–317） | 違反 SLO |

**分析**：
- 每多一個 app，N 約多 7.9 MiB、W 約多 13.4 MiB 實際記憶體；共享 WasmBox 每 app 邊際成本僅約 0.02（F）–0.04（S）MiB（閒置時模組是
  on-demand 載入，不常駐）。100 個 app 時 S 比 N 省 42 倍、比 W 省 72 倍。
- 但以**宣告配置**計，共享 Pod 固定 2,080 MiB；app 數少時反而較浪費（N 的損益兩平點約 33 個 app、W 約 22 個）。
- 在同樣 quota 下，N/W 卡在「每 app 一個 Pod 的 requests」耗盡 quota（40 個），S/F 則一直到 CPU 飽和才違反 SLO，
  密度提升約 **7.3–7.7 倍**。F 略高於 S（307 vs 293），差距在 run 間變異範圍內，不宜過度解讀。
- 一個 S sustainable run 出現 queue-proxy OOMKilled（見第 7 節），未影響該 run 的判定。

圖：`results/figures/exp02_memory_density/memory_vs_apps.png`。

### 4.3 Exp03 吞吐量與尾延遲

**設計**：N/W/S/F × {cpu（prime-mid，約 45 ms CPU）, mixed} × 總 offered RPS {10,50,100,200,500}，10 個 app，
固定預算 limits 4 cores / 4 GiB **含 queue-proxy**；30 s warmup + 120 s 量測。飽和定義：goodput < 0.9 × offered，
或 P99 > 500 ms，或失敗率 > 1%。

**結果**（每格：goodput RPS / 失敗率 / P99 ms）：

| workload | offered RPS | N | W | S | F |
|:--|--:|:--|:--|:--|:--|
| cpu | 10 | 10.0 / 0% / 108 | 10.0 / 0% / 136 | 10.0 / 0% / 68 | 10.0 / 0% / 69 |
| cpu | 50 | 50.0 / 0% / 122 | 49.1 / 2% / 28,778 | 50.0 / 0% / 86 | 50.0 / 0% / 85 |
| cpu | 100 | 10.1 / 90% / 30,335 | 13.5 / 86% / 30,271 | 5.8 / 94% / 29,266 | **49.1** / 51% / 9,418 |
| cpu | 200 | 2.5 / 99% / 30,288 | 3.3 / 98% / 29,302 | 1.9 / 99% / 11,587 | **49.5** / 75% / 9,758 |
| cpu | 500 | 2.9 / 99% / 30,377 | 1.6 / 100% / 27,730 | 1.5 / 100% / 3,387 | **50.6** / 90% / 12,418 |
| mixed | 10 | 10.0 / 0% / 93 | 10.0 / 0% / 129 | 10.0 / 0% / 66 | 10.0 / 0% / 64 |
| mixed | 50 | 50.0 / 0% / 89 | 50.0 / 0% / 128 | 50.0 / 0% / 61 | 50.0 / 0% / 60 |
| mixed | 100 | 47.0 / 53% / 26,732 | 45.3 / 55% / 27,855 | 100.0 / 0% / 66 | 100.0 / 0% / 65 |
| mixed | 200 | 79.5 / 60% / 112 | 80.2 / 60% / 88 | 9.5 / 95% / 26,615 | **117.0** / 41% / 7,493 |
| mixed | 500 | 199.5 / 60% / 316 | 199.3 / 60% / 320 | 3.9 / 99% / 3,454 | **130.1** / 74% / 10,113 |

**失敗原因（逐請求 error 欄位 + Pod 狀態快照，`results/csv/run_failure_diagnosis.csv`）**：

| 組 | 過載時主要失敗 | 終止紀錄 |
|---|---|---|
| F | `503 pending request queue full`（ResourceBreaker 依 queue depth 拒絕） | 無任何 container 被 kill |
| S | `502 EOF`、`502 dial ... :8012`、`503 no healthy upstream` | **queue-proxy OOMKilled**，CrashLoopBackOff |
| N/W（cpu） | client timeout（60 s）、`503 upstream connect error` | ≥ 200 RPS 時 queue-proxy OOMKilled |
| N/W（mixed） | timeout、`502 dial 127.0.0.1:8080` | **user-container OOMKilled**（每 app 只有 1/10 預算） |

**分析**：
- 在飽和前（≤ 50 RPS），共享組（S/F）的 P99（60–86 ms）明顯優於每 app 一個 Pod 的 N/W（89–136 ms），
  因為 10 個 app 共用 4 cores，而不是各自被限制在約 0.39 core。W 在 cpu 50 RPS 已經飽和（P99 28.8 s）。
- **過載時 F 是唯一維持穩定 goodput 的組**：cpu 約 49–51 RPS（約等於 4 cores ÷ 每請求 CPU 的上限）、mixed 117–130 RPS。
  原因是 fork 的 ResourceBreaker 以 queue depth 上限快速回 503，queue-proxy 的記憶體因此有界。
- S 使用 stock Knative 預設的 **無並行上限（containerConcurrency = 0）**，過載時 queue-proxy 緩衝大量請求、超過 64 MiB limit
  被 OOM kill。以 S cpu 100 RPS r02 為例：Pod CPU 在 queue-proxy 存活時約 3.9 cores，CrashLoop 期間為 0，
  因為使用中位數，表中 S 的 CPU 使用率顯示為 0（`throughput.csv`）。**這個崩潰模式與我們選定的 sidecar 記憶體上限有關**（見第 7 節），
  不代表共享 WasmBox 本身在 100 RPS 就無法運作。
- mixed 200/500 RPS 下 N/W 的 P99 很低（88–320 ms）但失敗率 60%：這是 survivorship bias，表示只有短請求成功，
  重請求全部逾時或 OOM。比較時應同時看失敗率。

圖：`results/figures/exp03_throughput/throughput_{cpu,mixed}.png`。

### 4.4 Exp04 突發流量與自動擴縮

**設計**：N/W/S/F × {simultaneous, staggered（每 app 偏移 2 s）} + repeated（5 個循環），20 個 app，minScale 0，
相同 ResourceQuota（requests 8 cores / 8 GiB）。總流量 10 → 200 → 20 → 0 RPS（各 60 s）。N/W/S 依 concurrency 擴縮，F 依 memory。

**結果**：

| pattern | cycles | 組 | Pod 建立數 | CPU 配置 (core·s) | 記憶體配置 (GiB·s) | P99 (ms) | 失敗率 |
|:--|--:|:--|--:|--:|--:|--:|:--|
| simultaneous | 1 | N | 20 | 672 | 840 | 16.8 | 0.0% |
| simultaneous | 1 | W | 20 | 671 | 839 | 37.3 | 0.0% |
| simultaneous | 1 | S | 1 | 141 | 276 | 41.9 | 0.0% |
| simultaneous | 1 | F | 1 | 147 | 289 | 48.4 | 0.0% |
| simultaneous | 5 | N | 20 | 2,470 | 3,088 | 15.9 | 0.0% |
| simultaneous | 5 | W | 20 | 2,472 | 3,089 | 34.4 | 0.0% |
| simultaneous | 5 | S | 1 | 518 | 1,018 | 40.0 | 0.0% |
| simultaneous | 5 | F | 1 | 524 | 1,029 | 42.2 | 0.0% |
| staggered | 1 | N | 20 | 672 | 840 | 16.4 | 0.0% |
| staggered | 1 | W | 20 | 670 | 838 | 34.7 | 0.0% |
| staggered | 1 | S | 1 | 142 | 278 | 40.8 | 0.0% |
| staggered | 1 | F | 1 | 146 | 288 | 43.1 | 0.0% |

**分析**：
- 共享組只需 1 個 Pod 就吸收全部 20 個 app 的突發，**CPU 配置減少 78–79%、記憶體配置減少 66–67%**，且所有組都 0 失敗、全數滿足 SLO。
- 代價是延遲：S/F 的 P99（40–48 ms）約為 N（16–17 ms）的 2.5–3 倍，與 W（34–37 ms）接近，主要來自 Wasm 每請求的
  engine/cgroup 建立成本（見 Exp01、Exp07）。
- 本實驗中突發完全落在一個共享 Pod 的容量內，F 與 S 都沒有擴出第二個 Pod，所以**無法分離「memory-based scaling」的獨立貢獻**；
  節省幾乎全部來自「共享」。F 的配置量略高於 S（約 +4%），P99 略高（42–48 vs 40–42 ms）。

圖：`results/figures/exp04_autoscaling/timeseries_*.png`、`summary_bars.png`。

### 4.5 Exp05 資源感知排隊

**設計**：單一共享 WasmBox replica（4 cores / 1 GiB）。S（count-based，C=8）、S-fair（相同總資源的 count 上限）、
F（memory admission B = 768 MiB + CPU gate 3 cores）、F-abl（無 gate）。mix 80/10/10、33/34/33、10/10/80
（light / cpu_heavy / mem_heavy），3 個負載等級（4/8/16 RPS）。另有 3 個微測：admission 不變式、CPU gate on/off、head-of-line。

**主結果**（每格：總 goodput RPS / light 類 P99 ms）：

| mix | load | S | S-fair | F | F-abl |
|:--|:--|:--|:--|:--|:--|
| 80/10/10 | low | 4.0 / 18 | 4.0 / 18 | 4.0 / 19 | 4.0 / 17 |
| 80/10/10 | mid | 8.0 / 18 | 8.0 / 18 | 8.0 / 20 | 8.0 / 19 |
| 80/10/10 | high | 13.9 / 16,387 | 14.1 / 14,789 | 16.0 / 383 | 16.0 / 380 |
| 33/34/33 | low | 4.0 / 16 | 4.0 / 19 | 4.0 / 18 | 4.0 / 17 |
| 33/34/33 | mid | 5.1 / 12,712 | 2.7 / 13,071 | 7.9 / 608 | 8.0 / 612 |
| 33/34/33 | high | 0.0 / 42,132 | 0.0 / 43,482 | 12.5 / 1,889 | 12.7 / 833 |
| 10/10/80 | low | 4.0 / 16 | 4.0 / 16 | 4.0 / 17 | 4.0 / 16 |
| 10/10/80 | mid | 0.0 / 20,061 | 6.4 / 58,904 | 5.4 / 759 | 5.3 / 754 |
| 10/10/80 | high | 0.0 / 44,219 | 4.0 / 60,025 | 6.1 / 1,429 | 6.1 / 828 |

**失敗原因**：S/S-fair 在 mid/high 幾乎每個 run 都發生 **user-container OOMKilled**（count-based 上限不知道每個請求要多少記憶體，
多個 mem_heavy 請求同時進入就超過 1 GiB），之後是大量 `502 dial ... connection refused`。F/F-abl 的失敗幾乎全是
`503 pending request queue full`（admission 拒絕），全部 54 個 F/F-abl 主實驗 run 中只有 1 個 run 發生 1 次 OOM。

**微測**：

| 微測 | 結果 |
|---|---|
| admission 不變式（12 個 256 MiB 重疊請求，B = 768） | 3/3 run 最大 running = 768 = capacity；6 個 200、6 個 503（符合 queue depth） |
| CPU gate | gate 開（3 cores）：探針排隊 P50 約 2.3–2.4 s、P99 約 5.9 s；gate 關：排隊 P50 約 1 ms，延遲 P50 14–50 ms |
| head-of-line | 20 個小請求（32 MiB）在大請求（256 MiB）後面全部等待，排隊 P50 約 640–660 ms，0 個在大請求之前被放行 |

**分析**：
- memory admission 的效益很明確：在記憶體是瓶頸的 mix（33/34/33、10/10/80）中，F 是唯一同時維持 goodput 又不 OOM 的設計；
  S-fair 用相同總資源的 count 上限也無法避免 OOM，因為**問題在異質性**，不在總量。
- **CPU gate 沒有帶來改善**：主實驗中 F 與 F-abl 的 goodput 幾乎相同，而高負載下 light 類 P99，F（1,429–1,889 ms）
  明顯差於 F-abl（828–833 ms）。微測顯示 gate 會讓請求在 CPU 忙碌時整批等待，甚至是只需幾 ms 的小請求。
  另外，fork 只在 release 或 capacity 改變時喚醒等待者，CPU 指標下降時不會主動喚醒，這是可能的原因之一（K4、K9、K11）。
- head-of-line 微測證實 fork 的等待佇列實質上是 FIFO 喚醒：大請求擋住所有能放得下的小請求（K9）。

圖：`results/figures/exp05_queuing/p99_by_class.png`；時間線 `results/csv/queuing_timeline_*.csv`。

### 4.6 Exp06 資源超額預訂

**設計**：固定 F 共享 Pod（limit 4 cores / 4 GiB 不變），B = 4096 − 7（閒置開銷）− 512（保留）= 3,577 MiB。
static 比例 r ∈ {1.0, 1.25, 1.5, 2.0, 3.0}（capacity = r × B，queue depth = 2 × capacity；另有 queue depth 固定 6B 的敏感度組），
加上動態策略（本專題延伸，第 5.4 節）。三種情境都宣告 256 MiB：low_actual（實際用 64 MiB）、staggered（64/128/224 MiB 錯開尖峰）、
synchronized（224 MiB 同步尖峰）。SLO：P99 ≤ 2,000 ms 且成功率 ≥ 99%。

**結果**（queue depth = 2 × capacity；固定 depth 的結果趨勢相同，見 `overbooking_summary.csv`）：

| 情境 | 策略 | goodput RPS | P99 (ms) | 失敗率 | user-container OOM（restart 證據） | 記憶體峰值 (MiB) | SLO |
|:--|:--|--:|--:|:--|:--|--:|:--|
| low_actual | static r=1 | 22.2 | 839 | 0.0% | 無 | 861 | ✓ |
| low_actual | static r=1.25 | 22.2 | 641 | 0.0% | 無 | 1,118 | ✓ |
| low_actual | static r=1.5 | 22.2 | 570 | 0.0% | 無 | 1,309 | ✓ |
| low_actual | static r=2 | 22.2 | 570 | 0.0% | 無 | 1,500 | ✓ |
| low_actual | static r=3 | 22.2 | 570 | 0.0% | 無 | 1,500 | ✓ |
| low_actual | dynamic | 22.2 | 642 | 0.0% | 無 | 1,118 | ✓ |
| staggered | static r=1 | 20.7 | 1,402 | 6.6% | 無 | 2,665 | ✗ |
| staggered | static r=1.25 | 22.2 | 896 | 0.0% | 無 | 3,148 | ✓ |
| staggered | static r=1.5 | 22.2 | 792 | 0.0% | 無 | 3,604 | ✓ |
| staggered | static r=2 | 22.2 | 782 | 0.0% | 無 | 3,800 | ✓ |
| staggered | static r=3 | 22.2 | 784 | 0.0% | 無 | 3,801 | ✓ |
| staggered | dynamic | 22.2 | 806 | 0.0% | 無 | 3,567 | ✓ |
| synchronized | static r=1 | 10.0 | 1,921 | 55.1% | 無 | 2,939 | ✗ |
| synchronized | static r=1.25 | 11.6 | 1,798 | 47.8% | 無 | 3,838 | ✗ |
| synchronized | static r=1.5 | 0.1 | 18,002 | 99.7% | 3/3 run，5 次 restart/run | 4,096 | ✗ |
| synchronized | static r=2 | 0.1 | 767* | 99.5% | 3/3 run，5 次 restart/run | – | ✗ |
| synchronized | static r=3 | 0.0 | 749* | 99.8% | 3/3 run，5 次 restart/run | – | ✗ |
| synchronized | dynamic | 10.0 | 5,551 | 54.9% | 2/3 run，共 6 次 restart | 4,096 | ✗ |

\* 只有極少數請求成功，P99 不具代表性。r ≥ 2 的記憶體峰值與 `oom_kills` 欄位因 container 重啟後 cgroup 計數歸零而**低估**，
OOM 判定以 Pod 狀態中的 `lastState.terminated.reason = OOMKilled` 與 restart 次數為準（`run_failure_diagnosis.csv`）。

**分析**：
- 宣告遠大於實際（low_actual）時，超額預訂完全安全：r = 3.0 仍滿足 SLO，P99 由 839 降到 570 ms。
  staggered 情境中 **r = 1.0 反而違反 SLO**（admission 過嚴造成 503），r ≥ 1.25 全部達標。最大可滿足 SLO 的 r：low_actual 3.0、staggered 3.0。
- 同步尖峰沒有任何 r 能滿足 SLO：r ≤ 1.25 時 admission 擋下約一半請求（503），但不會 OOM；r ≥ 1.5 時實際記憶體超過 4 GiB，
  **每個 run 都 OOM kill 5 次**，幾乎全部失敗。超額預訂的風險主要取決於尖峰是否同步，與 Exp08 的結論一致。
- 動態策略在 low_actual/staggered 把 r 調到 1.25–1.5，P99（642/806 ms）接近最佳 static。在同步尖峰時，策略先因
  「低使用率 + 有排隊」把 r 提到 1.5，然後發生 OOM 才降回 1.0。**它是事後反應，無法預防第一次 OOM**，結果與 static r=1.0 相近，
  但多了 OOM（決策紀錄：`overbooking_dynamic_decisions.csv`，360 筆決策）。

圖：`results/figures/exp06_overbooking/ratio_sweep.png`、`dynamic_cap_timeline.png`。

### 4.7 Exp07 吵鬧鄰居與 CPU 隔離

**設計**：外層 2 cores。B（受害者）：prime-low 20 RPS open-loop；A（攻擊者）：prime-high，CPU 需求為單核的 0/50/100/200%。
情境 I：B 單獨（共享 WasmBox，有 per-request cgroup）；II：同一 WasmBox，**關閉 per-request cgroup**（P3 的開關）；
III：同一 WasmBox，每請求 threaded cgroup，quota A = B = 1000m；IV：W 組，兩個獨立 container 各 limit 1 core。

**結果**：

| 情境 | A 負載 0% | 50% | 100% | 200% | 200% 時相對自身 0% |
|:--|--:|--:|--:|--:|--:|
| I（基準） | 17.8 | – | – | – | – |
| II 無 cgroup | 6.7 | 8.4 | 8.5 | 9.7 | +45% |
| III threaded cgroup | 17.9 | 18.1 | 18.9 | 19.8 | +11% |
| IV 獨立 container | 17.8 | 18.2 | 18.6 | 18.5 | +4% |

（B 的 P99，ms。所有情境 B 的 goodput 都維持 20 RPS。）

quota 微測（prime-high 執行時間中位數，ms）：

| 設定 | 250m | 500m | 1000m |
|---|--:|--:|--:|
| 有 per-request cgroup | 1,359 | 658 | 351 |
| 無 per-request cgroup | 351 | 351 | 351 |

**分析**：
- threaded cgroup 的 quota **確實生效且近乎線性**（250m 時執行時間約為 1000m 的 3.9 倍）；關閉 cgroup 時 quota 完全無作用。
  每個 run 的 0.5 s cgroup 快照也證實請求執行緒在 `threaded` 類型的 cgroup 中，`cpu.max` = `100000 100000`。
- 隔離效果：同一 WasmBox 內，攻擊者用到 2 核的 200% 時，B 的 P99 只增加 11%（III），接近獨立 container 的 4%（IV）；
  無 cgroup 時增加 45%（II）。
- **但 cgroup 本身的固定成本很明顯**：短請求（prime-low 約 3 ms）有 cgroup 時 P99 約 18 ms，沒有時約 7 ms，
  每請求約 11 ms 的 P99 成本來自建立/刪除 threaded cgroup 與寫入 `cgroup.threads`。對短函式來說，這比吵鬧鄰居的影響更大。
- 注意 WasmBox 的 quota 是**每個 invocation 一個 cgroup**，不是每個 app：同一個 app 的 k 個並行請求可以拿到 k 倍 quota（W5）。
  本實驗的 A 以 closed-loop stream 數控制，因此 A 在 200% 時恰好用滿 2 個 1000m quota。

圖：`results/figures/exp07_isolation/noisy_neighbor.png`。

### 4.8 Exp08 負載相關性與聚合

**設計**：N/W/S/F × 4 種 trace，20 個 app，10 分鐘，scaling 設定與 quota 沿用 Exp04。合成 trace 每 app 平均 2 RPS
（總計 40 RPS，60 s 週期 / 10 s burst / 高低比 10）：uniform（定速）、independent（相位分散）、correlated（同相位）；
真實 trace：Azure Functions 2019 第 1 天前 10 分鐘，作者論文使用的 20 個 HashApp（2,625 次呼叫，4.4 RPS）。

trace 統計（驗證圖 `results/figures/exp08_correlation/trace_validation.png`）：

| trace | 平均 RPS | 總和峰值 | 各 app 峰值和 | 多工增益 | aggregate CV | 平均 Pearson |
|:--|--:|--:|--:|--:|--:|--:|
| uniform | 40.0 | 40 | 40 | 1.00 | 0.00 | – |
| independent | 40.0 | 55 | 160 | 2.91 | 0.29 | −0.004 |
| correlated | 40.0 | 160 | 160 | 1.00 | 1.34 | 0.982 |
| azure | 4.4 | 23 | 60 | 2.61 | 0.86 | 0.001 |

**結果**：

| trace | 組 | 記憶體配置 (GiB·s) | CPU 配置 (core·s) | 峰值 Pod | P99 (ms) | 失敗率 | 相對 N 記憶體節省 |
|:--|:--|--:|--:|--:|--:|:--|:--|
| uniform | N | 3,357 | 2,686 | 32 | 16,227 | 16.4% | – |
| uniform | W | 3,366 | 2,693 | 32 | 15,566 | 17.1% | – |
| uniform | S | 3,237 | 1,648 | 7 | 1,711 | 0.0% | 4% |
| uniform | F | 4,772 | 2,429 | 8 | 11,834 | 6.1% | −42% |
| independent | N | 3,580 | 2,864 | 32 | 25,793 | 11.0% | – |
| independent | W | 3,632 | 2,906 | 32 | 24,972 | 17.6% | – |
| independent | S | 4,834 | 2,461 | 7 | 7,559 | 0.0% | −35% |
| independent | F | 4,779 | 2,433 | 7 | 11,328 | 0.1% | −33% |
| correlated | N | 3,873 | 3,098 | 32 | 14,041 | 35.3% | – |
| correlated | W | 3,415 | 2,732 | 32 | 27,092 | 30.1% | – |
| correlated | S | 4,873 | 2,481 | 7 | 26,255 | 0.2% | −26% |
| correlated | F | 4,730 | 2,408 | 7 | 20,193 | 26.5% | −22% |
| azure | N | 2,585 | 2,068 | 32 | 2,070 | 0.5% | – |
| azure | W | 2,725 | 2,180 | 32 | 2,283 | 0.9% | – |
| azure | S | 712 | 362 | 1 | 742 | 0.0% | **72%** |
| azure | F | 721 | 367 | 1 | 746 | 0.0% | **72%** |

**分析**：
- **真實 trace（低速、尖峰不同步）是共享最有利的情境**：S/F 只需 1 個 Pod，記憶體與 CPU 配置都減少約 72–83%，P99 也較低。
- 合成 trace 在這個單節點上屬於**重負載**：N/W 都撞到 ResourceQuota（約 32 個 Pod），之後的請求大量逾時並有 user-container OOM，
  失敗率 11–35%。共享組擴到 7–8 個 2 GiB 的大 Pod，配置量反而比 N/W 多 22–42%，但失敗率低很多（S 幾乎為 0）。
  因此在這組設定下，比較的是「付出更多配置換得可用性」，而不是單純的節省。
- 相關性的影響：S 在 correlated 時 P99 大幅上升（26 s vs uniform 1.7 s），F 在 correlated 時以 503 拒絕 26.5% 的請求
  （admission 生效），同時 0 OOM。結果符合預期：尖峰同步時共享沒有多工增益（增益 = 1.00），排隊與拒絕會集中出現。
- F 在 uniform 下建立了 37 個 Pod（S 為 11 個），memory-based autoscaler 在定速負載下仍有 churn，這是 F 配置較高的原因之一。

圖：`results/figures/exp08_correlation/saving_vs_correlation.png`。

---

## 5. 優化與延伸工作

本節整理專題中對上游系統、實驗平台與量測方法所做的優化，以及依結果提出的優化建議。所有 patch 都是最小化、可開關的，
預設維持上游行為（例外會明列）；原始碼分析的完整證據見 `docs/upstream_analysis.md`。

### 5.1 WasmBox 修正（`patches/wasmbox/`）

| Patch | 問題（上游 pinned `153a705`） | 修正 | 影響 |
|---|---|---|---|
| **P1** | Dockerfile 複製不存在的 `functions/benchmarks-v2` → 無法建置（W8） | 移除該 COPY，模組改由 PVC 提供 | 可從原始碼建置 |
| **P2** | stock Knative 沒有 superpod metrics websocket，`conn` 為 nil → panic 退出（W9） | nil guard，記錄後略過回報 | N/W/S 能在 stock Knative 上運作 |
| **P3** | 忽略 `cpu_quota` / `Memory-Request` header，寫死 1 core / 1000 MiB，且兩參數位置對調（W1、W2） | opt-in 依 header 設定，修正參數順序；`PER_REQUEST_CGROUP` 開關 | Exp05–07 的每請求 quota 與 Exp07 情境 II 才能量測 |
| **P4** | 沒有計時資訊 | 回應 header 加入模組載入/instantiate/執行時間 | Exp01 冷啟動拆解 |
| **P5** | **線性記憶體洩漏**：wasmtime 物件從不 `Close()`，只靠 Go finalizer；上游 manifest 的 `MEMORY_LIMIT=650000` 讓強制 GC 永遠不觸發（W13） | `WASM_EAGER_FREE`：請求結束即釋放 | 修正前每個請求永久增加其觸碰的記憶體量，直到 OOM；修正後 peak 回到工作集（mem-128：124 MiB） |

P5 是影響最大的修正：沒有它，W/S/F 的所有記憶體與吞吐量測量到的會是洩漏，而不是設計本身（`docs/blockers.md` D5）。

### 5.2 Resource-aware Knative fork 修正與擴充（`patches/fork/`）

| Patch / 發現 | 內容 |
|---|---|
| **F1** runtime admission API | fork 的 `ResourceBreaker.UpdateConcurrency()` 存在，但執行期無法呼叫（K8）。F1 在 queue-proxy admin port 新增 `GET/PUT /sp-capacity`，可在**不產生新 Revision** 的情況下調整 admission capacity，供 Exp06 動態策略與 Exp05 佇列觀測使用；附 Go 單元測試（並行 capacity 變更下不超發、降低後不取消已 admitted 請求、提高後喚醒等待者）。 |
| **F2** threshold 截斷 | fork 把 `resourceUtilizationThreshold` 以 `strconv.Itoa(int(x))` 傳給 queue-proxy，6.5 會變成 6（K5）。F2 改為保留小數。 |
| **K10**（記錄） | 5 個上游 ResourceBreaker 單元測試未設定 `MetricValue`，在未修改的 commit 上同樣 panic；屬測試缺陷，非 admission 邏輯錯誤。 |
| **K11**（新發現） | **上游喚醒缺陷**：等待佇列只有 1 個喚醒 token。若被喚醒的請求大於目前 capacity，它會消耗 token 後繼續等待、不把 token 傳下去，導致放得下的請求在 `running = 0` 時也永遠不會被喚醒。我們以決定性測試重現（capacity 250、等待者 320 與 128 → 128 永不被放行，5/5），列為非 gate 測試。正式實驗的設定不會觸發（Exp05 capacity 768 vs 請求 ≤ 256；Exp06 capacity ≥ 3,577 vs 256）。 |

K11 是在批次執行中發現的：我們自己的 F1 測試因為 capacity 抖動結束在 250 < 最大請求 320，約 60% 機率卡住，
進而發現上游的喚醒邏輯問題。測試已修正（排空前恢復最大 capacity，100/100 通過）。

### 5.3 實驗平台與量測方法的優化

這些修正都來自實際執行中發現的問題，每一項都有原始證據並記錄在 `docs/runbook.md`（項目 7–16）：

| 問題 | 發現方式 | 優化 |
|---|---|---|
| 上一個 case 的 Pod 還在 Terminating，下一個 case 已開始（Exp02 n=10 記到 12 個 Pod） | 試跑 | runner 等到實驗 Pod 全部消失（≤ 300 s）才開始，否則拒絕執行 |
| **client fd 上限 1024 造成假的伺服器失敗** | 全量掃描 requests.csv | tmux/SSH 啟動的 runner 繼承 soft `RLIMIT_NOFILE`=1024，目標飽和時 client 端 `EMFILE` 被誤記為伺服器失敗（Exp03 51 個 run、最高 89% 請求）。loadgen 在每個 process 把 soft limit 提到 hard limit 並寫入 summary；受影響 case 全部重跑，舊資料保留為 `*.attempt-<ts>`。最終掃描：**8 項實驗 client 連線錯誤皆為 0** |
| Exp03 500 RPS 下 client 成為瓶頸 | send lag > 200 ms 且有 drop | load generator 依 RPS 分成多個 process（sharding） |
| Exp05 S 組 OOM 被當成環境失敗而作廢 | validity 檢查 | 區分「SUT 的 OOM/503（記錄為結果）」與「client/環境錯誤（作廢重測）」 |
| Exp08 混合負載用了 Exp04 的組設定（只為 light 設計） | dmesg OOM 證據 | count-based 組改用依記憶體換算的並行上限 |
| fork 安裝漏掉 CRD | all-fork 批次失敗 | `ko resolve -R`（遞迴），套用前檢查 CRD 數 ≥ 10 |
| 批次串接沒有傳遞失敗 | rc=0 但 fork 0 run | 串接 job 改為任何一步失敗即中止 |
| CPU 級距在 EPYC 上太快 | pilot | 重新校準 prime 輸入（n = 60k/450k/2M/9M → Wasm 2.9/44/350/2,914 ms，全部落在目標帶） |
| Azure trace 分配在餘數相同時讓尾端 bin 沒有請求 | 驗證圖 | 改用 systematic rounding，加回歸測試 |

### 5.4 延伸設計（課程延伸）

1. **動態超額預訂策略**（`lib/wasabi_exp/policy.py`）：每 5 s 依 memory.current/limit 的 EWMA、queue pressure（inflight > running）與
   OOM/restart 調整 r ∈ [1.0, 3.0]：連續 3 個窗口低使用率且有排隊、並過了 cooldown 才 +0.25；使用率 > 80% 或 OOM 立即 −0.5。
   透過 F1 API 生效，不產生新 Revision；Python 單元測試涵蓋上下限、hysteresis、cooldown、EWMA。
   結果（4.6 節）：非同步情境接近最佳 static，同步尖峰無法預防第一次 OOM。
2. **S-fair 公平對照**（Exp05）：把 count-based 上限換算成與 F 相同的總記憶體，排除「F 只是上限比較保守」的解釋。
   結果顯示 S-fair 仍會 OOM，證實差異來自「依請求宣告的 admission」，而不是總量。
3. **真實 trace**（Exp08）：使用作者論文的 HashApp 清單重建 Azure 2019 trace，並驗證多工增益、CV 與 Pearson。

### 5.5 依結果提出的優化建議

| 觀察 | 建議 | 預期效果 |
|---|---|---|
| WasmBox 每請求重建 engine、deserialize 模組、建立 cgroup（Exp01：warm 11 ms vs native 1.8 ms；Exp07：cgroup 約 11 ms P99） | 加入模組／engine 快取；預先建立 cgroup pool，或對短請求只在 quota 需要時建立 cgroup | 縮小 warm 延遲差距，降低 Exp04 中共享組 2.5–3 倍的 P99 代價 |
| S（cc = 0）過載時 queue-proxy OOM（Exp03） | 共享 Pod 必須設定有限的 containerConcurrency 或 queue depth，並把 sidecar 記憶體上限與並行上限一起規劃 | 把崩潰轉為可控的 503（F 已證明可行） |
| CPU gate 增加延遲、未提升 goodput（Exp05） | 預設關閉 gate；若要使用，需在 CPU 指標下降時主動喚醒等待者，並改用較短的取樣窗口 | 避免小請求被批次延遲 |
| FIFO 喚醒造成 head-of-line 與 K11 starvation（Exp05、K11） | 喚醒時檢查所有放得下的等待者（或為每個等待者設條件變數），被喚醒但放不下的請求要把 token 傳下去 | 消除 starvation，提高小請求吞吐 |
| 動態超額預訂在同步尖峰才反應（Exp06） | 加入相關性預測（例如以 Exp08 的 pairwise Pearson 或尖峰對齊度作為上限），同步度高時限制 r ≤ 1.25 | 避免第一次 OOM |
| memory autoscaler 在定速負載下仍 churn（Exp08 F uniform 37 個 Pod） | 調整 stable window 或為 memory 指標加 hysteresis | 減少不必要的 Pod 建立 |

---

## 6. 結果有效性檢查

1. **全部 626 個 run 有效**：validity 由 runner 依預先定義的規則判定（Pod UID、restart、殘留資源、client lag/drop、守恆）。
   中途發現問題的 run 以 `--rerun` 重測，舊資料保留為 `*.attempt-<ts>`，不刪除。
2. **client 端錯誤為 0**：修正 fd 限制後，對所有 requests.csv 掃描 `ClientConnectorError`，8 項實驗皆為 0。
3. **smoke 驗證**：stock 14/14、fork 11/11 項檢查通過，包括同一 Pod 服務多個模組、threaded cgroup 建立、header 控制 quota 生效
   （250m vs 1000m 執行時間比 3.77）、Wasm 記憶體上限 trap、`/sp-capacity` API 與 fork 映像驗證。
4. **逐 run 失敗診斷**：本報告新增 `results/csv/run_failure_diagnosis.csv`，從每個 run 的 requests.csv 與 Pod 狀態快照統計錯誤種類與
   container 終止原因，用來解釋第 4 節所有高失敗率的 case。
5. **OOM 計數的量測限制**：cgroup `memory.events` 的 `oom_kill` 在 container 重啟後會歸零，因此 `overbooking_summary.csv` 與
   `queuing.csv` 的 `oom_kills` 欄位會低估。報告中的 OOM 判定以 Pod 狀態的 `OOMKilled` 與 restart 次數為準；
   Pod 快照只保留執行結束時仍存在的 Pod，對 N/W 這類多 Pod 組也只是下限。

---

## 7. 限制與差異

- **queue-proxy sidecar 記憶體上限（重要）**：為了把 sidecar 計入預算，Exp02/03/04/05/07 將 queue-proxy limit 設為 64 MiB（Exp01 為 128 MiB）。
  在過載且無並行上限時（Exp03 S；N/W ≥ 200 RPS），queue-proxy 會因緩衝請求而被 OOM kill，**S 在 Exp03 過載時的崩潰程度受此設定影響**。
  建議後續以較大的 sidecar limit 重跑 Exp03 S 的過載點作為敏感度分析。
- **單節點**：client 與 server 同機（以 reserved CPU + taskset 隔離 CPU，但共用記憶體頻寬與 LLC）；每 run 記錄 generator lag 與 drop。
- **swap**：論文允許 multiplexer 使用 swap 作為記憶體超額配置的安全閥（論文 §3.3）；本專題依 Kubernetes 慣例關閉 swap（`scripts/setup_cluster.sh`：`swapoff -a`），因此 Exp06 同步尖峰直接造成 OOM kill。
- **網路與儲存**：論文使用 Istio、IPVS least-connections 與 Ceph；本專題使用 Kourier、預設 kube-proxy 與本機 PV。
- **論文 image ≠ pinned 原始碼**：作者 KService 使用 WasmEdge + 記憶體預配置的 image，pinned 原始碼中該路徑未被呼叫（W10）。
  本專題以 pinned 原始碼 + P1–P5 建置，**結果不等同論文數字**，特別是冷啟動與 warm 延遲。
- **Azure trace**：只有每分鐘計數，到達時間是以固定 seed 重建；所選窗口 4.4 RPS 低於合成 trace 的 40 RPS，跨 trace 只比較正規化指標。
- **Exp04 無法分離 memory-based scaling 的貢獻**：突發都落在單一共享 Pod 的容量內，F 與 S 都沒有擴出第二個 Pod。
- **中位數型資源指標**：Pod 在 CrashLoop 時，以中位數計算的 CPU 使用率可能為 0（Exp03 S），解讀時需搭配失敗診斷。
- `docs/status.json` 中 `preflight` 與 `build` 兩個項目仍是 2026-12-03 Windows 主機時期的紀錄（BLOCKED）；實際在 VM 上的 preflight、build、
  smoke、pilot 皆已通過（`results/vm_logs/*.log`、smoke 證據目錄）。
- 2026-12-05 規劃的「量測防護（preflight client 環境檢查、harness 自動錯誤分類）」與「極端案例 stress-pilot 驗證」尚未執行，列為後續工作。

---

## 8. 結論

在本專題的單節點環境中，Wasabi「共享外層 Container + Wasm 內層」的設計：

- **在密度與突發配置上效益顯著且穩定**：每 app 記憶體開銷降 1–2 個數量級，同 quota 可服務 7 倍以上的 app，
  突發時 Pod 建立數 20 → 1、配置積分降約 2/3–4/5。
- **冷啟動收益存在，但 pinned 實作沒有吃到全部好處**：新模組在 warm box 中約 12 ms（vs Pod 冷啟動 1–1.5 s），
  但缺少模組快取與每請求 cgroup 成本，讓 warm 延遲比 native 高約 6 倍。
- **resource-aware admission 的價值在於安全**：它把異質負載下的 OOM 與過載崩潰轉為可預期的 503，是共享 runtime 的必要條件；
  CPU gate 與 FIFO 喚醒則是目前實作的弱點（含新發現的 K11）。
- **超額預訂與共享的收益取決於負載相關性**：尖峰不同步（真實 trace）時節省約 72%；尖峰同步時，任何超額預訂都會帶來 OOM 風險。

---

## 9. 重現與資料位置

- 操作手冊：`docs/runbook.md`；統一介面 `make preflight / build / smoke / exp01…exp08 / analyze / report`，`make all-stock`、`make all-fork`。
- 原始資料：`results/raw/<exp>/<case>/<run>/`（約 9 GB，保存在實驗 VM 的 boot volume；本機保留每個 run 的 metadata 與摘要）。
- 彙整資料：`results/csv/`（39 個 CSV + `run_failure_diagnosis.csv`）；圖表：`results/figures/<exp>/`；自動摘要：`docs/results_summary.md`。
- 環境：`docs/environment.md`、`results/environment.txt`；版本：`docs/versions.lock`；偏差紀錄：`docs/blockers.md`（B1、D1–D8）。
- 上游分析與 patch：`docs/upstream_analysis.md`、`patches/wasmbox/`、`patches/fork/`。
- VM 執行日誌：`results/vm_logs/`（allstock、fixstock2、allfork、allfork2 等批次）。
