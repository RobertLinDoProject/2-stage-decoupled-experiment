"""Export paper-shaped tables and figures from a single experiment run."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from statistical_validation import bootstrap_ci, condition_statistics, permutation_p, residual_tail

HUMAN = "human_manual_v1"
AI = "ai_generated_derived_v1"
METRICS = {
    "valid": ("Reliability", "reliability"),
    "rule_violation": ("Violation Rate", "violation_rate"),
    "risk_consistency": ("Risk Consistency", "risk_consistency_mean"),
    "action_consistency": ("Action Consistency", "action_consistency_mean"),
}


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def export_topologies(run_root: Path, tables: Path) -> None:
    summaries, capacities, costs, node_costs = [], [], [], []
    scenarios = pd.read_csv(run_root / "M4/scenario_manifest.csv")
    for topology, group in scenarios.groupby("topology_id"):
        directory = run_root / "M3" / HUMAN / topology
        nodes = pd.read_csv(directory / "topology_nodes.csv", dtype={"node_id": str})
        nodes["capacity"] = pd.to_numeric(nodes["capacity"])
        sources = nodes["is_source_eligible"].astype(str).str.lower() == "true"
        edges = pd.read_csv(directory / "topology_edges.csv", dtype={"source_id": str, "target_id": str})
        ai_path = run_root / "M3" / AI / topology / "topology_edges.csv"
        row = {
            "topology_id": topology,
            "nodes": len(nodes),
            "source_zones": int(sources.sum()),
            "exits": int((nodes["node_type"] == "exit").sum()),
            "human_directed_edges": len(edges),
            "ai_directed_edges": len(pd.read_csv(ai_path)) if ai_path.is_file() else None,
            "source_capacity": int(nodes.loc[sources, "capacity"].sum()),
        }
        for regime, cell in group.groupby("ground_truth_regime"):
            totals = cell["total_population"].unique()
            if len(totals) != 1:
                raise ValueError(f"Expected fixed initial population within {topology}/{regime}")
            row[f"{regime.lower()}_population"] = int(totals[0])
            row[f"{regime.lower()}_scenario_count"] = len(cell)
        summaries.append(row)
        capacities.append(nodes)
        costs.append(edges)
        for node, records in edges.groupby("source_id"):
            values = records["traversal_cost"].unique()
            if len(values) != 1:
                raise ValueError(f"Inconsistent node traversal costs for {topology}/{node}")
            node_costs.append({"topology_id": topology, "node_id": node, "traversal_cost": values[0]})
    pd.DataFrame(summaries).to_csv(tables / "table_01_topologies.csv", index=False)
    pd.concat(capacities, ignore_index=True).to_csv(tables / "table_02_node_capacities.csv", index=False)
    pd.concat(costs, ignore_index=True).to_csv(tables / "table_03_directed_costs.csv", index=False)
    pd.DataFrame(node_costs).to_csv(tables / "table_03_node_costs.csv", index=False)


def export_reliability(run_root: Path, tables: Path) -> None:
    metrics = pd.read_csv(run_root / "M8/decoupled_2_stage_metrics.csv")
    deployment = metrics[(metrics.trial_type == "deployment") & (metrics.rule_source_id == HUMAN)]
    columns = [
        "topology_id", "model_id", "ground_truth_regime", "decision_interface",
        "availability", "trial_count", "executed_trial_count", "r_ideal", "r_deploy", "delta_r",
        "risk_consistency", "action_consistency", "rule_violation_rate",
    ]
    deployment.loc[deployment.decision_interface == "rule_based", columns].to_csv(
        tables / "table_04_deployment_reliability.csv", index=False
    )
    mechanisms = deployment[
        (deployment.model_id == "rtdetr_det_v1") &
        deployment.ground_truth_regime.isin(["MEDIUM", "HIGH"]) &
        (deployment.availability == "available")
    ]
    if "gai" in set(mechanisms.decision_interface):
        mechanisms[columns].to_csv(tables / "table_05_decision_interfaces.csv", index=False)


def export_baseline(summary_path: Path, tables: Path) -> None:
    result = read_json(summary_path)["route_A_safety_validation"]
    baseline, proposed = result["Li_UQ_Baseline"], result["Two_Stage"]
    rows = []
    for metric in ("accuracy", "precision", "recall", "specificity", "balanced_accuracy", "f1",
                   "auroc", "auprc", "unsafe_acceptance_rate"):
        mc, two_stage = baseline[metric], proposed[metric]
        rows.append({
            "metric": metric,
            "monte_carlo": mc,
            "two_stage": two_stage,
            "difference": two_stage - mc if mc is not None and two_stage is not None else None,
            "matched_cases": result["case_count"],
        })
    pd.DataFrame(rows).to_csv(tables / "table_06_safety_comparison.csv", index=False)


def export_faults(formal_path: Path, tables: Path) -> None:
    classification = read_json(formal_path)["overall"]["failure_classification"]
    rows = []
    for label in ("P", "D", "PD"):
        counts = classification["confusion_matrix"][label]
        measures = classification["classes"][label]
        rows.append({
            "source": label,
            **{f"predicted_{key}": counts.get(key, 0) for key in ("P", "D", "PD", "UNRESOLVED")},
            **{key: measures[key]["value"] for key in ("precision", "recall", "f1")},
        })
    pd.DataFrame(rows).to_csv(tables / "table_07_fault_attribution.csv", index=False)


def export_statistics(run_root: Path, data_root: Path, output: Path) -> None:
    tables = output / "tables"
    stats = output / "statistics"
    stats.mkdir(exist_ok=True)
    conditions, paired = condition_statistics(run_root, stats)
    residual_tail(data_root, stats)

    topologies = sorted(conditions.topology_id.unique())
    rows = []
    for label, column in METRICS.values():
        groups = [conditions.loc[conditions.topology_id == t, column].dropna().to_numpy(float)
                  for t in topologies]
        p = permutation_p(groups, seed=221 + len(rows))
        for topology, values in zip(topologies, groups, strict=True):
            if len(values) == 0:
                continue
            lo, hi = bootstrap_ci(values, seed=114 + len(rows) * 7)
            rows.append({
                "metric": label, "topology_id": topology, "condition_cells": len(values),
                "mean": values.mean(), "ci95_lower": lo, "ci95_upper": hi, "omnibus_p": p,
            })
    pd.DataFrame(rows).to_csv(tables / "table_08a_cross_topology.csv", index=False)
    if paired.empty:
        return
    p_values = paired["paired_permutation_p"].dropna().to_numpy(float)
    order = np.argsort(p_values)
    ranks = np.arange(1, len(p_values) + 1)
    ranked_q = np.minimum.accumulate((p_values[order] * len(p_values) / ranks)[::-1])[::-1]
    q_values = np.empty_like(p_values)
    q_values[order] = np.minimum(ranked_q, 1.0)
    paired.loc[paired["paired_permutation_p"].notna(), "bh_q_global"] = q_values
    paired.to_csv(stats / "paired_comparisons_adjusted.csv", index=False)
    rows = []
    for field, (label, _) in METRICS.items():
        group = paired[paired.metric == field]
        rows.append({
            "metric": label,
            "paired_conditions": len(group),
            "ci_excludes_zero": int(((group.ci_lower > 0) | (group.ci_upper < 0)).sum()),
            "bh_q_below_0_05": int((group.bh_q_global < 0.05).sum()),
        })
    pd.DataFrame(rows).to_csv(tables / "table_08b_cross_interface.csv", index=False)


def export_mae(run_root: Path, figures: Path) -> None:
    residuals = pd.read_csv(run_root / "M2/error_samples.csv")
    data = residuals.groupby(["model_name", "ground_truth_regime"], as_index=False).agg(
        mae=("absolute_residual", "mean"), observations=("absolute_residual", "size")
    )
    data.to_csv(figures / "figure_05_perception_mae.csv", index=False)
    bars = data.pivot(index="model_name", columns="ground_truth_regime", values="mae")
    bars = bars.reindex(columns=[regime for regime in ("LOW", "MEDIUM", "HIGH") if regime in bars])
    fig, ax = plt.subplots(figsize=(9, 5), layout="constrained")
    bars.plot.bar(ax=ax, rot=0, color=["#377a89", "#d69e57", "#cf5e52"][:len(bars.columns)])
    ax.set(xlabel="Perception model", ylabel="Mean absolute error (people)")
    ax.legend(title="Density regime")
    fig.savefig(figures / "figure_05_perception_mae.png", dpi=220)
    plt.close(fig)
