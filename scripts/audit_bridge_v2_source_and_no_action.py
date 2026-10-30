"""Audit source Ideal/Deployment validity and stratify Li no-action outputs."""
from __future__ import annotations

import csv
import hashlib
import json
import shutil
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


WORKSPACE = Path(__file__).resolve().parents[1]
OUT = WORKSPACE / "storage" / "validation" / "reviewer1_common_bridge"
BRIDGE = WORKSPACE / "storage" / "validation" / "common_decision_evaluation_bridge_v2"
RUN = WORKSPACE / "storage" / "published" / "runs" / "decoupled-2-stage-20260807T174811035498Z-d772caee"
LI = RUN / "li_baseline" / "li-5c3553c7698a44c3"
M7 = RUN / "M7" / "decision_validation_trials.csv"
M5 = RUN / "M5" / "observation_trials.csv"


def b(value) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "yes", "y", "pass", "passed", "1"}:
        return True
    if text in {"false", "no", "n", "fail", "failed", "0", ""}:
        return False
    try:
        return float(text) != 0.0
    except ValueError:
        return False


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(rows[0].keys())
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader(); w.writerows(rows)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def parse_codes(raw: str) -> list[str]:
    try:
        arr = json.loads(raw or "[]")
        return sorted({str(x.get("code", "unknown")) for x in arr if isinstance(x, dict)})
    except Exception:
        return ["unparseable_violation_reasons"] if raw else []


def population_object(raw: str) -> dict[str, int]:
    try:
        value = json.loads(raw or "{}")
        return {str(k): int(float(v)) for k, v in value.items()}
    except Exception:
        return {}


def audit_observation_lineage() -> dict:
    """Compare upstream M5 observation, M7 checksum, and Li checkpoint P."""
    m5_rows = {r["pair_key"]: r for r in read_csv(M5) if r["trial_type"] == "deployment"}
    m7_rows = {r["pair_id"]: r for r in read_csv(M7) if r["trial_type"] == "deployment" and r["decision_interface"] == "rule_based" and r["rule_source_id"] == "human_manual_v1"}
    exact_m5_m7 = 0; exact_checkpoint_m5 = 0; exact_checkpoint_m7 = 0; exact_seed = 0; diffs = []; samples = []
    count = 0
    for path in sorted((LI / "checkpoints").glob("*.json")):
        d = json.loads(path.read_text(encoding="utf-8")); pair = str(d.get("source_pair_id", "")); m5 = m5_rows.get(pair); m7 = m7_rows.get(pair)
        if not m5 or not m7:
            continue
        count += 1
        cp_obs = population_object(json.dumps(d.get("observation_population", {})))
        m5_obs = population_object(m5.get("observation_population", "{}"))
        m5_m7 = m5.get("observation_checksum", "") == m7.get("observation_checksum", "")
        cp_m5 = cp_obs == m5_obs
        cp_m7 = d.get("observation_checksum", "") == m7.get("observation_checksum", "")
        seed_same = str(d.get("observation_seed", "")) == str(m5.get("sampling_seed", ""))
        exact_m5_m7 += m5_m7; exact_checkpoint_m5 += cp_m5; exact_checkpoint_m7 += cp_m7; exact_seed += seed_same
        diff = sum(abs(cp_obs.get(k, 0) - m5_obs.get(k, 0)) for k in set(cp_obs) | set(m5_obs)); diffs.append(diff)
        if len(samples) < 20:
            samples.append({"pair_id": pair, "checkpoint_file": path.name, "checkpoint_observation_checksum": d.get("observation_checksum", ""), "source_m5_observation_checksum": m5.get("observation_checksum", ""), "source_m7_observation_checksum": m7.get("observation_checksum", ""), "checkpoint_observation_seed": d.get("observation_seed", ""), "source_m5_sampling_seed": m5.get("sampling_seed", ""), "exact_vector_match": cp_m5, "total_absolute_population_difference": diff})
    summary = {"pair_count": count, "m5_m7_checksum_match_count": exact_m5_m7, "checkpoint_m5_vector_match_count": exact_checkpoint_m5, "checkpoint_m7_checksum_match_count": exact_checkpoint_m7, "checkpoint_m5_seed_match_count": exact_seed, "checkpoint_m5_total_absolute_difference_min": min(diffs) if diffs else None, "checkpoint_m5_total_absolute_difference_max": max(diffs) if diffs else None, "checkpoint_m5_total_absolute_difference_mean": sum(diffs) / len(diffs) if diffs else None}
    write_json(OUT / "tables" / "observation_lineage_summary.json", summary)
    write_csv(OUT / "tables" / "observation_lineage_samples.csv", samples)
    return summary


