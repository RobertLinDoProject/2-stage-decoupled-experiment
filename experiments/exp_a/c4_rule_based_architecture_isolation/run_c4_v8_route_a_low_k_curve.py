"""Route-A low-K Monte-Carlo sensitivity curve.

Keep the C4-v8 Route-A cases, safety event, actions, calibration law and
threshold fixed.  Only vary the number of Bernoulli-equivalent possible
worlds used by the Li-inspired Baseline.  The Two-Stage score is the fixed
exact product/gate score from the same common bridge.

This is an estimator-efficiency sensitivity analysis.  It must not be used
to claim a universal architecture advantage: as K tends to infinity the
Monte-Carlo Baseline estimates the same joint pass probability under the
imposed node-independence model.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import math
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = HERE / "outputs" / "c4_v8_route_a_low_k"

_conv_spec = importlib.util.spec_from_file_location(
    "c4_v8_route_a_convergence",
    HERE / "run_c4_v8_route_a_convergence.py",
)
assert _conv_spec and _conv_spec.loader
conv = importlib.util.module_from_spec(_conv_spec)
_conv_spec.loader.exec_module(conv)


K_VALUES = (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000)
ROOT_SEEDS = conv.ROOT_SEEDS
METRICS = ("accuracy", "precision", "recall", "f1", "auroc", "auprc", "unsafe_acceptance_rate")


def json_safe(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    return value


def prefix_counts(p_safe: float, seed: int) -> dict[int, int]:
    rng = np.random.default_rng(seed)
    pass_flags = rng.random(max(K_VALUES)) < float(p_safe)
    cumulative = np.cumsum(pass_flags, dtype=np.int64)
    return {k: int(cumulative[k - 1]) for k in K_VALUES}


def binomial_precision_rows() -> list[dict[str, float]]:
    p = conv.SAFETY_THRESHOLD
    rows = []
    for k in K_VALUES:
        standard_error = math.sqrt(p * (1.0 - p) / k)
        rows.append(
            {
                "sample_count": k,
                "score_step": 1.0 / k,
                "standard_error_at_p_0_95": standard_error,
                "normal_95_half_width": 1.96 * standard_error,
            }
        )
    return rows


def aggregate(per_seed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for k in K_VALUES:
        subset = [row for row in per_seed if row["sample_count"] == k]
        item: dict[str, Any] = {"sample_count": k, "seed_count": len(subset)}
        for metric in METRICS:
            baseline = np.asarray([row["baseline"][metric] for row in subset], dtype=float)
            delta = np.asarray([row["delta_two_stage_minus_baseline"][metric] for row in subset], dtype=float)
            item[f"baseline_{metric}_mean"] = float(np.mean(baseline))
            item[f"baseline_{metric}_std"] = float(np.std(baseline, ddof=1))
            item[f"delta_{metric}_mean"] = float(np.mean(delta))
            item[f"delta_{metric}_std"] = float(np.std(delta, ddof=1))
            item[f"delta_{metric}_positive_seed_count"] = int(np.sum(delta > 0))
        result.append(item)
    return result


def save_curve(summary: dict[str, Any], output_dir: Path) -> None:
    aggregate_rows = summary["aggregate_across_seeds"]
    k = np.asarray([row["sample_count"] for row in aggregate_rows], dtype=float)
    two = summary["two_stage_metrics_fixed"]

    plt.rcParams.update({"font.size": 11, "axes.titlesize": 14, "axes.labelsize": 11})
    fig, axes = plt.subplots(1, 3, figsize=(18, 5.8), constrained_layout=True)
    colors = {"baseline": "#1769AA", "two": "#D62728"}

    for ax, metric, title in (
        (axes[0], "auroc", "AUROC"),
        (axes[1], "auprc", "AUPRC"),
        (axes[2], "accuracy", "Accuracy at $p_{safe} \\geq 0.95$"),
    ):
        mean = np.asarray([row[f"baseline_{metric}_mean"] for row in aggregate_rows])
        std = np.asarray([row[f"baseline_{metric}_std"] for row in aggregate_rows])
        two_line = np.full_like(k, float(two[metric]))
        ax.errorbar(
            k, mean, yerr=std, marker="o", markersize=8, linewidth=3,
            capsize=3, color=colors["baseline"], label="MC Baseline (mean ±1 SD)", zorder=3,
        )
        ax.plot(
            k, two_line, marker="s", markersize=7, linewidth=3,
            color=colors["two"], label="Two-Stage (fixed)", zorder=4,
        )
        ax.set_xscale("log")
        ax.set_xticks(k)
        ax.set_xticklabels([f"{int(value):,}" for value in k], rotation=35, ha="right")
        ax.set_xlabel("Monte Carlo worlds K")
        ax.set_ylabel(title)
        ax.set_title(f"{title}: direct two-line comparison", fontweight="bold")
        ax.grid(True, alpha=0.28)
        ax.legend(loc="best", fontsize=9, framealpha=0.95)

        all_values = np.concatenate((mean - std, mean + std, two_line))
        data_range = float(np.max(all_values) - np.min(all_values))
        padding = max(data_range * 0.12, 0.0005)
        ax.set_ylim(float(np.min(all_values) - padding), float(np.max(all_values) + padding))

        for index in (0, 5, len(k) - 1):
            delta = float(two_line[index] - mean[index])
            midpoint = float((two_line[index] + mean[index]) / 2)
            ax.annotate(
                f"Δ {delta:+.4f}",
                xy=(k[index], midpoint),
                xytext=(0, 10 if delta >= 0 else -15),
                textcoords="offset points",
                ha="center",
                fontsize=8,
                color="#222222",
                bbox={"boxstyle": "round,pad=0.2", "fc": "white", "ec": "#AAAAAA", "alpha": 0.9},
            )

    fig.suptitle(
        "C4-v8 Route A: Two-Stage vs. Monte Carlo Baseline across K",
        fontsize=17,
        fontweight="bold",
    )
    fig.savefig(output_dir / "route_a_k_sensitivity_curve.png", dpi=220, bbox_inches="tight")
    fig.savefig(output_dir / "route_a_k_two_line_comparison.png", dpi=220, bbox_inches="tight")
    plt.close(fig)


def render_report(summary: dict[str, Any]) -> str:
    two = summary["two_stage_metrics_fixed"]
    lines = [
        "# C4-v8 Route A：低 K Monte Carlo 敏感度與曲線分析",
        "",
        "## 實驗問題",
        "",
        "固定同一批 held-out cases、Original M6 action、M7-like safety truth、calibration residual law 與 `p_safe >= 0.95`，只降低 Li-inspired Baseline 的 Monte Carlo world count。Two-Stage 使用同一事件的解析式分階段機率，分數固定不隨 K 改變。",
        "",
        f"- Cases：{summary['case_count']:,}",
        f"- K：{', '.join(f'{value:,}' for value in summary['sample_counts'])}",
        f"- Seeds：{', '.join(str(value) for value in summary['root_seeds'])}",
        f"- Two-Stage fixed：Accuracy={two['accuracy']:.6f}、AUROC={two['auroc']:.6f}、AUPRC={two['auprc']:.6f}",
        "",
        "## 結果",
        "",
        "| K | Baseline Accuracy | Baseline AUROC | Baseline AUPRC | Δ Accuracy | Δ AUROC | Δ AUPRC | AUROC positive seeds | AUPRC positive seeds |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in summary["aggregate_across_seeds"]:
        lines.append(
            f"| {row['sample_count']:,} | {row['baseline_accuracy_mean']:.6f} ± {row['baseline_accuracy_std']:.6f} | "
            f"{row['baseline_auroc_mean']:.6f} ± {row['baseline_auroc_std']:.6f} | "
            f"{row['baseline_auprc_mean']:.6f} ± {row['baseline_auprc_std']:.6f} | "
            f"{row['delta_accuracy_mean']:+.6f} | {row['delta_auroc_mean']:+.6f} | {row['delta_auprc_mean']:+.6f} | "
            f"{row['delta_auroc_positive_seed_count']}/{row['seed_count']} | {row['delta_auprc_positive_seed_count']}/{row['seed_count']} |"
        )
    lines.extend(
        [
            "",
            "## K 的數值精度",
            "",
            "在真實 `p_safe=0.95` 附近，Monte Carlo 標準誤為 `sqrt(0.95*0.05/K)`。",
            "",
            "| K | 分數最小刻度 1/K | p=0.95 標準誤 | 約略 95% 半寬 |",
            "|---:|---:|---:|---:|",
        ]
    )
    for row in summary["binomial_precision"]:
        lines.append(
            f"| {int(row['sample_count']):,} | {row['score_step']:.6f} | "
            f"{row['standard_error_at_p_0_95']:.6f} | ±{row['normal_95_half_width']:.6f} |"
        )
    lines.extend(
        [
            "",
            "## 正確解讀",
            "",
            "- `K=20` 是 0.95 threshold 可被 empirical proportion 精確表示的數學下限；K<20 時，通過門檻幾乎退化成必須 100% worlds 都通過。",
            "- 低 K 造成 Baseline 分數量化與 sampling variance，Two-Stage 的解析式分數因而可能保持或放大些微優勢。",
            "- 這是 estimator efficiency／低運算預算穩定性的優勢，不是一般性的 decoupling superiority。當 K 增加時，Baseline 應收斂至同一 estimand，差距應縮小。",
            "- 不得只挑選 Two-Stage 差距最大的 K 當主結果；應完整報告預先指定的 K 曲線，主實驗仍保留原始 K=1,000。",
            "",
            "## 輸出",
            "",
            "- `c4_v8_route_a_low_k_summary.json`",
            "- `c4_v8_route_a_low_k_results.csv`",
            "- `route_a_k_sensitivity_curve.png`",
            "- `route_a_k_two_line_comparison.png`",
        ]
    )
    return "\n".join(lines) + "\n"


def main(
    *,
    li_root: Path = conv.LI_ROOT,
    common_csv: Path = conv.COMMON_CSV,
    output_dir: Path = OUT,
    write_legacy_report: bool = True,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    rows, context = conv.load_common_rows(li_root, common_csv)
    labels = [int(row["unsafe_truth"]) for row in rows]
    two_scores = [float(row["two_stage_unsafe_score"]) for row in rows]
    two_metrics = conv.metric_summary(labels, two_scores)

    per_seed: list[dict[str, Any]] = []
    for root_seed in ROOT_SEEDS:
        scores_by_k: dict[int, list[float]] = {k: [] for k in K_VALUES}
        for row in rows:
            counts = prefix_counts(
                float(row["two_stage_p_safe"]),
                conv.derived_seed(root_seed, row["source_pair_id"]),
            )
            for k in K_VALUES:
                scores_by_k[k].append(1.0 - counts[k] / k)
        for k in K_VALUES:
            baseline_metrics = conv.metric_summary(labels, scores_by_k[k])
            delta = {metric: float(two_metrics[metric]) - float(baseline_metrics[metric]) for metric in METRICS}
            per_seed.append(
                {
                    "root_seed": root_seed,
                    "sample_count": k,
                    "baseline": baseline_metrics,
                    "two_stage": two_metrics,
                    "delta_two_stage_minus_baseline": delta,
                    "nested_prefix": True,
                }
            )

    summary = {
        "experiment": "C4-v8-route-A-low-K-sensitivity",
        "status": "SUCCEEDED",
        "case_count": len(rows),
        "sample_counts": list(K_VALUES),
        "root_seeds": list(ROOT_SEEDS),
        "safety_threshold_p_safe": conv.SAFETY_THRESHOLD,
        "same_cases_event_action_calibration": True,
        "two_stage_metrics_fixed": two_metrics,
        "per_seed_results": per_seed,
        "aggregate_across_seeds": aggregate(per_seed),
        "binomial_precision": binomial_precision_rows(),
        "integrity": context["audit"],
        "interpretation_scope": "finite-Monte-Carlo estimator efficiency; not universal decoupling superiority",
    }

    (output_dir / "c4_v8_route_a_low_k_summary.json").write_text(
        json.dumps(json_safe(summary), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with (output_dir / "c4_v8_route_a_low_k_results.csv").open("w", encoding="utf-8", newline="") as handle:
        fieldnames = [
            "root_seed", "sample_count",
            *[f"baseline_{metric}" for metric in METRICS],
            *[f"two_stage_{metric}" for metric in METRICS],
            *[f"delta_{metric}" for metric in METRICS],
        ]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in per_seed:
            writer.writerow(
                {
                    "root_seed": row["root_seed"],
                    "sample_count": row["sample_count"],
                    **{f"baseline_{metric}": row["baseline"][metric] for metric in METRICS},
                    **{f"two_stage_{metric}": row["two_stage"][metric] for metric in METRICS},
                    **{f"delta_{metric}": row["delta_two_stage_minus_baseline"][metric] for metric in METRICS},
                }
            )
    save_curve(summary, output_dir)
    if write_legacy_report:
        report = render_report(summary)
        (output_dir / "c4_v8_route_a_low_k_report.md").write_text(report, encoding="utf-8")
    print(json.dumps({"status": "SUCCEEDED", "case_count": len(rows), "output": str(output_dir)}, ensure_ascii=False))
    return summary


if __name__ == "__main__":
    main()
