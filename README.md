# Two-Stage Decoupled Crowd Evacuation Experiments

This repository contains the executable code for a two-stage crowd-evacuation study. It evaluates how empirical population-perception error affects decisions and safety, compares uncertainty-propagation and analytic safety validation, measures stagewise failure effects, and diagnoses failure sources from controlled interventions.

Read the [experimental design and results](EXPERIMENTAL_RESULTS.md) for the study questions, denominators, findings, and limitations. The [experiment index](experiments/paper_reproduction/README.md) maps each study topic to its source code. The [official experiment registry](experiments/official/official_experiments.json) records frozen requests and canonical evidence paths.

## Experiment map

| Study component | Executable source | Presentation |
|---|---|---|
| End-to-end evacuation evaluation | `backend/src/two_stage/api/routers/decoupled_experiment.py` and `backend/src/two_stage/application/use_cases/decoupled_2_stage_experiment.py` | Main frontend page `/`, including M0–M9 results |
| Uncertainty-propagation baseline comparison | `backend/src/two_stage/application/services/li_baseline.py`, `li_baseline_experiment.py`, and the baseline analysis runners under `experiments/exp_a/c4_rule_based_architecture_isolation/` | Baseline API and offline analyses |
| Stagewise failure-effect analysis | `experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v9_decoupling_effects.py` | Offline analysis |
| Fault-source attribution | `backend/src/two_stage/application/services/fault_attribution.py` and `fault_classification.py` | Frontend page `/fault-attribution` |

The `experiments/paper_reproduction/` directory groups study materials by research topic. Its `programs/` directories are inspectable copies; run the original source paths shown in each guide.

## Run the application

Docker Compose builds the API and frontend. Copy `.env.example` to `.env` and configure the model provider required by the selected experiment:

```powershell
Copy-Item .env.example .env
docker compose up -d --build
Invoke-RestMethod http://localhost:18000/api/v1/health
```

The frontend is available at `http://localhost:5273/` by default. See the [formal execution guide](experiments/official/README.md) for preflight and job requests. See the [baseline comparison](experiments/paper_reproduction/baseline_comparison/README.md) and [stagewise analysis](experiments/paper_reproduction/fault_attribution/stagewise_failure_analysis/README.md) guides for offline execution order.

## Data availability

Perception and topology inputs live in `data/`. Canonical M0–M9 results, baseline jobs, fault jobs, and derived analysis tables live in `storage/` and are excluded from Git because of their size. The code can generate new runs, but reproducing the exact reported numbers requires the frozen artifacts and checksum validation described in the experiment guides.
