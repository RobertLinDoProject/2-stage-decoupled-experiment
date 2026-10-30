# Stagewise Failure Effects and Fault-Source Attribution

This directory collects the core backend, interactive pages, and tests for the Two-Stage fault experiments. The research has two parts: controlled interventions analyze how perception and decision stages affect final outcomes; a fixed rule-based method then uses stagewise evidence to diagnose the failure source counterfactually, without reading the source labels.

## Core source and interactive pages

The programs/ directory contains copies of the original sources:

- backend/src/two_stage/application/services/fault_attribution.py and fault_classification.py: failure cases and fixed-rule diagnosis.
- backend/src/two_stage/api/routers/decoupled_experiment.py, backend/src/two_stage/application/services/run_execution.py, and backend/src/two_stage/api/main.py: API and execution integration.
- backend/src/two_stage/tests/: tests for fault cases and classification.
- frontend/src/app/FaultAttributionPage.tsx, FaultAttributionPanel.tsx, FailureClassification.tsx, and PairedInterventionPatterns.tsx: experiment controls and result presentation.

The offline stagewise failure-effect analysis is documented separately in [stagewise_failure_analysis](stagewise_failure_analysis/README.md). The two parts use different inputs and execution procedures; follow the corresponding README.

For the official API experiment's canonical job, formal revision, request, and execution procedure, see the [official experiment guide](../../official/README.md). The interactive page is available at /fault-attribution. The canonical frontend source remains in the repository-root frontend/ directory; see the [frontend presentation index](../presentation/README.md).

This package does not include the large storage/ inputs or results. A new API run requires a fully completed source run. See the [full experiment report](../../../Reviewer1_第一題_RouteA_B1_B2_B3_完整實驗報告.md) for reported values and limitations.