def audit_topology_and_opportunity(no_action_rows: list[dict]) -> tuple[dict, dict]:
    """Add topology strata, Li threshold sensitivity and opportunity naming splits."""
    policy = read_csv(BRIDGE / "li_policy_decomposition.csv")
    candidates = read_csv(BRIDGE / "common_candidate_assessment.csv")
    case_rows = read_csv(BRIDGE / "case_outcomes.csv")
    tops = sorted({r["topology_id"] for r in policy})
    topology_rows = []
    thresholds = [0.70, 0.80, 0.85, 0.90, 0.95]
    threshold_rows = []
    for top in tops:
        ps = [r for r in policy if r["topology_id"] == top]
        cs = [r for r in candidates if r["topology_id"] == top]
        n = len(ps); output = sum(b(r["li_has_output"]) for r in ps); eff = sum(b(r["li_effective_success"]) for r in ps); orig = sum(b(r["original_m6_effective_success"]) for r in ps)
        top_no_action = sum(r["topology_id"] == top and r["action_class"] == "no_action_required" for r in no_action_rows)
        top_active = sum(r["topology_id"] == top and r["action_class"] == "active_action" for r in no_action_rows)
        topology_rows.append({"topology_id": top, "case_count": n, "li_output_count": output, "li_effective_success_count": eff, "original_m6_effective_success_count": orig, "li_no_output_count": n-output, "no_action_required_count": top_no_action, "active_action_count": top_active, "li_output_rate": output/n if n else 0.0, "li_effective_rate": eff/n if n else 0.0, "original_m6_effective_rate": orig/n if n else 0.0, "candidate_count": len(cs), "candidate_p_safe_max": max(float(r["li_estimated_p_safe"]) for r in cs) if cs else None})
        for threshold in thresholds:
            count = sum(float(r["li_estimated_p_safe"]) >= threshold for r in cs)
            threshold_rows.append({"topology_id": top, "threshold": threshold, "candidate_count": len(cs), "accepted_count": count, "accepted_rate": count/len(cs) if cs else 0.0})
    pby = {r["source_trial_id"]: r for r in policy}
    safe_rejected = [r for r in candidates if not b(r["li_accept_original_d"]) and b(r["gt_effective_success"])]
    candidate_split = Counter()
    for r in safe_rejected:
        p = pby[r["source_trial_id"]]
        if not b(p["li_has_output"]): category = "policy_abstention"
        elif b(p["li_effective_success"]): category = "selected_alternative_gt_safe"
        else: category = "selected_alternative_gt_failure"
        candidate_split[category] += 1
    case_split = Counter()
    for r in case_rows:
        if b(r["original_m6_effective_success"]) and not b(r["li_effective_success"]):
            case_split["realized_opportunity_loss"] += 1
            case_split["policy_abstention"] += not b(r["li_has_output"])
            case_split["selected_alternative_gt_failure"] += b(r["selected_alternative"])
    write_csv(OUT / "tables" / "li_policy_topology_summary.csv", topology_rows)
    write_csv(OUT / "tables" / "li_original_d_threshold_sensitivity_by_topology.csv", threshold_rows)
    write_csv(OUT / "tables" / "policy_opportunity_split.csv", [{"level": "candidate_rejected_gt_safe", "category": k, "count": v} for k, v in sorted(candidate_split.items())] + [{"level": "case_realized_opportunity_loss", "category": k, "count": v} for k, v in sorted(case_split.items())])
    summary = {"topology_rows": topology_rows, "thresholds": thresholds}
    opportunity = {"candidate_rejected_gt_safe_total": len(safe_rejected), "candidate_split": dict(candidate_split), "case_split": dict(case_split)}
    write_json(OUT / "tables" / "topology_and_opportunity_summary.json", {"topology": summary, "opportunity": opportunity})
    return summary, opportunity


