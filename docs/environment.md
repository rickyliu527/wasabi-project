# 環境紀錄

原始輸出：`results/environment.txt`（目前為 Windows 主機檢查；Linux 端由 `make preflight` 覆寫並保留於 git 歷史）。

## 實驗主機：Oracle Cloud 專用 VM（2026-12-03 起，B1 的解法）
| 項目 | 值 |
|---|---|
| 平台 | OCI ap-singapore-1，專用 compartment，`scripts/oci/provision.sh` 建立（狀態 `deployment/oci-state.env`） |
| Shape | VM.Standard.E5.Flex，4 OCPU = 8 vCPU（AMD EPYC 9J14，SMT 2），32 GB（可見 31 GiB），100 GB boot |
| OS / kernel | Ubuntu 24.04.5 LTS，7.0.0-1013-oracle，cgroup2fs（cpuset cpu io memory hugetlb pids rdma misc dmem） |
| 軟體 | containerd 1.7.29、Docker 28.5.2（D6）、kubeadm/kubelet 1.30.14、Go 1.22.8、ko 0.15.4、k6 0.54.0、wasmtime 24.0.0 |
| 網路 | 只開 TCP/22（限 operator IP）；Kourier NodePort 31080 與 registry 只在 VM 內使用；iptables 調整見 D7 |
| CPU 分配 | kubelet static CPU manager，`reservedSystemCPUs=6-7`（client/collector 以 taskset 綁定） |
| 完整輸出 | `results/environment.txt`（`make preflight` 產生） |
與 WSL2 方案相比：原生 kernel 與 systemd cgroup 委派，無 WSL 差異；仍為單節點（client 與 server 同機）。

## 原 Windows 主機（2026-12-03 實測，未作為實驗環境）
| 項目 | 值 |
|---|---|
| OS | Windows 11 Home 10.0.26300 |
| CPU | AMD Ryzen 7 7735HS，8 核 16 緒，VirtualizationFirmwareEnabled=True |
| RAM | 31.2 GiB |
| 磁碟 | D: 466 GB（可用 271 GB）；C: 450 GB（可用 72 GB） |
| WSL | Ubuntu-22.04、docker-desktop distro 存在，**無法啟動**：`HCS_E_SERVICE_NOT_AVAILABLE`（虛擬機器平台未安裝） |
| Docker | client 28.3.2；Desktop engine 不可用 |
| 權限 | Agent session 非系統管理員 |
| 可用工具 | git、curl、Python 3.13.2（pandas/numpy/matplotlib/scipy/aiohttp/PyYAML） |

## 目標 Linux 環境（規格與差異）
| 項目 | 規格建議 | 本專案設定 | 差異說明 |
|---|---|---|---|
| OS | Ubuntu 24.04 VM | Ubuntu 24.04（WSL2 distro 或 VM） | WSL2 使用 Microsoft kernel；以 `.wslconfig` 強制 cgroup v2 only |
| Kubernetes | 1.27–1.30 | 1.30.x（kubeadm，pkgs.k8s.io v1.30） | — |
| containerd | 1.7.x | containerd.io 1.7.x（Docker repo，取最新 1.7） | 實際 patch 版本由 lock_versions 記錄 |
| Knative | 1.15.2 | stock v1.15.2；fork 3b9d00f + F1/F2 | 不同時安裝 |
| Ingress | 相容 networking | Kourier knative-v1.15.1（NodePort 31080） | 作者部署使用 istio（`wasmbox/deployment/platform/knative`）；所有組統一 Kourier |
| client | 建議另一台 VM | 同機，taskset 至 kubelet `reservedSystemCPUs`（最後 2 CPU） | 單機限制：client 與 server 共用記憶體頻寬/LLC；loadgen lag 與 drop 每 run 記錄 |
| cgroup driver | systemd | systemd | WasmBox 路徑硬編 `kubepods-burstable` → 所有組 Burstable QoS |
| Autoscaler | — | `scale-to-zero-grace-period=10s`、`allow-zero-initial-scale=true`；stable window 由各實驗 annotation 指定 | 縮短 cold-start 實驗週期，所有組一致 |

## 時間與量測
- 延遲：client `time.monotonic()`；每個 run 記錄 `t0_unix` 以對齊 server wall clock（同機同時鐘，不需 NTP）。
- Kubernetes condition 時間戳只有秒解析度；Pod watcher 另記 client 接收時間（ms）。
- cgroup 取樣 1 s（所有組一致），直接讀 `/sys/fs/cgroup/kubepods.slice/...`；Pod 層級列（container=POD）與 container 列分開，分析不重複加總。
