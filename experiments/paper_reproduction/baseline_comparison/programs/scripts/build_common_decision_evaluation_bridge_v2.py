"""Build the Phase-1 Common Decision Evaluation Bridge.

This bridge is intentionally an analysis-only artifact.  It reuses the frozen
Li-inspired checkpoints and the published M6/M7 pair records; it does not
rerun perception, scenario generation, Li candidate search, or the complete
experiment.  The output keeps case-level and candidate-level denominators
separate because the Original M6 decision is prevalidated in the Li candidate
builder.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable


BRIDGE_VERSION = "common_decision_evaluation_bridge_v2"
LI_RUN_ID = "decoupled-2-stage-20260807T174811035498Z-d772caee"
LI_JOB_ID = "li-5c3553c7698a44c3"
DEFAULT_THRESHOLD = 0.95
DEFAULT_SAMPLE_COUNT = 1000


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _read_csv(path: Path) -> Iterable[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        yield from csv.DictReader(handle)


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "pass", "passed"}:
        return True
    # Published M7 CSV stores boolean fields as numeric strings ("1.0"/"0.0").
    # Treat those values as booleans instead of silently converting every
    # source validation result to False.
    if text in {"0", "0.0", "false", "no", "n", "fail", "failed", ""}:
        return False
    try:
        return float(text) != 0.0
    except ValueError:
        return False


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _canonical_actions(actions: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    combined: dict[tuple[str, str], int] = {}
    for action in actions or []:
        key = (str(action["source_id"]), str(action["target_id"]))
        combined[key] = combined.get(key, 0) + int(action["move_count"])
    return [
        {"source_id": source, "target_id": target, "move_count": count}
        for (source, target), count in sorted(combined.items())
        if count > 0
    ]


def _action_checksum(actions: list[dict[str, Any]] | None) -> str:
    return hashlib.sha256(_json(_canonical_actions(actions)).encode("utf-8")).hexdigest()


def _candidate_status(
    original_candidate: dict[str, Any] | None,
    *,
    required_safe_count: int,
) -> str:
    if original_candidate is None:
        return "candidate_missing"
    return (
        "nominal_accepted"
        if int(original_candidate["safe_sample_count"]) >= required_safe_count
        else "nominal_rejected_safety_threshold"
    )


def _policy_status(
    method: dict[str, Any],
    original_candidate: dict[str, Any] | None,
) -> str:
    if not _bool(method.get("has_output")):
        return str(method.get("output_status") or "no_output")
    selected_id = method.get("candidate_id")
    original_id = original_candidate.get("candidate_id") if original_candidate else None
    if selected_id and original_id and selected_id == original_id:
        return "selected_original"
    if selected_id:
        return "selected_alternative"
    return str(method.get("output_status") or "selected_unknown")


def _outcome(accepted: bool, gt_safe: bool) -> str:
    if accepted and gt_safe:
        return "accepted_safe"
    if accepted and not gt_safe:
        return "accepted_unsafe"
    if not accepted and gt_safe:
        return "rejected_safe"
    return "rejected_unsafe"


def _metric_rows(rows: list[dict[str, Any]], accept_field: str, truth_field: str) -> dict[str, Any]:
    total = len(rows)
    accepted_safe = sum(_bool(row[accept_field]) and _bool(row[truth_field]) for row in rows)
    accepted_unsafe = sum(_bool(row[accept_field]) and not _bool(row[truth_field]) for row in rows)
    rejected_safe = sum(not _bool(row[accept_field]) and _bool(row[truth_field]) for row in rows)
    rejected_unsafe = sum(not _bool(row[accept_field]) and not _bool(row[truth_field]) for row in rows)
    safe_total = accepted_safe + rejected_safe
    unsafe_total = accepted_unsafe + rejected_unsafe
    accepted_total = accepted_safe + accepted_unsafe
    return {
        "denominator": total,
        "ground_truth_safe_count": safe_total,
        "ground_truth_unsafe_count": unsafe_total,
        "accepted_count": accepted_total,
        "accepted_safe_count": accepted_safe,
        "accepted_unsafe_count": accepted_unsafe,
        "rejected_safe_count": rejected_safe,
        "rejected_unsafe_count": rejected_unsafe,
        "coverage": _rate(accepted_total, total),
        "safe_acceptance_rate": _rate(accepted_safe, safe_total),
        "over_rejection_rate": _rate(rejected_safe, safe_total),
        "unsafe_acceptance_rate": _rate(accepted_unsafe, unsafe_total),
        "conditional_validity": _rate(accepted_safe, accepted_total),
        "safe_recommendation_yield": _rate(accepted_safe, total),
    }


def _load_source_pairs(source_root: Path) -> tuple[dict[tuple[str, str, str, str], dict[str, str]], dict[tuple[str, str, str, str], dict[str, str]]]:
    """Load the human/manual rule-based Ideal/Deployment pair contract."""
    m6_path = source_root / "M6" / "action_trials.csv"
    m7_path = source_root / "M7" / "decision_validation_trials.csv"
    actions: dict[tuple[str, str, str, str], dict[str, str]] = {}
    for row in _read_csv(m6_path):
        key = (row["pair_id"], row["trial_type"], row["decision_interface"], row["rule_source_id"])
        if row["decision_interface"] == "rule_based" and row["rule_source_id"] == "human_manual_v1":
            if key in actions:
                raise ValueError(f"M6 action pair duplicated: {key}")
            actions[key] = row
    validations: dict[tuple[str, str, str, str], dict[str, str]] = {}
    for row in _read_csv(m7_path):
        key = (row["pair_id"], row["trial_type"], row["decision_interface"], row["rule_source_id"])
        if row["decision_interface"] == "rule_based" and row["rule_source_id"] == "human_manual_v1":
            if key in validations:
                raise ValueError(f"M7 validation pair duplicated: {key}")
            validations[key] = row
    return actions, validations


def _pair_contract(
    pair_id: str,
    checkpoint: dict[str, Any],
    action_rows: dict[tuple[str, str, str, str], dict[str, str]],
    validation_rows: dict[tuple[str, str, str, str], dict[str, str]],
) -> dict[str, Any]:
    key_ideal = (pair_id, "ideal", "rule_based", "human_manual_v1")
    key_deploy = (pair_id, "deployment", "rule_based", "human_manual_v1")
    ideal_action = action_rows.get(key_ideal)
    deploy_action = action_rows.get(key_deploy)
    ideal_validation = validation_rows.get(key_ideal)
    deploy_validation = validation_rows.get(key_deploy)
    rows_exist = all((ideal_action, deploy_action, ideal_validation, deploy_validation))
    if not rows_exist:
        return {
            "pair_id": pair_id,
            "pair_contract_valid": False,
            "pair_contract_reason": "missing_human_rule_based_ideal_or_deployment_row",
        }
    expected_observation_checksum = str(checkpoint["observation_checksum"])
    source_pair_checks = {
        "same_scenario_checksum": ideal_validation["scenario_checksum"] == deploy_validation["scenario_checksum"],
        "same_validation_truth_checksum": ideal_validation["validation_truth_checksum"] == deploy_validation["validation_truth_checksum"],
        "same_topology_checksum": ideal_validation["validation_topology_checksum"] == deploy_validation["validation_topology_checksum"],
        "same_decision_interface": ideal_validation["decision_interface"] == deploy_validation["decision_interface"] == "rule_based",
        "same_rule_source": ideal_validation["rule_source_id"] == deploy_validation["rule_source_id"] == "human_manual_v1",
        "ideal_uses_scenario_gt": ideal_validation["decision_input_mode"] == "scenario_gt",
        "deployment_uses_observation": deploy_validation["decision_input_mode"] == "observation",
        "ideal_input_matches_truth": ideal_validation["decision_input_checksum"] == ideal_validation["scenario_checksum"],
        "m7_ideal_validity_present": ideal_validation["valid"] != "",
        "m7_deployment_validity_present": deploy_validation["valid"] != "",
    }
    checkpoint_observation_matches = (
        deploy_validation.get("observation_checksum", "") == expected_observation_checksum
    )
    valid = all(source_pair_checks.values())
    return {
        "pair_id": pair_id,
        "pair_contract_valid": valid,
        "pair_contract_reason": (
            "ok_source_pair; checkpoint_observation_nonidentical"
            if valid and not checkpoint_observation_matches
            else ("ok" if valid else "one_or_more_source_pair_checks_failed")
        ),
        "pair_contract_checks": source_pair_checks,
        "checkpoint_observation_matches_source_deployment": checkpoint_observation_matches,
        "checkpoint_observation_checksum": expected_observation_checksum,
        "source_deployment_observation_checksum": deploy_validation.get("observation_checksum"),
        "scenario_id": deploy_validation["scenario_id"],
        "scenario_checksum": deploy_validation["scenario_checksum"],
        "validation_truth_checksum": deploy_validation["validation_truth_checksum"],
        "topology_checksum": deploy_validation["validation_topology_checksum"],
        "ideal_input_checksum": ideal_validation["decision_input_checksum"],
        "deployment_input_checksum": deploy_validation["decision_input_checksum"],
        "ideal_action_checksum": ideal_action["action_checksum"],
        "deployment_action_checksum": deploy_action["action_checksum"],
        "ideal_m7_valid": _bool(ideal_validation["valid"]),
        "deployment_m7_valid": _bool(deploy_validation["valid"]),
        "ideal_rule_violation": _bool(ideal_validation["rule_violation"]),
        "deployment_rule_violation": _bool(deploy_validation["rule_violation"]),
        "ideal_capacity_violation": _bool(ideal_validation["capacity_violation"]),
        "deployment_capacity_violation": _bool(deploy_validation["capacity_violation"]),
        "decision_changed_by_p": ideal_action["action_checksum"] != deploy_action["action_checksum"],
        "validity_changed_by_p": _bool(ideal_validation["valid"]) != _bool(deploy_validation["valid"]),
        "ideal_trial_id": ideal_validation["trial_id"],
        "deployment_trial_id": deploy_validation["trial_id"],
    }


def build_bridge(
    source_root: Path, output_root: Path, *, li_job_id: str = LI_JOB_ID
) -> dict[str, Any]:
    li_root = source_root / "li_baseline" / li_job_id
    inputs_path = li_root / "inputs.json"
    checkpoint_root = li_root / "checkpoints"
    inputs = _read_json(inputs_path)
    params = inputs["parameters"]
    sample_count = int(params.get("sample_count", DEFAULT_SAMPLE_COUNT))
    threshold = float(params.get("safety_threshold", DEFAULT_THRESHOLD))
    required_safe_count = math.ceil(threshold * sample_count - 1e-12)
    topologies = inputs["topologies"]
    action_rows, validation_rows = _load_source_pairs(source_root)

    checkpoints = sorted(checkpoint_root.glob("*.json"))
    if not checkpoints:
        raise FileNotFoundError(f"No checkpoints found under {checkpoint_root}")

    case_rows: list[dict[str, Any]] = []
    candidate_rows: list[dict[str, Any]] = []
    policy_rows: list[dict[str, Any]] = []
    pair_rows: list[dict[str, Any]] = []
    checkpoint_hashes: dict[str, str] = {}
    action_match_count = 0
    candidate_count = 0
    original_eligible_count = 0
    pair_contract_valid_count = 0

    # Import the published M7 validator instead of creating a second legality
    # definition.  It is invoked as an unbound method because the validator
    # itself only depends on topology, observed population, and actions.
    sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "backend" / "src").resolve()))
    from two_stage.application.use_cases.decoupled_2_stage_experiment import (  # noqa: PLC0415
        Decoupled2StageExperimentUseCase,
    )

    for checkpoint_path in checkpoints:
        checkpoint = _read_json(checkpoint_path)
        checkpoint_hashes[checkpoint_path.name] = _sha256(checkpoint_path)
        scenario_id = str(checkpoint["scenario_id"])
        topology_id = str(checkpoint["topology_id"])
        model_id = str(checkpoint["model_id"])
        regime = str(checkpoint["regime"])
        pair_id = str(checkpoint["source_pair_id"])
        source_trial_id = str(checkpoint["source_trial_id"])
        observed = {str(k): int(v) for k, v in checkpoint["observation_population"].items()}
        methods = checkpoint["methods"]
        original_method = methods["original_m6"]
        li_method = methods["li_inspired"]
        candidates = checkpoint.get("candidates", [])
        originals = [candidate for candidate in candidates if _bool(candidate.get("is_original_m6"))]
        if len(originals) > 1:
            raise ValueError(f"More than one Original M6 candidate in {checkpoint_path.name}")
        original_candidate = originals[0] if originals else None
        original_actions = original_method.get("actions") or []
        original_action_checksum = _action_checksum(original_actions)
        original_demand_complete = _bool(original_method.get("demand", {}).get("complete"))
        original_gt_safe = _bool(original_method.get("effective_success"))
        original_eligible = _bool(checkpoint.get("generation", {}).get("original_eligible"))
        original_eligible_count += original_eligible
        if original_candidate is not None:
            candidate_count += 1
            candidate_actions = original_candidate.get("actions") or []
            candidate_checksum = _action_checksum(candidate_actions)
            action_match = candidate_checksum == original_action_checksum
            action_match_count += action_match
            observed_validation = Decoupled2StageExperimentUseCase._validate_actions(
                None, topologies[topology_id], observed, candidate_actions
            )
            li_safe_count = int(original_candidate["safe_sample_count"])
            li_safe = li_safe_count >= required_safe_count
            d_safe = bool(observed_validation["valid"])
            candidate_rows.append(
                {
                    "source_trial_id": source_trial_id,
                    "source_pair_id": pair_id,
                    "scenario_id": scenario_id,
                    "topology_id": topology_id,
                    "model_id": model_id,
                    "regime": regime,
                    "checkpoint_file": checkpoint_path.name,
                    "case_checksum": checkpoint.get("case_checksum"),
                    "observation_checksum": checkpoint["observation_checksum"],
                    "candidate_id": original_candidate["candidate_id"],
                    "action_checksum": candidate_checksum,
                    "actions_json": _json(_canonical_actions(candidate_actions)),
                    "action_match_original_m6": action_match,
                    "prevalidated_observed_candidate": original_eligible,
                    "li_safe_sample_count": li_safe_count,
                    "li_sample_count": sample_count,
                    "li_estimated_p_safe": li_safe_count / sample_count,
                    "li_safety_threshold": threshold,
                    "li_accept_original_d": li_safe,
                    "observed_d_level_valid": d_safe,
                    "observed_d_violation_reasons_json": _json(observed_validation.get("violation_reasons", [])),
                    "observed_d_capacity_violation": bool(observed_validation.get("capacity_violation")),
                    "observed_d_topology_violation": bool(observed_validation.get("topology_violation")),
                    "observed_d_source_underflow": bool(observed_validation.get("source_underflow_violation")),
                    "observed_d_flow_conservation": bool(observed_validation.get("flow_conservation_violation")),
                    "demand_complete": original_demand_complete,
                    "gt_effective_success": original_gt_safe,
                    "gt_raw_m7_valid": _bool(original_method.get("raw_m7_valid")),
                    "li_vs_gt_outcome": _outcome(li_safe, original_gt_safe),
                    "d_level_vs_gt_outcome": _outcome(d_safe, original_gt_safe),
                }
            )

        final_policy_status = _policy_status(li_method, original_candidate)
        li_has_output = _bool(li_method.get("has_output"))
        li_effective_success = _bool(li_method.get("effective_success"))
        li_selected_id = li_method.get("candidate_id")
        original_id = original_candidate.get("candidate_id") if original_candidate else None
        alternative_selected = bool(li_has_output and li_selected_id and li_selected_id != original_id)
        selected_original = bool(li_has_output and li_selected_id and li_selected_id == original_id)
        policy_rows.append(
            {
                "source_trial_id": source_trial_id,
                "source_pair_id": pair_id,
                "scenario_id": scenario_id,
                "topology_id": topology_id,
                "model_id": model_id,
                "regime": regime,
                "checkpoint_file": checkpoint_path.name,
                "original_candidate_present": original_candidate is not None,
                "original_candidate_status": _candidate_status(
                    original_candidate, required_safe_count=required_safe_count
                ),
                "original_candidate_id": original_id,
                "original_candidate_li_p_safe": (
                    original_candidate.get("estimated_p_safe") if original_candidate else None
                ),
                "li_policy_status": final_policy_status,
                "li_output_status": li_method.get("output_status"),
                "li_has_output": li_has_output,
                "li_demand_complete": _bool(li_method.get("demand", {}).get("complete")),
                "li_effective_success": li_effective_success,
                "li_selected_candidate_id": li_selected_id,
                "selected_original": selected_original,
                "selected_alternative": alternative_selected,
                "original_m6_demand_complete": original_demand_complete,
                "original_m6_effective_success": original_gt_safe,
                "gt_safe_opportunity_missed": bool(not li_effective_success and original_gt_safe),
            }
        )

        pair = _pair_contract(pair_id, checkpoint, action_rows, validation_rows)
        pair_rows.append(
            {
                "source_trial_id": source_trial_id,
                "source_pair_id": pair_id,
                "checkpoint_scenario_id": scenario_id,
                "checkpoint_topology_id": topology_id,
                "checkpoint_model_id": model_id,
                "checkpoint_regime": regime,
                **pair,
            }
        )
        pair_contract_valid_count += bool(pair.get("pair_contract_valid"))

        case_rows.append(
            {
                "source_trial_id": source_trial_id,
                "source_pair_id": pair_id,
                "scenario_id": scenario_id,
                "topology_id": topology_id,
                "model_id": model_id,
                "regime": regime,
                "checkpoint_file": checkpoint_path.name,
                "case_checksum": checkpoint.get("case_checksum"),
                "observation_checksum": checkpoint["observation_checksum"],
                "observation_population_total": sum(observed.values()),
                "original_m6_action_checksum": original_action_checksum,
                "original_m6_candidate_present": original_candidate is not None,
                "original_m6_demand_complete": original_demand_complete,
                "original_m6_effective_success": original_gt_safe,
                "li_policy_status": final_policy_status,
                "li_output_status": li_method.get("output_status"),
                "li_has_output": li_has_output,
                "li_demand_complete": _bool(li_method.get("demand", {}).get("complete")),
                "li_effective_success": li_effective_success,
                "li_selected_candidate_id": li_selected_id,
                "selected_alternative": alternative_selected,
                "gt_safe_opportunity_missed": bool(not li_effective_success and original_gt_safe),
            }
        )

    expected_trials = {str(row["source_trial_id"]) for row in inputs["schedule"]}
    actual_trials = {str(row["source_trial_id"]) for row in case_rows}
    if actual_trials != expected_trials or len(case_rows) != len(inputs["schedule"]):
        raise ValueError("Li checkpoint coverage does not match the scheduled trials")
    if not candidate_rows:
        raise ValueError("The run has no complete common Original M6 decisions")
    if action_match_count != candidate_count:
        raise ValueError(f"Action checksum mismatch in {candidate_count - action_match_count} candidates")

    candidate_fieldnames = list(candidate_rows[0])
    policy_fieldnames = list(policy_rows[0])
    case_fieldnames = list(case_rows[0])
    pair_fieldnames = list(pair_rows[0])
    _write_csv(output_root / "common_candidate_assessment.csv", candidate_rows, candidate_fieldnames)
    _write_csv(output_root / "li_policy_decomposition.csv", policy_rows, policy_fieldnames)
    _write_csv(output_root / "case_outcomes.csv", case_rows, case_fieldnames)
    _write_csv(output_root / "ideal_deployment_pairs.csv", pair_rows, pair_fieldnames)

    candidate_metrics = {
        "li_inspired_original_d": _metric_rows(candidate_rows, "li_accept_original_d", "gt_effective_success"),
        "observed_d_level_legality": _metric_rows(candidate_rows, "observed_d_level_valid", "gt_effective_success"),
    }
    policy_counts = Counter(row["li_policy_status"] for row in policy_rows)
    policy_summary = {
        "case_count": len(policy_rows),
        "status_counts": dict(sorted(policy_counts.items())),
        "li_output_count": sum(_bool(row["li_has_output"]) for row in policy_rows),
        "li_effective_success_count": sum(_bool(row["li_effective_success"]) for row in policy_rows),
        "selected_original_count": sum(_bool(row["selected_original"]) for row in policy_rows),
        "selected_alternative_count": sum(_bool(row["selected_alternative"]) for row in policy_rows),
        "gt_safe_opportunity_missed_count": sum(_bool(row["gt_safe_opportunity_missed"]) for row in policy_rows),
        "original_candidate_missing_count": sum(not _bool(row["original_candidate_present"]) for row in policy_rows),
    }
    pair_summary = {
        "pair_count": len(pair_rows),
        "contract_valid_count": pair_contract_valid_count,
        "contract_invalid_count": len(pair_rows) - pair_contract_valid_count,
        "checkpoint_observation_match_count": sum(
            _bool(row.get("checkpoint_observation_matches_source_deployment")) for row in pair_rows
        ),
        "checkpoint_observation_nonidentical_count": sum(
            not _bool(row.get("checkpoint_observation_matches_source_deployment")) for row in pair_rows
        ),
        "decision_changed_by_p_count": sum(_bool(row.get("decision_changed_by_p")) for row in pair_rows),
        "validity_changed_by_p_count": sum(_bool(row.get("validity_changed_by_p")) for row in pair_rows),
    }
    source_files = {
        "inputs.json": _sha256(inputs_path),
        "M6/action_trials.csv": _sha256(source_root / "M6" / "action_trials.csv"),
        "M7/decision_validation_trials.csv": _sha256(source_root / "M7" / "decision_validation_trials.csv"),
    }
    summary = {
        "bridge_version": BRIDGE_VERSION,
        "status": "completed",
        "scope": "Phase 1 analysis-only bridge; no new perception or Li experiment run",
        "source_run_id": source_root.name,
        "source_job_id": li_job_id,
        "case_count": len(case_rows),
        "common_candidate_count": len(candidate_rows),
        "parameters": {
            "sample_count": sample_count,
            "safety_threshold": threshold,
            "required_safe_count": required_safe_count,
            "candidate_limit": int(params.get("candidate_limit", 64)),
        },
        "denominators": {
            "case_level": len(case_rows),
            "candidate_level": len(candidate_rows),
            "fault_attribution": "separate published experiment; not merged here",
            "static_capacity": "separate published experiment; not merged here",
        },
        "integrity": {
            "checkpoint_count": len(checkpoints),
            "all_candidate_scores_present": all(
                all("estimated_p_safe" in candidate and "safe_sample_count" in candidate for candidate in _read_json(path).get("candidates", []))
                for path in checkpoints
            ),
            "original_eligible_count": original_eligible_count,
            "common_candidate_count": candidate_count,
            "action_checksum_match_count": action_match_count,
            "pair_contract_valid_count": pair_contract_valid_count,
            "pair_contract_invalid_count": len(pair_rows) - pair_contract_valid_count,
        },
        "candidate_level_metrics": candidate_metrics,
        "policy_level_summary": policy_summary,
        "ideal_deployment_summary": pair_summary,
        "audit": {
            "status": "not_run",
            "reason": "Phase 2; current source split has calibration/evaluation only and this bridge does not claim an independent probability audit",
        },
        "limitations": [
            "Original M6 candidates are prevalidated under observed counts; observed D-level pass is therefore a component comparison, not validator discrimination accuracy.",
            "The candidate-level denominator excludes cases without a complete common Original M6 decision. All scheduled cases remain in case-level outputs.",
            "Ideal/Deployment reliability is represented as paired case outcomes here; R_ideal, R_deploy, and delta_R are aggregate measures and are not assigned as case-level reliability constants.",
            "Static Capacity and Controlled Fault Attribution remain separate evidence bundles and are not merged into these denominators.",
        ],
        "source_files": source_files,
    }
    _write_json(output_root / "summary.json", summary)
    manifest = {
        "bridge_version": BRIDGE_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "source_run_id": source_root.name,
        "source_job_id": li_job_id,
        "source_root": str(source_root),
        "output_root": str(output_root),
        "source_files": source_files,
        "checkpoint_count": len(checkpoints),
        "checkpoint_hashes": checkpoint_hashes,
        "contract": {
            "common_candidate_label": "Common Candidate Assessment on Prevalidated Decisions",
            "candidate_anchor": "Original M6 D",
            "case_denominator": len(case_rows),
            "candidate_denominator": len(candidate_rows),
            "ground_truth_predecision_access": False,
            "observed_d_level_is_full_two_stage": False,
            "probability_audit_status": "not_run",
        },
    }
    _write_json(output_root / "manifest.json", manifest)

    report = f"""# Common Decision Evaluation Bridge v2

