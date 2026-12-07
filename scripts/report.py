"""make report — results summary, figure index and experiment status, generated ONLY from files on disk
(docs/status.json, results/csv/*.csv, results/figures/**). Output: docs/results_summary.md (繁體中文)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from wasabi_exp.analysis import run_table  # noqa: E402
from wasabi_exp.common import now_iso  # noqa: E402

EXPS = [("exp01_cold_start", "Exp01 冷啟動延遲"), ("exp02_memory_density", "Exp02 記憶體開銷與密度"),
        ("exp03_throughput", "Exp03 吞吐量與尾延遲"), ("exp04_autoscaling", "Exp04 突發流量與自動擴縮"),
        ("exp05_queuing", "Exp05 資源感知排隊"), ("exp06_overbooking", "Exp06 資源超額預訂"),
        ("exp07_isolation", "Exp07 吵鬧鄰居與 CPU 隔離"), ("exp08_correlation", "Exp08 負載相關性與聚合")]
KEY_TABLES = {"exp01_cold_start": "cold_start_summary", "exp02_memory_density": "density_summary",
              "exp03_throughput": "throughput_summary", "exp04_autoscaling": "autoscaling_summary",
              "exp05_queuing": "queuing_micro", "exp06_overbooking": "overbooking_summary",
              "exp07_isolation": "isolation_summary", "exp08_correlation": "correlation_traces"}


def main() -> int:
    st = json.loads((ROOT / "docs" / "status.json").read_text(encoding="utf-8")) if (ROOT / "docs" / "status.json").exists() else {}
    L = [f"# 實驗結果摘要（自動產生）", "", f"產生時間：{now_iso()}　來源：docs/status.json、results/csv、results/figures。",
         "本檔僅彙整磁碟上的實測檔案；沒有原始資料的項目不會出現數字。", "",
         "## 實驗狀態", "", "| 實驗 | 狀態 | 有效/全部 run | 說明 |", "|---|---|---|---|"]
    for k in ("smoke_stock", "smoke_fork"):
        if k in st:
            L.append(f"| {k} | {st[k]['status']} | – | {st[k]['note']} |")
    for exp, title in EXPS:
        rt = run_table(exp)
        nv = int((rt["validity"] == "valid").sum()) if not rt.empty else 0
        s = st.get(exp, {"status": "NOT_RUN", "note": "尚未執行"})
        L.append(f"| {title} | **{s['status']}** | {nv}/{len(rt)} | {s['note']} |")
    L += ["", "狀態定義：PASS＝所有 case 皆有足量有效 run 與必要證據；PARTIAL＝部分完成；FAILED＝已執行但無有效結果；"
          "BLOCKED＝環境阻礙（見 docs/blockers.md）；NOT_RUN＝尚未執行。研究假設被反駁不等於 FAILED。", ""]
    L += ["## 主要表格", ""]
    for exp, title in EXPS:
        p = ROOT / "results" / "csv" / f"{KEY_TABLES[exp]}.csv"
        L.append(f"### {title}")
        if p.exists():
            df = pd.read_csv(p)
            L.append(f"來源：`{p.relative_to(ROOT).as_posix()}`（{len(df)} 列，以下顯示前 12 列）")
            L.append("")
            L.append(df.head(12).to_markdown(index=False, floatfmt=".3g"))
        else:
            L.append("尚無資料。")
        L.append("")
    L += ["## 圖表索引", ""]
    figs = sorted((ROOT / "results" / "figures").rglob("*.png"))
    L += [f"- `{f.relative_to(ROOT).as_posix()}`" for f in figs] or ["- 尚無圖表"]
    L += ["", "## 無效 / 中止的 run（保留，不刪除）", ""]
    any_bad = False
    for exp, _ in EXPS:
        rt = run_table(exp)
        if not rt.empty:
            bad = rt[rt["validity"] != "valid"]
            for _, r in bad.iterrows():
                any_bad = True
                L.append(f"- {exp}/{r['case']}/{r['run_id']}: {r['validity']} — {r['invalid_reason']}")
    if not any_bad:
        L.append("- 無")
    (ROOT / "docs" / "results_summary.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("wrote docs/results_summary.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