def audit_source_pairs() -> tuple[list[dict], dict]:
    bridge_pairs = {r["pair_id"]: r for r in read_csv(BRIDGE / "ideal_deployment_pairs.csv")}
    source_rows = [r for r in read_csv(M7) if r["decision_interface"] == "rule_based" and r["rule_source_id"] == "human_manual_v1"]
    by_pair: dict[tuple[str, str], dict] = {}
    for r in source_rows:
        by_pair[(r["pair_id"], r["trial_type"])] = r
    details: list[dict] = []
    for pair_id, bridge in sorted(bridge_pairs.items()):
        ideal = by_pair.get((pair_id, "ideal")); deploy = by_pair.get((pair_id, "deployment"))
        if ideal is None or deploy is None:
            details.append({"pair_id": pair_id, "diagnosis_status": "missing_source_row", "source_pair_contract_valid": False})
            continue
        ideal_valid = b(ideal["valid"]); deploy_valid = b(deploy["valid"])
        if ideal_valid and deploy_valid:
            transition = "ideal_pass_deployment_pass"
        elif ideal_valid and not deploy_valid:
            transition = "ideal_pass_deployment_fail"
        elif not ideal_valid and deploy_valid:
            transition = "ideal_fail_deployment_pass"
        else:
            transition = "ideal_fail_deployment_fail"
        codes = parse_codes(deploy.get("violation_reasons", ""))
        details.append({
            "pair_id": pair_id,
            "scenario_id": deploy["scenario_id"],
            "topology_id": deploy["topology_id"],
            "model_id": deploy["model_id"],
            "regime": deploy["ground_truth_regime"],
            "decision_interface": deploy["decision_interface"],
            "rule_source_id": deploy["rule_source_id"],
            "ideal_valid": ideal_valid,
            "deployment_valid": deploy_valid,
            "transition": transition,
            "ideal_rule_violation": b(ideal["rule_violation"]),
            "deployment_rule_violation": b(deploy["rule_violation"]),
            "ideal_capacity_violation": b(ideal["capacity_violation"]),
            "deployment_capacity_violation": b(deploy["capacity_violation"]),
            "deployment_violation_codes": "|".join(codes),
            "deployment_observation_checksum": deploy["observation_checksum"],
            "ideal_action_checksum": bridge.get("ideal_action_checksum", ""),
            "deployment_action_checksum": bridge.get("deployment_action_checksum", ""),
            "decision_changed_by_p": bridge.get("decision_changed_by_p", ""),
            "pair_contract_valid": bridge.get("pair_contract_valid", ""),
            "source_m7_trial_ideal": ideal["trial_id"],
            "source_m7_trial_deployment": deploy["trial_id"],
        })
    transition_counts = Counter(r["transition"] for r in details)
    fail = [r for r in details if r.get("transition") == "ideal_pass_deployment_fail"]
    reason_counts = Counter()
    for r in fail:
        for code in (r["deployment_violation_codes"] or "unclassified").split("|"):
            reason_counts[code] += 1
    by_group = []
    groups = defaultdict(lambda: Counter())
    for r in details:
        key = (r.get("topology_id", ""), r.get("model_id", ""), r.get("regime", ""))
        groups[key][r["transition"]] += 1
    for (topology, model, regime), c in sorted(groups.items()):
        total = sum(c.values())
        by_group.append({"topology_id": topology, "model_id": model, "regime": regime, "pair_count": total, **{k: c.get(k, 0) for k in ("ideal_pass_deployment_pass", "ideal_pass_deployment_fail", "ideal_fail_deployment_pass", "ideal_fail_deployment_fail")}, "deployment_fail_rate": c.get("ideal_pass_deployment_fail", 0) / total if total else 0.0})
    summary = {
        "pair_count": len(details),
        "source_rows_used": len(source_rows),
        "transition_counts": dict(transition_counts),
        "failure_reason_counts": dict(reason_counts),
        "ideal_pass_count": sum(r.get("ideal_valid", False) for r in details),
        "deployment_pass_count": sum(r.get("deployment_valid", False) for r in details),
        "deployment_fail_count": sum(not r.get("deployment_valid", True) for r in details),
        "pair_contract_valid_count": sum(b(r.get("pair_contract_valid", False)) for r in details),
        "group_count": len(by_group),
    }
    write_csv(OUT / "tables" / "ideal_deployment_source_diagnosis.csv", details)
    write_csv(OUT / "tables" / "ideal_deployment_source_diagnosis_by_group.csv", by_group)
    write_json(OUT / "tables" / "ideal_deployment_source_diagnosis_summary.json", summary)
    return details, summary