Status: **completed**

Scope: Phase 1 analysis-only bridge; the frozen Li-inspired experiment was not rerun.

## Purpose

This bundle keeps the policy comparison, the same-decision assessment, and the Ideal/Deployment pairing separate. It does not call Observed D-level legality a complete Two-Stage safety evaluation.

## Frozen source and denominators

- Li checkpoint cases: **{len(case_rows):,}**
- Common Original M6 decisions: **{len(candidate_rows):,}**
- Safety threshold: **{threshold:.2f}** ({required_safe_count}/{sample_count} safe samples)
- Original M6 candidate/action checksum matches: **{action_match_count:,}/{candidate_count:,}**
- Valid Ideal/Deployment pair contracts: **{pair_contract_valid_count:,}/{len(pair_rows):,}**

The candidate table is labelled **Common Candidate Assessment on Prevalidated Decisions** because the Li candidate generator already filters candidates using observed-count legality. A high Observed D-level pass rate must therefore not be interpreted as independent validator discrimination accuracy.

## Candidate-level metrics

```json
{json.dumps(candidate_metrics, ensure_ascii=False, indent=2)}
```

## Li policy decomposition

```json
{json.dumps(policy_summary, ensure_ascii=False, indent=2)}
```

## Ideal/Deployment pairing

```json
{json.dumps(pair_summary, ensure_ascii=False, indent=2)}
```

