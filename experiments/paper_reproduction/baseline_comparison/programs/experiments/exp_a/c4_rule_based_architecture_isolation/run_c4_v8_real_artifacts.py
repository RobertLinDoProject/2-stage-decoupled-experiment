from __future__ import annotations

"""C4-v8: compare Baseline and Two-Stage on frozen original-project artifacts.

Route A compares the published Li-inspired 1,000-world Monte-Carlo safety
validator with an exact, rule-based two-stage decomposition while holding the
observation, topology, Original-M6 action, residual calibration artifact,
threshold, and M7 safety truth fixed.

Route B compares the published two-stage controlled fault attribution with the
diagnostic output available to an undecomposed end-to-end safety gate.
"""

import bisect
import csv
import hashlib
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from typing import Any


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = HERE / "outputs"
RUN_ID = "decoupled-2-stage-20260807T174811035498Z-d772caee"
LI_JOB_ID = "li-5c3553c7698a44c3"
FAULT_JOB_ID = "fault-befadf3bee90"
FAULT_REVISION = "20260930T001941-862cba58"
RUN_ROOT = ROOT / "storage" / "published" / "runs" / RUN_ID
LI_ROOT = RUN_ROOT / "li_baseline" / LI_JOB_ID
COMMON_CSV = (
    ROOT
    / "storage"
    / "validation"
    / "common_decision_evaluation_bridge_v2"
    / "common_candidate_assessment.csv"
)
FAULT_JSON = (
    RUN_ROOT
    / "fault_attribution"
    / FAULT_JOB_ID
    / "evaluation_revisions"
    / FAULT_REVISION
    / "formal_evaluation.json"
)
SAFETY_THRESHOLD = 0.95
BOOTSTRAP_ITERATIONS = 1000
BOOTSTRAP_SEED = 114


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def checksum(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def as_bool(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def json_safe(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    return value


def seed_value(root_seed: int, *parts: Any) -> int:
    digest = hashlib.sha256(
        ":".join([str(root_seed), *[str(part) for part in parts]]).encode()
    ).hexdigest()
    return int(digest[:16], 16) % ((2**63) - 1)


def natural_key(value: str) -> tuple[int, str]:
    digits = "".join(character for character in value if character.isdigit())
    return (int(digits) if digits else 10**9, value)


def rebuild_observation(
    truth: dict[str, int], residual_pool: list[float], seed: int
) -> dict[str, int]:
    rng = random.Random(seed)
    observation: dict[str, int] = {}
    for node_id, value in truth.items():
        residual = float(rng.choice(residual_pool))
        observation[node_id] = max(0, math.floor(float(value) + residual + 0.5))
    return observation


def selected_residual_pool(calibration: dict[str, Any], observed: int) -> list[float]:
    index = bisect.bisect_left(calibration["cuts"], observed)
    selected = calibration["bins"][index]
    pool = calibration["all"] if len(selected) < calibration["minimum_bin_size"] else selected
    if not pool:
        raise ValueError("Calibration residual pool is empty")
    return sorted(float(value) for value in pool)


def interval_probability(
    sorted_residuals: list[float], observed: int, lower: int, upper: int | None
) -> float:
    """P(lower <= max(0, floor(observed - residual + .5)) <= upper)."""
    if upper is not None and upper < 0:
        return 0.0
    effective_lower = max(0, int(lower))
    if upper is not None and effective_lower > upper:
        return 0.0
    # The lower residual bound is open; the upper residual bound is closed.
    low_residual = -math.inf if upper is None else observed - upper - 0.5
    high_residual = math.inf if effective_lower == 0 else observed + 0.5 - effective_lower
    lo_index = 0 if math.isinf(low_residual) else bisect.bisect_right(
        sorted_residuals, low_residual
    )
    hi_index = len(sorted_residuals) if math.isinf(high_residual) else bisect.bisect_right(
        sorted_residuals, high_residual
    )
    return max(0, hi_index - lo_index) / len(sorted_residuals)


def static_action_valid(topology: dict[str, Any], actions: list[dict[str, Any]]) -> bool:
    capacities = topology["capacity_by_node"]
    sources = set(topology["source_nodes"])
    exits = set(topology["external_exits"])
    allowed = set(topology["rules"].get("allowed_node_types_as_destination", ["zone", "exit"]))
    adjacency = topology["adjacency"]
    outgoing = 0
    incoming = 0
    for action in actions:
        source = action.get("source_id")
        target = action.get("target_id")
        count = action.get("move_count")
        if (
            not isinstance(source, str)
            or not isinstance(target, str)
            or not isinstance(count, int)
            or count <= 0
            or source not in sources
            or target not in capacities
            or target not in adjacency.get(source, [])
        ):
            return False
        target_type = "exit" if target in exits or target.upper().startswith("E") else "zone"
        if target_type not in allowed:
            return False
        outgoing += count
        incoming += count
    return outgoing == incoming


def exact_two_stage_score(
    topology: dict[str, Any],
    observation: dict[str, int],
    actions: list[dict[str, Any]],
    calibration: dict[str, Any],
) -> dict[str, float | bool]:
    """Exact empirical Stage-I probability followed by a Stage-II hard gate."""
    hard_valid = static_action_valid(topology, actions)
    incoming: dict[str, int] = defaultdict(int)
    outgoing: dict[str, int] = defaultdict(int)
    for action in actions:
        if isinstance(action.get("source_id"), str) and isinstance(action.get("target_id"), str):
            count = int(action.get("move_count") or 0)
            outgoing[action["source_id"]] += count
            incoming[action["target_id"]] += count

    nodes = set(topology["capacity_by_node"]) | set(topology["source_nodes"])
    exits = set(topology["external_exits"])
    node_probabilities: list[float] = []
    for node in sorted(nodes, key=natural_key):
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
            probability = 1.0 if max(0, lower) <= 0 and (upper is None or 0 <= upper) else 0.0
        else:
            probability = interval_probability(
                selected_residual_pool(calibration, observed), observed, lower, upper
            )
        node_probabilities.append(probability)

    stage_i_p_safe = math.prod(node_probabilities) if node_probabilities else 1.0
    stage_ii_p_safe = 1.0 if hard_valid else 0.0
    p_safe = stage_i_p_safe * stage_ii_p_safe
    return {
        "stage_i_p_safe": stage_i_p_safe,
        "stage_ii_p_safe": stage_ii_p_safe,
        "p_safe": p_safe,
        "rP": 1.0 - stage_i_p_safe,
        "rD": 1.0 - stage_ii_p_safe,
        "unsafe_score": 1.0 - p_safe,
        "hard_valid": hard_valid,
    }


def average_ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    start = 0
    while start < len(values):
        end = start + 1
        while end < len(values) and values[order[end]] == values[order[start]]:
            end += 1
        tied_rank = (start + 1 + end) / 2.0
        for index in order[start:end]:
            ranks[index] = tied_rank
        start = end
    return ranks


def auroc(labels: list[int], scores: list[float]) -> float:
    positives = sum(labels)
    negatives = len(labels) - positives
    if not positives or not negatives:
        return math.nan
    ranks = average_ranks(scores)
    positive_rank_sum = sum(rank for rank, label in zip(ranks, labels, strict=True) if label == 1)
    return (positive_rank_sum - positives * (positives + 1) / 2) / (positives * negatives)


def average_precision(labels: list[int], scores: list[float]) -> float:
    positives = sum(labels)
    if not positives:
        return math.nan
    order = sorted(range(len(scores)), key=lambda index: -scores[index])
    cumulative_positive = 0
    cumulative_count = 0
    precision_sum = 0.0
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and scores[order[end]] == scores[order[start]]:
            end += 1
        block_positive = sum(labels[index] for index in order[start:end])
        cumulative_positive += block_positive
        cumulative_count += end - start
        precision_sum += block_positive * cumulative_positive / cumulative_count
        start = end
    return precision_sum / positives


def binary_metrics(labels: list[int], scores: list[float], threshold: float) -> dict[str, Any]:
    predictions = [int(score > threshold) for score in scores]
    tp = sum(prediction == 1 and label == 1 for prediction, label in zip(predictions, labels, strict=True))
    fp = sum(prediction == 1 and label == 0 for prediction, label in zip(predictions, labels, strict=True))
    fn = sum(prediction == 0 and label == 1 for prediction, label in zip(predictions, labels, strict=True))
    tn = sum(prediction == 0 and label == 0 for prediction, label in zip(predictions, labels, strict=True))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    specificity = tn / (tn + fp) if tn + fp else 0.0
    return {
        "n": len(labels),
        "positive_unsafe": sum(labels),
        "negative_safe": len(labels) - sum(labels),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "accuracy": (tp + tn) / len(labels),
        "precision": precision,
        "recall": recall,
        "specificity": specificity,
        "balanced_accuracy": (recall + specificity) / 2,
        "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
        "auroc": auroc(labels, scores),
        "auprc": average_precision(labels, scores),
        "unsafe_acceptance_rate": fn / sum(labels) if sum(labels) else 0.0,
        "predicted_unsafe_rate": sum(predictions) / len(predictions),
    }


def metric_deltas(
    labels: list[int], baseline: list[float], two_stage: list[float], threshold: float
) -> dict[str, float]:
    base = binary_metrics(labels, baseline, threshold)
    two = binary_metrics(labels, two_stage, threshold)
    return {
        key: float(two[key]) - float(base[key])
        for key in ("accuracy", "precision", "recall", "f1", "auroc", "auprc")
    }


def cluster_bootstrap(
    labels: list[int],
    baseline: list[float],
    two_stage: list[float],
    groups: list[str],
    threshold: float,
) -> dict[str, Any]:
    grouped: dict[str, list[int]] = defaultdict(list)
    for index, group in enumerate(groups):
        grouped[group].append(index)
    group_indexes = list(grouped.values())
    rng = random.Random(BOOTSTRAP_SEED)
    samples: dict[str, list[float]] = defaultdict(list)
    for _ in range(BOOTSTRAP_ITERATIONS):
        chosen = [rng.randrange(len(group_indexes)) for _ in group_indexes]
        indexes = [item for index in chosen for item in group_indexes[index]]
        delta = metric_deltas(
            [labels[index] for index in indexes],
            [baseline[index] for index in indexes],
            [two_stage[index] for index in indexes],
            threshold,
        )
        for key, value in delta.items():
            if math.isfinite(value):
                samples[key].append(value)
    point = metric_deltas(labels, baseline, two_stage, threshold)
    return {
        key: {
            "value": point[key],
            "lower": quantile(values, 0.025),
            "upper": quantile(values, 0.975),
            "iterations": len(values),
        }
        for key, values in samples.items()
    }


def quantile(values: list[float], probability: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    low = math.floor(position)
    high = math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def pearson(left: list[float], right: list[float]) -> float:
    left_mean = sum(left) / len(left)
    right_mean = sum(right) / len(right)
    numerator = sum(
        (a - left_mean) * (b - right_mean) for a, b in zip(left, right, strict=True)
    )
    left_scale = math.sqrt(sum((value - left_mean) ** 2 for value in left))
    right_scale = math.sqrt(sum((value - right_mean) ** 2 for value in right))
    return numerator / (left_scale * right_scale) if left_scale and right_scale else math.nan


def exact_mcnemar_p(baseline_correct: list[bool], two_stage_correct: list[bool]) -> float:
    baseline_only = sum(base and not two for base, two in zip(baseline_correct, two_stage_correct, strict=True))
    two_stage_only = sum(not base and two for base, two in zip(baseline_correct, two_stage_correct, strict=True))
    n = baseline_only + two_stage_only
    if not n:
        return 1.0
    tail = min(baseline_only, two_stage_only)
    log_terms = [
        math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1) - n * math.log(2)
        for k in range(tail + 1)
    ]
    largest = max(log_terms)
    log_probability = largest + math.log(sum(math.exp(value - largest) for value in log_terms))
    return min(1.0, 2.0 * math.exp(log_probability))


def grouped_metrics(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    values = sorted({str(row[key]) for row in rows})
    for value in values:
        subset = [row for row in rows if str(row[key]) == value]
        labels = [int(row["unsafe_truth"]) for row in subset]
        baseline = [float(row["baseline_unsafe_score"]) for row in subset]
        two_stage = [float(row["two_stage_unsafe_score"]) for row in subset]
        result[value] = {
            "Li_UQ_Baseline": binary_metrics(labels, baseline, 1.0 - SAFETY_THRESHOLD),
            "Two_Stage": binary_metrics(labels, two_stage, 1.0 - SAFETY_THRESHOLD),
        }
    return result


def route_b_summary(formal: dict[str, Any]) -> dict[str, Any]:
    failure = formal["overall"]["failure_classification"]
    classes = failure["classes"]
    total = int(failure["case_count"])
    d_support = int(classes["D"]["support"])
    baseline_precision = d_support / total
    baseline_f1_d = 2 * baseline_precision / (1 + baseline_precision)
    two_stage_accuracy = float(formal["conditional_failure_set"]["diagnosis_accuracy"]["value"])
    two_stage_macro_f1 = float(failure["macro_f1"]["value"])
    baseline_accuracy = baseline_precision
    baseline_macro_f1 = baseline_f1_d / 3
    two_stage_only = int(classes["P"]["tp"]) + int(classes["PD"]["tp"])
    baseline_only = int(classes["D"]["fn"])
    both_correct = int(classes["D"]["tp"])
    both_wrong = total - two_stage_only - baseline_only - both_correct
    return {
        "definition": (
            "Conditional on a true system failure. The undecomposed baseline has only its final "
            "failure gate, so it emits D for every failure; the published Two-Stage diagnostic "
            "uses separate perception and decision counterfactual validations."
        ),
        "case_count": total,
        "known_label_support": {label: int(classes[label]["support"]) for label in ("P", "D", "PD")},
        "Baseline_single_gate": {
            "accuracy": baseline_accuracy,
            "macro_f1": baseline_macro_f1,
            "class_metrics": {
                "P": {"precision": 0.0, "recall": 0.0, "f1": 0.0},
                "D": {"precision": baseline_precision, "recall": 1.0, "f1": baseline_f1_d},
                "PD": {"precision": 0.0, "recall": 0.0, "f1": 0.0},
            },
        },
        "Two_Stage": {
            "accuracy": two_stage_accuracy,
            "accuracy_ci": formal["conditional_failure_set"]["bootstrap"],
            "macro_f1": two_stage_macro_f1,
            "macro_f1_ci": failure["macro_f1"]["confidence_interval"],
            "class_metrics": {
                label: {
                    "precision": float(classes[label]["precision"]["value"]),
                    "recall": float(classes[label]["recall"]["value"]),
                    "f1": float(classes[label]["f1"]["value"]),
                }
                for label in ("P", "D", "PD")
            },
            "confusion_matrix": failure["confusion_matrix"],
        },
        "delta_TwoStage_minus_Baseline": {
            "accuracy": two_stage_accuracy - baseline_accuracy,
            "macro_f1": two_stage_macro_f1 - baseline_macro_f1,
        },
        "paired_accuracy_counts": {
            "both_correct": both_correct,
            "TwoStage_only_correct": two_stage_only,
            "Baseline_only_correct": baseline_only,
            "both_wrong": both_wrong,
        },
        "mcnemar_exact_two_sided_p": exact_mcnemar_p(
            [True] * baseline_only + [False] * two_stage_only,
            [False] * baseline_only + [True] * two_stage_only,
        ),
    }


def format_metric(value: float) -> str:
    return "NA" if not math.isfinite(value) else f"{value:.4f}"


def markdown_table(route: dict[str, Any]) -> str:
    lines = [
        "| 方法 | Accuracy | Precision | Recall | F1 | AUROC | AUPRC | Unsafe acceptance |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, key in (("Li-like UQ Baseline", "Li_UQ_Baseline"), ("Two-Stage", "Two_Stage")):
        metric = route[key]
        lines.append(
            f"| {label} | {format_metric(metric['accuracy'])} | {format_metric(metric['precision'])} "
            f"| {format_metric(metric['recall'])} | {format_metric(metric['f1'])} "
            f"| {format_metric(metric['auroc'])} | {format_metric(metric['auprc'])} "
            f"| {format_metric(metric['unsafe_acceptance_rate'])} |"
        )
    return "\n".join(lines)


def write_report(summary: dict[str, Any], output_dir: Path) -> str:
    route_a = summary["route_A_safety_validation"]
    route_b = summary["route_B_fault_attribution"]
    delta = route_a["paired_delta_TwoStage_minus_Baseline"]
    bdelta = route_b["delta_TwoStage_minus_Baseline"]
    route_a_p = route_a["mcnemar_exact_two_sided_p"]
    route_b_p = route_b["mcnemar_exact_two_sided_p"]
    route_a_p_text = "<1e-300" if route_a_p == 0.0 else f"{route_a_p:.3g}"
    route_b_p_text = "<1e-300" if route_b_p == 0.0 else f"{route_b_p:.3g}"
    report = f"""# C4-v8：原專案資料的 Baseline vs Two-Stage 實驗

## 結論

This analysis uses frozen artifacts from the project rather than an independently generated test set. It has two complementary evidence streams:

1. **Route A（representative uncertainty-propagation / safety-validation）**：比較 Li-like 1,000 possible worlds Baseline 與規則式 Two-Stage；兩者讀取相同 held-out observation、M3 topology、Original M6 action、校準 residual 與 M7 truth。
2. **Route B（controlled fault attribution）**：以已知 P／D／PD failure-source labels 評估單一 final gate Baseline 與 Two-Stage decomposition 的診斷能力。

Route A 的結果不能解讀為重新規劃 action 的改善，因為 action 被刻意固定；它只測安全驗證器。Route B 才直接測「能否分開 perception failure 與 decision failure」。

## 實驗單位與資料流

| 階段 | 使用資料 | 是否可進入方法 | 用途 |
|---|---|---:|---|
| Calibration | M1 calibration residuals（251 個跨模型分組 sample IDs） | 是 | 建立各 perception model 的 empirical error bins |
| Evaluation observation | M4 scenario 加上 M1 evaluation residuals（65 個 sample IDs） | 是 | 模擬系統在部署時真正看見的人數 |
| Decision | M3 topology/rules + Original M6 action | 是 | 兩方法都驗證同一個 action |
| Safety truth | M7 `gt_effective_success` | 否，只在評分揭露 | 計算 accuracy/precision/recall/F1/AUC |
| Source truth | P／D／PD known labels | 否，只在評分揭露 | 計算 diagnosis accuracy 與 Macro-F1 |

每一筆比較單位是 `(topology, scenario, perception model, regime)`。原 job 有 13,500 筆；其中 13,439 筆具有可共同比較的完整 Original M6 action。所有數值均使用固定 threshold，沒有用 test labels 搜尋門檻，也沒有訓練機器學習分類器。

## Route A：同資料、同 action 的 safety-validation

有效配對樣本：**{route_a['case_count']:,}**；安全門檻：`p_safe >= {SAFETY_THRESHOLD:.2f}`；unsafe 為正類。

{markdown_table(route_a)}

Two-Stage − Baseline 的 paired delta：Accuracy **{delta['accuracy']['value']:+.4f}**（95% cluster bootstrap CI {delta['accuracy']['lower']:+.4f} 至 {delta['accuracy']['upper']:+.4f}）、F1 **{delta['f1']['value']:+.4f}**、AUROC **{delta['auroc']['value']:+.4f}**、AUPRC **{delta['auprc']['value']:+.4f}**。Accuracy 配對為 Two-Stage-only correct={route_a['paired_accuracy_counts']['TwoStage_only_correct']:,}、Baseline-only correct={route_a['paired_accuracy_counts']['Baseline_only_correct']:,}，McNemar p={route_a_p_text}；因此 Accuracy/F1 的小幅差異不能宣稱顯著，但 AUROC/AUPRC 的 cluster CI 不跨 0。

此處 Baseline 的 `p_safe` 是 1,000 次 Monte-Carlo world 中通過 M7-like capacity／source-underflow 規則的比例。Two-Stage 不訓練分類器：Stage I 直接用相同 empirical residual pool 計算各節點安全機率並依原方法的 node-independence assumption 相乘；Stage II 再執行 topology／輸出格式／flow conservation hard gate。最後 `p_safe = p_stage1 × p_stage2`。

形式化地，Baseline 為 `p_B = (1/K) Σ I[V(X_k, D)=pass]`，其中 `K=1000`；Two-Stage 為 `p_P = Π_z P[V_z(X_z, D)=pass]`、`p_D = I[hard_rule(D)=pass]`、`p_T = p_P × p_D`。兩者都用 `p_safe >= 0.95` 判定 safe。正類定義為 unsafe，因此 report 中的 precision、recall、F1、AUROC、AUPRC 都是在辨識不安全 action。

要特別注意：common candidate 建立時已要求 action 在 observed count 下合法，所以本批 13,439 筆的 Stage-II hard gate 全數通過、`rD=0`。也就是說，Route A 的小幅差距主要來自「1,000-world Monte-Carlo 近似」對「相同 empirical distribution 的精確機率」，**不能單獨拿來宣稱 decision decomposition 的優勢**。兩組 unsafe scores 的 Pearson correlation 為 {route_a['score_agreement']['pearson_correlation']:.6f}，也驗證它們量測的是同一安全概念。

## Route B：known failure-source labels 的診斷比較

條件式 failure set：**{route_b['case_count']:,}** 筆；P={route_b['known_label_support']['P']:,}、D={route_b['known_label_support']['D']:,}、PD={route_b['known_label_support']['PD']:,}。

| 方法 | Diagnosis accuracy | Macro-F1 |
|---|---:|---:|
| Single-gate Baseline | {route_b['Baseline_single_gate']['accuracy']:.4f} | {route_b['Baseline_single_gate']['macro_f1']:.4f} |
| Two-Stage | {route_b['Two_Stage']['accuracy']:.4f} | {route_b['Two_Stage']['macro_f1']:.4f} |
| Two-Stage − Baseline | {bdelta['accuracy']:+.4f} | {bdelta['macro_f1']:+.4f} |

Baseline 只有最終 failure gate，對已發生失敗的樣本只能回報 decision/end-to-end failure，因此固定輸出 D；這不是刻意把規則寫壞，而是「未解耦系統」可觀察資訊的限制。Two-Stage 則使用四個受控反事實驗證結果做 P／D／PD 診斷；known labels 僅在最後評分時揭露。配對結果中，Two-Stage-only correct={route_b['paired_accuracy_counts']['TwoStage_only_correct']:,}、Baseline-only correct={route_b['paired_accuracy_counts']['Baseline_only_correct']:,}，McNemar exact two-sided p={route_b_p_text}。

Two-Stage 各類別：P F1={route_b['Two_Stage']['class_metrics']['P']['f1']:.4f}、D F1={route_b['Two_Stage']['class_metrics']['D']['f1']:.4f}、PD F1={route_b['Two_Stage']['class_metrics']['PD']['f1']:.4f}。PD recall 仍只有 {route_b['Two_Stage']['class_metrics']['PD']['recall']:.4f}，所以本實驗支持「顯著提升可診斷性」，但不支持「已完美解耦」或「普遍優於所有 baseline」。

Route B 取自既有 108,000 筆受控介入結果中的 37,433 筆真實 failure 且可診斷案例。Two-Stage 對原 observation/action、修復 perception、修復 decision，以及兩者皆修復的結果進行反事實比對，再輸出 P、D 或 PD；診斷函式執行時不讀 known label。Baseline 沒有 stage-specific intermediate state，雖能看到 final failure，卻無法觀察是哪一階段造成，因此其唯一可識別輸出是 D/end-to-end failure。這正是 Route B 差距代表的內容。

## 兩個系統實際讀到什麼

- 共同輸入：M3 topology/rules、由 M4 scenario truth 搭配 M1 held-out residual 重建的 evaluation observation、固定 Original M6 action。
- Baseline 額外讀取：以 M1 calibration partition 建立的 residual bins；用 1,000 次抽樣估計 action 的 `p_safe`。
- Two-Stage Route A 額外讀取：同一份 residual bins；Stage I 計算不確定人口造成的 capacity/source-underflow risk，Stage II 驗證 action 本身的 hard-rule risk。
- M7 `gt_effective_success` 僅在 score 產生完成後當 safety truth；P／D／PD labels 僅在 Route B 計分時使用。

## 資料完整性與限制

- Observation checksum 一致：{summary['integrity']['observation_checksum_matches']:,}/{summary['integrity']['common_rows']:,}。
- Original M6 action checksum 一致：{summary['integrity']['action_checksum_matches']:,}/{summary['integrity']['common_rows']:,}。
- Calibration/evaluation 依 `sample_id` 跨模型分組切割，重疊數：{summary['integrity']['split_overlap_count']}。
- 原 job 的 13,500 筆中有 61 筆 Original M6 candidate 不完整，依預先建立的 common bridge 排除；不是看結果後刪除。
- M1 residual 來自原 perception benchmark；M4 情境本身是系統生成的受控 scenario，不是現場人流量測。
- Route A 的 Two-Stage 精確乘積沿用原 Li-like baseline 的節點獨立假設。若真實節點誤差相關，機率可能失準。
- Route A 的 Stage-II gate 因 common-candidate 預篩而沒有失敗案例；它不能提供 decision gate 的辨識率。
- Route B 是 offline controlled diagnostic；因反事實替換需要 M4 truth，它不是部署時可直接執行的 ground-truth-free classifier。

## 可重現檔案

- `experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v8_real_artifacts.py`
- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v8_real_results.csv`
- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v8_real_summary.json`
"""
    (output_dir / "c4_v8_real_report.md").write_text(report, encoding="utf-8")
    return report


def main(
    *,
    source_root: Path = RUN_ROOT,
    li_job_id: str = LI_JOB_ID,
    fault_evaluation: Path = FAULT_JSON,
    common_csv: Path = COMMON_CSV,
    output_dir: Path = OUT,
    write_legacy_report: bool = True,
) -> dict[str, Any]:
    li_root = source_root / "li_baseline" / li_job_id
    output_dir.mkdir(parents=True, exist_ok=True)
    inputs = load_json(li_root / "inputs.json")
    split = load_json(li_root / "split_manifest.json")
    formal = load_json(fault_evaluation)
    schedule = {case["source_trial_id"]: case for case in inputs["schedule"]}

    assignments = split["assignments"]
    calibration_ids = {row["sample_id"] for row in assignments if row["partition"] == "calibration"}
    evaluation_ids = {row["sample_id"] for row in assignments if row["partition"] == "evaluation"}
    overlap = calibration_ids & evaluation_ids
    if overlap:
        raise ValueError(f"Calibration/evaluation leakage: {len(overlap)} sample IDs")

    rows: list[dict[str, Any]] = []
    observation_matches = 0
    action_matches = 0
    static_matches = 0
    with common_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        for source in csv.DictReader(handle):
            case = schedule[source["source_trial_id"]]
            scenario = inputs["scenarios"][case["scenario_id"]]
            truth = {
                str(key): int(value) for key, value in scenario["scenario_gt_population"].items()
            }
            truth = dict(sorted(truth.items(), key=lambda item: natural_key(item[0])))
            observation_seed = seed_value(
                inputs["parameters"]["seed"],
                "li_baseline_v1",
                "evaluation_observation",
                case["source_pair_id"],
            )
            observation = rebuild_observation(
                truth,
                inputs["evaluation"][f"{case['model_id']}|{case['regime']}"],
                observation_seed,
            )
            if checksum(observation) == source["observation_checksum"]:
                observation_matches += 1
            else:
                raise ValueError(f"Observation checksum mismatch: {source['source_trial_id']}")
            actions = json.loads(source["actions_json"])
            if checksum(actions) == source["action_checksum"] and as_bool(
                source["action_match_original_m6"]
            ):
                action_matches += 1
            else:
                raise ValueError(f"Action checksum mismatch: {source['source_trial_id']}")

            topology = inputs["topologies"][case["topology_id"]]
            score = exact_two_stage_score(
                topology, observation, actions, inputs["calibration"][case["model_id"]]
            )
            if bool(score["hard_valid"]) == as_bool(source["observed_d_level_valid"]):
                static_matches += 1
            else:
                raise ValueError(f"Stage-II validation mismatch: {source['source_trial_id']}")

            baseline_p_safe = float(source["li_estimated_p_safe"])
            rows.append(
                {
                    "source_trial_id": source["source_trial_id"],
                    "source_pair_id": source["source_pair_id"],
                    "scenario_id": source["scenario_id"],
                    "topology_id": source["topology_id"],
                    "model_id": source["model_id"],
                    "regime": source["regime"],
                    "observation_checksum": source["observation_checksum"],
                    "action_checksum": source["action_checksum"],
                    "unsafe_truth": int(not as_bool(source["gt_effective_success"])),
                    "baseline_p_safe": baseline_p_safe,
                    "baseline_unsafe_score": 1.0 - baseline_p_safe,
                    "baseline_predicted_unsafe": int(baseline_p_safe < SAFETY_THRESHOLD),
                    "two_stage_stage_i_p_safe": float(score["stage_i_p_safe"]),
                    "two_stage_stage_ii_p_safe": float(score["stage_ii_p_safe"]),
                    "two_stage_p_safe": float(score["p_safe"]),
                    "two_stage_rP": float(score["rP"]),
                    "two_stage_rD": float(score["rD"]),
                    "two_stage_unsafe_score": float(score["unsafe_score"]),
                    "two_stage_predicted_unsafe": int(float(score["p_safe"]) < SAFETY_THRESHOLD),
                }
            )

    labels = [int(row["unsafe_truth"]) for row in rows]
    baseline_scores = [float(row["baseline_unsafe_score"]) for row in rows]
    two_stage_scores = [float(row["two_stage_unsafe_score"]) for row in rows]
    threshold = 1.0 - SAFETY_THRESHOLD
    baseline_metrics = binary_metrics(labels, baseline_scores, threshold)
    two_stage_metrics = binary_metrics(labels, two_stage_scores, threshold)
    baseline_correct = [
        int(score > threshold) == label
        for score, label in zip(baseline_scores, labels, strict=True)
    ]
    two_stage_correct = [
        int(score > threshold) == label
        for score, label in zip(two_stage_scores, labels, strict=True)
    ]
    paired_counts = {
        "both_correct": sum(base and two for base, two in zip(baseline_correct, two_stage_correct, strict=True)),
        "TwoStage_only_correct": sum(not base and two for base, two in zip(baseline_correct, two_stage_correct, strict=True)),
        "Baseline_only_correct": sum(base and not two for base, two in zip(baseline_correct, two_stage_correct, strict=True)),
        "both_wrong": sum(not base and not two for base, two in zip(baseline_correct, two_stage_correct, strict=True)),
    }
    groups = [f"{row['topology_id']}|{row['scenario_id']}" for row in rows]
    bootstrap = cluster_bootstrap(
        labels, baseline_scores, two_stage_scores, groups, threshold
    )

    route_a = {
        "definition": "Fixed observation, Original-M6 action, topology, calibration and M7 truth.",
        "case_count": len(rows),
        "safety_threshold_p_safe": SAFETY_THRESHOLD,
        "positive_class": "unsafe / gt_effective_success=false",
        "Li_UQ_Baseline": baseline_metrics,
        "Two_Stage": two_stage_metrics,
        "paired_delta_TwoStage_minus_Baseline": bootstrap,
        "paired_accuracy_counts": paired_counts,
        "mcnemar_exact_two_sided_p": exact_mcnemar_p(baseline_correct, two_stage_correct),
        "score_agreement": {
            "pearson_correlation": pearson(baseline_scores, two_stage_scores),
            "mean_absolute_difference": sum(
                abs(base - two) for base, two in zip(baseline_scores, two_stage_scores, strict=True)
            )
            / len(rows),
            "maximum_absolute_difference": max(
                abs(base - two) for base, two in zip(baseline_scores, two_stage_scores, strict=True)
            ),
        },
        "strata": {
            "topology": grouped_metrics(rows, "topology_id"),
            "model": grouped_metrics(rows, "model_id"),
            "regime": grouped_metrics(rows, "regime"),
        },
    }

    source_verification: dict[str, Any] = {}
    for relative, expected in inputs["source_checksums"].items():
        path = source_root / relative
        source_verification[relative] = {
            "exists": path.is_file(),
            "expected": expected,
            "actual": sha256_file(path) if path.is_file() else None,
        }
        if not path.is_file() or source_verification[relative]["actual"] != expected:
            raise ValueError(f"Frozen source checksum mismatch: {relative}")

    summary = {
        "experiment": "C4-v8-real-artifacts",
        "status": "SUCCEEDED",
        "source_run_id": source_root.name,
        "li_baseline_job_id": li_job_id,
        "fault_attribution_job_id": formal["job_id"],
        "fault_attribution_revision": fault_evaluation.parent.name,
        "route_A_safety_validation": route_a,
        "route_B_fault_attribution": route_b_summary(formal),
        "integrity": {
            "common_rows": len(rows),
            "observation_checksum_matches": observation_matches,
            "action_checksum_matches": action_matches,
            "stage_ii_validation_matches": static_matches,
            "calibration_sample_id_count": len(calibration_ids),
            "evaluation_sample_id_count": len(evaluation_ids),
            "split_overlap_count": len(overlap),
            "excluded_incomplete_original_candidates": len(inputs["schedule"]) - len(rows),
            "source_verification": source_verification,
            "common_bridge_sha256": sha256_file(common_csv),
            "fault_evaluation_sha256": sha256_file(fault_evaluation),
        },
        "information_policy": {
            "prediction_inputs": [
                "held-out observation reconstructed from M1 evaluation residuals and M4 scenario",
                "M3 topology/rules",
                "fixed Original M6 action",
                "M1 calibration residual artifact",
            ],
            "evaluation_only": ["M7 gt_effective_success", "known P/D/PD failure-source labels"],
            "trained_classifier": False,
        },
        "limitations": [
            "M4 scenarios are controlled generated scenarios, not field crowd measurements.",
            "Route A inherits the Li-like node-independence assumption.",
            "All Route-A common candidates pass the observed-count Stage-II hard gate, so Route A alone cannot estimate decision-gate discrimination.",
            "Route B is an offline controlled diagnostic that uses truth-based counterfactual interventions.",
            "The result does not establish universal dominance or perfect P/D separation.",
        ],
    }
    summary = json_safe(summary)

    result_fields = list(rows[0])
    with (output_dir / "c4_v8_real_results.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=result_fields)
        writer.writeheader()
        writer.writerows(rows)
    (output_dir / "c4_v8_real_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    if write_legacy_report:
        write_report(summary, output_dir)
    return summary


if __name__ == "__main__":
    result = main()
    compact = {
        "status": result["status"],
        "route_A": {
            "n": result["route_A_safety_validation"]["case_count"],
            "baseline": result["route_A_safety_validation"]["Li_UQ_Baseline"],
            "two_stage": result["route_A_safety_validation"]["Two_Stage"],
            "delta": result["route_A_safety_validation"][
                "paired_delta_TwoStage_minus_Baseline"
            ],
        },
        "route_B": result["route_B_fault_attribution"],
        "integrity": {
            key: value
            for key, value in result["integrity"].items()
            if key != "source_verification"
        },
    }
    print(json.dumps(compact, ensure_ascii=False, indent=2, allow_nan=False))
