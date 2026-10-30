"""Truth-blind, deterministic candidate and uncertainty kernels for baseline v1.

Only the experiment controller owns evaluation residuals and M4 truth. These
functions receive observations, public topology, and calibration data only.
"""

from __future__ import annotations

import bisect
import hashlib
import itertools
import json
import math
import random
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from two_stage.application.use_cases.decoupled_2_stage_experiment import (
    Decoupled2StageExperimentUseCase,
)

VERSION = "li_baseline_v1"
METHODS = ("original_m6", "shared_nominal", "li_inspired")
DEFAULTS = {"candidate_limit": 64, "sample_count": 1000, "safety_threshold": 0.95, "seed": 114}


def checksum(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def clean_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "source_id": str(a["source_id"]),
            "target_id": str(a["target_id"]),
            "move_count": int(a["move_count"]),
        }
        for a in actions
    ]


def canonical_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    combined: dict[tuple[str, str], int] = defaultdict(int)
    for action in actions:
        combined[(str(action["source_id"]), str(action["target_id"]))] += int(action["move_count"])
    return [
        {"source_id": s, "target_id": t, "move_count": q}
        for (s, t), q in sorted(combined.items())
        if q > 0
    ]


def partition_residuals(
    rows: list[dict[str, Any]], seed: int
) -> tuple[dict[str, Any], dict[str, Any], dict[str, list[float]]]:
    """Split scene groups globally, then construct calibration and evaluation pools."""
    labels: dict[str, str] = {}
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        identity = (str(row["model_id"]), str(row["dataset_id"]), str(row["sample_id"]))
        if identity in seen:
            raise ValueError(f"Duplicate perception sample: {identity}")
        seen.add(identity)
        sample = str(row["sample_id"])
        regime = str(row["ground_truth_regime"]).upper()
        if regime not in {"LOW", "MEDIUM", "HIGH"} or labels.get(sample, regime) != regime:
            raise ValueError(f"Inconsistent scene regime: {sample}")
        labels[sample] = regime
        if not all(
            math.isfinite(float(row[k])) for k in ("predicted_count", "ground_truth_count", "error")
        ):
            raise ValueError("Perception residual contains a non-finite number")
        if not math.isclose(
            float(row["error"]),
            float(row["predicted_count"]) - float(row["ground_truth_count"]),
            abs_tol=1e-7,
        ):
            raise ValueError("Residual sign/lineage mismatch")
    partitions: dict[str, str] = {}
    for regime in ("LOW", "MEDIUM", "HIGH"):
        ids = [s for s, r in labels.items() if r == regime]
        ids.sort(
            key=lambda s: hashlib.sha256(f"{seed}|li_baseline_split_v1|{s}".encode()).hexdigest()
        )
        cutoff = math.floor(0.8 * len(ids))
        partitions.update(
            {s: "calibration" if i < cutoff else "evaluation" for i, s in enumerate(ids)}
        )
    calibration: dict[str, Any] = {}
    evaluation: dict[str, list[float]] = defaultdict(list)
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for model in sorted({str(r["model_id"]) for r in rows}):
        subset = sorted(
            [r for r in rows if str(r["model_id"]) == model],
            key=lambda r: (str(r["sample_id"]), str(r["dataset_id"])),
        )
        cal = [r for r in subset if partitions[str(r["sample_id"])] == "calibration"]
        if not cal:
            raise ValueError(f"No calibration residuals for {model}")
        predicted = sorted(float(r["predicted_count"]) for r in cal)

        def quantile(p: float, values: list[float] = predicted) -> float:
            position = (len(values) - 1) * p
            lo, hi = math.floor(position), math.ceil(position)
            return values[lo] + (values[hi] - values[lo]) * (position - lo)

        cuts = [quantile(1 / 3), quantile(2 / 3)]
        bins: list[list[float]] = [[], [], []]
        for r in cal:
            bins[bisect.bisect_left(cuts, float(r["predicted_count"]))].append(float(r["error"]))
        calibration[model] = {
            "cuts": cuts,
            "bins": bins,
            "all": [float(r["error"]) for r in cal],
            "minimum_bin_size": 20,
        }
        for r in subset:
            part = partitions[str(r["sample_id"])]
            counts[model][part] += 1
            counts[model][f"{part}_{r['ground_truth_regime']}"] += 1
            if part == "evaluation":
                evaluation[f"{model}|{r['ground_truth_regime']}"].append(float(r["error"]))
    split = {
        "version": "li_baseline_split_v1",
        "seed": seed,
        "calibration_fraction": 0.8,
        "group_key": "sample_id across models/datasets",
        "stratification": "ground_truth_regime of benchmark scene",
        "assignments": [
            {"sample_id": s, "regime": labels[s], "partition": partitions[s]}
            for s in sorted(labels)
        ],
        "model_counts": {m: dict(c) for m, c in counts.items()},
        "quantile_estimator": "linear (n-1)*p",
    }
    split["checksum"] = checksum(split)
    return split, calibration, dict(evaluation)


