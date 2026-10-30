# Paper Experiment Reproduction Index

This directory follows the research questions and experiment purposes in the paper. Readers can locate the implementation by experiment topic; directory names do not use reviewer question numbers or internal route labels.

## Experiment entry points

| Research topic in the paper | Directory | Contents |
|---|---|---|
| End-to-end evaluation of two-stage decoupled crowd evacuation | [end_to_end_evacuation](end_to_end_evacuation/README.md) | Official registry, canonical M0–M9 run, and execution guidance |
| Uncertainty-propagation baseline and safety-validation comparison | [baseline_comparison](baseline_comparison/README.md) | Li-inspired Monte Carlo baseline, Two-Stage comparison, convergence, and sensitivity analyses |
| Stagewise failure effects and fault-source attribution | [fault_attribution](fault_attribution/README.md) | Controlled failure analysis, rule-based counterfactual diagnosis, and related code |

The [official experiment guide](../official/README.md) and official_experiments.json remain authoritative for formal experiment paths and canonical evidence. This index does not replace the official registry or include the large datasets.

## Shared backend, frontend, and result presentation

The canonical backend and frontend source remain in the repository-root backend/ and frontend/ directories. Experiments do not duplicate the shared application. See the [frontend presentation index](presentation/README.md) for page routes and source files.

| Page | Route | Presentation |
|---|---|---|
| Main page | / | Experiment controls, runs, and M0–M9 results in frontend/src/app/App.tsx |
| Fault Attribution | /fault-attribution | Interactive controls and detailed results in frontend/src/app/FaultAttributionPage.tsx |

Baseline Comparison and stagewise failure-effect analysis are offline analyses and do not currently have dedicated frontend routes. Follow each experiment README to locate its inputs, source code, and outputs, and run it from the repository root when applicable.

## Shared dependencies and data

- The programs/ directories in the curated packages contain copies of original source files and preserve their repository-relative paths for inspection.
- The canonical dependencies remain at their original repository paths. Do not remove or rewrite original sources because curated copies exist.
- Canonical inputs and results remain at the data/ and storage/ paths listed in the registry. Large results are not copied into this index.
- See each experiment README for frozen inputs, execution commands, and limitations.
