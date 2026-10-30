# Two-Stage Decoupled Crowd-Evacuation End-to-End Experiment

This experiment covers the original End-to-End line in the official registry and the canonical run's M0–M9 artifacts. The official experiment guide and official_experiments.json are authoritative for the formal runner, configuration, topology inputs, frozen request, canonical run ID, and rerun limitations.

Canonical run: decoupled-2-stage-20260807T174811035498Z-d772caee.

## Frontend and backend presentation

- Experiment controls and M0–M9 results: repository-root frontend/src/app/App.tsx at /.
- API and execution flow: repository-root backend/src/two_stage/api/routers/decoupled_experiment.py and its application services.

See the [frontend presentation index](../presentation/README.md) for the full application mapping and startup entry point. This directory is an index; it does not copy canonical data or replace the official registry.
