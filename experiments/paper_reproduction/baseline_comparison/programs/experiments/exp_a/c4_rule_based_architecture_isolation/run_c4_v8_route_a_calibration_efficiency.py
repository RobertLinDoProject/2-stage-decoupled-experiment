"""Strengthen C4-v8 Route A with probability calibration and runtime evidence.

The discrimination analysis already compares a Li-inspired full-world Monte
Carlo estimator with the Two-Stage analytic product/gate estimator.  This
script adds:

1. Brier score, log loss and equal-width ECE against the same held-out binary
   safety truth.
2. MAE/RMSE of finite-K Monte Carlo scores against the analytic same-estimand
   reference (not against an unobserved true probability).
3. A deterministic stratified wall-clock benchmark using the real population
   sampler and real candidate validator, rather than the fast Bernoulli
   convergence surrogate.

The outputs support an estimator-efficiency claim under the imposed marginal
residual/node-independence model.  They do not prove universal calibration or
architecture superiority.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import platform
import statistics
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = HERE / "outputs" / "c4_v8_route_a_calibration_efficiency"

_conv_spec = importlib.util.spec_from_file_location(
    "c4_v8_route_a_convergence",
    HERE / "run_c4_v8_route_a_convergence.py",
)
assert _conv_spec and _conv_spec.loader
conv = importlib.util.module_from_spec(_conv_spec)
_conv_spec.loader.exec_module(conv)


K_VALUES = (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000)
ROOT_SEEDS = conv.ROOT_SEEDS
ECE_BINS = 10
RUNTIME_K_VALUES = (20, 100, 500, 1000, 5000, 10000)
RUNTIME_CASES_PER_STRATUM = 2
RUNTIME_BASELINE_REPEATS = 3
RUNTIME_TWO_STAGE_REPEATS = 20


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
    flags = rng.random(max(K_VALUES)) < float(p_safe)
    cumulative = np.cumsum(flags, dtype=np.int64)
    return {k: int(cumulative[k - 1]) for k in K_VALUES}


def reliability_bins(labels: np.ndarray, scores: np.ndarray, bin_count: int = ECE_BINS) -> list[dict[str, float | int]]:
    edges = np.linspace(0.0, 1.0, bin_count + 1)
    result: list[dict[str, float | int]] = []
    for index in range(bin_count):
        lower = float(edges[index])
        upper = float(edges[index + 1])
        if index == bin_count - 1:
            mask = (scores >= lower) & (scores <= upper)
        else:
            mask = (scores >= lower) & (scores < upper)
        count = int(np.sum(mask))
        result.append(
            {
                "bin_index": index,
                "lower": lower,
                "upper": upper,
                "count": count,
                "mean_predicted_unsafe": float(np.mean(scores[mask])) if count else float("nan"),
                "observed_unsafe_rate": float(np.mean(labels[mask])) if count else float("nan"),
            }
        )
    return result


def calibration_metrics(labels: list[int], scores: list[float]) -> dict[str, Any]:
    y = np.asarray(labels, dtype=float)
    q = np.clip(np.asarray(scores, dtype=float), 1e-12, 1.0 - 1e-12)
    bins = reliability_bins(y, q)
    ece = sum(
        int(row["count"]) / len(y) * abs(float(row["mean_predicted_unsafe"]) - float(row["observed_unsafe_rate"]))
        for row in bins
        if int(row["count"]) > 0
    )
    return {
        "n": len(y),
        "brier_score": float(np.mean((q - y) ** 2)),
        "log_loss": float(-np.mean(y * np.log(q) + (1.0 - y) * np.log(1.0 - q))),
        "ece_equal_width_10": float(ece),
        "mean_predicted_unsafe": float(np.mean(q)),
        "observed_unsafe_rate": float(np.mean(y)),
        "reliability_bins": bins,
    }


def deterministic_stratified_subset(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[(str(row["topology_id"]), str(row["model_id"]), str(row["regime"]))].append(row)
    selected: list[dict[str, Any]] = []
    for key in sorted(groups):
        ordered = sorted(
            groups[key],
            key=lambda row: hashlib.sha256(str(row["source_pair_id"]).encode("utf-8")).hexdigest(),
        )
        selected.extend(ordered[:RUNTIME_CASES_PER_STRATUM])
    return selected, {"strata": len(groups), "cases": len(selected), "cases_per_stratum": RUNTIME_CASES_PER_STRATUM}


def benchmark_runtime(rows: list[dict[str, Any]]) -> dict[str, Any]:
    selected, selection = deterministic_stratified_subset(rows)

    # Warm both paths before timing imports, allocations and first-call effects.
    for row in selected[:3]:
        conv.v8.exact_two_stage_score(row["topology"], row["observation"], row["actions"], row["calibration"])
        samples, _ = conv.li_baseline.sample_populations(
            row["observation"], row["calibration"], 20,
            conv.derived_seed(114, row["source_pair_id"]),
        )
        conv.custom_pass_count(row["topology"], samples, row["actions"])

    two_times = []
    two_checksum = 0.0
    for _ in range(RUNTIME_TWO_STAGE_REPEATS):
        started = time.perf_counter()
        local = 0.0
        for row in selected:
            local += float(
                conv.v8.exact_two_stage_score(
                    row["topology"], row["observation"], row["actions"], row["calibration"]
                )["p_safe"]
            )
        two_times.append(time.perf_counter() - started)
        two_checksum += local
    two_median = float(statistics.median(two_times))

    baseline_rows = []
    for k in RUNTIME_K_VALUES:
        elapsed = []
        checksum = 0
        for repeat_index in range(RUNTIME_BASELINE_REPEATS):
            root_seed = ROOT_SEEDS[repeat_index]
            started = time.perf_counter()
            local = 0
            for row in selected:
                samples, _ = conv.li_baseline.sample_populations(
                    row["observation"], row["calibration"], k,
                    conv.derived_seed(root_seed, row["source_pair_id"]),
                )
                local += conv.custom_pass_count(row["topology"], samples, row["actions"])
            elapsed.append(time.perf_counter() - started)
            checksum += local
        median_seconds = float(statistics.median(elapsed))
        baseline_rows.append(
            {
                "sample_count": k,
                "possible_world_validations_per_repeat": len(selected) * k,
                "repeat_seconds": elapsed,
                "median_total_seconds": median_seconds,
                "median_ms_per_case": 1000.0 * median_seconds / len(selected),
                "two_stage_median_total_seconds": two_median,
                "two_stage_median_ms_per_case": 1000.0 * two_median / len(selected),
                "wall_clock_speedup_baseline_over_two_stage": median_seconds / two_median,
                "checksum": checksum,
            }
        )
    return {
        "selection": selection,
        "selection_rule": "2 SHA-256-ordered cases per topology_id × model_id × regime stratum",
        "baseline_repeats": RUNTIME_BASELINE_REPEATS,
        "two_stage_repeats": RUNTIME_TWO_STAGE_REPEATS,
        "two_stage_repeat_seconds": two_times,
        "two_stage_median_total_seconds": two_median,
        "two_stage_median_ms_per_case": 1000.0 * two_median / len(selected),
        "two_stage_checksum": two_checksum,
        "baseline_by_k": baseline_rows,
        "implementation": {
            "baseline": "real li_baseline.sample_populations + real custom_pass_count",
            "two_stage": "real exact_two_stage_score (marginal interval probabilities × hard gate)",
            "timer": "time.perf_counter",
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "scope": "implementation-dependent wall-clock benchmark; not a hardware-independent complexity theorem",
    }


def aggregate_calibration(per_seed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    metric_names = ("brier_score", "log_loss", "ece_equal_width_10", "mae_to_analytic", "rmse_to_analytic", "bias_to_analytic")
    for k in K_VALUES:
        subset = [row for row in per_seed if row["sample_count"] == k]
        item: dict[str, Any] = {"sample_count": k, "seed_count": len(subset)}
        for metric in metric_names:
            values = np.asarray([row[metric] for row in subset], dtype=float)
            item[f"{metric}_mean"] = float(np.mean(values))
            item[f"{metric}_std"] = float(np.std(values, ddof=1))
        result.append(item)
    return result


def plot_results(summary: dict[str, Any], output_dir: Path) -> None:
    aggregate_rows = summary["aggregate_across_seeds"]
    k = np.asarray([row["sample_count"] for row in aggregate_rows], dtype=float)
    two_cal = summary["two_stage_calibration"]
    runtime_rows = summary["runtime_benchmark"]["baseline_by_k"]

    fig, axes = plt.subplots(2, 2, figsize=(14, 10), constrained_layout=True)
    colors = {"baseline": "#1769AA", "two": "#D62728", "high": "#2CA02C"}

    ax = axes[0, 0]
    for label, bins, color, marker in (
        ("Two-Stage", two_cal["reliability_bins"], colors["two"], "s"),
        ("MC Baseline K=1,000", summary["canonical_reliability"]["K=1000"], colors["baseline"], "o"),
        ("MC Baseline K=10,000", summary["canonical_reliability"]["K=10000"], colors["high"], "^"),
    ):
        valid = [row for row in bins if int(row["count"]) > 0]
        ax.plot(
            [row["mean_predicted_unsafe"] for row in valid],
            [row["observed_unsafe_rate"] for row in valid],
            marker=marker, linewidth=2.2, markersize=7, label=label,
        )
    ax.plot([0, 1], [0, 1], "--", color="#555555", linewidth=1.5, label="Perfect calibration")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_xlabel("Mean predicted unsafe probability")
    ax.set_ylabel("Observed unsafe rate")
    ax.set_title("Reliability diagram (canonical seed 114)", fontweight="bold")
    ax.grid(True, alpha=0.25)
    ax.legend(fontsize=8)

    for ax, metric, title in (
        (axes[0, 1], "brier_score", "Brier score (lower is better)"),
        (axes[1, 0], "ece_equal_width_10", "ECE-10 (lower is better)"),
    ):
        mean = np.asarray([row[f"{metric}_mean"] for row in aggregate_rows])
        std = np.asarray([row[f"{metric}_std"] for row in aggregate_rows])
        ax.errorbar(k, mean, yerr=std, marker="o", linewidth=2.5, capsize=3, color=colors["baseline"], label="MC Baseline")
        ax.plot(k, np.full_like(k, float(two_cal[metric])), marker="s", linewidth=2.5, color=colors["two"], label="Two-Stage")
        ax.set_xscale("log")
        ax.set_xticks(k)
        ax.set_xticklabels([f"{int(value):,}" for value in k], rotation=35, ha="right")
        ax.set_xlabel("Monte Carlo worlds K")
        ax.set_ylabel(metric)
        ax.set_title(title, fontweight="bold")
        ax.grid(True, alpha=0.25)
        ax.legend(fontsize=9)

    ax = axes[1, 1]
    rk = np.asarray([row["sample_count"] for row in runtime_rows], dtype=float)
    baseline_ms = np.asarray([row["median_ms_per_case"] for row in runtime_rows])
    two_ms = np.full_like(rk, float(summary["runtime_benchmark"]["two_stage_median_ms_per_case"]))
    ax.plot(rk, baseline_ms, marker="o", linewidth=2.8, markersize=7, color=colors["baseline"], label="MC Baseline")
    ax.plot(rk, two_ms, marker="s", linewidth=2.8, markersize=7, color=colors["two"], label="Two-Stage")
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xticks(rk)
    ax.set_xticklabels([f"{int(value):,}" for value in rk], rotation=35, ha="right")
    ax.set_xlabel("Monte Carlo worlds K")
    ax.set_ylabel("Median wall-clock ms per case (log scale)")
    ax.set_title("Measured runtime on deterministic stratified subset", fontweight="bold")
    ax.grid(True, which="both", alpha=0.25)
    ax.legend(fontsize=9)

    fig.suptitle("C4-v8 Route A: probability calibration and estimator efficiency", fontsize=16, fontweight="bold")
    fig.savefig(output_dir / "route_a_calibration_efficiency.png", dpi=220, bbox_inches="tight")
    plt.close(fig)


def render_report(summary: dict[str, Any]) -> str:
    two = summary["two_stage_calibration"]
    runtime = summary["runtime_benchmark"]
    k1000 = next(row for row in summary["aggregate_across_seeds"] if row["sample_count"] == 1000)
    runtime1000 = next(row for row in runtime["baseline_by_k"] if row["sample_count"] == 1000)
    lines = [
        "# C4-v8 Route A：機率校準與實際計算效率補強",
        "",
        "## 結論",
        "",
        "本補強固定原 Route A 的 13,439 筆 held-out cases、M7-like safety truth、Original M6 action、calibration artifact 與 `p_safe >= 0.95`。結果把『風險排序』、『機率校準』及『實際執行成本』分開評估。",
        "",
        f"Two-Stage：Brier={two['brier_score']:.6f}、Log loss={two['log_loss']:.6f}、ECE-10={two['ece_equal_width_10']:.6f}。",
        f"K=1,000 Baseline：Brier={k1000['brier_score_mean']:.6f}、Log loss={k1000['log_loss_mean']:.6f}、ECE-10={k1000['ece_equal_width_10_mean']:.6f}。兩者 Brier／ECE 幾乎相同；Two-Stage 的主要實證優勢是避免 finite-K 極端機率造成的 Log-loss 懲罰，以及在本實作中將 K=1,000 的中位計算時間由 {runtime1000['median_ms_per_case']:.6f} 降至 {runtime1000['two_stage_median_ms_per_case']:.6f} ms/case（{runtime1000['wall_clock_speedup_baseline_over_two_stage']:.2f}×）。",
        "",
        f"注意：Two-Stage 的 ECE-10={two['ece_equal_width_10']:.6f} 並不低，因此結果只能支持『相對 Baseline 維持相近的機率品質』，不能支持『輸出已高度校準或等於真實物理安全機率』。",
        "",
        "## 機率校準與解析式收斂",
        "",
        "| K | Baseline Brier | Baseline Log loss | Baseline ECE-10 | MAE to analytic p | RMSE to analytic p |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for row in summary["aggregate_across_seeds"]:
        lines.append(
            f"| {row['sample_count']:,} | {row['brier_score_mean']:.6f} ± {row['brier_score_std']:.6f} | "
            f"{row['log_loss_mean']:.6f} ± {row['log_loss_std']:.6f} | "
            f"{row['ece_equal_width_10_mean']:.6f} ± {row['ece_equal_width_10_std']:.6f} | "
            f"{row['mae_to_analytic_mean']:.6f} | {row['rmse_to_analytic_mean']:.6f} |"
        )
    lines.extend(
        [
            "",
            "`MAE/RMSE to analytic p` 只檢查有限 K Monte Carlo 是否收斂到同一獨立性模型下的解析式 estimand；它不是對未知真實安全機率的誤差。Brier、Log loss 與 ECE 才是相對 held-out binary safety truth 的校準證據。",
            "",
            "## 實際 runtime benchmark",
            "",
            f"- 固定分層：{runtime['selection']['strata']} 個 topology × model × regime strata，每層 {runtime['selection']['cases_per_stratum']} 筆，共 {runtime['selection']['cases']} 筆。",
            f"- Baseline：每個 K 重複 {runtime['baseline_repeats']} 次，執行真實 `sample_populations` 與真實 action validation。",
            f"- Two-Stage：重複 {runtime['two_stage_repeats']} 次解析式 `exact_two_stage_score`；中位數 {runtime['two_stage_median_ms_per_case']:.6f} ms/case。",
            "",
            "| K | Possible-world validations / repeat | Baseline ms/case | Two-Stage ms/case | Measured speedup |",
            "|---:|---:|---:|---:|---:|",
        ]
    )
    for row in runtime["baseline_by_k"]:
        lines.append(
            f"| {row['sample_count']:,} | {row['possible_world_validations_per_repeat']:,} | "
            f"{row['median_ms_per_case']:.6f} | {row['two_stage_median_ms_per_case']:.6f} | "
            f"{row['wall_clock_speedup_baseline_over_two_stage']:.2f}× |"
        )
    lines.extend(
        [
            "",
            "## 可支持的論文主張",
            "",
            "在相同 marginal residual calibration、相同安全事件及區域獨立性假設下，Two-Stage 透過解析式 stage-wise probability 與 hard decision gate，避免 per-case full-world Monte Carlo。它在 held-out data 上維持安全風險辨識，並可用 Brier／Log loss／ECE 檢查其機率品質；實際 runtime benchmark 量化了省下的抽樣與驗證成本。",
            "",
            "## 限制",
            "",
            "- Runtime 是目前 Python 實作與目前機器上的 wall-clock 結果，不是硬體無關的理論 speedup。",
            "- Reliability metrics 使用單次案例結果作為 binary truth，不等同取得每個案例真正、可重複試驗的物理安全機率。",
            "- Two-Stage 的解析式乘積依賴 node independence；現有 frozen calibration artifact 沒有跨區域 paired residual vectors，無法實證檢查相關性。",
            "- 目前 Route A 的 Stage-II hard gate 全部通過，因此效率與校準結果主要反映 Stage-I 解析式 estimator。",
            "- 這項補強支持 estimator efficiency，不應被改寫成 Two-Stage 在所有環境下普遍更安全。",
            "",
            "## 輸出",
            "",
            "- `c4_v8_route_a_calibration_efficiency_summary.json`",
            "- `c4_v8_route_a_calibration_by_k.csv`",
            "- `c4_v8_route_a_runtime_by_k.csv`",
            "- `route_a_calibration_efficiency.png`",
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
    analytic_scores = [float(row["two_stage_unsafe_score"]) for row in rows]
    analytic = np.asarray(analytic_scores, dtype=float)
    two_calibration = calibration_metrics(labels, analytic_scores)

    per_seed: list[dict[str, Any]] = []
    canonical_reliability: dict[str, Any] = {}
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
            scores = np.asarray(scores_by_k[k], dtype=float)
            calibration = calibration_metrics(labels, scores_by_k[k])
            difference = scores - analytic
            per_seed.append(
                {
                    "root_seed": root_seed,
                    "sample_count": k,
                    "brier_score": calibration["brier_score"],
                    "log_loss": calibration["log_loss"],
                    "ece_equal_width_10": calibration["ece_equal_width_10"],
                    "mean_predicted_unsafe": calibration["mean_predicted_unsafe"],
                    "mae_to_analytic": float(np.mean(np.abs(difference))),
                    "rmse_to_analytic": float(math.sqrt(np.mean(difference ** 2))),
                    "bias_to_analytic": float(np.mean(difference)),
                }
            )
            if root_seed == 114 and k in (1000, 10000):
                canonical_reliability[f"K={k}"] = calibration["reliability_bins"]

    runtime = benchmark_runtime(rows)
    summary = {
        "experiment": "C4-v8-route-A-calibration-efficiency",
        "status": "SUCCEEDED",
        "case_count": len(rows),
        "sample_counts": list(K_VALUES),
        "root_seeds": list(ROOT_SEEDS),
        "ece_bins": ECE_BINS,
        "two_stage_calibration": two_calibration,
        "per_seed_calibration": per_seed,
        "aggregate_across_seeds": aggregate_calibration(per_seed),
        "canonical_reliability": canonical_reliability,
        "runtime_benchmark": runtime,
        "same_cases_event_action_calibration": True,
        "integrity": context["audit"],
        "claim_scope": "probability calibration against held-out binary outcomes plus implementation-dependent estimator efficiency",
    }

    (output_dir / "c4_v8_route_a_calibration_efficiency_summary.json").write_text(
        json.dumps(json_safe(summary), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with (output_dir / "c4_v8_route_a_calibration_by_k.csv").open("w", encoding="utf-8", newline="") as handle:
        fields = ["root_seed", "sample_count", "brier_score", "log_loss", "ece_equal_width_10", "mean_predicted_unsafe", "mae_to_analytic", "rmse_to_analytic", "bias_to_analytic"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(per_seed)
    with (output_dir / "c4_v8_route_a_runtime_by_k.csv").open("w", encoding="utf-8", newline="") as handle:
        fields = ["sample_count", "possible_world_validations_per_repeat", "median_total_seconds", "median_ms_per_case", "two_stage_median_total_seconds", "two_stage_median_ms_per_case", "wall_clock_speedup_baseline_over_two_stage"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in runtime["baseline_by_k"]:
            writer.writerow({field: row[field] for field in fields})
    plot_results(summary, output_dir)
    if write_legacy_report:
        report = render_report(summary)
        (output_dir / "c4_v8_route_a_calibration_efficiency_report.md").write_text(report, encoding="utf-8")
    print(json.dumps({"status": "SUCCEEDED", "case_count": len(rows), "runtime_cases": runtime["selection"]["cases"], "output": str(output_dir)}, ensure_ascii=False))
    return summary


if __name__ == "__main__":
    main()
