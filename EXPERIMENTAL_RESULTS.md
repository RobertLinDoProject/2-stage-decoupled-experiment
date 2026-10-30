# Experimental Design and Results

This repository contains the implementation of a two-stage, decoupled crowd-evacuation experiment. The study evaluates how errors in observed population counts affect evacuation decisions and independently validated safety. It also compares safety-risk estimation methods and examines what stage-level evidence reveals about failure sources.

## Research questions and experiment sequence

| Experiment | Question | Evidence |
|---|---|---|
| End-to-end evaluation | How does empirical perception error change validated evacuation reliability under matched scenarios? | Paired ideal and deployment decisions, M0–M9 artifacts, and independent M7 validation. |
| Uncertainty-propagation baseline | Does the two-stage safety score preserve discrimination relative to a possible-world Monte Carlo estimate on the same action and safety event? | Common-candidate comparison, convergence, calibration, and runtime analyses. |
| Stagewise failure effects | Which changes in perception propagate to decisions and safety, and how do perception and decision faults interact? | Ideal/deployment pairs and controlled NONE, P, D, and PD interventions. |
| Fault-source attribution | Can stagewise replacement outcomes identify the source of an observed failure? | Label-blind rule-based diagnosis evaluated against known injected sources. |

These experiments have different denominators and answer different questions. Their rates must not be pooled into one overall accuracy measure.

## Shared setting

The source experiment covers three site topologies, five perception models, and low, medium, and high population regimes. The formal end-to-end design also compares two rule sources and the `rule_based` and `gai` decision interfaces. Each formal condition uses 300 trials, and each regime uses 300 scenarios. The canonical M7 table has 108,000 validation rows.

A decision passes independent validation only when its movements obey adjacency and exit rules, destination capacities are respected, population flow is conserved, and required demand is served. Validation uses the source scenario's true population rather than the perception model's own estimate.

The canonical end-to-end run is `decoupled-2-stage-20260807T174811035498Z-d772caee`. Its pipeline is:

```text
M0 experiment manifest -> M1 perception samples -> M2 empirical residuals
-> M3 topology and capacity -> M4 scenario truth -> M5 observation
-> M6 evacuation decision -> M7 independent validation
-> M8 aggregate metrics -> M9 delivery and reproducibility manifests
```

The run status is `SUCCEEDED`, but the GAI subset includes 3,904 failed external calls out of 112,837. Results for that subset should retain this limitation; the overall run status does not imply every GAI request succeeded.

## Uncertainty-propagation baseline comparison

The comparison fixes the observation, topology, original M6 action, empirical residual calibration, safety event, and 0.95 threshold. The Li-inspired baseline estimates the action's safe probability with 1,000 sampled possible worlds. The two-stage method computes an analytic score under the same marginal residual and node-independence assumptions. This is a matched safety-validation comparison, not a reproduction of the original Li planner.

The source data use disjoint calibration and evaluation groups: 251 source groups for calibration and 65 for evaluation. Of 13,500 paired scenarios, 61 lacked a complete common action and were excluded before outcome inspection, leaving 13,439 common candidates.

| Measure | Result |
|---|---:|
| Two-stage AUROC | 0.9013 |
| Monte Carlo baseline AUROC | 0.8989 |
| Two-stage AUPRC | 0.7901 |
| Monte Carlo baseline AUPRC | 0.7578 |
| Pearson correlation between safety scores | 0.999881 |
| Median time per case, analytic two-stage score | 0.1274 ms |
| Median time per case, 1,000-world baseline | 11.8755 ms |

Accuracy, precision, recall, and F1 at the fixed threshold were nearly identical. The paired accuracy comparison had McNemar two-sided `p = 0.2820`; it does not establish a significant thresholded-accuracy advantage. The runtime figures describe this implementation and hardware, not a universal speed guarantee.

Five random seeds and sample counts from 20 through 10,000 were used for convergence analyses. The AUROC and AUPRC differences decreased as the number of sampled worlds increased. At high sample counts, Brier score and expected calibration error approached the analytic score. The expected calibration error remained about 0.146, so these scores should not be presented as perfectly calibrated incident probabilities. Both methods assume independent node-level residuals because paired, simultaneous cross-node errors were unavailable.

## Stagewise failure effects

The ideal/deployment analysis pairs 13,500 scenarios. A perception change altered the decision in 72.15% of pairs, while the final safety outcome changed in 28.87%. A changed decision therefore does not by itself imply a changed safety outcome.

The controlled analysis uses two decision-fault types, `non_adjacent_destination` and `destination_capacity_overflow`. For each source pair it evaluates four conditions: no injected fault (NONE), perception fault only (P), decision fault only (D), and both faults (PD). This gives 27,000 intervention groups and 108,000 cells. The main analysis reports a perception effect of 0.2887, a decision effect of 0.5469, a combined effect of 0.5508, and an interaction of -0.2848 on the binary failure outcome.

A separate effective-intervention subset contains 16,385 complete groups in which the intended interventions changed their corresponding conditions. Its higher failure rates do not replace the full-group results. The negative interaction is largely consistent with saturation and masking in a binary pass/fail outcome: once either fault causes failure, the joint condition cannot count that failure twice. The fault types are explicit rule violations, so their dominance in this experiment is not a general claim about all decision errors.

## Fault-source attribution

For each observed failure, the diagnostic rule checks the original outcome and three counterfactual replacements: corrected perception, corrected decision, and both corrected. The rule receives validation outcomes, not the known source label or injection record. Known labels are used only for evaluation. The analysis is controlled and offline; access to true population in a replacement check is not a deployment-time capability.

The failure-only evaluation contains 37,433 cases with known P, D, or PD sources. It correctly diagnoses 29,226 cases:

| Measure | Result |
|---|---:|
| Accuracy | 0.7808 (95% grouped-bootstrap CI: 0.7714–0.7900) |
| Macro-F1 | 0.7866 (95% grouped-bootstrap CI: 0.7772–0.7958) |
| P recall | 1.0000 |
| D recall | 1.0000 |
| PD recall | 0.4482 |

The intervals use 2,000 bootstrap resamples of 2,700 scenario groups. PD precision is 1.0000, but PD recall shows that more than half of jointly injected failures are not uniquely identifiable from these replacement outcomes. The rule returns fixed classes rather than continuous class scores, so AUROC and AUPRC are not defined for this diagnostic output.

## Code and frozen evidence

Start with the [experiment index](experiments/paper_reproduction/README.md) for the source files, API/frontend entry points, and execution order. The [official experiment registry](experiments/official/official_experiments.json) records the formal end-to-end request and a reference Fault Attribution job. The baseline and stagewise runners use a separate frozen Fault Attribution job (`fault-befadf3bee90`, revision `20260930T001941-862cba58`) and Li baseline job (`li-5c3553c7698a44c3`). These identifiers distinguish separate evidence bundles, not different definitions of the experiments.

The large frozen `storage/published/` artifacts and generated `storage/validation/` tables are not included in Git. Exact reproduction of the reported numbers requires those source artifacts and their checksums. The repository supplies the executable code, formal configuration, topology and perception inputs, and instructions for generating new runs without overwriting canonical evidence.
