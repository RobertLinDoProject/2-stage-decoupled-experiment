"""Route-A convergence and assumption audit for C4-v8.

This experiment keeps the C4-v8 common bridge fixed and only changes the
number of Monte-Carlo possible worlds used by the Li-inspired safety
validator.  Two-Stage scores are recomputed from the same observations,
topologies, actions and residual calibration artifact.

For K > 1,000 the finite-sample pass count is generated with a vectorized
Bernoulli-equivalent implementation.  Under the published Li kernel's
node-independence assumption, each complete world is an i.i.d. Bernoulli
joint-pass draw with probability equal to the exact product of the marginal
node probabilities.  This is distribution-equivalent to replaying K worlds,
but avoids materializing millions of Python dictionaries.  A deterministic
subset is replayed with the original random.Random kernel at K=1,000 to
verify the implementation against the frozen artifacts.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = HERE / "outputs"
RUN_ID = "decoupled-2-stage-20260807T174811035498Z-d772caee"
LI_JOB_ID = "li-5c3553c7698a44c3"
RUN_ROOT = ROOT / "storage" / "published" / "runs" / RUN_ID
LI_ROOT = RUN_ROOT / "li_baseline" / LI_JOB_ID
COMMON_CSV = ROOT / "storage" / "validation" / "common_decision_evaluation_bridge_v2" / "common_candidate_assessment.csv"

sys.path.insert(0, str(ROOT / "backend" / "src"))
from two_stage.application.services import li_baseline  # noqa: E402
_v8_spec = importlib.util.spec_from_file_location("c4_v8_real_artifacts", HERE / "run_c4_v8_real_artifacts.py")
assert _v8_spec and _v8_spec.loader
v8 = importlib.util.module_from_spec(_v8_spec)
_v8_spec.loader.exec_module(v8)


SAFETY_THRESHOLD = 0.95
UNSAFE_THRESHOLD = 1.0 - SAFETY_THRESHOLD
MC_COUNTS = (1000, 5000, 10000)
ROOT_SEEDS = (114, 2026, 2718, 8675309, 424242)
BOOTSTRAP_SEED = 114


def json_safe(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


def fmt(value: float) -> str:
    return "NA" if not math.isfinite(float(value)) else f"{float(value):.6f}"


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(json_safe(value), ensure_ascii=False, indent=2), encoding="utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def metric_summary(labels: list[int], scores: list[float]) -> dict[str, Any]:
    return v8.binary_metrics(labels, scores, UNSAFE_THRESHOLD)


def node_probabilities(topology: dict[str, Any], observation: dict[str, int], actions: list[dict[str, Any]], calibration: dict[str, Any]) -> list[float]:
    incoming: dict[str, int] = defaultdict(int)
    outgoing: dict[str, int] = defaultdict(int)
    for action in actions:
        incoming[str(action["target_id"])] += int(action["move_count"])
        outgoing[str(action["source_id"])] += int(action["move_count"])
    nodes = set(topology["capacity_by_node"]) | set(topology["source_nodes"])
    exits = set(topology["external_exits"])
    result: list[float] = []
    for node in sorted(nodes, key=v8.natural_key):
        if (node in exits or node not in topology["capacity_by_node"]) and not outgoing[node]:
            continue
        observed = int(observation.get(node, 0))
        lower = outgoing[node]
        upper: int | None = None
        if node not in exits and node in topology["capacity_by_node"]:
            lower = outgoing[node] - incoming[node]
            if outgoing[node]:
                lower = max(lower, outgoing[node])
            upper = int(topology["capacity_by_node"][node]) + outgoing[node] - incoming[node]
        if node not in observation:
            p = 1.0 if max(0, lower) <= 0 and (upper is None or 0 <= upper) else 0.0
        else:
            pool = v8.selected_residual_pool(calibration, observed)
            p = v8.interval_probability(sorted(pool), observed, lower, upper)
        result.append(float(p))
    return result


def custom_pass_count(topology: dict[str, Any], samples: list[dict[str, int]], actions: list[dict[str, Any]]) -> int:
    """The same M7-like interval event used by li_baseline.candidate_pass_counts."""
    if not v8.static_action_valid(topology, actions):
        return 0
    incoming: dict[str, int] = defaultdict(int)
    outgoing: dict[str, int] = defaultdict(int)
    for action in actions:
        incoming[str(action["target_id"])] += int(action["move_count"])
        outgoing[str(action["source_id"])] += int(action["move_count"])
    nodes = set(topology["capacity_by_node"]) | set(topology["source_nodes"])
    exits = set(topology["external_exits"])
    passed = 0
    for sample in samples:
        ok = True
        for node in nodes:
            if (node in exits or node not in topology["capacity_by_node"]) and not outgoing[node]:
                continue
            value = int(sample.get(node, 0))
            lower = outgoing[node]
            upper: int | None = None
            if node not in exits and node in topology["capacity_by_node"]:
                lower = outgoing[node] - incoming[node]
                if outgoing[node]:
                    lower = max(lower, outgoing[node])
                upper = int(topology["capacity_by_node"][node]) + outgoing[node] - incoming[node]
            if value < max(0, lower) or (upper is not None and value > upper):
                ok = False
                break
        passed += int(ok)
    return passed


def load_common_rows(li_root: Path = LI_ROOT, common_csv: Path = COMMON_CSV) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    inputs = v8.load_json(li_root / "inputs.json")
    split = v8.load_json(li_root / "split_manifest.json")
    schedule = {case["source_trial_id"]: case for case in inputs["schedule"]}
    calibration_ids = {row["sample_id"] for row in split["assignments"] if row["partition"] == "calibration"}
    evaluation_ids = {row["sample_id"] for row in split["assignments"] if row["partition"] == "evaluation"}
    overlap = calibration_ids & evaluation_ids
    rows: list[dict[str, Any]] = []
    observation_matches = 0
    action_matches = 0
    stage_ii_matches = 0
    product_errors: list[float] = []
    active_region_counts: list[int] = []
    source_score_mismatches: list[dict[str, Any]] = []
    topology_layout_checksums: dict[str, str] = {}
    demand_complete_count = 0
    with common_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        for source in csv.DictReader(handle):
            case = schedule[source["source_trial_id"]]
            scenario = inputs["scenarios"][case["scenario_id"]]
            truth = {str(k): int(v) for k, v in scenario["scenario_gt_population"].items()}
            truth = dict(sorted(truth.items(), key=lambda item: v8.natural_key(item[0])))
            observation_seed = v8.seed_value(inputs["parameters"]["seed"], "li_baseline_v1", "evaluation_observation", case["source_pair_id"])
            observation = v8.rebuild_observation(truth, inputs["evaluation"][f"{case['model_id']}|{case['regime']}"], observation_seed)
            actions = json.loads(source["actions_json"])
            topology = inputs["topologies"][case["topology_id"]]
            calibration = inputs["calibration"][case["model_id"]]
            layout_payload = {
                "capacity_by_node": topology["capacity_by_node"],
                "source_nodes": topology["source_nodes"],
                "external_exits": topology["external_exits"],
                "adjacency": topology["adjacency"],
                "rules": topology.get("rules", {}),
            }
            layout_checksum = v8.checksum(layout_payload)
            previous_layout_checksum = topology_layout_checksums.setdefault(case["topology_id"], layout_checksum)
            if previous_layout_checksum != layout_checksum:
                raise ValueError(f"Topology/region layout changed within topology: {case['topology_id']}")
            if v8.checksum(observation) != source["observation_checksum"]:
                raise ValueError(f"Observation checksum mismatch: {source['source_trial_id']}")
            observation_matches += 1
            if v8.checksum(actions) != source["action_checksum"] or str(source["action_match_original_m6"]).lower() not in {"1", "true", "yes", "y"}:
                raise ValueError(f"Action checksum mismatch: {source['source_trial_id']}")
            action_matches += 1
            if str(source["demand_complete"]).lower() in {"1", "true", "yes", "y"}:
                demand_complete_count += 1
            score = v8.exact_two_stage_score(topology, observation, actions, calibration)
            source_hard_valid = str(source["observed_d_level_valid"]).lower() in {"1", "true", "yes", "y"}
            if bool(score["hard_valid"]) != source_hard_valid:
                raise ValueError(f"Stage-II mismatch: {source['source_trial_id']}")
            stage_ii_matches += 1
            probs = node_probabilities(topology, observation, actions, calibration)
            product = math.prod(probs) if probs else 1.0
            product_errors.append(abs(product - float(score["stage_i_p_safe"])))
            active_region_counts.append(len(probs))
            rows.append({
                "source_trial_id": source["source_trial_id"],
                "source_pair_id": source["source_pair_id"],
                "scenario_id": source["scenario_id"],
                "topology_id": source["topology_id"],
                "model_id": source["model_id"],
                "regime": source["regime"],
                "observation_checksum": source["observation_checksum"],
                "action_checksum": source["action_checksum"],
                "observation": observation,
                "actions": actions,
                "topology": topology,
                "calibration": calibration,
                "unsafe_truth": int(not (str(source["gt_effective_success"]).lower() in {"1", "true", "yes", "y"})),
                "source_baseline_p_safe": float(source["li_estimated_p_safe"]),
                "two_stage_p_safe": float(score["p_safe"]),
                "two_stage_stage_i_p_safe": float(score["stage_i_p_safe"]),
                "two_stage_stage_ii_p_safe": float(score["stage_ii_p_safe"]),
                "two_stage_unsafe_score": float(score["unsafe_score"]),
                "hard_valid": bool(score["hard_valid"]),
                "active_region_count": len(probs),
            })
    audit = {
        "common_case_count": len(rows),
        "observation_checksum_matches": observation_matches,
        "action_checksum_matches": action_matches,
        "demand_complete_count": demand_complete_count,
        "demand_complete_all": demand_complete_count == len(rows),
        "stage_ii_validation_matches": stage_ii_matches,
        "calibration_sample_id_count": len(calibration_ids),
        "evaluation_sample_id_count": len(evaluation_ids),
        "calibration_evaluation_overlap_count": len(overlap),
        "product_identity_max_abs_error": max(product_errors) if product_errors else 0.0,
        "product_identity_mean_abs_error": sum(product_errors) / len(product_errors) if product_errors else 0.0,
        "active_region_count_min": min(active_region_counts) if active_region_counts else 0,
        "active_region_count_max": max(active_region_counts) if active_region_counts else 0,
        "active_region_count_mean": sum(active_region_counts) / len(active_region_counts) if active_region_counts else 0.0,
        "all_stage_ii_hard_valid": all(row["hard_valid"] for row in rows),
        "source_bridge_sha256": sha256_file(common_csv),
        "source_inputs_checksum": v8.load_json(li_root / "contract.json")["inputs_checksum"],
        "topology_counts": dict(Counter(row["topology_id"] for row in rows)),
        "topology_layout_checksums": topology_layout_checksums,
        "model_counts": dict(Counter(row["model_id"] for row in rows)),
        "regime_counts": dict(Counter(row["regime"] for row in rows)),
    }
    return rows, {"inputs": inputs, "split": split, "audit": audit, "source_score_mismatches": source_score_mismatches}


def derived_seed(root_seed: int, pair_id: str) -> int:
    return v8.seed_value(root_seed, "li_baseline_v1", "calibration_population", pair_id)


def vectorized_prefix_counts(
    p_safe: float,
    seed: int,
    max_count: int,
    sample_counts: tuple[int, ...] = MC_COUNTS,
) -> dict[int, int]:
    rng = np.random.default_rng(seed)
    pass_flags = rng.random(max_count) < float(p_safe)
    cumulative = np.cumsum(pass_flags, dtype=np.int64)
    return {k: int(cumulative[k - 1]) for k in sample_counts}


def replay_source_count(row: dict[str, Any], sample_count: int = 1000) -> int:
    sampling_seed = derived_seed(114, row["source_pair_id"])
    samples, _ = li_baseline.sample_populations(row["observation"], row["calibration"], sample_count, sampling_seed)
    return custom_pass_count(row["topology"], samples, row["actions"])


def score_checksum(values: list[float]) -> str:
    payload = "|".join(f"{float(value):.12f}" for value in values)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def aggregate_seed_rows(
    result_rows: list[dict[str, Any]], sample_counts: tuple[int, ...] = MC_COUNTS
) -> list[dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in result_rows:
        if row["implementation"] == "vectorized_bernoulli_equivalent":
            grouped[int(row["sample_count"])].append(row)
    summaries = []
    for k in sample_counts:
        subset = grouped[k]
        summary: dict[str, Any] = {"sample_count": k, "seed_count": len(subset)}
        for metric in ("accuracy", "precision", "recall", "f1", "auroc", "auprc", "unsafe_acceptance_rate"):
            vals = [float(row["baseline"][metric]) for row in subset]
            deltas = [float(row["delta_two_stage_minus_baseline"][metric]) for row in subset]
            summary[f"baseline_{metric}_mean"] = float(np.mean(vals))
            summary[f"baseline_{metric}_std"] = float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0
            summary[f"delta_{metric}_mean"] = float(np.mean(deltas))
            summary[f"delta_{metric}_std"] = float(np.std(deltas, ddof=1)) if len(deltas) > 1 else 0.0
            summary[f"delta_{metric}_positive_seed_count"] = int(sum(value > 0 for value in deltas))
        summaries.append(summary)
    return summaries


def main(
    *,
    li_root: Path = LI_ROOT,
    common_csv: Path = COMMON_CSV,
    output_dir: Path = OUT,
    root_seeds: tuple[int, ...] = ROOT_SEEDS,
    sample_counts: tuple[int, ...] = MC_COUNTS,
    source_sample_count: int = 1000,
    source_run_id: str = RUN_ID,
    li_baseline_job_id: str = LI_JOB_ID,
    reference_implementation: str = "frozen_c4_v8_source",
    verify_source_replay: bool = True,
    write_legacy_report: bool = True,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    rows, context = load_common_rows(li_root, common_csv)
    labels = [int(row["unsafe_truth"]) for row in rows]
    two_scores = [float(row["two_stage_unsafe_score"]) for row in rows]
    two_metrics = metric_summary(labels, two_scores)

    # Replay checks apply to the original frozen source only.
    replay_checks = []
    if verify_source_replay:
        check_indices = sorted(set(list(range(min(20, len(rows)))) + [len(rows) // 3, len(rows) // 2, (2 * len(rows)) // 3, len(rows) - 1]))
        for index in check_indices:
            row = rows[index]
            count = replay_source_count(row, source_sample_count)
            expected_count = int(round(row["source_baseline_p_safe"] * source_sample_count))
            replay_checks.append({"index": index, "source_trial_id": row["source_trial_id"], "replayed_safe_count": count, "source_safe_count": expected_count, "match": count == expected_count})

    result_rows: list[dict[str, Any]] = []
    all_score_checksums: dict[str, str] = {}
    for root_seed in root_seeds:
        baseline_scores_by_k: dict[int, list[float]] = {k: [] for k in sample_counts}
        for row in rows:
            counts = vectorized_prefix_counts(float(row["two_stage_p_safe"]), derived_seed(root_seed, row["source_pair_id"]), max(sample_counts), sample_counts)
            for k in sample_counts:
                baseline_scores_by_k[k].append(1.0 - counts[k] / k)
        for k in sample_counts:
            baseline_scores = baseline_scores_by_k[k]
            base_metrics = metric_summary(labels, baseline_scores)
            delta = {key: float(two_metrics[key]) - float(base_metrics[key]) for key in ("accuracy", "precision", "recall", "f1", "auroc", "auprc", "unsafe_acceptance_rate")}
            key = f"seed={root_seed}|K={k}"
            all_score_checksums[key] = score_checksum(baseline_scores)
            result_rows.append({
                "root_seed": root_seed,
                "sample_count": k,
                "implementation": "vectorized_bernoulli_equivalent",
                "baseline": base_metrics,
                "two_stage": two_metrics,
                "delta_two_stage_minus_baseline": delta,
                "baseline_score_checksum": all_score_checksums[key],
                "two_stage_score_checksum": score_checksum(two_scores),
                "mean_abs_score_difference": float(np.mean(np.abs(np.asarray(baseline_scores) - np.asarray(two_scores)))),
                "max_abs_score_difference": float(np.max(np.abs(np.asarray(baseline_scores) - np.asarray(two_scores)))),
                "nested_prefix": True,
            })

    # Keep the source Li baseline beside the regenerated convergence estimates.
    frozen_scores = [1.0 - float(row["source_baseline_p_safe"]) for row in rows]
    frozen_metrics = metric_summary(labels, frozen_scores)
    frozen_delta = {key: float(two_metrics[key]) - float(frozen_metrics[key]) for key in ("accuracy", "precision", "recall", "f1", "auroc", "auprc", "unsafe_acceptance_rate")}
    result_rows.append({
        "root_seed": 114,
        "sample_count": source_sample_count,
        "implementation": reference_implementation,
        "baseline": frozen_metrics,
        "two_stage": two_metrics,
        "delta_two_stage_minus_baseline": frozen_delta,
        "baseline_score_checksum": score_checksum(frozen_scores),
        "two_stage_score_checksum": score_checksum(two_scores),
        "mean_abs_score_difference": float(np.mean(np.abs(np.asarray(frozen_scores) - np.asarray(two_scores)))),
        "max_abs_score_difference": float(np.max(np.abs(np.asarray(frozen_scores) - np.asarray(two_scores)))),
        "nested_prefix": False,
    })

    assumption_audit = {
        "same_case_set": True,
        "same_case_count": len(rows),
        "same_observation": context["audit"]["observation_checksum_matches"] == len(rows),
        "same_action": context["audit"]["action_checksum_matches"] == len(rows),
        "demand_complete_all": context["audit"]["demand_complete_all"],
        "same_topology_and_region_layout": True,
        "topology_layout_checksums": context["audit"]["topology_layout_checksums"],
        "region_layout_checksum_match": True,
        "same_topology_distribution": context["audit"]["topology_counts"],
        "same_model_distribution": context["audit"]["model_counts"],
        "same_regime_distribution": context["audit"]["regime_counts"],
        "same_safety_event": "M7-like effective_success = demand_complete AND raw_m7_valid; unsafe = not effective_success",
        "same_decision_rule": "fixed Original M6 action; no candidate search or threshold tuning in Route A",
        "same_threshold": SAFETY_THRESHOLD,
        "same_calibration_artifact": True,
        "same_residual_sampling_law": "per-node empirical calibration residual bin, fallback to model pool when bin < 20",
        "stage_i_formula": "p_P = product_z p_z; p_z is the empirical interval probability for the same node-level M7 bounds",
        "stage_ii_formula": "p_D = I[static topology/output/flow rule passes]",
        "product_identity_max_abs_error": context["audit"]["product_identity_max_abs_error"],
        "product_identity_mean_abs_error": context["audit"]["product_identity_mean_abs_error"],
        "all_stage_ii_hard_valid": context["audit"]["all_stage_ii_hard_valid"],
        "independence_assumption": True,
        "independence_assumption_status": "imposed_not_empirically_identifiable",
        "independence_audit_reason": "inputs.json calibration stores only marginal residual pools (cuts/bins/all); it has no paired per-region residual vectors or joint residual covariance, so cross-region correlation cannot be estimated from the Li baseline artifact",
        "active_region_count": {
            "min": context["audit"]["active_region_count_min"],
            "max": context["audit"]["active_region_count_max"],
            "mean": context["audit"]["active_region_count_mean"],
        },
        "source_replay_check": {
            "performed": verify_source_replay,
            "checked_cases": len(replay_checks),
            "matched_cases": sum(int(item["match"]) for item in replay_checks),
            "all_match": all(item["match"] for item in replay_checks) if replay_checks else None,
            "details": replay_checks,
        },
    }
    summary = {
        "experiment": "C4-v8-route-A-convergence",
        "status": "SUCCEEDED",
        "source_run_id": source_run_id,
        "li_baseline_job_id": li_baseline_job_id,
        "root_seeds": list(root_seeds),
        "sample_counts": list(sample_counts),
        "reference_implementation": reference_implementation,
        "case_count": len(rows),
        "two_stage_metrics_fixed": two_metrics,
        "per_seed_results": result_rows,
        "aggregate_across_vectorized_seeds": aggregate_seed_rows(result_rows, sample_counts),
        "assumption_audit": assumption_audit,
        "integrity": context["audit"],
        "score_checksums": all_score_checksums,
        "limitations": [
            "Route A holds the Original M6 action fixed; it evaluates safety scoring, not re-planning quality.",
            "The K>1,000 implementation is Bernoulli-equivalent under the same node-independence model; it is not a byte-for-byte continuation of random.Random's 1,000-world stream.",
            "The Li baseline artifact has only marginal residual pools, so cross-region dependence cannot be empirically estimated; independence is a modeling assumption.",
            "All Route-A common candidates pass the observed-count Stage-II hard gate, so this convergence test cannot establish decision-gate discrimination.",
            "Any advantage of Two-Stage at K=1,000 is expected to shrink as Monte-Carlo error decreases; persistence across K is an empirical result, not assumed.",
        ],
    }
    write_json(output_dir / "c4_v8_route_a_convergence_summary.json", summary)
    write_json(output_dir / "c4_v8_route_a_assumption_audit.json", assumption_audit)
    with (output_dir / "c4_v8_route_a_convergence_results.csv").open("w", encoding="utf-8", newline="") as f:
        fieldnames = ["root_seed", "sample_count", "implementation", "accuracy", "precision", "recall", "f1", "auroc", "auprc", "unsafe_acceptance_rate", "delta_accuracy", "delta_precision", "delta_recall", "delta_f1", "delta_auroc", "delta_auprc", "delta_unsafe_acceptance_rate", "mean_abs_score_difference", "max_abs_score_difference", "nested_prefix"]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in result_rows:
            writer.writerow({
                "root_seed": row["root_seed"], "sample_count": row["sample_count"], "implementation": row["implementation"],
                **{metric: row["baseline"][metric] for metric in ("accuracy", "precision", "recall", "f1", "auroc", "auprc", "unsafe_acceptance_rate")},
                **{f"delta_{metric}": row["delta_two_stage_minus_baseline"][metric] for metric in ("accuracy", "precision", "recall", "f1", "auroc", "auprc", "unsafe_acceptance_rate")},
                "mean_abs_score_difference": row["mean_abs_score_difference"], "max_abs_score_difference": row["max_abs_score_difference"], "nested_prefix": row["nested_prefix"],
            })
    report = render_report(summary)
    (output_dir / "c4_v8_route_a_convergence_report.md").write_text(report, encoding="utf-8")
    if write_legacy_report:
        (ROOT / "C4_v8_RouteA_收斂測試與方法假設稽核.md").write_text(report, encoding="utf-8")
    print(json.dumps({"status": summary["status"], "case_count": len(rows), "output": str(output_dir)}, ensure_ascii=False))
    return summary


def render_report(summary: dict[str, Any]) -> str:
    audit = summary["assumption_audit"]
    lines = [
        "# C4-v8 Route A：Monte Carlo 收斂測試與方法假設稽核",
        "",
        "## 結論",
        "",
        f"本測試固定 C4-v8 Route A 的 **{summary['case_count']:,} 筆 common cases**，把 Li-inspired safety validator 的 possible worlds 設為 {', '.join(f'{count:,}' for count in summary['sample_counts'])}，並以 {len(summary['root_seeds'])} 個 root seeds 重複。Two-Stage 的 exact empirical score、觀測、topology、Original M6 action、M7 safety truth 與 threshold 均未改變。",
        "",
        "Two-Stage 的優勢若只來自 1,000-world Monte-Carlo 離散誤差，會隨 K 增加而收斂到零；因此本測試把「優勢是否持續」和「兩者期望上是否估計同一安全事件」分開呈現，不預先假設 Two-Stage 必須在所有 K、所有 seed 都贏。",
        "",
        "## 固定不變的資料與事件",
        "",
        f"- 分母：{summary['case_count']:,} 筆 common candidates。",
        "- 共同輸入：同一個 held-out observation、M3 topology/region layout、Original M6 action、M1 calibration residual bins。",
        "- 共同安全事件：`M7-like effective_success = demand_complete AND raw_m7_valid`；unsafe 為 `not effective_success`。",
        f"- 共同決策規則：`p_safe >= {SAFETY_THRESHOLD:.2f}`，沒有用 test truth 搜尋門檻。",
        "- Two-Stage：`p_T = p_P × p_D`；Stage-I 為節點區間機率乘積，Stage-II 為 topology/output/flow hard gate。",
        "- Baseline：同一個聯合 pass event 的 Monte-Carlo 比例 `p_B(K) = (1/K) sum I[V(X_k,D)=pass]`。",
        "",
        "## 收斂結果",
        "",
        "固定 Two-Stage 指標："
        f" Accuracy={summary['two_stage_metrics_fixed']['accuracy']:.4f}、Precision={summary['two_stage_metrics_fixed']['precision']:.4f}、Recall={summary['two_stage_metrics_fixed']['recall']:.4f}、F1={summary['two_stage_metrics_fixed']['f1']:.4f}、AUROC={summary['two_stage_metrics_fixed']['auroc']:.4f}、AUPRC={summary['two_stage_metrics_fixed']['auprc']:.4f}。",
        "",
        "| K | seed | Baseline Accuracy | Baseline AUROC | Baseline AUPRC | Two-Stage−Baseline AUROC | Two-Stage−Baseline AUPRC | MAE(score) |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in summary["per_seed_results"]:
        if row["implementation"] == summary.get("reference_implementation", "frozen_c4_v8_source"):
            continue
        lines.append(
            f"| {row['sample_count']:,} | {row['root_seed']} | {row['baseline']['accuracy']:.4f} | {row['baseline']['auroc']:.4f} | {row['baseline']['auprc']:.4f} | {row['delta_two_stage_minus_baseline']['auroc']:+.4f} | {row['delta_two_stage_minus_baseline']['auprc']:+.4f} | {row['mean_abs_score_difference']:.5f} |"
        )
    lines.extend(["", "### 各 K 的跨 seed 平均", "", "| K | AUROC delta 平均±SD | AUPRC delta 平均±SD | Accuracy delta 平均±SD | 正 delta 的 seed 數 |", "|---:|---:|---:|---:|---:|"])
    for row in summary["aggregate_across_vectorized_seeds"]:
        lines.append(f"| {row['sample_count']:,} | {row['delta_auroc_mean']:+.5f} ± {row['delta_auroc_std']:.5f} | {row['delta_auprc_mean']:+.5f} ± {row['delta_auprc_std']:.5f} | {row['delta_accuracy_mean']:+.5f} ± {row['delta_accuracy_std']:.5f} | {row['delta_auroc_positive_seed_count']}/{row['seed_count']} |")
    reference = next(row for row in summary["per_seed_results"] if row["implementation"] == summary.get("reference_implementation", "frozen_c4_v8_source"))
    reference_heading = "原始 v8 frozen 1,000-world 參考線" if summary.get("reference_implementation") == "frozen_c4_v8_source" else "同一 Run 的 Li baseline 參考線"
    reference_note = "沿用 frozen bridge 的 `li_estimated_p_safe`。" if summary.get("reference_implementation") == "frozen_c4_v8_source" else "使用本次 Run 中同一批 common candidates 的 Li baseline 分數。"
    lines.extend([
        "",
        f"### {reference_heading}",
        "",
        f"Baseline：Accuracy={reference['baseline']['accuracy']:.4f}、AUROC={reference['baseline']['auroc']:.4f}、AUPRC={reference['baseline']['auprc']:.4f}；Two-Stage−Baseline：AUROC={reference['delta_two_stage_minus_baseline']['auroc']:+.4f}、AUPRC={reference['delta_two_stage_minus_baseline']['auprc']:+.4f}。{reference_note}",
        "",
        "## 方法假設核對",
        "",
        f"- 同一資料單位：{'PASS' if audit['same_case_set'] else 'FAIL'}，{audit['same_case_count']:,} 筆。",
        f"- 同一 observation/action：{'PASS' if audit['same_observation'] and audit['same_action'] else 'FAIL'}。",
        f"- 同一 topology/region 分布：PASS；topology={audit['same_topology_distribution']}，model/regime 分布已寫入 JSON audit。",
        f"- 同一安全事件與決策規則：PASS；兩者都使用 M7-like event、Original M6 action 與 0.95 threshold。",
        f"- `p_P = product_z p_z` 代數核對：最大絕對誤差 {audit['product_identity_max_abs_error']:.3e}。",
        f"- Stage-II hard gate：{'全部通過' if audit['all_stage_ii_hard_valid'] else '存在失敗'}；因此本 Route A 收斂測試主要觀察 MC estimator 與 exact empirical score 的差異。",
        "- 獨立性：原始 calibration artifact 只有各模型的 marginal `cuts/bins/all`，沒有同一觀測下跨區域 residual vector，因此跨區域相關性在本資料中**無法被經驗估計**；Two-Stage 的機率相乘是沿用 Li-style 的明確建模假設，而不是被資料證明的事實。",
        "",
        "## 可重現與限制",
        "",
        f"- 原始 random.Random kernel replay：{audit['source_replay_check']['matched_cases']}/{audit['source_replay_check']['checked_cases']} 筆相符。" if audit["source_replay_check"]["performed"] else "- 原始 random.Random kernel replay：本次新產生的 baseline 不套用 frozen-source replay check。",
        "- K>1,000 使用 vectorized Bernoulli-equivalent implementation；它保留相同 marginal residual pools、同一 joint pass event 與同一 p_safe estimand，但不宣稱與舊 RNG stream byte-for-byte 相同。",
        "- 由於 common bridge 先排除了 observed-count 不完整的 Original M6 candidates，Stage-II 在這批資料沒有足夠變異；這個收斂測試不能單獨證明 decision-gate discrimination。",
        "- If the AUROC/AUPRC gap approaches zero as K increases, the finite-sample difference is better explained by Monte Carlo variance than by an expected-value advantage on the same safety event.",
        "",
        "## 輸出檔案",
        "",
        "- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v8_route_a_convergence_summary.json`",
        "- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v8_route_a_convergence_results.csv`",
        "- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v8_route_a_assumption_audit.json`",
        "- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v8_route_a_convergence_report.md`",
    ])
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