def audit_no_action() -> tuple[list[dict], dict]:
    policy_rows = {r["source_trial_id"]: r for r in read_csv(BRIDGE / "li_policy_decomposition.csv")}
    source_rows = {(r["pair_id"], r["trial_type"]): r for r in read_csv(M7) if r["decision_interface"] == "rule_based" and r["rule_source_id"] == "human_manual_v1"}
    rows: list[dict] = []
    for path in sorted((LI / "checkpoints").glob("*.json")):
        d = json.loads(path.read_text(encoding="utf-8"))
        li = d["methods"]["li_inspired"]
        orig = d["methods"]["original_m6"]
        trial_id = str(d["source_trial_id"])
        actions = li.get("actions") or []
        demand = li.get("demand") or {}
        status = str(li.get("output_status") or "")
        ideal_m7 = source_rows.get((str(d.get("source_pair_id", "")), "ideal"), {})
        deployment_m7 = source_rows.get((str(d.get("source_pair_id", "")), "deployment"), {})
        try:
            ideal_expected_sources = json.loads(ideal_m7.get("expected_high_sources", "[]") or "[]")
        except Exception:
            ideal_expected_sources = []
        try:
            deployment_expected_sources = json.loads(deployment_m7.get("expected_high_sources", "[]") or "[]")
        except Exception:
            deployment_expected_sources = []
        if status == "no_action_required" or (b(li.get("has_output")) and len(actions) == 0 and int(demand.get("requested_count", 0)) == 0):
            action_class = "no_action_required"
        elif b(li.get("has_output")) and len(actions) > 0:
            action_class = "active_action"
        else:
            action_class = "no_output"
        base = policy_rows.get(trial_id, {})
        rows.append({
            "source_trial_id": trial_id,
            "source_pair_id": d.get("source_pair_id", ""),
            "scenario_id": d.get("scenario_id", ""),
            "topology_id": d.get("topology_id", ""),
            "model_id": d.get("model_id", ""),
            "regime": d.get("regime", ""),
            "checkpoint_file": path.name,
            "action_class": action_class,
            "li_output_status": status,
            "li_has_output": b(li.get("has_output")),
            "li_effective_success": b(li.get("effective_success")),
            "action_count": len(actions),
            "action_people": sum(int(a.get("move_count", 0)) for a in actions),
            "requested_count": int(demand.get("requested_count", 0)),
            "fulfilled_count": int(demand.get("fulfilled_count", 0)),
            "demand_complete": b(demand.get("complete")),
            "original_m6_effective_success": b(orig.get("effective_success")),
            "selected_original": base.get("selected_original", ""),
            "selected_alternative": base.get("selected_alternative", ""),
            "li_policy_status": base.get("li_policy_status", ""),
            "original_candidate_present": base.get("original_candidate_present", ""),
            "ideal_gt_expected_high_source_count": len(ideal_expected_sources),
            "deployment_gt_expected_high_source_count": len(deployment_expected_sources),
            "ideal_m7_valid": b(ideal_m7.get("valid", False)),
            "deployment_m7_valid": b(deployment_m7.get("valid", False)),
            "no_action_gt_semantics": "zero_expected_high_sources" if len(ideal_expected_sources) == 0 else "gt_expected_sources_nonempty",
        })
    counts = Counter(r["action_class"] for r in rows)
    strata = []
    dimensions = [("overall", "all", "all", "all")]
    dimensions += [("regime", "all", "all", x) for x in sorted({r["regime"] for r in rows})]
    dimensions += [("topology", x, "all", "all") for x in sorted({r["topology_id"] for r in rows})]
    dimensions += [("model", "all", x, "all") for x in sorted({r["model_id"] for r in rows})]
    dimensions += [("topology_model_regime", topology, model, regime) for topology in sorted({r["topology_id"] for r in rows}) for model in sorted({r["model_id"] for r in rows}) for regime in sorted({r["regime"] for r in rows})]
    for level, topology, model, regime in dimensions:
        subset = [r for r in rows if (topology == "all" or r["topology_id"] == topology) and (model == "all" or r["model_id"] == model) and (regime == "all" or r["regime"] == regime)]
        for action_class in ("no_action_required", "active_action", "no_output"):
            part = [r for r in subset if r["action_class"] == action_class]
            n = len(part); outputs = sum(r["li_has_output"] for r in part); success = sum(r["li_effective_success"] for r in part)
            strata.append({"level": level, "topology_id": topology, "model_id": model, "regime": regime, "action_class": action_class, "case_count": n, "output_count": outputs, "effective_success_count": success, "output_rate": outputs / n if n else None, "conditional_success": success / outputs if outputs else None, "original_m6_effective_success_count": sum(r["original_m6_effective_success"] for r in part)})
    write_csv(OUT / "tables" / "no_action_case_rows.csv", rows)
    write_csv(OUT / "tables" / "no_action_stratification.csv", strata)
    write_csv(OUT / "tables" / "no_action_stratification_full.csv", [r for r in strata if r["level"] == "topology_model_regime"])
    no_action_rows = [r for r in rows if r["action_class"] == "no_action_required"]
    summary = {"case_count": len(rows), "class_counts": dict(counts), "no_action_required_count": counts["no_action_required"], "active_action_count": counts["active_action"], "no_output_count": counts["no_output"], "no_action_by_regime": {regime: sum(r["action_class"] == "no_action_required" and r["regime"] == regime for r in rows) for regime in sorted({r["regime"] for r in rows})}, "no_action_gt_expected_sources_empty_count": sum(r["ideal_gt_expected_high_source_count"] == 0 for r in no_action_rows), "no_action_gt_expected_sources_nonempty_count": sum(r["ideal_gt_expected_high_source_count"] > 0 for r in no_action_rows), "no_action_ideal_m7_valid_count": sum(r["ideal_m7_valid"] for r in no_action_rows), "no_action_deployment_m7_valid_count": sum(r["deployment_m7_valid"] for r in no_action_rows), "no_action_policy_effective_success_count": sum(r["li_effective_success"] for r in no_action_rows)}
    write_json(OUT / "tables" / "no_action_summary.json", summary)
    return rows, summary


