# Formal End-to-End and Fault Attribution Experiments

This directory records the formal end-to-end experiment and the Fault Attribution job derived from a successful source run. The [registry](official_experiments.json) is authoritative for the frozen requests, canonical identifiers, required paths, and expected outcomes. The [paper experiment index](../paper_reproduction/README.md) also covers the uncertainty-propagation baseline and stagewise failure analyses.

## Start the API

```powershell
docker compose up -d --build
Invoke-RestMethod http://localhost:18000/api/v1/health
```

Docker mounts `data/` as read-only input and writes results to `storage/`. A new run or job receives a new identifier and must not overwrite these canonical artifacts:

- End-to-end run: `decoupled-2-stage-20260807T174811035498Z-d772caee`
- Reference Fault Attribution job: `fault-2fc1fea3ba12`
- Reference formal-evaluation revision: `20260930T000538-84579bb2`

## End-to-end evaluation

The canonical design covers three topologies, five perception models, three density regimes, two rule sources, and `rule_based` and `gai` decision interfaces. Each condition uses 300 trials, and each regime uses 300 scenarios. M7 contains 108,000 independent-validation rows.

Read the frozen request from the registry and run the read-only preflight:

```powershell
$registry = Get-Content experiments/official/official_experiments.json -Raw | ConvertFrom-Json
$request = $registry.experiment_lines.end_to_end_main.execution.request | ConvertTo-Json -Depth 10
Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:18000/api/v1/decoupled-2-stage-experiment/preflight `
  -ContentType application/json `
  -Body $request
```

After checking provider access and capacity, submit the same request for a new run:

```powershell
Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:18000/api/v1/decoupled-2-stage-experiment/runs `
  -ContentType application/json `
  -Body $request
```

This is a large formal run. The canonical run made 112,837 external calls to the local Ollama provider, of which 3,904 failed. Its overall status was `SUCCEEDED`, while the GAI subset had `failed` status. Report that limitation when interpreting GAI results.

## Fault Attribution

Fault Attribution requires a completed end-to-end source run. The reference job applies NONE, P, D, and PD conditions to 27,000 paired groups, producing 108,000 cases. Decision faults include `non_adjacent_destination` and `destination_capacity_overflow`.

```powershell
$runId = 'decoupled-2-stage-20260807T174811035498Z-d772caee'
$faultRequest = $registry.experiment_lines.fault_attribution.execution.request | ConvertTo-Json -Depth 10
Invoke-RestMethod `
  -Method Post `
  -Uri "http://localhost:18000/api/v1/decoupled-2-stage-experiment/runs/$runId/fault-attribution/preflight" `
  -ContentType application/json `
  -Body $faultRequest
```

Create a new job:

```powershell
$created = Invoke-RestMethod `
  -Method Post `
  -Uri "http://localhost:18000/api/v1/decoupled-2-stage-experiment/runs/$runId/fault-attribution/jobs" `
  -ContentType application/json `
  -Body $faultRequest
$created
```

After the job completes, generate a formal evaluation for its new job ID:

```powershell
$jobId = $created.job_id
Invoke-RestMethod `
  -Method Post `
  -Uri "http://localhost:18000/api/v1/decoupled-2-stage-experiment/runs/$runId/fault-attribution/jobs/$jobId/formal-evaluation"
```

The reference evaluation contains 37,433 failure-only classification cases and 29,226 correct diagnoses (accuracy `0.7807549`). Source-specific measures and 2,000 scenario-group bootstrap resamples are stored in the recorded revision. The baseline and stagewise analyses use a separate frozen fault job; see the [experimental results](../../EXPERIMENTAL_RESULTS.md) for that distinction.
