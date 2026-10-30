"""Exact-source classification on eligible original failures only."""
from __future__ import annotations

import math
import random
from typing import Any

LABELS = ("P", "D", "PD")
OUTPUTS = ("P", "D", "PD", "NO_FAILURE", "UNRESOLVED")
SOURCES = (*LABELS, "NONE")
SIZE = len(SOURCES) * len(OUTPUTS)


def ratio(numerator: int, denominator: int) -> dict[str, Any]:
    return {"status": "available" if denominator else "unavailable",
            "value": numerator / denominator if denominator else None,
            "numerator": numerator, "denominator": denominator,
            **({"reason": "zero_denominator"} if not denominator else {})}


def classify(counts: list[int]) -> dict[str, Any]:
    classes = {}
    for i, label in enumerate(LABELS):
        support = sum(counts[i * 5:(i + 1) * 5])
        predicted = sum(counts[j * 5 + i] for j in range(len(SOURCES)))
        tp = counts[i * 5 + i]
        fp, fn = predicted - tp, support - tp
        classes[label] = {"tp": tp, "fp": fp, "fn": fn, "support": support,
                          "predicted_count": predicted, "precision": ratio(tp, predicted),
                          "recall": ratio(tp, support), "f1": ratio(2 * tp, 2 * tp + fp + fn)}
    f1s = [classes[label]["f1"]["value"] for label in LABELS]
    macro = {"status": "available", "value": sum(f1s) / 3} if all(v is not None for v in f1s) else {
        "status": "unavailable", "value": None, "reason": "undefined_class_f1"}
    return {"definition": "依既有資格判定可計分且原始驗證失敗；完整來源標籤比對，UNRESOLVED 保留為漏判。",
            "labels": list(LABELS), "case_count": sum(counts), "classes": classes, "macro_f1": macro,
            "confusion_matrix": {label: dict(zip(OUTPUTS, counts[i * 5:(i + 1) * 5])) for i, label in enumerate(SOURCES)}}


def flattened(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {**{f"{label}_{name}": result["classes"][label][name]
               for label in LABELS for name in ("precision", "recall", "f1")}, "macro_f1": result["macro_f1"]}


def percentile(values: list[float], p: float) -> float:
    position = (len(values) - 1) * p
    lo = int(position)
    return values[lo] + (values[min(lo + 1, len(values) - 1)] - values[lo]) * (position - lo)


def evaluate(groups: dict[str, list[int]], seed: int = 114, iterations: int = 2000) -> dict[str, Any]:
    vectors = [groups[key] for key in sorted(groups)]
    result = classify([sum(v[i] for v in vectors) for i in range(SIZE)])
    metrics = flattened(result)
    samples: dict[str, list[float]] = {name: [] for name in metrics}
    rng = random.Random(seed)
    if len(vectors) >= 2:
        for _ in range(iterations):
            selected = [vectors[rng.randrange(len(vectors))] for _ in vectors]
            totals = [sum(column) for column in zip(*selected)]
            for name, metric in flattened(classify(totals)).items():
                if metric["value"] is not None:
                    samples[name].append(metric["value"])
    minimum = math.ceil(iterations * 0.95)
    for name, metric in metrics.items():
        values = sorted(samples[name])
        ci: dict[str, Any] = {"status": "unavailable", "lower": None, "upper": None,
                             "seed": seed, "iterations": iterations, "valid_iterations": len(values),
                             "minimum_valid_iterations": minimum, "scenario_group_count": len(vectors)}
        if metric["value"] is None:
            ci["reason"] = metric["reason"]
        elif len(vectors) < 2:
            ci["reason"] = "fewer_than_two_independent_scenario_groups"
        elif len(values) < minimum:
            ci["reason"] = "insufficient_valid_bootstrap_estimates"
        else:
            lower, upper = percentile(values, .025), percentile(values, .975)
            ci.update(status="available", lower=lower, upper=upper, degenerate=lower == upper)
            if lower == upper:
                ci["warning"] = "退化區間不代表沒有不確定性，也不證明能推廣至未知故障。"
        metric["confidence_interval"] = ci
    result["bootstrap_parameters"] = {"seed": seed, "iterations": iterations,
        "resampling_unit": "topology_id + scenario_id; all models, observations and faults stay together",
        "method": "95% percentile", "minimum_valid_iterations": minimum}
    return result
