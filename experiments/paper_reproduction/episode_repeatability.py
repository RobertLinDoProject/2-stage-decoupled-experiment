"""Repeat complete M6 deployment decision episodes on fixed scenarios."""

from __future__ import annotations

import csv
import json
import math
import random
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

from two_stage.application.use_cases.decoupled_2_stage_experiment import (  # noqa: E402
    FRAMEWORK_WITH,
    RULE_SOURCE_HUMAN,
    RULE_SOURCE_LABELS,
    Decoupled2StageExperimentUseCase,
    ResolvedRunConfig,
)
from two_stage.settings import Settings


from repeatability import SEEDS


def _load_sources(run_root: Path, selected: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str, str, int], dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    scenarios: dict[str, dict[str, Any]] = {}
    with (run_root / "M4/scenario_gt.jsonl").open("r", encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            scenarios[row["scenario_id"]] = {
                "scenario_id": row["scenario_id"],
                "scenario_checksum": row["scenario_checksum"],
                "scenario_gt_population": {str(k): int(v) for k, v in row["population_by_node"].items()},
            }
    observations: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    with (run_root / "M5/observation_trials.csv").open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            trial_index = int(row["trial_id"].split("::")[3])
            observations[(row["topology_id"], row["model_id"], row["ground_truth_regime"], trial_index)] = {
                "observation_population": {str(k): int(v) for k, v in json.loads(row["observation_population"]).items()},
                "observation_checksum": row["observation_checksum"],
            }
    topologies: dict[tuple[str, str], dict[str, Any]] = {}
    for rule_source, topology_id in sorted({(row["rule_source"], row["topology_id"]) for row in selected}):
        path = run_root / "M3" / rule_source / topology_id / "topology_spec.json"
        topologies[(rule_source, topology_id)] = json.loads(path.read_text(encoding="utf-8"))
    return scenarios, observations, topologies


def run_episodes(source_run: Path, output_dir: Path, settings: Settings) -> dict[str, Any]:
    trials = output_dir / "episode_trials.csv"
    selection = json.loads((output_dir / "selected_inputs.json").read_text(encoding="utf-8"))
    model_identity = json.loads((output_dir / "model_identity.json").read_text(encoding="utf-8"))
    if selection["source_run_id"] != source_run.name:
        raise ValueError("The selected inputs come from a different run")
    model = str(selection["inputs"][0]["provider_request"]["model"])
    scenarios, observations, topologies = _load_sources(source_run, selection["inputs"])
    settings = replace(settings, gai_max_retries=0)
    manifest = json.loads((source_run / "M0" / "experiment_manifest.json").read_text(encoding="utf-8"))
    config = ResolvedRunConfig(
        root_seed=manifest["root_seed"], split=manifest["split"],
        trial_count_per_condition=manifest["trial_count_per_condition"],
        scenarios_per_regime=manifest["scenarios_per_regime"],
        risk_threshold=manifest["risk_threshold"], risk_f_beta=manifest["risk_f_beta"],
        scenario_alpha=manifest["scenario_alpha"], scenario_beta=manifest["scenario_beta"],
        hotspot_ratio=manifest["rho"], hotspot_selection=manifest["hotspot_selection"],
        run_purpose=manifest["run_purpose"],
        selected_topology_ids=tuple(manifest["selected_topology_ids"]),
        selected_model_ids=tuple(sorted({item["model_id"] for item in selection["inputs"]})),
        selected_regimes=tuple(manifest["selected_regimes"]), selected_interfaces=("gai",),
        gai_provider="ollama", gai_execution_mode="live", effective_gai_budget=100000,
        gai_budget_hard_limit=100000,
    )
    completed: set[tuple[int, int]] = set()
    fields = ["input_id", "topology_id", "regime", "model_id", "rule_source", "scenario_index", "scenario_id", "trial_id", "seed", "decision_output_status", "valid", "m6_contract_violation", "m6_decision_infeasible", "topology_violation", "capacity_violation", "source_underflow", "flow_conservation_violation", "risk_consistency", "action_consistency", "action_agreement_with_ideal", "request_count", "action_count", "actions"]
    if trials.exists():
        with trials.open("r", newline="", encoding="utf-8-sig") as handle:
            completed = {(int(row["input_id"]), int(row["seed"])) for row in csv.DictReader(handle)}
    write_header = not trials.exists() or trials.stat().st_size == 0
    with trials.open("a", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        if write_header:
            writer.writeheader()
        for seed in SEEDS:
            use_case = Decoupled2StageExperimentUseCase(settings)
            use_case._gai_provider_override = "ollama"
            use_case._gai_effective_budget = 100000
            use_case._gai_requests_used = 0
            run_root = output_dir / "episode_runs" / f"seed_{seed}"
            (run_root / "M6").mkdir(parents=True, exist_ok=True)
            for item in selection["inputs"]:
                key = (int(item["input_id"]), seed)
                if key in completed:
                    continue
                topology_id = item["topology_id"]
                regime = item["regime"]
                model_id = item["model_id"]
                rule_source = item["rule_source"]
                scenario_index = int(item["scenario_index"])
                scenario_id = item["scenario_id"]
                scenario = scenarios[scenario_id]
                observation = observations[(topology_id, model_id, regime, scenario_index)]
                decision_topology = topologies[(rule_source, topology_id)]
                validation_topology = topologies[("human_manual_v1", topology_id)]
                trial_id = item["trial_id"]
                result = use_case._comparison_gai_decision(
                    run_root=run_root,
                    condition={},
                    trial_id=trial_id,
                    scenario=scenario,
                    population=observation["observation_population"],
                    decision_topology=decision_topology,
                    risk_threshold=config.risk_threshold,
                    root_seed=seed,
                )
                evaluation = use_case._evaluate_trial(
                    condition={
                        "condition_id": f"{rule_source}__{topology_id}__{model_id}",
                        "base_condition_id": f"{topology_id}__{model_id}",
                        "rule_source_id": rule_source,
                        "rule_source_label": RULE_SOURCE_LABELS[rule_source],
                        "topology_id": topology_id,
                        "topology_name": decision_topology["topology_name"],
                        "model_id": model_id,
                        "model_name": model_id,
                        "paradigm": "detection" if "det" in model_id else "density",
                    },
                    topology=validation_topology,
                    regime=regime,
                    config=config,
                    pair_id=f"PAIR::{topology_id}::{regime}::{scenario_index:04d}",
                    trial_id=trial_id,
                    trial_index=scenario_index,
                    trial_type="deployment",
                    framework=FRAMEWORK_WITH,
                    scenario=scenario,
                    actions=result.get("actions", []),
                    ideal_actions=[],
                    observation_checksum=observation["observation_checksum"],
                    decision_topology=decision_topology,
                    decision_rule_source_id=rule_source,
                    validation_rule_source_id=RULE_SOURCE_HUMAN,
                    decision_interface="gai",
                    decision_output_status=str(result.get("decision_output_status", result.get("status", "unknown"))),
                )
                trace = result.get("trace", [])
                row = {
                    "input_id": item["input_id"], "topology_id": topology_id, "regime": regime,
                    "model_id": model_id, "rule_source": rule_source, "scenario_index": scenario_index,
                    "scenario_id": scenario_id, "trial_id": trial_id, "seed": seed,
                    "decision_output_status": result.get("decision_output_status", result.get("status")),
                    "valid": evaluation.get("valid"),
                    "m6_contract_violation": evaluation.get("m6_contract_violation"),
                    "m6_decision_infeasible": evaluation.get("m6_decision_infeasible"),
                    "topology_violation": evaluation.get("topology_violation"),
                    "capacity_violation": evaluation.get("capacity_violation"),
                    "source_underflow": evaluation.get("source_underflow"),
                    "flow_conservation_violation": evaluation.get("flow_conservation_violation"),
                    "risk_consistency": evaluation.get("risk_consistency"),
                    "action_consistency": evaluation.get("action_consistency"),
                    "action_agreement_with_ideal": evaluation.get("action_agreement_with_ideal"),
                    "request_count": sum(bool(entry.get("external_call_attempted")) for entry in trace),
                    "action_count": len(result.get("actions", [])),
                    "actions": json.dumps(result.get("actions", []), ensure_ascii=False, sort_keys=True),
                }
                writer.writerow(row)
                handle.flush()
                completed.add(key)
                if len(completed) % 25 == 0 or len(completed) == len(selection["inputs"]) * len(SEEDS):
                    print(f"completed {len(completed)}/{len(selection['inputs']) * len(SEEDS)} full episodes; M6 requests so far={use_case._gai_requests_used}", flush=True)

    rows = []
    with trials.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            for field in ("input_id", "scenario_index", "seed", "request_count", "action_count"):
                row[field] = int(row[field])
            for field in ("valid", "m6_contract_violation", "m6_decision_infeasible", "topology_violation", "capacity_violation", "source_underflow", "flow_conservation_violation", "risk_consistency", "action_consistency", "action_agreement_with_ideal"):
                row[field] = float(row[field]) if row[field] else 0.0
            rows.append(row)
    expected = {(item["input_id"], seed) for item in selection["inputs"] for seed in SEEDS}
    if len(rows) != len(expected) or {(row["input_id"], row["seed"]) for row in rows} != expected:
        raise ValueError("Episode trial records do not cover the selected inputs and seeds")
    grouped_actions: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped_actions[row["input_id"]].append(row)
    agreement = []
    for input_id, group in grouped_actions.items():
        valid_groups = [row["actions"] for row in group if row["valid"] > 0]
        if len(valid_groups) >= 2:
            agreement.append(sum(a == b for i, a in enumerate(valid_groups) for b in valid_groups[i+1:]) / math.comb(len(valid_groups), 2))
    r_deploy_stats = _bootstrap_r_deploy(rows)
    summary = {
        "status": "completed",
        "source_run_id": source_run.name,
        "model": model,
        "model_digest": model_identity["model"].get("digest"),
        "topology_count": len(config.selected_topology_ids),
        "density_count": len(config.selected_regimes),
        "scenario_cluster_count": selection["scenario_clusters"],
        "input_episode_count": len(selection["inputs"]),
        "repeats_per_episode": len(SEEDS),
        "episode_count": len(rows),
        "generation_seed_values": list(SEEDS),
        "mistral_request_count": sum(row["request_count"] for row in rows),
        "m6_valid_episode_count": sum(row["valid"] > 0 for row in rows),
        "r_deploy_mean": r_deploy_stats["overall"]["r_deploy"],
        "r_deploy_seeded_cluster_bootstrap_ci95": r_deploy_stats,
        "mean_exact_full_episode_action_agreement": sum(agreement) / len(agreement) if agreement else None,
        "paired_seed_episode_exact_agreement_ci95": _bootstrap_episode_agreement(rows),
        "invalid_or_infeasible_episode_count": sum(row["valid"] <= 0 for row in rows),
        "decision_situation_and_scenario_selection": selection["selection_method"],
        "confidence_interval_method": "Stratified scenario-cluster bootstrap; resample selected scenario indices within each topology-by-density stratum, keeping both rule-source episodes and all five generation-seed reruns together.",
        "r_deploy_definition": "Mean M7 valid indicator over full deployment decision episodes, using the exact canonical validator and fixed M4 truth/M5 observation for each selected scenario.",
        "trials_file": trials.name,
        "raw_m6_requests_by_seed": "episode_runs",
    }
    (output_dir / "episode_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    return summary


def _bootstrap_r_deploy(rows: list[dict[str, Any]], n_boot: int = 5000) -> dict[str, Any]:
    seed_values = sorted({int(row["seed"]) for row in rows})
    grouped: dict[tuple[str, str, int], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[(row["topology_id"], row["regime"], row["scenario_index"])].append(row)
    by_stratum: dict[str, list[list[dict[str, Any]]]] = defaultdict(list)
    for (topology_id, regime, _), values in grouped.items():
        by_stratum[f"{topology_id}/{regime}"].append(values)
    rng = random.Random(20261028)
    output: dict[str, Any] = {"overall": {}, "by_seed": {}}
    for seed in seed_values:
        point_by_stratum = []
        boot = []
        for stratum, clusters in by_stratum.items():
            vals = [row["valid"] for cluster in clusters for row in cluster if int(row["seed"]) == seed]
            point_by_stratum.append(sum(vals) / len(vals))
        point = sum(point_by_stratum) / len(point_by_stratum)
        for _ in range(n_boot):
            means = []
            for clusters in by_stratum.values():
                draw = [clusters[rng.randrange(len(clusters))] for _ in clusters]
                vals = [row["valid"] for cluster in draw for row in cluster if int(row["seed"]) == seed]
                if vals:
                    means.append(sum(vals) / len(vals))
            if means:
                boot.append(sum(means) / len(means))
        boot.sort()
        output["by_seed"][str(seed)] = {"r_deploy": round(point, 6), "ci95": [round(boot[int(0.025*len(boot))], 6), round(boot[min(len(boot)-1, int(0.975*len(boot)))], 6)]}
    stratum_means = []
    for clusters in by_stratum.values():
        values = [row["valid"] for cluster in clusters for row in cluster]
        if values:
            stratum_means.append(sum(values) / len(values))
    point = sum(stratum_means) / len(stratum_means)
    boot = []
    for _ in range(n_boot):
        means = []
        for clusters in by_stratum.values():
            draw = [clusters[rng.randrange(len(clusters))] for _ in clusters]
            vals = [row["valid"] for cluster in draw for row in cluster]
            if vals:
                means.append(sum(vals) / len(vals))
        if means:
            boot.append(sum(means) / len(means))
    boot.sort()
    output["overall"] = {"r_deploy": round(point, 6), "ci95": [round(boot[int(0.025*len(boot))], 6), round(boot[min(len(boot)-1, int(0.975*len(boot)))], 6)]}
    return output


def _bootstrap_episode_agreement(rows: list[dict[str, Any]], n_boot: int = 5000) -> list[float | None]:
    by_input: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_input[int(row["input_id"])].append(row)
    meta = {int(row["input_id"]): row for row in rows}
    clusters: dict[tuple[str, str, int], list[float]] = defaultdict(list)
    for input_id, group in by_input.items():
        valid = [row["actions"] for row in group if float(row["valid"]) > 0]
        if len(valid) < 2:
            continue
        rate = sum(a == b for i, a in enumerate(valid) for b in valid[i+1:]) / math.comb(len(valid), 2)
        row = meta[input_id]
        clusters[(row["topology_id"], row["regime"], int(row["scenario_index"]))].append(rate)
    by_stratum: dict[str, list[list[float]]] = defaultdict(list)
    for (topology_id, regime, _), vals in clusters.items():
        by_stratum[f"{topology_id}/{regime}"].append(vals)
    rng = random.Random(20261029)
    boot = []
    for _ in range(n_boot):
        means = []
        for values in by_stratum.values():
            draw = [values[rng.randrange(len(values))] for _ in values]
            flat = [x for cluster in draw for x in cluster]
            if flat:
                means.append(sum(flat)/len(flat))
        if means:
            boot.append(sum(means)/len(means))
    boot.sort()
    return [round(boot[int(0.025*len(boot))], 6), round(boot[min(len(boot)-1, int(0.975*len(boot)))], 6)] if boot else [None, None]