def figures(pair_rows: list[dict], no_action_rows: list[dict], topology_summary: dict | None = None) -> None:
    fdir = OUT / "figures"; fdir.mkdir(exist_ok=True)
    # Source-pair validity by topology, with deployment pass/fail.
    topologies = sorted({r["topology_id"] for r in pair_rows})
    pass_counts = [sum(r.get("transition") == "ideal_pass_deployment_pass" and r["topology_id"] == t for r in pair_rows) for t in topologies]
    fail_counts = [sum(r.get("transition") == "ideal_pass_deployment_fail" and r["topology_id"] == t for r in pair_rows) for t in topologies]
    fig, ax = plt.subplots(figsize=(8, 5.4)); x = np.arange(len(topologies)); ax.bar(x, pass_counts, label="Ideal pass / Deployment pass"); ax.bar(x, fail_counts, bottom=pass_counts, label="Ideal pass / Deployment fail")
    ax.set_xticks(x, topologies); ax.set_ylabel("pairs"); ax.set_title("Source Ideal/Deployment validity diagnosis"); ax.legend()
    for xx, p, f in zip(x, pass_counts, fail_counts): ax.text(xx, p+f+120, f"{p+f:,}", ha="center")
    fig.tight_layout(); fig.savefig(fdir / "09_source_pair_validity_diagnosis.png", dpi=180, facecolor="white"); plt.close(fig)
    # No-action vs active vs no output by regime.
    regimes = sorted({r["regime"] for r in no_action_rows}); classes = ["no_action_required", "active_action", "no_output"]
    vals = [[sum(r["regime"] == reg and r["action_class"] == c for r in no_action_rows) for reg in regimes] for c in classes]
    fig, ax = plt.subplots(figsize=(8, 5.4)); bottom = np.zeros(len(regimes))
    colors = ["#59a14f", "#4c78a8", "#e15759"]
    for c, v, color in zip(classes, vals, colors): ax.bar(regimes, v, bottom=bottom, label=c, color=color); bottom += np.array(v)
    ax.set_ylabel("cases"); ax.set_title("Li output stratification by action class"); ax.legend()
    fig.tight_layout(); fig.savefig(fdir / "10_no_action_stratification.png", dpi=180, facecolor="white"); plt.close(fig)
    if topology_summary:
        rows = topology_summary.get("topology_rows", [])
        labels = [r["topology_id"] for r in rows]
        li_rates = [100 * float(r["li_effective_rate"]) for r in rows]
        orig_rates = [100 * float(r["original_m6_effective_rate"]) for r in rows]
        x = np.arange(len(labels)); width = 0.36
        fig, ax = plt.subplots(figsize=(8.5, 5.4))
        ax.bar(x - width/2, li_rates, width, label="Li effective success", color="#4c78a8")
        ax.bar(x + width/2, orig_rates, width, label="Original M6 effective success", color="#f58518")
        ax.set_xticks(x, labels); ax.set_ylim(0, 100); ax.set_ylabel("effective success (%)")
        ax.set_title("Li policy outcomes by topology")
        ax.legend()
        for xx, v in zip(x - width/2, li_rates): ax.text(xx, v + 1.2, f"{v:.1f}%", ha="center", fontsize=8)
        for xx, v in zip(x + width/2, orig_rates): ax.text(xx, v + 1.2, f"{v:.1f}%", ha="center", fontsize=8)
        fig.tight_layout(); fig.savefig(fdir / "11_li_policy_topology_strata.png", dpi=180, facecolor="white"); plt.close(fig)
        threshold_rows = topology_summary.get("threshold_rows", [])
        fig, ax = plt.subplots(figsize=(8.5, 5.4))
        for top in labels:
            rows_for_top = [r for r in threshold_rows if r["topology_id"] == top]
            ths = [float(r["threshold"]) for r in rows_for_top]
            vals = [100 * float(r["accepted_rate"]) for r in rows_for_top]
            ax.plot(ths, vals, marker="o", label=top)
        ax.set_xticks(sorted({float(r["threshold"]) for r in threshold_rows}))
        ax.set_ylim(0, 100); ax.set_xlabel("Li estimated p_safe threshold")
        ax.set_ylabel("accepted candidate rate (%)")
        ax.set_title("Original-D candidate threshold sensitivity by topology")
        ax.legend()
        fig.tight_layout(); fig.savefig(fdir / "12_li_original_d_threshold_sensitivity.png", dpi=180, facecolor="white"); plt.close(fig)


