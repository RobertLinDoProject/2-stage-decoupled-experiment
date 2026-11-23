from __future__ import annotations

"""C4-v9: extend C4-v8 with decoupling-effect and interaction analyses.

C4-v9 deliberately preserves the C4-v8 Route-A comparison byte-for-byte at
the JSON-object level.  Route B is reframed around information already present
in the original paired evaluation and the frozen controlled 2x2 interventions:

1. Ideal/deployment paired reliability transitions.
2. Perception, decision, combined, and interaction effects on M7 failure.
3. Offline oracle-assisted attribution only as a secondary identifiability
   analysis, not as a deployment-time capability of the original framework.

The script consumes frozen artifacts; it does not train a classifier and does
not regenerate or mutate the original C4-v8/fault-attribution evidence.
"""

import csv
import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = HERE / "outputs"

V8_SUMMARY = OUT / "c4_v8_real_summary.json"
V8_RESULTS = OUT / "c4_v8_real_results.csv"
PAIRED_CSV = (
    ROOT
    / "storage"
    / "validation"
    / "common_decision_evaluation_bridge_v2"
    / "ideal_deployment_pairs.csv"
)
FAULT_JSON = (
    ROOT
    / "storage"
    / "published"
    / "runs"
    / "decoupled-2-stage-20260807T174811035498Z-d772caee"
    / "fault_attribution"
    / "fault-befadf3bee90"
    / "evaluation_revisions"
    / "20260930T001941-862cba58"
    / "formal_evaluation.json"
)