def sample_populations(
    observation: dict[str, int], calibration: dict[str, Any], sample_count: int, seed: int
) -> tuple[list[dict[str, int]], dict[str, Any]]:
    rng = random.Random(seed)
    nodes = sorted(observation)
    pools: dict[str, list[float]] = {}
    metadata: dict[str, Any] = {}
    for node in nodes:
        bin_index = bisect.bisect_left(calibration["cuts"], observation[node])
        selected = calibration["bins"][bin_index]
        fallback = len(selected) < calibration["minimum_bin_size"]
        pools[node] = calibration["all"] if fallback else selected
        if not pools[node]:
            raise ValueError("Calibration pool is empty")
        metadata[node] = {
            "observed_bin": bin_index,
            "bin_sample_count": len(selected),
            "pool_count": len(pools[node]),
            "fallback_to_model_pool": fallback,
        }
    samples = [
        {n: max(0, math.floor(observation[n] - rng.choice(pools[n]) + 0.5)) for n in nodes}
        for _ in range(sample_count)
    ]
    return samples, {
        "seed": seed,
        "sample_count": sample_count,
        "nodes": metadata,
        "sample_checksum": checksum(samples),
        "node_independence_assumed": True,
    }


def requirements(
    planner: Decoupled2StageExperimentUseCase,
    topology: dict[str, Any],
    observation: dict[str, int],
    risk_threshold: float,
) -> tuple[dict[str, Any], list[str]]:
    requested = planner._requested_move_counts(topology, observation, risk_threshold)
    order = sorted(
        requested,
        key=lambda s: (
            -requested[s]["utilization"],
            -requested[s]["requested_move_count"],
            planner._natural_key(s),
        ),
    )
    return requested, order


def demand_assessment(requested: dict[str, Any], actions: list[dict[str, Any]]) -> dict[str, Any]:
    outgoing: dict[str, int] = defaultdict(int)
    for a in actions:
        outgoing[a["source_id"]] += int(a["move_count"])
    demand = {s: int(r["requested_move_count"]) for s, r in requested.items()}
    complete = all(outgoing[s] == q for s, q in demand.items()) and not any(
        s not in demand and q for s, q in outgoing.items()
    )
    shortfalls = {s: max(0, q - outgoing[s]) for s, q in demand.items() if outgoing[s] < q}
    fulfilled = sum(min(outgoing[s], q) for s, q in demand.items())
    total = sum(demand.values())
    return {
        "complete": complete,
        "requested_count": total,
        "fulfilled_count": fulfilled,
        "completion_ratio": fulfilled / total if total else 1.0,
        "shortfalls": shortfalls,
    }


def weighted_cost(
    planner: Decoupled2StageExperimentUseCase,
    topology: dict[str, Any],
    actions: list[dict[str, Any]],
) -> int:
    costs = {
        (s, str(r["target_id"])): int(r["total_cost"])
        for s in topology["source_nodes"]
        for r in planner._ranked_targets(s, topology)
    }
    return sum(
        int(a["move_count"]) * costs.get((a["source_id"], a["target_id"]), 0) for a in actions
    )


