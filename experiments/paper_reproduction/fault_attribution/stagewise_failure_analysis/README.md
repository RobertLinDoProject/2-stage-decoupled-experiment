# Stagewise Failure-Effect Analysis

This analysis uses controlled Perception × Decision interventions to examine whether perception errors change decisions, whether those decision changes affect safety outcomes, and how stagewise main effects and interactions behave. The curated runner is a copy of the original C4-v9 analysis script:

programs/experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v9_decoupling_effects.py

Run the original source from the repository root:

    .venv\Scripts\python.exe experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v9_decoupling_effects.py

## Required inputs

The analysis inherits `c4_v8_real_summary.json` and `c4_v8_real_results.csv` from the baseline comparison. It reads `storage/validation/common_decision_evaluation_bridge_v2/ideal_deployment_pairs.csv` and the frozen Fault Attribution evaluation from job `fault-befadf3bee90`, revision `20260930T001941-862cba58`. The original program is authoritative for input paths and checksum validation. If frozen inputs are missing, consult the [baseline comparison guide](../../baseline_comparison/README.md); do not substitute results from a different revision.

This offline analysis has no interactive controls. Its exported tables are presented in the [Paper Results page](../../presentation/README.md); the [Fault Attribution entry point](../README.md) documents the interactive diagnosis page. Reported values and interpretation limits are in the [experimental design and results](../../../../EXPERIMENTAL_RESULTS.md).
