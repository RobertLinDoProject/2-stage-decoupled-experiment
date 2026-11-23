from __future__ import annotations

import csv
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
OUT = HERE / "outputs"
RESULTS = OUT / "c4_v8_real_results.csv"
SUMMARY = OUT / "c4_v8_real_summary.json"
CSV_OUT = OUT / "c4_v8_threshold_sensitivity.csv"
MD_OUT = OUT / "c4_v8_threshold_sensitivity.md"

# Pre-specified operating points. The 0.95 point is the primary C4-v8 result;
# the surrounding values are used only for sensitivity analysis.
THRESHOLDS = [0.80, 0.85, 0.90, 0.925, 0.95, 0.975, 0.99, 0.995]


def metric_rows(labels: list[int], safe_scores: list[float], threshold: float) -> dict[str, float | int]:
    predictions = [int(score < threshold) for score in safe_scores]  # 1 = predicted unsafe
    tp = sum(pred == 1 and label == 1 for pred, label in zip(predictions, labels, strict=True))
    fp = sum(pred == 1 and label == 0 for pred, label in zip(predictions, labels, strict=True))
    fn = sum(pred == 0 and label == 1 for pred, label in zip(predictions, labels, strict=True))
    tn = sum(pred == 0 and label == 0 for pred, label in zip(predictions, labels, strict=True))
    n = len(labels)
    positives = sum(labels)
    negatives = n - positives
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / positives if positives else 0.0
    specificity = tn / negatives if negatives else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "threshold_p_safe": threshold,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "accuracy": (tp + tn) / n,
        "precision": precision,
        "recall": recall,
        "specificity": specificity,
        "f1": f1,
        "unsafe_acceptance_rate": fn / positives if positives else 0.0,
        "predicted_unsafe_rate": sum(predictions) / n,
        "safe_rejection_rate": fp / negatives if negatives else 0.0,
    }


def fmt(value: float) -> str:
    return f"{value:.4f}"


def main(
    *,
    results_csv: Path = RESULTS,
    summary_json: Path = SUMMARY,
    output_dir: Path = OUT,
    write_legacy_report: bool = True,
) -> list[dict[str, float | int | str]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    with results_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    labels = [int(row["unsafe_truth"]) for row in rows]
    baseline = [float(row["baseline_p_safe"]) for row in rows]
    two_stage = [float(row["two_stage_p_safe"]) for row in rows]

    summary = json.loads(summary_json.read_text(encoding="utf-8"))["route_A_safety_validation"]
    auc_constant = {
        "baseline_auroc": float(summary["Li_UQ_Baseline"]["auroc"]),
        "two_stage_auroc": float(summary["Two_Stage"]["auroc"]),
        "baseline_auprc": float(summary["Li_UQ_Baseline"]["auprc"]),
        "two_stage_auprc": float(summary["Two_Stage"]["auprc"]),
    }

    output_rows: list[dict[str, float | int | str]] = []
    for threshold in THRESHOLDS:
        base = metric_rows(labels, baseline, threshold)
        two = metric_rows(labels, two_stage, threshold)
        for method, metrics in (("Baseline", base), ("Two-Stage", two)):
            output_rows.append(
                {
                    "method": method,
                    **metrics,
                    **auc_constant,
                }
            )
        output_rows.append(
            {
                "method": "Two-Stage minus Baseline",
                "threshold_p_safe": threshold,
                "accuracy": two["accuracy"] - base["accuracy"],
                "precision": two["precision"] - base["precision"],
                "recall": two["recall"] - base["recall"],
                "specificity": two["specificity"] - base["specificity"],
                "f1": two["f1"] - base["f1"],
                "unsafe_acceptance_rate": two["unsafe_acceptance_rate"] - base["unsafe_acceptance_rate"],
                "predicted_unsafe_rate": two["predicted_unsafe_rate"] - base["predicted_unsafe_rate"],
                "safe_rejection_rate": two["safe_rejection_rate"] - base["safe_rejection_rate"],
                "tp": two["tp"] - base["tp"],
                "fp": two["fp"] - base["fp"],
                "fn": two["fn"] - base["fn"],
                "tn": two["tn"] - base["tn"],
                **auc_constant,
            }
        )

    fieldnames = list(output_rows[0].keys())
    csv_out = output_dir / CSV_OUT.name
    md_out = output_dir / MD_OUT.name
    with csv_out.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(output_rows)

    lines = [
        "# C4-v8 Route A：safety threshold sensitivity",
        "",
        f"固定同一批 **{len(rows):,}** 筆 Route A held-out cases，只改 `p_safe` operating threshold。主實驗 threshold 為 **0.95**；其他 threshold 是預先指定的敏感度分析，不重新調參。",
        "",
        "## 重要解讀",
        "",
        "- Accuracy、Precision、Recall、Specificity、F1、unsafe acceptance rate 會隨 threshold 改變。",
        "- AUROC/AUPRC 不會隨 threshold 改變，因為它們使用完整的連續 score ranking；本表重複列出固定值供對照。",
        "- 這是 threshold sensitivity，不是重新選擇最佳 threshold；0.95 仍是主要報告 operating point。",
        "",
        "## Baseline 與 Two-Stage",
        "",
        "| p_safe threshold | Method | Accuracy | Precision | Recall | Specificity | F1 | Unsafe acceptance | Pred. unsafe rate | AUROC | AUPRC |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for threshold in THRESHOLDS:
        base = next(row for row in output_rows if row["method"] == "Baseline" and row["threshold_p_safe"] == threshold)
        two = next(row for row in output_rows if row["method"] == "Two-Stage" and row["threshold_p_safe"] == threshold)
        for row in (base, two):
            lines.append(
                f"| {row['threshold_p_safe']:.3f} | {row['method']} | {fmt(float(row['accuracy']))} | {fmt(float(row['precision']))} | {fmt(float(row['recall']))} | {fmt(float(row['specificity']))} | {fmt(float(row['f1']))} | {fmt(float(row['unsafe_acceptance_rate']))} | {fmt(float(row['predicted_unsafe_rate']))} | {fmt(float(row['baseline_auroc'] if row['method']=='Baseline' else row['two_stage_auroc']))} | {fmt(float(row['baseline_auprc'] if row['method']=='Baseline' else row['two_stage_auprc']))} |"
            )
    lines += [
        "",
        "## Two-Stage − Baseline 差值",
        "",
        "| p_safe threshold | Δ Accuracy | Δ Precision | Δ Recall | Δ Specificity | Δ F1 | Δ Unsafe acceptance |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for threshold in THRESHOLDS:
        row = next(row for row in output_rows if row["method"] == "Two-Stage minus Baseline" and row["threshold_p_safe"] == threshold)
        lines.append(
            f"| {threshold:.3f} | {float(row['accuracy']):+.4f} | {float(row['precision']):+.4f} | {float(row['recall']):+.4f} | {float(row['specificity']):+.4f} | {float(row['f1']):+.4f} | {float(row['unsafe_acceptance_rate']):+.4f} |"
        )
    lines += [
        "",
        "## 注意",
        "",
        "本分析只改門檻，不改 observation、action、topology、calibration、M7 truth 或任何 score 計算；因此可用來判斷結論是否依賴單一 0.95 operating point。",
        "",
    ]
    md_out.write_text("\n".join(lines), encoding="utf-8")
    if write_legacy_report:
        print(f"Wrote {csv_out}")
        print(f"Wrote {md_out}")
    return output_rows


if __name__ == "__main__":
    main()
