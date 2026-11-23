"""Repeat fixed Mistral action requests, stratified by topology and density."""

from __future__ import annotations

import csv
import hashlib
import itertools
import json
import math
import random
import time
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit


ROOT_SEED = 114
SCENARIOS_PER_TOPOLOGY_DENSITY = 10
REPEATS = 5
SEEDS = (114, 115, 116, 117, 118)
TOPOLOGIES = ("fcu", "taichung_lantern_festival", "taipei_new_years_eve")
REGIMES = ("LOW", "MEDIUM", "HIGH")
RULE_SOURCES = ("human_manual_v1", "ai_generated_derived_v1")


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _input_situation(action_request: dict[str, Any]) -> tuple[str, int, bool]:
    candidates = action_request.get("candidates", [])
    count = len(candidates)
    exit_available = any(bool(item.get("external_exit")) for item in candidates)
    count_bin = "1" if count == 1 else "2" if count == 2 else "3+"
    return f"{'exit available' if exit_available else 'no exit available'} / {count_bin} candidates", count, exit_available


def _load_source_requests(trace: Path) -> dict[tuple[str, str, int, str, str], list[dict[str, Any]]]:
    grouped: dict[tuple[str, str, int, str, str], dict[tuple[str, str], dict[str, Any]]] = defaultdict(dict)
    with trace.open("r", encoding="utf-8") as handle:
        for line in handle:
            record = json.loads(line)
            trial_id = str(record.get("trial_id", ""))
            parts = trial_id.split("::")
            if len(parts) < 8 or parts[-1] != "deployment":
                continue
            topology_model = parts[2]
            if "__" not in topology_model:
                continue
            topology_id, model_id = topology_model.split("__", 1)
            if topology_id not in TOPOLOGIES or parts[3] not in REGIMES:
                continue
            if parts[5] not in RULE_SOURCES:
                continue
            request = record.get("request") or {}
            provider_request = request.get("provider_request")
            action_request = request.get("request")
            if not isinstance(provider_request, dict) or not isinstance(action_request, dict):
                continue
            checksum = str(action_request.get("input_checksum") or "")
            action_id = str(record.get("action_id") or action_request.get("action_id") or "")
            if not checksum or not action_id:
                continue
            scenario_index = int(parts[4])
            group_key = (topology_id, parts[3], scenario_index, model_id, parts[5])
            # The trace can contain a journal replay or a retry. Keep one copy
            # of each distinct action input, not each transport attempt.
            grouped[group_key].setdefault((action_id, checksum), {
                "trial_id": trial_id,
                "action_id": action_id,
                "scenario_id": str((record.get("parsed_response") or {}).get("scenario_id") or f"{topology_id}_{parts[3].lower()}_{scenario_index:03d}"),
                "input_checksum": checksum,
                "provider_request": provider_request,
                "action_request": action_request,
            })
    return {key: list(values.values()) for key, values in grouped.items()}