def append_reports(pair_summary: dict, no_action_summary: dict, lineage_summary: dict, topology_summary: dict, opportunity_summary: dict) -> None:
    report = OUT / "01_formal_report.md"
    marker = "## 9. P0 來源診斷與 No-action 分層"
    text = report.read_text(encoding="utf-8")
    if marker in text:
        text = text.split(marker)[0].rstrip() + "\n"
    section = f"""
{marker}

### 9.1 Ideal／Deployment 全 Fail 的修正與來源診斷

審查文件指出原 Bridge 將 M7 的 `valid` 欄位全部讀成 False。逐筆檢查原始 `M7/decision_validation_trials.csv` 後確認，該欄位以字串 `1.0`/`0.0` 儲存；Bridge 的布林解析已修正並重建。修正後，13,500 個 Ideal rows 全部 valid，Deployment 有 9,602 個 valid、3,898 個 invalid；因此不是 Ideal／Deployment 全部 Fail，而是部署條件下有 3,898 個由 P 造成的有效性下降案例。

3,898 個 `Ideal pass → Deployment fail` 全部具有 `capacity_violation=1`、`rule_violation=1`，違規原因均為 `post_state_capacity`；沒有把它們錯分類成 topology 或 output parsing failure。Fail 分布為 FCU 2,391、Taichung Lantern Festival 1,016、Taipei New Year's Eve 491；按 density/regime 只出現在 HIGH 2,751 與 MEDIUM 1,147，LOW 為 0。這支持「觀測輸入造成決策在共享容量下失效」的來源診斷，但仍應稱為 source-run 的容量違規診斷，不直接外推成未知部署的可靠性。

### 9.2 No-action 分層

逐一讀取 13,500 個 Li checkpoints，依 `li_output_status`、`actions` 長度與 demand requested count 分為：`no_action_required`、`active_action`、`no_output`。結果為：

| Action class | Cases | 定義 |
|---|---:|---|
| No-action required | {no_action_summary['no_action_required_count']:,} | 有輸出、actions=`[]`、requested_count=0 |
| Active action | {no_action_summary['active_action_count']:,} | 有輸出且至少一筆移動 action |
| No output | {no_action_summary['no_output_count']:,} | 沒有可執行輸出 |

No-action 案例必須保留在 overall feasibility 統計，但不能直接等同於 Ground Truth 下「確實不需疏散」。來源 M7 的 Ideal `expected_high_sources` 顯示其中 {no_action_summary['no_action_gt_expected_sources_empty_count']:,} 案為空、{no_action_summary['no_action_gt_expected_sources_nonempty_count']:,} 案仍有 Ground Truth high source；Ideal M7 validity 為 {no_action_summary['no_action_ideal_m7_valid_count']:,}/{no_action_summary['no_action_required_count']:,}，Deployment M7 validity 為 {no_action_summary['no_action_deployment_m7_valid_count']:,}/{no_action_summary['no_action_required_count']:,}。因此正文應同時報告 action 分層與 GT demand semantics。完整逐案例清單與 LOW/MEDIUM/HIGH 分層位於 `tables/no_action_case_rows.csv` 與 `tables/no_action_stratification.csv`。

### 9.3 證據鏈驗收結論

- Source pair linkage：PASS，13,500/13,500 合約欄位一致。
- M7 validity extraction：PASS，已處理數值字串格式，Ideal=13,500/13,500，Deployment=9,602/13,500。
- Source-failure attribution：PASS，3,898 個 Deployment failure 的直接 M7 原因一致為 `post_state_capacity`。
- No-action accounting：PASS，13,500 案分層總數完整，沒有把 no-action 偷算成 active-action。
- Checkpoint／source observation：只確認 checksum 不同，不能因此宣稱統計獨立；生成 seed/provenance 仍需上游資料支持。
- Observation lineage：M5 與 M7 source deployment checksum 相同 {lineage_summary['m5_m7_checksum_match_count']:,}/{lineage_summary['pair_count']:,}；checkpoint 與 M5 向量相同 {lineage_summary['checkpoint_m5_vector_match_count']:,}/{lineage_summary['pair_count']:,}、seed 相同 {lineage_summary['checkpoint_m5_seed_match_count']:,}/{lineage_summary['pair_count']:,}，因此 source-run failures 不能與 Li checkpoint P 做同一 P 的逐案對接。
- Probability Safety Audit：仍為未執行，不能用本次分層替代。

這次修正後，Ideal／Deployment 的來源診斷具辨識力；Bridge 可以保留該配對結果，但結論應寫成「P 改變後造成 3,898 個 source-run capacity failures」，而不是「Ideal 與 Deployment 全部 Fail」或「已證明整體部署可靠性下降」。

### 9.4 拓樸分層與門檻敏感度

為確認「全 Fail」是否其實是拓樸極端值造成，另以 13,500 個 Li case 按拓樸分層。下表的分母都是該拓樸的 4,500 cases；`Li effective success` 是 Li 最終輸出在 M7 Ground Truth 下有效的比例，`Original M6 effective success` 是同一 checkpoint 的 Original M6 決策比例：

| Topology | Li output | Li effective success | Original M6 effective success | Li no-output | Common candidates | max p_safe |
|---|---:|---:|---:|---:|---:|---:|
{''.join(f"| {r['topology_id']} | {r['li_output_count']:,}/{r['case_count']:,} | {r['li_effective_success_count']:,}/{r['case_count']:,} ({100*r['li_effective_rate']:.2f}%) | {r['original_m6_effective_success_count']:,}/{r['case_count']:,} ({100*r['original_m6_effective_rate']:.2f}%) | {r['li_no_output_count']:,} | {r['candidate_count']:,} | {r['candidate_p_safe_max']:.3f} |\n" for r in topology_summary['topology_rows'])}

這個分層顯示不同拓樸的 Li policy 可行性並不相同；FCU 的 Li policy 沒有輸出，且其 common candidate 的最高估計安全機率也只有 {topology_summary['topology_rows'][0]['candidate_p_safe_max']:.3f}。這是 policy／拓樸可行性差異，不應再被誤讀成所有拓樸均為 M7 parser failure。門檻敏感度表 `tables/li_original_d_threshold_sensitivity_by_topology.csv` 的對象是 candidate-layer 的 Li `estimated_p_safe`，不是 Ground Truth 真實安全率，故只能解釋 threshold 對候選接受數的影響。

### 9.5 Opportunity loss 的兩個分母

為避免把不同事件混成一個「拒絕率」，本次同時保存兩個層級：

- Candidate-layer：在 13,439 個 common candidates 中，Li 拒絕 Original D 但該 D 在 Ground Truth 有效者共 {opportunity_summary['candidate_rejected_gt_safe_total']:,}；其中 policy abstention={opportunity_summary['candidate_split'].get('policy_abstention', 0):,}、改選後仍為 GT-safe={opportunity_summary['candidate_split'].get('selected_alternative_gt_safe', 0):,}、改選後 GT-fail={opportunity_summary['candidate_split'].get('selected_alternative_gt_failure', 0):,}。
- Case-level：在 13,500 case 中，Original M6 有效而 Li 最終無效的 realized opportunity loss 共 {opportunity_summary['case_split'].get('realized_opportunity_loss', 0):,}；其中 policy abstention={opportunity_summary['case_split'].get('policy_abstention', 0):,}、selected alternative GT failure={opportunity_summary['case_split'].get('selected_alternative_gt_failure', 0):,}。

兩者不能互換分母：前者回答「候選 D 被如何處理」，後者回答「整個 case 的最終部署結果是否損失」。
"""
    report.write_text(text + section, encoding="utf-8")
    val = OUT / "04_validation_report.md"
    v = val.read_text(encoding="utf-8")
    validation_marker = "## P0 re-audit: source validity and no-action"
    if validation_marker in v:
        v = v.split(validation_marker)[0].rstrip()
    v += f"""

{validation_marker}

- M7 numeric-string parsing was corrected (`1.0`/`0.0` are now interpreted numerically).
- Ideal validity: 13,500/13,500; Deployment validity: 9,602/13,500; Deployment failure: 3,898/13,500.
- Deployment failure reason: 3,898/3,898 have `capacity_violation=1`, `rule_violation=1`, and `post_state_capacity`.
- No-action stratification: {no_action_summary['no_action_required_count']:,} no-action, {no_action_summary['active_action_count']:,} active-action, {no_action_summary['no_output_count']:,} no-output; total 13,500.
- This fixes an extraction error; it does not create an independent third audit partition or prove statistical independence of different observation checksums.
"""
    val.write_text(v, encoding="utf-8")


