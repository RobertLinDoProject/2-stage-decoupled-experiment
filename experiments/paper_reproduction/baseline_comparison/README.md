# Uncertainty-Propagation Baseline and Safety-Validation Comparison

This experiment compares a Li-inspired Monte Carlo possible-world baseline with Two-Stage safety validation under the same observations, actions, topology, calibration residuals, safety event, and threshold. It also examines sampling convergence, calibration efficiency, low-sample behavior, and threshold sensitivity.

## Source files

The programs/ directory contains curated copies of the following sources, preserving their repository-relative paths:

- experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v8_real_artifacts.py: primary baseline comparison.
- run_c4_v8_route_a_convergence.py: possible-world sampling convergence.
- run_c4_v8_route_a_calibration_efficiency.py: calibration metrics and computational cost.
- run_c4_v8_route_a_low_k_curve.py: sensitivity to a low number of samples.
- run_c4_v8_threshold_sensitivity.py: safety-threshold sensitivity.
- backend/src/two_stage/application/services/li_baseline.py and li_baseline_experiment.py, plus backend/src/two_stage/api/routers/li_baseline.py: baseline kernel, job generation, and API.
- backend/src/two_stage/tests/test_li_baseline.py and backend/pyproject.toml: focused test and dependency reference.
- scripts/build_common_decision_evaluation_bridge_v2.py: regenerates the shared candidate assessment and paired decision evaluation tables from the frozen Li and M6/M7 records.
- scripts/audit_bridge_v2_source_and_no_action.py: audits source M7 parsing, no-action cases, and topology strata for the same comparison package.

The curated copies are not a standalone package. To reproduce the analyses, run the original source paths from the repository root:

    .venv\Scripts\python.exe scripts/build_common_decision_evaluation_bridge_v2.py
    .venv\Scripts\python.exe experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v8_real_artifacts.py
    .venv\Scripts\python.exe experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v8_route_a_convergence.py
    .venv\Scripts\python.exe experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v8_route_a_calibration_efficiency.py
    .venv\Scripts\python.exe experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v8_route_a_low_k_curve.py
    .venv\Scripts\python.exe experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v8_threshold_sensitivity.py

The source and no-action audit is optional after the bridge has been generated:

    .venv\Scripts\python.exe scripts/audit_bridge_v2_source_and_no_action.py

## Frozen inputs

The primary comparison uses the E2E run `decoupled-2-stage-20260807T174811035498Z-d772caee`, Li job `li-5c3553c7698a44c3`, Fault Attribution job `fault-befadf3bee90` at revision `20260930T001941-862cba58`, and `storage/validation/common_decision_evaluation_bridge_v2/common_candidate_assessment.csv`. These frozen analysis job IDs are fixed in the original runner; the formal experiment registry lists a different reference Fault Attribution job. The Li inputs and split manifest, source files named in their checksum manifest, and analysis fault formal evaluation must be available before execution.

The large frozen `storage/published/` artifacts and generated `storage/validation/` tables are local data dependencies; they are excluded from this code publication. Regenerating the bridge additionally needs the Li checkpoint files and the source M6/M7 records. The script validates source checksums, so a different run cannot silently replace the reported evidence.

The results also provide inputs for the [stagewise failure-effect analysis](../fault_attribution/stagewise_failure_analysis/README.md). There is no dedicated frontend page for this offline comparison; see the [frontend presentation index](../presentation/README.md) for the shared application routes.

See the [experimental design and results](../../../EXPERIMENTAL_RESULTS.md) for reported values and interpretation limits. Canonical inputs and results are not copied into this package.