def prepare_selection(run_root: Path, output_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    trace = run_root / "M6" / "gai_decision_trace.jsonl"
    grouped = _load_source_requests(trace)
    models = sorted({key[3] for key in grouped})
    indices = defaultdict(set)
    for topology, regime, idx, _, _ in grouped:
        indices[topology, regime].add(idx)

    selected: list[dict[str, Any]] = []
    strata_counts: dict[str, dict[str, int]] = {}
    selected_scenario_count = 0
    no_prompt_strata: list[str] = []
    for topology_id in TOPOLOGIES:
        for regime in REGIMES:
            cell_seed_text = f"{ROOT_SEED}:Q3-stratified:{topology_id}:{regime}"
            cell_seed = int(_sha256(cell_seed_text)[:16], 16)
            eligible_scenarios = []
            for scenario_index in sorted(indices[topology_id, regime]):
                available_models = []
                for model_id in models:
                    if all((topology_id, regime, scenario_index, model_id, source) in grouped
                           for source in RULE_SOURCES):
                        available_models.append(model_id)
                if available_models:
                    eligible_scenarios.append((scenario_index, available_models))
            if not eligible_scenarios:
                cell_key = f"{topology_id}/{regime}"
                strata_counts[cell_key] = {model_id: 0 for model_id in models}
                no_prompt_strata.append(cell_key)
                continue

            rng = random.Random(cell_seed)
            rng.shuffle(eligible_scenarios)
            # Balance all five perception model types within every topology-density cell.
            chosen: list[tuple[int, str]] = []
            model_load = {model_id: 0 for model_id in models}
            target_count = min(SCENARIOS_PER_TOPOLOGY_DENSITY, len(eligible_scenarios))
            for scenario_index, available_models in eligible_scenarios:
                least_loaded = min(model_load[model_id] for model_id in available_models)
                candidates = [model_id for model_id in available_models if model_load[model_id] == least_loaded]
                model_id = candidates[rng.randrange(len(candidates))]
                chosen.append((scenario_index, model_id))
                model_load[model_id] += 1
                if len(chosen) == target_count:
                    break

            cell_key = f"{topology_id}/{regime}"
            strata_counts[cell_key] = {model_id: 0 for model_id in models}
            for scenario_index, model_id in chosen:
                selected_scenario_count += 1
                strata_counts[cell_key][model_id] += 1
                for rule_source in RULE_SOURCES:
                    action_options = grouped[(topology_id, regime, scenario_index, model_id, rule_source)]
                    selection_text = f"{cell_seed_text}:{scenario_index}:{model_id}:{rule_source}"
                    action_rng = random.Random(int(_sha256(selection_text)[:16], 16))
                    chosen_action = action_options[action_rng.randrange(len(action_options))]
                    situation, candidate_count, exit_available = _input_situation(chosen_action["action_request"])
                    selected.append({
                        "input_id": len(selected),
                        "topology_id": topology_id,
                        "regime": regime,
                        "model_id": model_id,
                        "rule_source": rule_source,
                        "scenario_index": scenario_index,
                        "scenario_id": chosen_action["scenario_id"],
                        "trial_id": chosen_action["trial_id"],
                        "action_id": chosen_action["action_id"],
                        "input_checksum": chosen_action["input_checksum"],
                        "decision_situation": situation,
                        "candidate_count": candidate_count,
                        "external_exit_available": exit_available,
                        "provider_request": chosen_action["provider_request"],
                        "action_request": chosen_action["action_request"],
                    })

    if not selected:
        raise ValueError("No Mistral deployment action requests could be paired across both rule sources")
    manifest = {
        "status": "prepared",
        "source_run_id": run_root.name,
        "source_trace": "M6/gai_decision_trace.jsonl",
        "root_seed_for_sampling": ROOT_SEED,
        "selection_method": "Within each topology-by-density cell, sample 10 distinct scenario indices using a SHA256-derived seed; assign the five perception-model conditions as evenly as the archived paired traces allow; include both rule sources for every selected scenario; select one logged deployment action uniformly from the selected trial episode.",
        "topology_count": len(TOPOLOGIES),
        "density_count": len(REGIMES),
        "scenario_clusters": selected_scenario_count,
        "no_prompt_topology_density_strata": no_prompt_strata,
        "scenario_limit_per_topology_density": SCENARIOS_PER_TOPOLOGY_DENSITY,
        "prompts_per_scenario": len(RULE_SOURCES),
        "selected_input_count": len(selected),
        "repeats_per_input": REPEATS,
        "generation_count_planned": len(selected) * REPEATS,
        "generation_seeds": list(SEEDS),
        "perception_model_balance_by_topology_density": strata_counts,
        "inputs": selected,
    }
    (output_dir / "selected_inputs.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _post(endpoint: str, payload: dict[str, Any]) -> tuple[int, str, int]:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        endpoint, data=encoded,
        headers={"Content-Type": "application/json", "Accept": "application/json"}, method="POST"
    )
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.status, response.read().decode("utf-8"), int((time.perf_counter() - started) * 1000)


def _parse_action(body: str, action_request: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    try:
        decoded = json.loads(body)
        content = decoded.get("message", {}).get("content")
        action = json.loads(content) if isinstance(content, str) else content
    except (json.JSONDecodeError, TypeError, AttributeError) as exc:
        return None, f"parse_error:{exc.__class__.__name__}"
    if not isinstance(action, dict):
        return None, "schema_error:not_object"
    if not {"action_id", "from_node", "to_node", "count"}.issubset(action):
        return None, "schema_error:missing_required"
    if action.get("action_id") != action_request.get("action_id") or action.get("from_node") != action_request.get("from_node"):
        return None, "contract_error:action_or_source_mismatch"
    count = action["count"]
    if type(count) is not int:
        return None, "contract_error:count_not_integer"
    candidate = next((c for c in action_request.get("candidates", []) if c.get("target_id") == action.get("to_node")), None)
    if candidate is None:
        return None, "contract_error:target_not_candidate"
    if count < 1 or count != int(candidate.get("max_count", -1)):
        return None, "contract_error:count_not_max_count"
    return {"action_id": action["action_id"], "from_node": action["from_node"], "to_node": action["to_node"], "count": count}, None


def model_metadata(endpoint: str, model_name: str) -> dict[str, Any]:
    parts = urlsplit(endpoint)
    if parts.scheme not in {"http", "https"} or not parts.netloc or not parts.path.endswith("/api/chat"):
        raise ValueError("The Ollama URL must be an HTTP(S) endpoint ending in /api/chat")
    tags_url = urlunsplit(parts._replace(path=parts.path.removesuffix("/chat") + "/tags", query="", fragment=""))
    with urllib.request.urlopen(tags_url, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    matches = [item for item in payload.get("models", []) if item.get("name") == model_name or item.get("model") == model_name]
    if not matches:
        raise RuntimeError(f"model tag not present in local Ollama: {model_name}")
    model = matches[0]
    if not model.get("digest"):
        raise ValueError(f"Ollama did not provide a digest for {model_name}")
    return {"model": model, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def run_single_step(
    run_root: Path, output_dir: Path, endpoint: str, identity: dict[str, Any]
) -> dict[str, Any]:
    selection_file = output_dir / "selected_inputs.json"
    trials = output_dir / "single_step_trials.csv"
    selection = (
        json.loads(selection_file.read_text(encoding="utf-8"))
        if selection_file.is_file() else prepare_selection(run_root, output_dir)
    )
    if selection["source_run_id"] != run_root.name:
        raise ValueError("The selected inputs come from a different run")
    inputs = selection["inputs"]
    (output_dir / "model_identity.json").write_text(
        json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    fields = ["input_id", "topology_id", "regime", "model_id", "rule_source", "scenario_index", "scenario_id", "trial_id", "action_id", "input_checksum", "decision_situation", "candidate_count", "external_exit_available", "repeat_index", "seed", "http_status", "latency_ms", "valid_output", "error", "action", "raw_response", "request_checksum"]
    completed: set[tuple[int, int]] = set()
    if trials.exists():
        with trials.open("r", newline="", encoding="utf-8-sig") as handle:
            completed = {(int(row["input_id"]), int(row["seed"])) for row in csv.DictReader(handle)}
    write_header = not trials.exists() or trials.stat().st_size == 0
    done = len(completed)
    with trials.open("a", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        if write_header:
            writer.writeheader()
        for item in inputs:
            for repeat_index, seed in enumerate(SEEDS):
                if (int(item["input_id"]), seed) in completed:
                    continue
                payload = json.loads(json.dumps(item["provider_request"]))
                payload.setdefault("options", {})["seed"] = seed
                status_code: int | None = None
                raw_body = ""
                latency_ms: int | None = None
                action: dict[str, Any] | None = None
                error: str | None = None
                try:
                    status_code, raw_body, latency_ms = _post(endpoint, payload)
                    if status_code == 200:
                        action, error = _parse_action(raw_body, item["action_request"])
                    else:
                        error = f"http_status:{status_code}"
                except Exception as exc:
                    error = f"transport_error:{exc.__class__.__name__}:{exc}"
                writer.writerow({
                    **{key: item[key] for key in fields if key in item},
                    "repeat_index": repeat_index,
                    "seed": seed,
                    "http_status": status_code,
                    "latency_ms": latency_ms,
                    "valid_output": int(action is not None),
                    "error": error or "",
                    "action": json.dumps(action, ensure_ascii=False, sort_keys=True) if action else "",
                    "raw_response": raw_body,
                    "request_checksum": _sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True)),
                })
                handle.flush()
                done += 1
                if done % 25 == 0 or done == len(inputs) * REPEATS:
                    print(f"completed {done}/{len(inputs) * REPEATS} generations", flush=True)
    summary = analyze_results(selection, identity, trials)
    (output_dir / "single_step_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    return summary


def _percentile(sorted_values: list[float], p: float) -> float:
    return sorted_values[min(len(sorted_values) - 1, max(0, int(p * len(sorted_values))))]


def _bootstrap_stratified(cluster_rows: dict[str, dict[str, float]], n_boot: int = 5000) -> dict[str, Any]:
    strata: dict[str, list[dict[str, float]]] = defaultdict(list)
    for key, item in cluster_rows.items():
        strata[key.rsplit("/", 1)[0]].append(item)
    means_by_metric = {metric: [] for metric in ("valid_rate", "pairwise_agreement")}
    rng = random.Random(20261028)
    for _ in range(n_boot):
        draw = []
        for rows in strata.values():
            draw.extend(rows[rng.randrange(len(rows))] for _ in range(len(rows)))
        for metric in means_by_metric:
            vals = [row[metric] for row in draw if not math.isnan(row[metric])]
            means_by_metric[metric].append(sum(vals) / len(vals) if vals else math.nan)
    output = {}
    for metric, values in means_by_metric.items():
        clean = sorted(v for v in values if not math.isnan(v))
        output[metric] = [round(_percentile(clean, 0.025), 6), round(_percentile(clean, 0.975), 6)] if clean else [None, None]
    return output


def analyze_results(selection: dict[str, Any], identity: dict[str, Any], trials: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    with trials.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            row["input_id"] = int(row["input_id"])
            row["scenario_index"] = int(row["scenario_index"])
            row["seed"] = int(row["seed"])
            row["valid_output"] = int(row["valid_output"])
            rows.append(row)
    if len(rows) != selection["generation_count_planned"]:
        raise RuntimeError(f"expected {selection['generation_count_planned']} trial rows; found {len(rows)}")

    input_rows: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        input_rows[row["input_id"]].append(row)
    prompt_metrics: dict[int, dict[str, float]] = {}
    for input_id, group in input_rows.items():
        valid = [r["action"] for r in group if r["valid_output"]]
        equal_pairs = sum(a == b for a, b in itertools.combinations(valid, 2))
        pair_count = math.comb(len(valid), 2)
        prompt_metrics[input_id] = {
            "valid_rate": sum(r["valid_output"] for r in group) / len(group),
            "pairwise_agreement": equal_pairs / pair_count if pair_count else math.nan,
        }

    input_meta = {item["input_id"]: item for item in selection["inputs"]}
    clusters: dict[str, list[dict[str, float]]] = defaultdict(list)
    for input_id, metrics in prompt_metrics.items():
        item = input_meta[input_id]
        cluster = f"{item['topology_id']}/{item['regime']}/{item['scenario_id']}"
        clusters[cluster].append(metrics)
    cluster_metrics: dict[str, dict[str, float]] = {}
    for cluster, values in clusters.items():
        cluster_metrics[cluster] = {}
        for metric in ("valid_rate", "pairwise_agreement"):
            nonmissing = [row[metric] for row in values if not math.isnan(row[metric])]
            cluster_metrics[cluster][metric] = sum(nonmissing) / len(nonmissing) if nonmissing else math.nan

    strata: dict[str, dict[str, Any]] = {}
    for topology_id in TOPOLOGIES:
        for regime in REGIMES:
            stratum = f"{topology_id}/{regime}"
            ids = [key for key in cluster_metrics if key.startswith(stratum + "/")]
            for metric in ("valid_rate", "pairwise_agreement"):
                vals = [cluster_metrics[key][metric] for key in ids if not math.isnan(cluster_metrics[key][metric])]
                mean = sum(vals) / len(vals) if vals else None
                # A simple percentile bootstrap within this single prespecified stratum.
                rng = random.Random(int(_sha256(f"20261028:{stratum}:{metric}")[:16], 16))
                boot = sorted(sum(vals[rng.randrange(len(vals))] for _ in vals) / len(vals) for _ in range(3000)) if vals else []
                interval = [_percentile(boot, 0.025), _percentile(boot, 0.975)] if boot else [None, None]
                strata.setdefault(stratum, {"scenario_clusters": len(ids)})[metric] = {"mean": mean, "ci95": interval}

    model_coverage = defaultdict(set)
    for item in selection["inputs"]:
        model_coverage[item["model_id"]].add(item["scenario_id"])
    situation_counts = defaultdict(int)
    for item in selection["inputs"]:
        situation_counts[item["decision_situation"]] += 1
    errors = defaultdict(int)
    for row in rows:
        if row["error"]:
            errors[row["error"].split(":", 1)[0]] += 1

    cluster_bootstrap_ci = _bootstrap_stratified(cluster_metrics)
    agreements = [m["pairwise_agreement"] for m in prompt_metrics.values() if not math.isnan(m["pairwise_agreement"])]
    summary = {
        "status": "completed",
        "source_run_id": selection["source_run_id"],
        "model": selection["inputs"][0]["provider_request"].get("model"),
        "model_digest": identity["model"].get("digest"),
        "prompt_template_version": "m6_ollama_action_v1",
        "temperature": selection["inputs"][0]["provider_request"].get("options", {}).get("temperature"),
        "num_ctx": selection["inputs"][0]["provider_request"].get("options", {}).get("num_ctx"),
        "num_predict": selection["inputs"][0]["provider_request"].get("options", {}).get("num_predict"),
        "topology_count": len(TOPOLOGIES),
        "density_count": len(REGIMES),
        "rule_sources": list(RULE_SOURCES),
        "perception_models": sorted(model_coverage),
        "scenario_cluster_count": len(cluster_metrics),
        "stratified_scenario_count_per_topology_density_maximum": SCENARIOS_PER_TOPOLOGY_DENSITY,
        "no_prompt_topology_density_strata": selection.get("no_prompt_topology_density_strata", []),
        "input_count": len(input_meta),
        "repeats_per_input": REPEATS,
        "generation_count": len(rows),
        "valid_output_count": sum(row["valid_output"] for row in rows),
        "valid_output_rate": sum(row["valid_output"] for row in rows) / len(rows),
        "exact_pairwise_action_agreement_rate": sum(agreements) / len(agreements) if agreements else None,
        "cluster_bootstrap_ci95": cluster_bootstrap_ci,
        "topology_density_strata": strata,
        "perception_model_unique_scenarios": {key: len(value) for key, value in sorted(model_coverage.items())},
        "decision_situation_counts": dict(sorted(situation_counts.items())),
        "error_counts": dict(sorted(errors.items())),
        "seed_values": list(SEEDS),
        "raw_response_policy": "Every raw Ollama response and parsed action is retained in single_step_trials.csv.",
        "confidence_interval_method": "5,000 stratified cluster-bootstrap resamples; resample scenario clusters within each topology-by-density stratum and retain the paired human/AI rule-source prompts within each cluster.",
        "agreement_definition": "Within each fixed input, the proportion of all pairs of valid generations that return exactly the same action_id, from_node, to_node, and count; summarize by scenario cluster and bootstrap by scenario.",
        "valid_output_definition": "A response is valid only if it is JSON with the four required fields, preserves action_id/from_node, selects a listed candidate, and uses that candidate's exact max_count.",
        "selection_file": "selected_inputs.json",
        "trials_file": trials.name,
    }
    return summary