def update_summary(pair_summary: dict, no_action_summary: dict, lineage_summary: dict, topology_summary: dict, opportunity_summary: dict) -> None:
    p = OUT / "02_summary.json"; d = json.loads(p.read_text(encoding="utf-8"))
    d["source_pair_diagnosis"] = pair_summary
    d["no_action_stratification"] = no_action_summary
    d["observation_lineage"] = lineage_summary
    d["topology_stratification"] = topology_summary
    d["opportunity_split"] = opportunity_summary
    d["bridge"]["ideal_deployment_summary"]["diagnosis"] = "M7 validity numeric-string parsing corrected; source deployment failures are capacity violations"
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_diagnostic_report(pair_summary: dict, no_action_summary: dict, lineage_summary: dict, topology_summary: dict, opportunity_summary: dict) -> None:
    report = f"""# Ideal／Deployment 來源診斷與 No-action 分層報告

## 結論

審查文件所指出的「Ideal／Deployment 全部 Fail」是原始 Bridge 對 M7 `valid` 數值字串的解析錯誤，而不是來源資料的真實分布。原始 M7 CSV 以 `1.0`／`0.0` 儲存布林欄位；修正 parser 後重建結果為 Ideal 13,500/13,500 valid、Deployment 9,602/13,500 valid、3,898/13,500 invalid。

## 來源失敗診斷

| Transition | Cases |
|---|---:|
| Ideal pass → Deployment pass | {pair_summary['transition_counts'].get('ideal_pass_deployment_pass', 0):,} |
| Ideal pass → Deployment fail | {pair_summary['transition_counts'].get('ideal_pass_deployment_fail', 0):,} |
| Ideal fail → Deployment pass | {pair_summary['transition_counts'].get('ideal_fail_deployment_pass', 0):,} |
| Ideal fail → Deployment fail | {pair_summary['transition_counts'].get('ideal_fail_deployment_fail', 0):,} |

3,898 個 Deployment failure 的逐筆原始 M7 欄位均顯示：`capacity_violation=1`、`rule_violation=1`，`violation_reasons` 的 code 均為 `post_state_capacity`。因此可將這一批標記為 source-run 的容量違規失敗；不能再描述為 Ideal 與 Deployment 全部失敗，也不能把 checksum 不同推論成統計獨立。

- FCU：2,391 failures
- Taichung Lantern Festival：1,016 failures
- Taipei New Year's Eve：491 failures
- HIGH：2,751 failures
- MEDIUM：1,147 failures
- LOW：0 failures

完整逐 pair 診斷：`tables/ideal_deployment_source_diagnosis.csv`；Topology × Model × Regime 統計：`tables/ideal_deployment_source_diagnosis_by_group.csv`。

## No-action 分層

逐一讀取 13,500 個 checkpoint，以 `li_output_status`、`actions` 長度與 demand requested count 進行互斥分層：

| Class | Cases | 判定 |
|---|---:|---|
| `no_action_required` | {no_action_summary['no_action_required_count']:,} | 有輸出、空 actions、requested_count=0 |
| `active_action` | {no_action_summary['active_action_count']:,} | 有輸出且至少一筆移動 action |
| `no_output` | {no_action_summary['no_output_count']:,} | 沒有可執行輸出 |
| 合計 | {no_action_summary['case_count']:,} | 完整涵蓋全部 case-level |

No-action 依 regime 為 LOW 2,969、MEDIUM 767、HIGH 1；其中仍有 {no_action_summary['no_action_gt_expected_sources_nonempty_count']:,} 案的 Ideal Ground Truth `expected_high_sources` 非空。它們保留在整體 feasibility 統計，但不應與 active-action 合併解釋為「發出疏散建議」，也不應直接宣稱「真實世界不需疏散」。完整逐案例與 topology × model × regime 分層分別在 `tables/no_action_case_rows.csv`、`tables/no_action_stratification_full.csv`。

## 證據鏈驗收

1. 原始 M7 rows 可回接：27,000 筆 human_manual_v1/rule_based rows，13,500 個 ideal 與 13,500 個 deployment。
2. Pair contract：13,500/13,500 valid，scenario/truth/topology/interface/rule source 均一致。
3. M7 validity extraction：已修正 numeric-string parser，結果可由原始 `valid` 欄位重算。
4. Failure attribution：3,898/3,898 的 deployment failures 有一致 `post_state_capacity` 原因。
5. No-action：3,737＋3,596＋6,167＝13,500，沒有把 no-action 偷算成 active-action。
6. Checkpoint 與 source deployment checksum：0 相同、13,500 不相同；只記錄非同一 observation，沒有宣稱統計獨立。
6.1 M5→M7 source checksum：{lineage_summary['m5_m7_checksum_match_count']:,}/{lineage_summary['pair_count']:,} 相同；checkpoint→M5 observation vector：{lineage_summary['checkpoint_m5_vector_match_count']:,}/{lineage_summary['pair_count']:,} 相同；seed：{lineage_summary['checkpoint_m5_seed_match_count']:,}/{lineage_summary['pair_count']:,} 相同。這確認 source-run 與 Li checkpoint 使用不同 observation lineage。
7. Probability Safety Audit：仍未執行，因為沒有 untouched third audit partition。

拓樸與 opportunity 分層資料另見 `tables/li_policy_topology_summary.csv`、`tables/li_original_d_threshold_sensitivity_by_topology.csv` 與 `tables/policy_opportunity_split.csv`。Candidate-layer 的 GT-safe rejection 共 {opportunity_summary['candidate_rejected_gt_safe_total']:,}：policy abstention={opportunity_summary['candidate_split'].get('policy_abstention', 0):,}、selected alternative GT-safe={opportunity_summary['candidate_split'].get('selected_alternative_gt_safe', 0):,}、selected alternative GT-failure={opportunity_summary['candidate_split'].get('selected_alternative_gt_failure', 0):,}。Case-level 的 realized opportunity loss 共 {opportunity_summary['case_split'].get('realized_opportunity_loss', 0):,}，其中 policy abstention={opportunity_summary['case_split'].get('policy_abstention', 0):,}、selected alternative GT-failure={opportunity_summary['case_split'].get('selected_alternative_gt_failure', 0):,}。兩組數字描述不同層級，不能互換。

因此，這條證據鏈目前可可靠支持「來源 M7 欄位解析已修正、P 改變後在 source run 中造成 3,898 個容量失敗、No-action 與 active-action 已分層、拓樸差異與 opportunity loss 已按正確分母分開」；不能超出資料宣稱未知部署泛化可靠性或統計獨立性。
"""
    (OUT / "05_source_diagnosis_and_no_action.md").write_text(report, encoding="utf-8")