def candidate_plans(
    planner: Decoupled2StageExperimentUseCase,
    topology: dict[str, Any],
    observation: dict[str, int],
    risk_threshold: float,
    limit: int,
    cancel_check: Callable[[], None] = lambda: None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    requested, source_order = requirements(planner, topology, observation, risk_threshold)
    ranked = {s: planner._ranked_targets(s, topology) for s in source_order}
    destinations = set(topology["rules"].get("allowed_node_types_as_destination", ["zone", "exit"]))
    exits = set(topology["external_exits"])
    for s in ranked:
        ranked[s] = [
            r
            for r in ranked[s]
            if (
                "exit"
                if r["target_id"] in exits or str(r["target_id"]).upper().startswith("E")
                else "zone"
            )
            in destinations
        ]
    cost_map = {(s, str(r["target_id"])): int(r["total_cost"]) for s in ranked for r in ranked[s]}

    def ordering(actions: list[dict[str, Any]]) -> tuple[Any, ...]:
        flows = {
            (a["source_id"], a["target_id"]): a["move_count"] for a in canonical_actions(actions)
        }
        total = sum(q * cost_map.get((s, t), 0) for (s, t), q in flows.items())
        priorities = tuple(
            -flows.get((s, str(r["target_id"])), 0) for s in source_order for r in ranked[s]
        )
        return total, priorities, checksum(canonical_actions(actions))

    original = clean_actions(planner._decide_actions(topology, observation, risk_threshold))
    beam: list[list[dict[str, Any]]] = [[]]
    for source in source_order:
        cancel_check()
        quantity = int(requested[source]["requested_move_count"])
        targets = [str(r["target_id"]) for r in ranked[source]]
        expanded: dict[str, list[dict[str, Any]]] = {}
        for prefix in beam:
            incoming: dict[str, int] = defaultdict(int)
            outgoing: dict[str, int] = defaultdict(int)
            for a in prefix:
                incoming[a["target_id"]] += a["move_count"]
                outgoing[a["source_id"]] += a["move_count"]
            available = {
                t: planner._target_remaining_capacity(topology, observation, incoming, outgoing, t)
                for t in targets
            }

            def add(
                distribution: list[tuple[str, int]],
                demand: int = quantity,
                capacity: dict[str, int] = available,
                assigned: list[dict[str, Any]] = prefix,
                from_node: str = source,
                results: dict[str, list[dict[str, Any]]] = expanded,
            ) -> None:
                if sum(q for _, q in distribution) != demand or any(
                    q <= 0 or q > capacity[t] for t, q in distribution
                ):
                    return
                actions = canonical_actions(
                    assigned
                    + [
                        {"source_id": from_node, "target_id": t, "move_count": q}
                        for t, q in distribution
                    ]
                )
                results[checksum(actions)] = actions

            for t in targets:
                add([(t, quantity)])
            for a, b in itertools.combinations(targets, 2):
                for fraction in (0.25, 0.5, 0.75):
                    count = planner._round_half_up(quantity * fraction)
                    add([(a, count), (b, quantity - count)])
            for sequence in (targets, list(reversed(targets))):
                for shift in range(len(sequence)):
                    remaining = quantity
                    distribution = []
                    for t in sequence[shift:] + sequence[:shift]:
                        count = min(remaining, available[t])
                        if count:
                            distribution.append((t, count))
                            remaining -= count
                        if not remaining:
                            break
                    if not remaining:
                        add(distribution)
        beam = sorted(expanded.values(), key=ordering)[:limit]
        if not beam:
            break
    feasible = {
        checksum(a): a
        for a in beam
        if demand_assessment(requested, a)["complete"]
        and planner._validate_actions(topology, observation, a)["valid"]
    }
    original_canonical = canonical_actions(original)
    original_eligible = (
        demand_assessment(requested, original)["complete"]
        and planner._validate_actions(topology, observation, original)["valid"]
    )
    if original_eligible:
        feasible[checksum(original_canonical)] = original_canonical
    ordered = sorted(feasible.values(), key=ordering)
    kept = ordered[:limit]
    if original_eligible and original_canonical not in kept:
        kept = sorted(ordered[: limit - 1] + [original_canonical], key=ordering)
    candidates = [
        {
            "candidate_id": checksum(a),
            "actions": a,
            "weighted_cost": ordering(a)[0],
            "is_original_m6": a == original_canonical,
        }
        for a in kept
    ]
    return (
        candidates,
        original,
        {
            "requested": requested,
            "source_priority_order": source_order,
            "original_eligible": bool(original_eligible),
            "candidate_checksum": checksum(candidates),
        },
    )


def build_sample_indexes(
    topology: dict[str, Any], samples: list[dict[str, int]]
) -> dict[str, tuple[list[int], list[int]]]:
    """Build reusable sorted-value/prefix-bitset indexes for one sample pool."""
    if not samples:
        raise ValueError("Population samples must be nonempty")
    indexes: dict[str, tuple[list[int], list[int]]] = {}
    nodes = set(topology["capacity_by_node"]) | set(topology["source_nodes"])
    for node in nodes:
        pairs = sorted((int(sample.get(node, 0)), i) for i, sample in enumerate(samples))
        masks = [0]
        for _, i in pairs:
            masks.append(masks[-1] | (1 << i))
        indexes[node] = ([v for v, _ in pairs], masks)
    return indexes


def candidate_pass_counts_from_indexes(
    planner: Decoupled2StageExperimentUseCase,
    topology: dict[str, Any],
    samples: list[dict[str, int]],
    candidates: list[dict[str, Any]],
    indexes: dict[str, tuple[list[int], list[int]]],
    cancel_check: Callable[[], None] = lambda: None,
) -> list[int]:
    """Evaluate exact M7 semantics using a precomputed sample index."""
    if not samples:
        raise ValueError("Population samples must be nonempty")
    nodes = set(topology["capacity_by_node"]) | set(topology["source_nodes"])
    exits = set(topology["external_exits"])
    static_flags = (
        "invalid_output",
        "topology_violation",
        "unknown_target_violation",
        "forbidden_target_violation",
        "flow_conservation_violation",
    )
    results = []
    for candidate in candidates:
        cancel_check()
        actions = candidate["actions"]
        check = planner._validate_actions(topology, samples[0], actions)
        if any(check[flag] for flag in static_flags):
            results.append(0)
            continue
        incoming: dict[str, int] = defaultdict(int)
        outgoing: dict[str, int] = defaultdict(int)
        for a in actions:
            incoming[a["target_id"]] += a["move_count"]
            outgoing[a["source_id"]] += a["move_count"]
        mask = (1 << len(samples)) - 1
        for node in nodes:
            if (node in exits or node not in topology["capacity_by_node"]) and not outgoing[node]:
                continue
            values, prefixes = indexes[node]
            lower = outgoing[node]
            if node not in exits and node in topology["capacity_by_node"]:
                lower = outgoing[node] - incoming[node]
                if outgoing[node]:
                    lower = max(lower, outgoing[node])
                upper = (
                    int(topology["capacity_by_node"].get(node, 0)) + outgoing[node] - incoming[node]
                )
                hi = bisect.bisect_right(values, upper)
            else:
                hi = len(values)
            lo = bisect.bisect_left(values, lower)
            mask &= prefixes[hi] ^ prefixes[lo] if hi >= lo else 0
            if not mask:
                break
        results.append(mask.bit_count())
    return results


def candidate_pass_counts(
    planner: Decoupled2StageExperimentUseCase,
    topology: dict[str, Any],
    samples: list[dict[str, int]],
    candidates: list[dict[str, Any]],
    cancel_check: Callable[[], None] = lambda: None,
) -> list[int]:
    """Exact M7 semantics using sample-index bitsets, with no numpy dependency."""
    return candidate_pass_counts_from_indexes(
        planner,
        topology,
        samples,
        candidates,
        build_sample_indexes(topology, samples),
        cancel_check,
    )


def select_candidates(
    candidates: list[dict[str, Any]], counts: list[int], sample_count: int, threshold: float
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if len(candidates) != len(counts):
        raise ValueError("Candidate and safety-score lengths differ")
    required = math.ceil(threshold * sample_count - 1e-12)
    nominal = candidates[0] if candidates else None
    safe = next((a for a, n in zip(candidates, counts, strict=True) if n >= required), None)
    return nominal, safe
