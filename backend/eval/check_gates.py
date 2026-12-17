"""CI gate for the retrieval-quality and performance reports.

Two reports, two sets of thresholds:

* **Retrieval quality** -- Recall@10 >= 0.85, MRR >= 0.70,
  nDCG@10 >= 0.80, refusal accuracy >= 0.95, zero leakage.
* **Performance** -- the cross-meeting search must stay under the
  reference budget at the benchmark corpus size, and the dashboard must
  stay under its own budget.

The performance threshold is expressed as a multiple of the recorded
baseline rather than an absolute number, so the gate survives hardware
differences between the developer's machine and the CI runner.  The
baseline lives in ``backend/eval/results/baseline_100.json``.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

RETRIEVAL_THRESHOLDS = {
    "mrr": 0.70,
    "ndcg_at_10": 0.80,
    "refusal_accuracy": 0.95,
}

#: The recall threshold is checked against this K.
RECALL_K = "10"
RECALL_THRESHOLD = 0.85

#: How much slower than the baseline a run may be before CI fails.
PERF_TOLERANCE = 2.5

#: Absolute ceilings: even a slow machine must not exceed these.
PERF_CEILING = {
    "search_p95_ms": 1500.0,
    "dashboard_p95_ms": 400.0,
}


def check_retrieval(report: dict) -> list[str]:
    failures: list[str] = []
    recall = (report.get("recall_at_k") or {}).get(RECALL_K)
    if recall is None:
        failures.append(f"recall_at_k[{RECALL_K}]: 报告缺失该指标")
    elif float(recall) < RECALL_THRESHOLD:
        failures.append(f"recall@{RECALL_K}={recall} < 门槛 {RECALL_THRESHOLD}")
    for key, threshold in RETRIEVAL_THRESHOLDS.items():
        value = report.get(key)
        if value is None:
            failures.append(f"{key}: 报告缺失该指标")
            continue
        if float(value) < threshold:
            failures.append(f"{key}={value} < 门槛 {threshold}")
    leaked = int((report.get("leakage") or {}).get("leaked", 0))
    if leaked:
        failures.append(f"零泄漏检查失败：{leaked} 条越权命中")
    return failures


def check_perf(report: dict, baseline_path: Path | None) -> list[str]:
    failures: list[str] = []
    search = report.get("cross_meeting_search") or {}
    dashboard = report.get("dashboard") or {}

    if not search or not dashboard:
        return ["性能报告缺少 cross_meeting_search 或 dashboard 字段"]

    for key, ceiling in PERF_CEILING.items():
        section = search if key.startswith("search") else dashboard
        value = float(section.get(key.replace("search_", "").replace("dashboard_", ""), 0) or 0)
        if value > ceiling:
            failures.append(f"{key}={value}ms 超过绝对上限 {ceiling}ms")

    if baseline_path and baseline_path.exists():
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        base_search = float((baseline.get("cross_meeting_search") or {}).get("p95_ms", 0) or 0)
        base_dashboard = float((baseline.get("dashboard") or {}).get("p95_ms", 0) or 0)
        now_search = float(search.get("p95_ms", 0) or 0)
        now_dashboard = float(dashboard.get("p95_ms", 0) or 0)
        if base_search > 0 and now_search > base_search * PERF_TOLERANCE:
            failures.append(
                f"跨会议检索 p95 {now_search}ms 超过基线 {base_search}ms 的 {PERF_TOLERANCE} 倍"
            )
        if base_dashboard > 0 and now_dashboard > base_dashboard * PERF_TOLERANCE:
            failures.append(
                f"数据总览 p95 {now_dashboard}ms 超过基线 {base_dashboard}ms 的 {PERF_TOLERANCE} 倍"
            )
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(description="MinutesTrace CI gates")
    parser.add_argument("--report", default="", help="retrieval report json")
    parser.add_argument("--perf", default="", help="performance report json")
    parser.add_argument("--baseline", default="backend/eval/results/baseline_100.json")
    args = parser.parse_args()

    failures: list[str] = []

    if args.report:
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
        failures.extend(check_retrieval(report))
        print(
            "检索质量："
            f"Recall@10={report.get('recall_at_k', {}).get('10')} "
            f"MRR={report.get('mrr')} "
            f"nDCG@10={report.get('ndcg_at_10')} "
            f"拒答准确率={report.get('refusal_accuracy')} "
            f"泄漏={(report.get('leakage') or {}).get('leaked', 0)}"
        )

    if args.perf:
        perf = json.loads(Path(args.perf).read_text(encoding="utf-8"))
        baseline_path = Path(args.baseline) if args.baseline else None
        failures.extend(check_perf(perf, baseline_path))
        search = perf.get("cross_meeting_search") or {}
        dashboard = perf.get("dashboard") or {}
        print(
            f"性能：检索 p95={search.get('p95_ms')}ms "
            f"总览 p95={dashboard.get('p95_ms')}ms "
            f"(语料 {perf.get('corpus', {}).get('total_items')} 条)"
        )

    if failures:
        print("\n门禁未通过：")
        for failure in failures:
            print(f"  - {failure}")
        sys.exit(1)
    print("\n门禁通过。")


if __name__ == "__main__":
    main()