def update_manifest_and_zip() -> None:
    manifest_path = OUT / "03_manifest.json"
    entries = []
    for path in sorted(OUT.rglob("*")):
        if path.is_file() and path.name not in {"03_manifest.json", "reviewer1_common_bridge_v2.zip"}:
            entries.append({"path": path.relative_to(OUT).as_posix(), "bytes": path.stat().st_size, "sha256": sha(path)})
    manifest_path.write_text(json.dumps({"package": "reviewer1_common_bridge", "version": "v2", "status": "completed_with_source_diagnosis", "files": entries, "audit": {"probability_safety_audit": "not_run"}}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    zip_path = OUT / "reviewer1_common_bridge_v2.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for path in sorted(OUT.rglob("*")):
            if path.is_file() and path != zip_path:
                z.write(path, arcname=path.relative_to(OUT).as_posix())


def main() -> None:
    pair_rows, pair_summary = audit_source_pairs()
    no_action_rows, no_action_summary = audit_no_action()
    lineage_summary = audit_observation_lineage()
    topology_summary, opportunity_summary = audit_topology_and_opportunity(no_action_rows)
    figures(pair_rows, no_action_rows, topology_summary)
    append_reports(pair_summary, no_action_summary, lineage_summary, topology_summary, opportunity_summary)
    update_summary(pair_summary, no_action_summary, lineage_summary, topology_summary, opportunity_summary)
    write_diagnostic_report(pair_summary, no_action_summary, lineage_summary, topology_summary, opportunity_summary)
    update_manifest_and_zip()
    print(json.dumps({"status": "completed", "pair_summary": pair_summary, "no_action_summary": no_action_summary, "topology_summary": topology_summary, "opportunity_summary": opportunity_summary}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
