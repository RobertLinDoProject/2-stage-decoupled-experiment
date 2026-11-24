# Paper Experiment Reproduction Index

This directory follows the study's research questions and experiment sequence. Readers can locate implementations by scientific purpose, from end-to-end evaluation through safety comparison and failure analysis.

## Run from the frontend

The frontend can start the complete registered paper workflow and show its progress. From Windows PowerShell in the repository root:

1. Create `.env` from `.env.example` and start the API and frontend:

   ```powershell
   Copy-Item .env.example .env
   docker compose up -d --build
   Invoke-RestMethod http://localhost:18000/api/v1/health
   ```

2. Start Ollama on the same computer and install the required model:

   ```powershell
   ollama pull mistral:7b-instruct-v0.3-q4_K_M
   ```

3. Open `http://localhost:5273/` and click **Run Full Paper Experiment** in the **Full Paper Experiment and Paper Results** panel. The API verifies Ollama connectivity and model availability before queuing the run. Keep Docker and Ollama running while it executes.

4. Monitor the panel on the home page. It updates the current workflow stage, completed-stage count and percentage. During the end-to-end stage it also displays the current M0–M9 substage. Refreshing the page reconnects to the active run. The start button remains disabled until that run finishes.

5. On completion, click **Open This Paper Results**, or open `http://localhost:5273/paper-results`. Generated outputs are under `storage/paper_runs/<run-directory>/`. Failed runs show an error on the home page and remain in the Paper Results run history with completed stages and the failure reason.

Use **Run Selected End-to-End Conditions Only** for a custom end-to-end run. It does not run the full analysis/export workflow and therefore does not create a complete set of Paper Results. Start with **Run Full Paper Experiment** when you need the end-to-end results together with baseline comparison, fault analyses, statistical results, tables, and figures. The full registered configuration uses 300 trials per condition and both decision interfaces; expect a long run and substantial disk use.

## Run the paper experiments

Install Docker with Compose and run a local Ollama server with the Mistral model
used by this workflow. From the repository root:

```sh
ollama pull mistral:7b-instruct-v0.3-q4_K_M
docker compose -f compose.paper.yml run --rm --build reproduce
```

The runner starts with the checked-in perception predictions and topology
inputs. It generates one end-to-end run, then supplies that run and its
analysis job IDs to the Monte Carlo comparison, convergence and threshold
sensitivity analyses, controlled fault analyses, Mistral repeatability and
statistical validation. The paper configuration uses
300 trials per condition and both decision interfaces. Allow time and disk
space for the full experiment. The original deployment alone issued over
100,000 model calls. Running Ollama on an accessible server is also supported
through `PAPER_OLLAMA_URL`, which must point to its `/api/chat` endpoint.
On Linux, configure Ollama so the Docker container can reach it.

Outputs are written to `storage/paper_runs/<run-directory>/`. The generated
`experiment_manifest.json` records the configuration, model digest, stages, and
output paths. The `tables/` and `figures/` directories contain Tables I–VIII
and Figures 5–6 as CSV and PNG. The `analyses/` directory also contains the
Monte Carlo convergence and safety-threshold sensitivity tables, calibration
and sampling-budget outputs, and controlled stagewise effects. Separate
subdirectories contain model-repeatability records and statistical estimates.

For a small local check without Ollama:

```sh
docker compose -f compose.paper.yml run --rm --build reproduce --mode smoke
```

Use `--mode smoke-live` to test the same small workload with Ollama and the
repeatability stages enabled. Smoke modes verify the workflow but do not
produce paper-scale estimates. Only the `paper` mode runs the full experiment.
To continue an interrupted run, pass the same mode and its output directory:

```sh
docker compose -f compose.paper.yml run --rm reproduce --resume --output storage/paper_runs/<run-directory>
```

If a run was started in a smoke mode, also pass its corresponding `--mode`.
For native execution, use Python 3.12 and the paper dependencies:

```sh
python -m pip install -e "./backend[paper]"
python experiments/paper_reproduction/run.py --mode smoke
```

The full native run uses the same script with its default mode and connects
to Ollama at `http://127.0.0.1:11434/api/chat` by default.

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
| Paper Results | /paper-results | Generated Tables I–VIII, stagewise failure-effect tables, Figures 5–6, and run metadata in frontend/src/app/PaperResultsPage.tsx |

Baseline Comparison and stagewise failure-effect analyses are generated offline; the Paper Results page presents their exported tables alongside the end-to-end results. Follow each experiment README to locate its inputs, source code, and execution guidance.

## Shared dependencies and data

- The programs/ directories in the curated packages contain copies of original source files and preserve their repository-relative paths for inspection.
- The canonical dependencies remain at their original repository paths. Do not remove or rewrite original sources because curated copies exist.
- Canonical inputs and results remain at the data/ and storage/ paths listed in the registry. Large results are not copied into this index.
- See each experiment README for frozen inputs, execution commands, and limitations.