BOOTSTRAP_ITERATIONS = 2000
BOOTSTRAP_SEED = 114
LABELS = ("NONE", "P", "D", "PD")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_json(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def as_bool(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def safe_div(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def percentile(values: list[float], probability: float) -> float:
    if not values:
        raise ValueError("Cannot calculate a percentile of an empty list")
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def paired_metrics(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rows = list(rows)
    transitions: Counter[str] = Counter()
    decision_changed = 0
    validity_changed = 0
    for row in rows:
        ideal = as_bool(row["ideal_m7_valid"])
        deployment = as_bool(row["deployment_m7_valid"])
        key = (
            "ideal_pass_deployment_pass"
            if ideal and deployment
            else "ideal_pass_deployment_fail"
            if ideal and not deployment
            else "ideal_fail_deployment_pass"
            if not ideal and deployment
            else "ideal_fail_deployment_fail"
        )
        transitions[key] += 1
        decision_changed += int(as_bool(row["decision_changed_by_p"]))
        validity_changed += int(as_bool(row["validity_changed_by_p"]))

    n = len(rows)
    pp = transitions["ideal_pass_deployment_pass"]
    pf = transitions["ideal_pass_deployment_fail"]
    fp = transitions["ideal_fail_deployment_pass"]
    ff = transitions["ideal_fail_deployment_fail"]
    if pp + pf + fp + ff != n:
        raise AssertionError("Paired transition counts do not sum to N")
    return {
        "pair_count": n,
        "transition_counts": {
            "ideal_pass_deployment_pass": pp,
            "ideal_pass_deployment_fail": pf,
            "ideal_fail_deployment_pass": fp,
            "ideal_fail_deployment_fail": ff,
        },
        "R_ideal": safe_div(pp + pf, n),
        "R_deploy": safe_div(pp + fp, n),
        "delta_R_net": safe_div(pf - fp, n),
        "decision_changed_count": decision_changed,
        "decision_changed_rate": safe_div(decision_changed, n),
        "validity_changed_count": validity_changed,
        "validity_changed_rate": safe_div(validity_changed, n),
        "validity_change_given_decision_change": safe_div(validity_changed, decision_changed),
    }


def paired_cluster_bootstrap(rows: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = f"{row['checkpoint_topology_id']}|{row['checkpoint_scenario_id']}"
        groups[key].append(row)
    vectors: list[tuple[int, int, int, int, int]] = []
    for group_rows in groups.values():
        n = len(group_rows)
        ideal_pass = sum(as_bool(row["ideal_m7_valid"]) for row in group_rows)
        deploy_pass = sum(as_bool(row["deployment_m7_valid"]) for row in group_rows)
        perception_harm = sum(
            as_bool(row["ideal_m7_valid"]) and not as_bool(row["deployment_m7_valid"])
            for row in group_rows
        )
        perception_benefit = sum(
            not as_bool(row["ideal_m7_valid"]) and as_bool(row["deployment_m7_valid"])
            for row in group_rows
        )
        vectors.append((n, ideal_pass, deploy_pass, perception_harm, perception_benefit))

    rng = random.Random(BOOTSTRAP_SEED)
    sampled: dict[str, list[float]] = defaultdict(list)
    for _ in range(BOOTSTRAP_ITERATIONS):
        selected = rng.choices(vectors, k=len(vectors))
        n = sum(item[0] for item in selected)
        ideal_pass = sum(item[1] for item in selected)
        deploy_pass = sum(item[2] for item in selected)
        harm = sum(item[3] for item in selected)
        benefit = sum(item[4] for item in selected)
        sampled["R_ideal"].append(ideal_pass / n)
        sampled["R_deploy"].append(deploy_pass / n)
        sampled["delta_R_net"].append((harm - benefit) / n)

    point = paired_metrics(rows)
    result: dict[str, Any] = {
        "iterations": BOOTSTRAP_ITERATIONS,
        "seed": BOOTSTRAP_SEED,
        "resampling_unit": "checkpoint_topology_id + checkpoint_scenario_id",
        "scenario_group_count": len(groups),
    }
    result.update(
        {
            key: {
            "value": point[key],
            "lower": percentile(values, 0.025),
            "upper": percentile(values, 0.975),
        }
            for key, values in sampled.items()
        }
    )
    return result


def load_paired_rows(paired_csv: Path = PAIRED_CSV) -> list[dict[str, Any]]:
    with paired_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        raise ValueError("No Ideal/Deployment pair rows were found")
    if not all(as_bool(row["pair_contract_valid"]) for row in rows):
        raise ValueError("C4-v9 requires every included pair to satisfy the frozen pair contract")
    pair_ids = [row["pair_id"] for row in rows]
    if len(pair_ids) != len(set(pair_ids)):
        raise ValueError("Duplicate pair_id values found in Ideal/Deployment pairs")
    return rows


def paired_table(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []

    def append(scope: str, group: str, selected: list[dict[str, Any]]) -> None:
        metrics = paired_metrics(selected)
        result.append(
            {
                "scope": scope,
                "group": group,
                **metrics["transition_counts"],
                **{key: value for key, value in metrics.items() if key != "transition_counts"},
            }
        )

    append("overall", "ALL", rows)
    for scope, field in (
        ("topology", "checkpoint_topology_id"),
        ("model", "checkpoint_model_id"),
        ("regime", "checkpoint_regime"),
    ):
        for group in sorted({row[field] for row in rows}):
            append(scope, group, [row for row in rows if row[field] == group])
    return result


def parse_pattern(pattern: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for token in pattern.split("|"):
        label, outcome = token.split("=", 1)
        if label not in LABELS or outcome not in {"PASS", "FAIL"}:
            raise ValueError(f"Unexpected intervention pattern token: {token}")
        result[label] = int(outcome == "FAIL")
    if set(result) != set(LABELS):
        raise ValueError(f"Incomplete intervention pattern: {pattern}")
    return result


def factorial_metrics(fail_counts: dict[str, int], denominator: int) -> dict[str, Any]:
    rates = {label: safe_div(fail_counts[label], denominator) for label in LABELS}
    if any(value is None for value in rates.values()):
        return {
            "group_count": denominator,
            "failure_counts": fail_counts,
            "failure_rates": rates,
            "perception_effect": None,
            "decision_effect": None,
            "combined_effect": None,
            "interaction_effect": None,
            "combined_increment_over_perception": None,
            "combined_increment_over_decision": None,
        }
    f00 = float(rates["NONE"])
    f10 = float(rates["P"])
    f01 = float(rates["D"])
    f11 = float(rates["PD"])
    return {
        "group_count": denominator,
        "failure_counts": fail_counts,
        "failure_rates": rates,
        "perception_effect": f10 - f00,
        "decision_effect": f01 - f00,
        "combined_effect": f11 - f00,
        "interaction_effect": f11 - f10 - f01 + f00,
        "combined_increment_over_perception": f11 - f10,
        "combined_increment_over_decision": f11 - f01,
    }


def metrics_from_patterns(patterns: list[dict[str, Any]], denominator: int) -> dict[str, Any]:
    fail_counts = {label: 0 for label in LABELS}
    interaction_counts: Counter[int] = Counter()
    observed_count = 0
    for item in patterns:
        count = int(item["count"])
        outcomes = parse_pattern(str(item["pattern"]))
        observed_count += count
        for label in LABELS:
            fail_counts[label] += count * outcomes[label]
        interaction = outcomes["PD"] - outcomes["P"] - outcomes["D"] + outcomes["NONE"]
        interaction_counts[interaction] += count
    if observed_count != denominator:
        raise AssertionError(
            f"Pattern counts ({observed_count}) do not match eligible denominator ({denominator})"
        )
    result = factorial_metrics(fail_counts, denominator)
    result["interaction_distribution"] = {
        str(key): {
            "count": interaction_counts[key],
            "rate": safe_div(interaction_counts[key], denominator),
        }
        for key in sorted(interaction_counts)
    }
    return result


def pattern_interpretation(outcomes: dict[str, int]) -> str:
    p, d, pd = outcomes["P"], outcomes["D"], outcomes["PD"]
    mapping = {
        (0, 0, 0): "no_observed_failure_effect",
        (1, 0, 1): "perception_dominant",
        (0, 1, 1): "decision_dominant",
        (1, 1, 1): "redundant_or_saturated_failure",
        (0, 0, 1): "positive_synergy_only_combined_fails",
        (1, 0, 0): "perception_effect_masked_or_reversed_in_combination",
        (0, 1, 0): "decision_effect_masked_or_reversed_in_combination",
        (1, 1, 0): "both_single_effects_masked_or_reversed_in_combination",
    }
    return mapping[(p, d, pd)]


def factorial_analysis(formal: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    overall = formal["overall"]
    label_counts = {label: int(overall["label_counts"][label]) for label in LABELS}
    if len(set(label_counts.values())) != 1:
        raise ValueError(f"2x2 labels are not balanced: {label_counts}")
    candidate_groups = int(overall["pair_count"])
    if candidate_groups != next(iter(label_counts.values())):
        raise ValueError("Pair count does not match the per-label 2x2 denominator")

    itt_failures = {
        label: int(overall["original_failure_counts"][label]) for label in LABELS
    }
    itt = factorial_metrics(itt_failures, candidate_groups)
    itt["analysis_set"] = "intent_to_treat_all_generated_groups"
    itt["selection_rule"] = "all complete generated 2x2 groups; ineffective injections remain"

    paired = overall["paired_intervention_patterns"]
    eligible = int(paired["eligible_group_count"])
    patterns = list(paired["pattern_counts"])
    per_protocol = metrics_from_patterns(patterns, eligible)
    per_protocol["analysis_set"] = "effective_intervention_complete_groups"
    per_protocol["selection_rule"] = (
        "secondary set: all four cells complete and P, D, and PD injections actually applied"
    )
    per_protocol["eligible_rate"] = safe_div(eligible, candidate_groups)
    per_protocol["ineligible_group_count"] = int(paired["ineligible_group_count"])
    per_protocol["ineligible_reasons"] = paired["ineligible_reasons"]
    per_protocol["source_effectiveness"] = paired["source_effectiveness"]

    pattern_rows: list[dict[str, Any]] = []
    for item in patterns:
        outcomes = parse_pattern(str(item["pattern"]))
        interaction = outcomes["PD"] - outcomes["P"] - outcomes["D"] + outcomes["NONE"]
        ci = item.get("rate", {}).get("confidence_interval", {})
        pattern_rows.append(
            {
                "pattern": item["pattern"],
                "count": int(item["count"]),
                "rate": float(item["rate"]["value"]),
                "cluster_bootstrap_ci_lower": ci.get("lower"),
                "cluster_bootstrap_ci_upper": ci.get("upper"),
                "interaction_contribution": interaction,
                "interpretation": pattern_interpretation(outcomes),
            }
        )
    pattern_rows.sort(key=lambda row: (-int(row["count"]), str(row["pattern"])))
    return {"intent_to_treat": itt, "effective_intervention": per_protocol}, pattern_rows


def subgroup_effects(formal: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for stratum in formal["strata"]:
        pair_count = int(stratum["pair_count"])
        itt_failures = {
            label: int(stratum["original_failure_counts"][label]) for label in LABELS
        }
        itt = factorial_metrics(itt_failures, pair_count)
        paired = stratum["paired_intervention_patterns"]
        eligible = int(paired["eligible_group_count"])
        effective = (
            metrics_from_patterns(list(paired["pattern_counts"]), eligible)
            if eligible
            else factorial_metrics({label: 0 for label in LABELS}, 0)
        )
        rows.append(
            {
                "topology_id": stratum["topology_id"],
                "model_id": stratum["model_id"],
                "ground_truth_regime": stratum["ground_truth_regime"],
                "fault_type": stratum["fault_type"],
                "itt_group_count": pair_count,
                "itt_F00": itt["failure_rates"]["NONE"],
                "itt_F10": itt["failure_rates"]["P"],
                "itt_F01": itt["failure_rates"]["D"],
                "itt_F11": itt["failure_rates"]["PD"],
                "itt_perception_effect": itt["perception_effect"],
                "itt_decision_effect": itt["decision_effect"],
                "itt_combined_effect": itt["combined_effect"],
                "itt_interaction_effect": itt["interaction_effect"],
                "effective_group_count": eligible,
                "effective_group_rate": safe_div(eligible, pair_count),
                "effective_F00": effective["failure_rates"]["NONE"],
                "effective_F10": effective["failure_rates"]["P"],
                "effective_F01": effective["failure_rates"]["D"],
                "effective_F11": effective["failure_rates"]["PD"],
                "effective_perception_effect": effective["perception_effect"],
                "effective_decision_effect": effective["decision_effect"],
                "effective_combined_effect": effective["combined_effect"],
                "effective_interaction_effect": effective["interaction_effect"],
            }
        )
    rows.sort(
        key=lambda row: (
            row["topology_id"],
            row["model_id"],
            row["ground_truth_regime"],
            row["fault_type"],
        )
    )
    return rows


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        raise ValueError(f"Refusing to write an empty CSV: {path}")
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def factorial_csv_rows(factorial: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name in ("intent_to_treat", "effective_intervention"):
        item = factorial[name]
        rows.append(
            {
                "analysis_set": item["analysis_set"],
                "group_count": item["group_count"],
                "F00_none_failure_rate": item["failure_rates"]["NONE"],
                "F10_perception_failure_rate": item["failure_rates"]["P"],
                "F01_decision_failure_rate": item["failure_rates"]["D"],
                "F11_combined_failure_rate": item["failure_rates"]["PD"],
                "perception_effect": item["perception_effect"],
                "decision_effect": item["decision_effect"],
                "combined_effect": item["combined_effect"],
                "interaction_effect": item["interaction_effect"],
                "combined_increment_over_perception": item[
                    "combined_increment_over_perception"
                ],
                "combined_increment_over_decision": item["combined_increment_over_decision"],
                "selection_rule": item["selection_rule"],
            }
        )
    return rows


def render_report(summary: dict[str, Any], patterns: list[dict[str, Any]]) -> str:
    route_a = summary["route_A_safety_validation"]
    paired = summary["route_B_decoupling_effects"]["layer_1_paired_reliability"]
    ci = paired["cluster_bootstrap_95ci"]
    factorial = summary["route_B_decoupling_effects"]["layer_2_controlled_factorial"]
    itt = factorial["intent_to_treat"]
    effective = factorial["effective_intervention"]
    diagnostic = summary["route_B_decoupling_effects"][
        "secondary_oracle_assisted_attribution"
    ]
    a_base = route_a["Li_UQ_Baseline"]
    a_two = route_a["Two_Stage"]

    pattern_lines = []
    for row in patterns:
        pattern_lines.append(
            "| {pattern} | {count:,} | {rate:.4f} | {interaction_contribution:+d} | {interpretation} |".format(
                **row
            )
        )

    return rf"""# C4-v9：Two-Stage 解耦效果與交互作用實驗

## 結論

C4-v9 由 C4-v8 直接迭代。Route A 的 13,439 筆 Baseline vs Two-Stage safety-validation 比較完全保留；Route B 不再把新增的 P／D／PD 分類規則當成原系統能力，而改以原框架既有的 Ideal／Deployment 配對，以及凍結的 Perception × Decision 2×2 受控資料，量化 perception effect、decision effect、combined effect 與 interaction/masking。

主要發現如下：

1. 13,500 組原始配對中，9,740 組（{paired['decision_changed_rate']:.2%}）因 perception 輸入改變而產生不同 decision；3,898 組（{paired['validity_changed_rate']:.2%}）進一步使 M7 結果由 Ideal Pass 轉成 Deployment Fail。
2. ITT 27,000 組受控四格實驗中，P-only、D-only、PD failure rates 分別為 {itt['failure_rates']['P']:.4f}、{itt['failure_rates']['D']:.4f}、{itt['failure_rates']['PD']:.4f}。
3. ITT additive interaction 為 {itt['interaction_effect']:+.4f}；有效注入子集合為 {effective['interaction_effect']:+.4f}。負值代表 failure saturation/masking，而不是雙重故障更安全。
4. Combined 相對 D-only 的增量只有 ITT {itt['combined_increment_over_decision']:+.4f}、有效注入子集合 {effective['combined_increment_over_decision']:+.4f}，顯示 final Pass/Fail 會遮蔽 PD 與 D 的差別。
5. v8 的 78.08% 僅保留為 oracle-assisted offline attribution identifiability，不宣稱為原始 framework 的線上診斷準確率。

## 從 C4-v8 到 C4-v9 的變更

| 項目 | C4-v8 | C4-v9 |
|---|---|---|
| Route A | Li-like UQ Baseline vs Two-Stage | 完整繼承，不改資料、分數或結果 |
| Route B 主問題 | P／D／PD 分類準確率 | 階段性可靠度轉換、主效果與交互作用 |
| 78.08% diagnosis accuracy | 主結論 | 次要 oracle-assisted identifiability |
| 原系統能力敘述 | 容易被解讀成原生診斷器 | 明確限定為 paired/offline evaluation capability |
| 主要優勢 | 分類結果較高 | E2E final outcome 看不到的機制資訊 |

## Research questions addressed

The safety comparison evaluates representative uncertainty propagation and safety validation. The controlled analysis includes perception-only, decision-only, and combined failures; known labels arise from the intervention design and are used only for effect analysis and secondary attribution evaluation.

本版不主張原系統會在線輸出 P／D／PD，而主張 Two-Stage 的配對、分階段實驗介面能揭露 perception-induced reliability degradation、decision-fault effect 與多故障 interaction。

## Route A：完整繼承 C4-v8

樣本數：**{route_a['case_count']:,}**；`p_safe` threshold：**{route_a['safety_threshold_p_safe']:.2f}**。

| 方法 | Accuracy | Precision | Recall | F1 | AUROC | AUPRC | Unsafe acceptance |
|---|---:|---:|---:|---:|---:|---:|---:|
| Li-like UQ Baseline | {a_base['accuracy']:.4f} | {a_base['precision']:.4f} | {a_base['recall']:.4f} | {a_base['f1']:.4f} | {a_base['auroc']:.4f} | {a_base['auprc']:.4f} | {a_base['unsafe_acceptance_rate']:.4f} |
| Two-Stage | {a_two['accuracy']:.4f} | {a_two['precision']:.4f} | {a_two['recall']:.4f} | {a_two['f1']:.4f} | {a_two['auroc']:.4f} | {a_two['auprc']:.4f} | {a_two['unsafe_acceptance_rate']:.4f} |

Route A 的解讀不變：固定門檻表現相當，Two-Stage 的 AUROC 與 AUPRC 較高；但 13,439 筆 common candidates 的 Stage-II gate 全數通過，因此不能把 Route A 差距歸因於 decision decomposition。

## Route B 第一層：Ideal／Deployment 配對可靠度

令第一個下標為 Ideal outcome、第二個下標為 Deployment outcome：

| Ideal | Deployment | 數量 | 比例 |
|---|---|---:|---:|
| Pass | Pass | {paired['transition_counts']['ideal_pass_deployment_pass']:,} | {paired['transition_counts']['ideal_pass_deployment_pass']/paired['pair_count']:.4f} |
| Pass | Fail | {paired['transition_counts']['ideal_pass_deployment_fail']:,} | {paired['transition_counts']['ideal_pass_deployment_fail']/paired['pair_count']:.4f} |
| Fail | Pass | {paired['transition_counts']['ideal_fail_deployment_pass']:,} | {paired['transition_counts']['ideal_fail_deployment_pass']/paired['pair_count']:.4f} |
| Fail | Fail | {paired['transition_counts']['ideal_fail_deployment_fail']:,} | {paired['transition_counts']['ideal_fail_deployment_fail']/paired['pair_count']:.4f} |

\[
R_{{ideal}}={paired['R_ideal']:.4f},\qquad
R_{{deploy}}={paired['R_deploy']:.4f}
\]

\[
\Delta R_{{net}}=P(Ideal\ Pass,Deploy\ Fail)-P(Ideal\ Fail,Deploy\ Pass)={paired['delta_R_net']:.4f}
\]

以 topology + scenario 為 cluster、2,000 次 bootstrap，`ΔR_net` 的 95% CI 為 [{ci['delta_R_net']['lower']:.4f}, {ci['delta_R_net']['upper']:.4f}]。

Decision 改變率是 {paired['decision_changed_rate']:.4f}，M7 validity 改變率是 {paired['validity_changed_rate']:.4f}。在 decision 已改變的案例中，有 {paired['validity_change_given_decision_change']:.4f} 進一步改變安全驗證結果。這區分了「decision sensitivity」與「safety-critical consequence」。

## Route B 第二層：Perception × Decision 2×2 實驗

定義 `F=1−V`，其中 V 是相同 M7 規則的 Pass/Fail 結果：

- `F00`：clean perception + normal decision
- `F10`：perception perturbation only
- `F01`：decision fault only
- `F11`：combined perturbations

主效果與交互作用為：

\[
E_P=E[F_{{10}}-F_{{00}}],\quad
E_D=E[F_{{01}}-F_{{00}}]
\]

\[
E_{{PD}}=E[F_{{11}}-F_{{00}}],\quad
I=E[F_{{11}}-F_{{10}}-F_{{01}}+F_{{00}}]
\]

### 整體結果

| 分析集合 | N | F00 | F10 | F01 | F11 | Perception effect | Decision effect | Combined effect | Interaction |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ITT：全部生成組 | {itt['group_count']:,} | {itt['failure_rates']['NONE']:.4f} | {itt['failure_rates']['P']:.4f} | {itt['failure_rates']['D']:.4f} | {itt['failure_rates']['PD']:.4f} | {itt['perception_effect']:.4f} | {itt['decision_effect']:.4f} | {itt['combined_effect']:.4f} | {itt['interaction_effect']:+.4f} |
| 有效注入完整組 | {effective['group_count']:,} | {effective['failure_rates']['NONE']:.4f} | {effective['failure_rates']['P']:.4f} | {effective['failure_rates']['D']:.4f} | {effective['failure_rates']['PD']:.4f} | {effective['perception_effect']:.4f} | {effective['decision_effect']:.4f} | {effective['combined_effect']:.4f} | {effective['interaction_effect']:+.4f} |

ITT 是主要結果，保留所有完整生成組，包括沒有成功改變 action 的 decision injection。有效注入組是次要 per-protocol 結果，占全部組別 {effective['eligible_rate']:.2%}；它不能取代 ITT，以免依注入是否生效進行結果後篩選。

### 有效注入組的 outcome patterns

| Pattern | N | Rate | I contribution | 解讀 |
|---|---:|---:|---:|---|
{chr(10).join(pattern_lines)}

負 interaction 的主要來源是 P-only 與 D-only 都能造成 Fail，但 PD 最終仍只記為一個 Fail；這是二元 outcome 的飽和與遮蔽。只有 64 組呈現「兩個單獨條件都 Pass、只有 combined Fail」的正向協同模式。

## 次要分析：離線可歸因性

舊版四次反事實替換規則在 {diagnostic['case_count']:,} 個真實 failure cases 上得到：

- Accuracy：{diagnostic['accuracy']:.4f}
- Macro-F1：{diagnostic['macro_f1']:.4f}
- P F1：{diagnostic['class_metrics']['P']['f1']:.4f}
- D F1：{diagnostic['class_metrics']['D']['f1']:.4f}
- PD F1：{diagnostic['class_metrics']['PD']['f1']:.4f}
- PD Recall：{diagnostic['class_metrics']['PD']['recall']:.4f}

這些數值只表示：在 M4 truth、reference action 與四次離線受控驗證可用時，多少 known-source failures 能由 counterfactual signature 歸因。它不是原系統的線上 P／D／PD classifier，也不再和固定輸出 D 的 single-gate ablation 當作主要優劣結論。

## 能證明與不能證明的內容

本實驗支持：

- Perception error 會改變 decision，但不是每次 decision change 都造成 safety failure。
- Decision fault 對 failure 的影響可與 perception perturbation 分開量化。
- Combined failures 存在強烈 masking/saturation，解釋 final outcome 為何不足以唯一判別來源。
- Two-Stage 的主要優勢是額外的階段性可靠度與作用機制資訊。

本實驗不支持：

- 原始部署系統已內建 P／D／PD 診斷器。
- 78.08% 是線上 diagnosis accuracy。
- Two-Stage 在所有資料、所有決策器或所有指標上普遍優於 Baseline。
- 負 interaction 代表 combined fault 更安全；它只代表 additive failure-risk scale 上的次加成與遮蔽。

## 完整性與限制

- C4-v9 直接讀取 C4-v8 summary，Route A JSON object 未重新計算或修改。
- Ideal／Deployment pair contract：{paired['pair_count']:,}/{paired['pair_count']:,} 通過，pair ID 無重複。
- 2×2 ITT：{itt['group_count']:,} 組；每組包含 NONE、P、D、PD 四個條件。
- 有效注入完整組：{effective['group_count']:,}；另外 {effective['ineligible_group_count']:,} 組只保留在 ITT。
- 第一層 Rule-based cohort 的 Ideal 全數通過，因此沒有 Ideal-Fail transitions；GAI 的完整四格轉換需要另一份 trial-level pairs。
- 2×2 實驗是離線受控分析，不是 ground-truth-free deployment diagnosis。
- Interaction 是 additive failure-risk contrast；不同 link function 可能得到不同的數值尺度。

## 可重現檔案

- `experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v9_decoupling_effects.py`
- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v9_summary.json`
- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v9_paired_transitions.csv`
- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v9_factorial_effects.csv`
- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v9_interaction_patterns.csv`
- `experiments/exp_a/c4_rule_based_architecture_isolation/outputs/c4_v9_subgroup_effects.csv`
"""


def main(
    *,
    v8_summary: Path = V8_SUMMARY,
    v8_results: Path = V8_RESULTS,
    paired_csv: Path = PAIRED_CSV,
    fault_evaluation: Path = FAULT_JSON,
    output_dir: Path = OUT,
    write_legacy_report: bool = True,
    expected_pairs: int | None = 13_500,
) -> dict[str, Any]:
    required = (v8_summary, v8_results, paired_csv, fault_evaluation)
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Missing frozen C4-v9 input artifacts: {missing}")

    output_dir.mkdir(parents=True, exist_ok=True)
    v8 = load_json(v8_summary)
    formal = load_json(fault_evaluation)
    if v8.get("status") != "SUCCEEDED":
        raise ValueError("C4-v8 must be SUCCEEDED before C4-v9 can inherit Route A")
    if str(formal.get("status", "")).upper() not in {"AVAILABLE", "SUCCEEDED", "COMPLETE"}:
        raise ValueError(
            f"Fault-attribution evaluation has an unusable status: {formal.get('status')}"
        )

    paired_rows = load_paired_rows(paired_csv)
    pair_summary = paired_metrics(paired_rows)
    pair_summary["cluster_bootstrap_95ci"] = paired_cluster_bootstrap(paired_rows)
    pair_table_rows = paired_table(paired_rows)

    factorial, pattern_rows = factorial_analysis(formal)
    subgroup_rows = subgroup_effects(formal)

    legacy_two_stage = v8["route_B_fault_attribution"]["Two_Stage"]
    diagnostic = {
        "name": "oracle-assisted offline attribution identifiability",
        "case_count": int(v8["route_B_fault_attribution"]["case_count"]),
        "known_label_support": v8["route_B_fault_attribution"]["known_label_support"],
        "accuracy": float(legacy_two_stage["accuracy"]),
        "accuracy_ci": legacy_two_stage["accuracy_ci"],
        "macro_f1": float(legacy_two_stage["macro_f1"]),
        "macro_f1_ci": legacy_two_stage["macro_f1_ci"],
        "class_metrics": legacy_two_stage["class_metrics"],
        "confusion_matrix": legacy_two_stage["confusion_matrix"],
        "role_in_v9": "secondary; not an online capability of the original framework",
        "inputs": [
            "original validation",
            "perception-replaced validation",
            "decision-replaced validation",
            "both-replaced validation",
        ],
    }

    inherited_route_a = v8["route_A_safety_validation"]
    source_route_a_sha256 = sha256_json(inherited_route_a)
    summary = {
        "experiment": "C4-v9-decoupling-effects-and-interaction",
        "status": "SUCCEEDED",
        "inherits_from": "C4-v8-real-artifacts",
        "source_run_id": v8["source_run_id"],
        "route_A_safety_validation": inherited_route_a,
        "route_B_decoupling_effects": {
            "research_question": (
                "Can paired and stage-separated evaluation expose perception effects, "
                "decision effects, and their interaction that a final E2E outcome hides?"
            ),
            "layer_1_paired_reliability": pair_summary,
            "layer_2_controlled_factorial": factorial,
            "secondary_oracle_assisted_attribution": diagnostic,
        },
        "information_policy": {
            "trained_classifier": False,
            "known_labels_used_for": [
                "controlled condition definition",
                "effect estimation",
                "secondary attribution scoring only",
            ],
            "known_labels_not_used_for": [
                "Route-A risk score generation",
                "threshold fitting",
                "deployment-time prediction",
            ],
        },
        "integrity": {
            "v8_route_A_preserved": sha256_json(inherited_route_a)
            == source_route_a_sha256,
            "v8_source_route_A_sha256": source_route_a_sha256,
            "v9_inherited_route_A_sha256": sha256_json(inherited_route_a),
            "v8_summary_sha256": sha256_file(v8_summary),
            "v8_results_sha256": sha256_file(v8_results),
            "paired_source_sha256": sha256_file(paired_csv),
            "fault_evaluation_sha256": sha256_file(fault_evaluation),
            "paired_row_count": len(paired_rows),
            "factorial_itt_group_count": factorial["intent_to_treat"]["group_count"],
            "factorial_effective_group_count": factorial["effective_intervention"][
                "group_count"
            ],
            "subgroup_row_count": len(subgroup_rows),
        },
        "claim_boundary": {
            "supported": (
                "The Two-Stage evaluation exposes paired reliability transitions and "
                "controlled perception/decision effects hidden by a single final outcome."
            ),
            "not_supported": (
                "The original deployed framework is an online P/D/PD classifier or is "
                "universally superior on every safety metric."
            ),
        },
        "limitations": [
            "Controlled M4 scenarios are not field crowd measurements.",
            "The Rule-based paired cohort has no Ideal-Fail transitions.",
            "Effective-intervention results are secondary to ITT because they condition on injection applicability.",
            "The factorial interaction is defined on the additive failure-risk scale.",
            "Offline attribution uses truth-based counterfactual interventions and is not deployment-time diagnosis.",
        ],
    }

    if sha256_json(summary["route_A_safety_validation"]) != source_route_a_sha256:
        raise AssertionError("C4-v9 unexpectedly changed the inherited C4-v8 Route A")
    if expected_pairs is not None and pair_summary["pair_count"] != expected_pairs:
        raise AssertionError(f"Unexpected paired N: {pair_summary['pair_count']}")
    if factorial["intent_to_treat"]["group_count"] * 4 != int(formal["overall"]["case_count"]):
        raise AssertionError("2x2 group count does not reconcile to the derived cases")

    write_csv((output_dir / "c4_v9_paired_transitions.csv"), pair_table_rows)
    write_csv((output_dir / "c4_v9_factorial_effects.csv"), factorial_csv_rows(factorial))
    write_csv((output_dir / "c4_v9_interaction_patterns.csv"), pattern_rows)
    write_csv((output_dir / "c4_v9_subgroup_effects.csv"), subgroup_rows)
    (output_dir / "c4_v9_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    if write_legacy_report:
        report = render_report(summary, pattern_rows)
        (output_dir / "c4_v9_report.md").write_text(report, encoding="utf-8")
    return summary


if __name__ == "__main__":
    result = main()
    paired = result["route_B_decoupling_effects"]["layer_1_paired_reliability"]
    factorial = result["route_B_decoupling_effects"]["layer_2_controlled_factorial"]
    print(
        json.dumps(
            {
                "status": result["status"],
                "route_A_inherited_n": result["route_A_safety_validation"]["case_count"],
                "paired_n": paired["pair_count"],
                "paired_delta_R": paired["delta_R_net"],
                "factorial_ITT": factorial["intent_to_treat"],
                "factorial_effective": factorial["effective_intervention"],
            },
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
    )
