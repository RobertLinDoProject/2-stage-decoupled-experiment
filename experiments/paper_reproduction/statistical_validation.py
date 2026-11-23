"""Deployment uncertainty, paired interface tests and residual diagnostics."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

import numpy as np
import pandas as pd

SEED = 114
BOOTSTRAP_REPS = 2000


def wilson(successes: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if n <= 0:
        return (math.nan, math.nan)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def cluster_bootstrap(values: np.ndarray, cluster_ids: Iterable[Any], reps: int = BOOTSTRAP_REPS, seed: int = SEED) -> tuple[float, float, float]:
    groups: dict[str, list[float]] = defaultdict(list)
    for value, cluster in zip(values, cluster_ids):
        if np.isfinite(value):
            groups[str(cluster)].append(float(value))
    if not groups:
        return (math.nan, math.nan, math.nan)
    group_values = np.asarray([np.mean(x) for x in groups.values()], dtype=float)
    estimate = float(np.mean(group_values))
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(group_values), size=(reps, len(group_values)))
    boot = group_values[draws].mean(axis=1)
    return estimate, float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975))


def paired_bootstrap(values: np.ndarray, reps: int = BOOTSTRAP_REPS, seed: int = SEED) -> tuple[float, float, float, float]:
    values = values[np.isfinite(values)]
    if len(values) == 0:
        return (math.nan, math.nan, math.nan, math.nan)
    estimate = float(np.mean(values))
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(values), size=(reps, len(values)))
    boot = values[draws].mean(axis=1)
    # Sign-flip permutation p-value for a paired mean difference.
    signs = rng.choice(np.asarray([-1.0, 1.0]), size=(reps, len(values)))
    perm = (values[None, :] * signs).mean(axis=1)
    p = float((np.sum(np.abs(perm) >= abs(estimate)) + 1) / (reps + 1))
    return estimate, float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975)), p


def condition_statistics(run_root: Path, out: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    path = run_root / "M7" / "decision_validation_trials.csv"
    usecols = [
        "condition_id", "scenario_id", "trial_type", "framework_condition", "decision_interface",
        "topology_id", "model_id", "ground_truth_regime", "rule_source_id", "valid", "rule_violation",
        "invalid_output", "risk_consistency", "action_consistency",
    ]
    df = pd.read_csv(path, usecols=usecols, low_memory=False)
    df = df[(df["trial_type"] == "deployment") & (df["framework_condition"] == "w/ Two-stage framework")].copy()
    numeric = ["valid", "rule_violation", "invalid_output", "risk_consistency", "action_consistency"]
    for col in numeric:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    summary_rows = []
    for keys, group in df.groupby(["condition_id", "ground_truth_regime", "decision_interface"], dropna=False):
        condition_id, regime, interface = keys
        n = len(group)
        valid = group["valid"].dropna().to_numpy(dtype=float)
        violation = group["rule_violation"].dropna().to_numpy(dtype=float)
        valid_lo, valid_hi = wilson(int(valid.sum()), len(valid))
        viol_lo, viol_hi = wilson(int(violation.sum()), len(violation))
        row = {
            "condition_id": condition_id,
            "decision_interface": interface,
            "topology_id": group["topology_id"].iloc[0],
            "model_id": group["model_id"].iloc[0],
            "ground_truth_regime": regime,
            "rule_source_id": group["rule_source_id"].iloc[0],
            "n": n,
            "reliability": float(valid.mean()),
            "reliability_ci_lower": valid_lo,
            "reliability_ci_upper": valid_hi,
            "violation_rate": float(violation.mean()),
            "violation_ci_lower": viol_lo,
            "violation_ci_upper": viol_hi,
            "invalid_output_rate": float(group["invalid_output"].mean()),
        }
        for metric in ("risk_consistency", "action_consistency"):
            values = group[metric].dropna().to_numpy(dtype=float)
            estimate, lo, hi = cluster_bootstrap(values, group.loc[group[metric].notna(), "scenario_id"])
            row[f"{metric}_mean"] = estimate
            row[f"{metric}_sd"] = float(np.std(values, ddof=1)) if len(values) > 1 else math.nan
            row[f"{metric}_ci_lower"] = lo
            row[f"{metric}_ci_upper"] = hi
        summary_rows.append(row)
    summary = pd.DataFrame(summary_rows).sort_values(["topology_id", "model_id", "ground_truth_regime", "decision_interface"])
    summary.to_csv(out / "condition_statistics.csv", index=False, encoding="utf-8-sig")

    paired_rows = []
    # Paired comparison is done within each scenario and condition.
    for keys, group in df.groupby(["condition_id", "ground_truth_regime"]):
        condition_id, regime = keys
        wide = group.pivot_table(index="scenario_id", columns="decision_interface", values=["valid", "rule_violation", "risk_consistency", "action_consistency"], aggfunc="first")
        if not {"rule_based", "gai"}.issubset(set(wide.columns.get_level_values(1))):
            continue
        for metric in ("valid", "rule_violation", "risk_consistency", "action_consistency"):
            try:
                diff = (wide[(metric, "gai")] - wide[(metric, "rule_based")]).dropna().to_numpy(dtype=float)
            except KeyError:
                continue
            estimate, lo, hi, p = paired_bootstrap(diff)
            paired_rows.append({
                "condition_id": condition_id,
                "ground_truth_regime": regime,
                "metric": metric,
                "n_pairs": len(diff),
                "gai_minus_rule_based": estimate,
                "ci_lower": lo,
                "ci_upper": hi,
                "paired_permutation_p": p,
            })
    paired = pd.DataFrame(paired_rows, columns=[
        "condition_id", "ground_truth_regime", "metric", "n_pairs",
        "gai_minus_rule_based", "ci_lower", "ci_upper", "paired_permutation_p",
    ])
    paired.to_csv(out / "paired_comparisons.csv", index=False, encoding="utf-8-sig")
    return summary, paired


def residual_tail(data_root: Path, out: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    samples = pd.read_csv(data_root / "Perception資料" / "A1_benchmark_samples_combined.csv")
    preds = pd.read_csv(data_root / "Perception資料" / "A3_model_predictions_raw.csv")
    rows = preds.merge(samples[["sample_id", "dataset_id", "scene_gt_count", "perception_regime", "count_error_eligible"]], on=["sample_id", "dataset_id"], how="inner")
    rows = rows[(rows["prediction_status"] == "success") & (rows["count_error_eligible"].astype(str).str.lower() == "true")].copy()
    rows["residual"] = pd.to_numeric(rows["benchmark_pred"], errors="coerce") - pd.to_numeric(rows["scene_gt_count"], errors="coerce")
    rows["abs_residual"] = rows["residual"].abs()
    rows = rows.dropna(subset=["residual"])
    tail_rows = []
    for keys, group in rows.groupby(["perception_model_id", "perception_regime"]):
        model, regime = keys
        x = group["residual"].to_numpy(dtype=float)
        ax = np.abs(x)
        q50, q90, q95, q99 = [float(np.quantile(ax, q)) for q in (0.50, 0.90, 0.95, 0.99)]
        mu, sigma = float(np.mean(x)), float(np.std(x, ddof=1)) if len(x) > 1 else 0.0
        lap_mu, lap_scale = float(np.median(x)), float(np.mean(np.abs(x - np.median(x))))
        ks_n = ks_statistic(x, lambda z, mu=mu, sigma=sigma: normal_cdf(z, mu, sigma))
        ks_l = ks_statistic(x, lambda z, mu=lap_mu, scale=lap_scale: laplace_cdf(z, mu, scale))
        tail_rows.append({
            "model_id": model,
            "regime": regime,
            "n": len(x),
            "mean_residual": mu,
            "sd_residual": sigma,
            "excess_kurtosis": float(pd.Series(x).kurt()) if len(x) > 3 else math.nan,
            "abs_q50": q50,
            "abs_q90": q90,
            "abs_q95": q95,
            "abs_q99": q99,
            "max_abs": float(np.max(ax)),
            "q99_to_q50": q99 / q50 if q50 > 0 else math.inf,
            "ks_normal": ks_n,
            "ks_laplace": ks_l,
            "lower_ks_proxy": "laplace" if ks_l < ks_n else "normal",
        })
    stats_df = pd.DataFrame(tail_rows).sort_values(["model_id", "regime"])
    stats_df.to_csv(out / "residual_tail_statistics.csv", index=False, encoding="utf-8-sig")

    # Build a compact empirical CCDF table at fixed quantiles for plots/appendix.
    ccdf_rows = []
    for keys, group in rows.groupby(["perception_model_id", "perception_regime"]):
        model, regime = keys
        ax = np.sort(group["abs_residual"].to_numpy(dtype=float))
        for q in (0.50, 0.75, 0.90, 0.95, 0.99):
            threshold = float(np.quantile(ax, q))
            ccdf_rows.append({"model_id": model, "regime": regime, "quantile": q, "abs_threshold": threshold, "ccdf": float(np.mean(ax >= threshold))})
    ccdf = pd.DataFrame(ccdf_rows)
    ccdf.to_csv(out / "residual_ccdf_quantiles.csv", index=False, encoding="utf-8-sig")
    return stats_df, ccdf


def normal_cdf(x: np.ndarray, mu: float, sigma: float) -> np.ndarray:
    if sigma <= 0:
        return (x >= mu).astype(float)
    return 0.5 * (1 + np.vectorize(math.erf)((x - mu) / (sigma * math.sqrt(2))))


def laplace_cdf(x: np.ndarray, mu: float, scale: float) -> np.ndarray:
    if scale <= 0:
        return (x >= mu).astype(float)
    return np.where(x < mu, 0.5 * np.exp((x - mu) / scale), 1 - 0.5 * np.exp(-(x - mu) / scale))


def ks_statistic(values: np.ndarray, cdf) -> float:
    x = np.sort(values.astype(float))
    n = len(x)
    fitted = cdf(x)
    upper = np.max(np.abs(fitted - np.arange(1, n + 1) / n))
    lower = np.max(np.abs(fitted - np.arange(0, n) / n))
    return float(max(upper, lower))


def bootstrap_ci(values: np.ndarray, seed: int, reps: int = 2000) -> tuple[float, float]:
    values = np.asarray(values, dtype=float)
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(values), size=(reps, len(values)))
    means = values[draws].mean(axis=1)
    return float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))


def permutation_p(groups: list[np.ndarray], seed: int, reps: int = 10000) -> float:
    if len(groups) < 2 or any(len(group) < 2 for group in groups):
        return math.nan
    values = np.concatenate(groups).astype(float)
    sizes = [len(g) for g in groups]
    labels = np.concatenate([np.full(n, i, dtype=np.int8) for i, n in enumerate(sizes)])
    overall = float(values.mean())
    def stat(lbl: np.ndarray) -> float:
        between = sum(np.sum(lbl == i) * (float(values[lbl == i].mean()) - overall) ** 2 for i in range(len(sizes)))
        within = sum(float(np.sum(lbl == i)) * float(np.var(values[lbl == i], ddof=1)) for i in range(len(sizes)))
        return between / max(len(sizes) - 1, 1) / max(within / max(len(values) - len(sizes), 1), 1e-15)
    observed = stat(labels)
    rng = np.random.default_rng(seed)
    exceed = 0
    for _ in range(reps):
        perm = rng.permutation(labels)
        if stat(perm) >= observed:
            exceed += 1
    return (exceed + 1) / (reps + 1)