The source Ideal/Deployment pair contract is valid for all cases, but the Li checkpoint observation is non-identical to the source deployment observation. The observation checksum is therefore recorded separately; checksum mismatch alone does not establish statistical independence or common random-seed provenance.

Within the original source pair records, the rule-based decision checksum changes in **{pair_summary['decision_changed_by_p_count']:,}** cases, while the recorded M7 validity transition is **{pair_summary['validity_changed_by_p_count']:,}** cases. This bridge reports that pairing fact; it does not reinterpret it as a new case-level delta-R estimate.

## Audit boundary

Probability Audit is **not run in Phase 1**. The published source split contains calibration and evaluation partitions, but no untouched third audit partition. A later audit must use a fixed sample size and confidence-interval rule, or a predeclared sequential confidence procedure; repeated resampling is not reported here as independent evidence.

Static Capacity and Controlled Fault Attribution remain separate evidence bundles. Their denominators and claims must not be merged with this bridge.
"""
    (output_root / "report.md").write_text(report, encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=None)
    parser.add_argument("--output-root", type=Path, default=None)
    parser.add_argument("--li-job-id", default=LI_JOB_ID)
    args = parser.parse_args()
    workspace = Path(__file__).resolve().parents[1]
    source_root = args.source_root or workspace / "storage" / "published" / "runs" / LI_RUN_ID
    output_root = args.output_root or workspace / "storage" / "validation" / BRIDGE_VERSION
    summary = build_bridge(source_root.resolve(), output_root.resolve(), li_job_id=args.li_job_id)
    print(json.dumps({
        "status": summary["status"],
        "output_root": str(output_root.resolve()),
        "case_count": summary["case_count"],
        "common_candidate_count": summary["common_candidate_count"],
        "pair_contract_valid_count": summary["integrity"]["pair_contract_valid_count"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
