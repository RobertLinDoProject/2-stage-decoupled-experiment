"""Run and resume the paper experiments in a self-contained output directory."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend/src"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "experiments/exp_a/c4_rule_based_architecture_isolation"))

from build_common_decision_evaluation_bridge_v2 import build_bridge
from two_stage.application.services.fault_attribution import FaultAttributionService
from two_stage.application.services.li_baseline_experiment import LiBaselineService
from two_stage.application.use_cases.decoupled_2_stage_experiment import Decoupled2StageExperimentUseCase
from two_stage.settings import get_settings

import run_c4_v8_real_artifacts as safety_comparison
import run_c4_v8_route_a_calibration_efficiency as calibration
import run_c4_v8_route_a_convergence as convergence
import run_c4_v8_route_a_low_k_curve as sampling_budget
import run_c4_v8_threshold_sensitivity as threshold_sensitivity
import run_c4_v9_decoupling_effects as stagewise_effects
from episode_repeatability import run_episodes
from export_results import (
    export_baseline,
    export_faults,
    export_mae,
    export_reliability,
    export_statistics,
    export_topologies,
    read_json,
)
from repeatability import model_metadata, run_single_step

MODEL = "mistral:7b-instruct-v0.3-q4_K_M"
STATE_SCHEMA = 2


def write_json(path: Path, data: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


@contextmanager
def output_lock(output: Path) -> Iterator[None]:
    """Prevent simultaneous resume processes from writing the same run."""
    with (output / ".run.lock").open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("This experiment directory is in use") from exc
        else:
            import fcntl

            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("This experiment directory is in use") from exc
        yield


def run_paper(
    output: Path,
    *,
    mode: str,
    resume: bool,
    endpoint: str,
    run_id: str | None = None,
    prepared: bool = False,
) -> None:
    if not resume:
        output.mkdir(parents=True, exist_ok=prepared)
    with output_lock(output):
        _execute(output, mode=mode, resume=resume, endpoint=endpoint, run_id=run_id)


def _execute(output: Path, *, mode: str, resume: bool, endpoint: str, run_id: str | None = None) -> None:
    state_path = output / "experiment_manifest.json"
    use_gai = mode != "smoke"
    full_size = mode == "paper"
    definition = read_json(ROOT / "experiments/official/official_experiments.json")
    registry = definition["experiment_lines"]
    request = dict(registry["end_to_end_main"]["execution"]["request"])
    fault_request = dict(registry["fault_attribution"]["execution"]["request"])
    baseline_request = {
        "candidate_limit": 64 if full_size else 8,
        "sample_count": 1000 if full_size else 40,
        "safety_threshold": 0.95,
        "seed": request["root_seed"],
    }

    if not full_size:
        request.update(
            run_purpose="development",
            trial_count_per_condition=8,
            scenarios_per_regime=8,
            selected_model_ids=["rtdetr_det_v1"],
        )
        fault_request["model_ids"] = request["selected_model_ids"]
    if not use_gai:
        request["selected_interfaces"] = ["rule_based"]

    identity = model_metadata(endpoint, MODEL) if use_gai else None
    model_digest = identity["model"]["digest"] if identity else None
    settings = replace(
        get_settings(),
        local_artifact_root=str(output / "artifacts"),
        current_project_data_root=str(ROOT / "data"),
        current_project_config_root=str(ROOT / "configs"),
        live_gai_provider_enabled=use_gai,
        gai_execution_mode="live" if use_gai else "reserved_unavailable",
        gai_provider_endpoint=endpoint if use_gai else None,
        gai_provider_api_key=None,
        gai_provider_name="ollama",
        gai_provider_model=MODEL,
        gai_provider_model_version=model_digest,
        gai_prompt_template_version="m6_ollama_action_v1",
        gai_temperature=0.0,
        gai_timeout_ms=120000,
        gai_max_retries=1,
        gai_max_output_tokens=64,
        gai_num_ctx=2048,
        gai_keep_alive="5m",
        gai_seed=request["root_seed"],
        gai_budget_mode="auto",
        gai_budget_hard_limit=900000,
    )
    input_paths = {
        path for path in (definition["shared_required_paths"] + registry["end_to_end_main"]["required_paths"])
        if path.startswith(("data/", "configs/"))
    }
    experiment = {
        "mode": mode,
        "end_to_end_request": request,
        "baseline_request": baseline_request,
        "fault_request": fault_request,
        "input_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
                         for path in sorted(input_paths)},
        "environment": {package: version(package) for package in ("numpy", "pyarrow", "pandas", "matplotlib")},
        "ollama_model": MODEL if use_gai else None,
        "ollama_model_digest": model_digest,
        "ollama_options": {"temperature": 0, "num_ctx": 2048, "num_predict": 64, "timeout_ms": 120000}
        if use_gai else None,
    }
    if resume:
        state = read_json(state_path)
        if state.get("schema") != STATE_SCHEMA or state.get("experiment") != experiment:
            raise ValueError("Resume requires the same mode, inputs, dependencies and Ollama model digest")
    else:
        state = {
            "schema": STATE_SCHEMA,
            "experiment": experiment,
            "run_id": run_id or f"paper-{secrets.token_hex(10)}",
            "completed_stages": [],
        }

    def checkpoint() -> None:
        state["updated_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        write_json(state_path, state)

    def stage(name: str, action: Callable[[], object]) -> None:
        if name in state["completed_stages"]:
            return
        print(f"Running {name}", flush=True)
        state.update(status="running", current_stage=name)
        checkpoint()
        action()
        state["completed_stages"].append(name)
        checkpoint()

    run_id = state["run_id"]
    run_root = Path(settings.local_artifact_root) / "published" / "runs" / run_id
    analyses = output / "analyses"
    bridge_dir = analyses / "common_decisions"
    comparison_dir = analyses / "baseline_comparison"
    convergence_dir = comparison_dir / "convergence"
    threshold_dir = comparison_dir / "threshold_sensitivity"
    fault_dir = analyses / "stagewise_failure_effects"
    repeats_dir = output / "repeatability"
    tables = output / "tables"
    figures = output / "figures"

    def end_to_end() -> None:
        main_summary = run_root / "M9" / "run_summary.json"
        if main_summary.is_file() and read_json(main_summary)["status"] == "SUCCEEDED":
            return
        result = Decoupled2StageExperimentUseCase(settings).run_rule_source_comparison(
            **request, run_id=run_id
        )
        if result["status"] != "SUCCEEDED":
            raise RuntimeError(f"End-to-end run status: {result['status']}")

    def run_baseline() -> None:
        service = LiBaselineService(settings)
        if "li_job_id" not in state:
            state["li_job_id"] = service.create_job(run_id, baseline_request)["job_id"]
            checkpoint()
        job_id = state["li_job_id"]
        if service.get_job(run_id, job_id)["status"] != "SUCCEEDED":
            service.run_job(run_id, job_id, lambda: False)
        if service.get_job(run_id, job_id)["status"] != "SUCCEEDED":
            raise RuntimeError(f"Baseline job {job_id} did not complete")

    def run_faults() -> None:
        service = FaultAttributionService(settings)
        if "fault_job_id" not in state:
            state["fault_job_id"] = service.create_job(run_id, fault_request)["job_id"]
            checkpoint()
        job_id = state["fault_job_id"]
        if service.get_job(run_id, job_id)["status"] != "SUCCEEDED":
            service.run_job(run_id, job_id, lambda: False)
        if service.get_job(run_id, job_id)["status"] != "SUCCEEDED":
            raise RuntimeError(f"Fault job {job_id} did not complete")

    try:
        stage("end_to_end", end_to_end)
        stage("monte_carlo_baseline", run_baseline)
        stage("fault_attribution", run_faults)
        li_job = state["li_job_id"]
        formal = run_root / "fault_attribution" / state["fault_job_id"] / "formal_evaluation.json"
        li_root = run_root / "li_baseline" / li_job
        common = bridge_dir / "common_candidate_assessment.csv"
        v8_summary = comparison_dir / "c4_v8_real_summary.json"
        curve_dir = comparison_dir / "sampling_budget"
        stage("common_decision_evaluation", lambda: build_bridge(run_root, bridge_dir, li_job_id=li_job))
        stage("safety_comparison", lambda: safety_comparison.main(
            source_root=run_root, li_job_id=li_job, fault_evaluation=formal,
            common_csv=common, output_dir=comparison_dir, write_legacy_report=False,
        ))
        stage("monte_carlo_convergence", lambda: convergence.main(
            li_root=li_root,
            common_csv=common,
            output_dir=convergence_dir,
            root_seeds=tuple(convergence.ROOT_SEEDS) if full_size else (request["root_seed"],),
            sample_counts=tuple(convergence.MC_COUNTS) if full_size else (
                baseline_request["sample_count"], baseline_request["sample_count"] * 2,
            ),
            source_sample_count=baseline_request["sample_count"],
            source_run_id=run_id,
            li_baseline_job_id=li_job,
            reference_implementation="source_li_baseline",
            verify_source_replay=False,
            write_legacy_report=False,
        ))
        stage("threshold_sensitivity", lambda: threshold_sensitivity.main(
            results_csv=comparison_dir / "c4_v8_real_results.csv",
            summary_json=v8_summary,
            output_dir=threshold_dir,
            write_legacy_report=False,
        ))
        stage("sampling_budget", lambda: sampling_budget.main(
            li_root=li_root, common_csv=common, output_dir=curve_dir, write_legacy_report=False,
        ))
        if full_size:
            stage("calibration_and_runtime", lambda: calibration.main(
                li_root=li_root, common_csv=common, output_dir=comparison_dir / "calibration",
                write_legacy_report=False,
            ))
        stage("stagewise_failure_effects", lambda: stagewise_effects.main(
            v8_summary=v8_summary, v8_results=comparison_dir / "c4_v8_real_results.csv",
            paired_csv=bridge_dir / "ideal_deployment_pairs.csv", fault_evaluation=formal,
            output_dir=fault_dir, expected_pairs=read_json(bridge_dir / "summary.json")["case_count"],
            write_legacy_report=False,
        ))
        if identity is not None:
            stage("mistral_single_step", lambda: run_single_step(run_root, repeats_dir, endpoint, identity))
            stage("mistral_full_episodes", lambda: run_episodes(run_root, repeats_dir, settings))

        def export() -> None:
            tables.mkdir(exist_ok=True)
            figures.mkdir(exist_ok=True)
            export_topologies(run_root, tables)
            export_reliability(run_root, tables)
            export_baseline(v8_summary, tables)
            export_faults(formal, tables)
            export_statistics(run_root, ROOT / "data", output)
            export_mae(run_root, figures)
            shutil.copyfile(curve_dir / "route_a_k_two_line_comparison.png",
                            figures / "figure_06_monte_carlo_budgets.png")
            shutil.copyfile(curve_dir / "c4_v8_route_a_low_k_results.csv",
                            figures / "figure_06_monte_carlo_budgets.csv")
            report = read_json(run_root / "M9/reproducibility_manifest.json")
            if use_gai and not all(
                (tables / name).is_file()
                for name in ("table_05_decision_interfaces.csv", "table_08b_cross_interface.csv")
            ):
                raise RuntimeError("The live run did not produce the required decision-interface tables")
            state["gai_execution"] = report.get("gai", {})
            state["outputs"] = {
                directory.name: sorted(p.relative_to(output).as_posix() for p in directory.iterdir() if p.is_file())
                for directory in (tables, figures)
            }
            state["outputs"]["analyses"] = sorted(
                path.relative_to(output).as_posix()
                for path in analyses.rglob("*")
                if path.is_file()
            )

        stage("export", export)
        state.update(status="completed", current_stage=None)
        state.pop("error", None)
        checkpoint()
        print(f"Results: {output}", flush=True)
    except (Exception, KeyboardInterrupt) as exc:
        state.update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed",
                     error=str(exc) or type(exc).__name__)
        checkpoint()
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("paper", "smoke", "smoke-live"), default="paper",
                        help="use the full protocol, a small offline run, or a small live Ollama run")
    parser.add_argument("--output", type=Path, help="new output directory, or an existing directory with --resume")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--run-id", help=argparse.SUPPRESS)
    parser.add_argument("--prepared", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--ollama-url",
                        default=os.getenv("PAPER_OLLAMA_URL", "http://127.0.0.1:11434/api/chat"))
    args = parser.parse_args()
    if args.resume and args.output is None:
        parser.error("--resume requires --output")
    output = args.output or ROOT / "storage" / "paper_runs" / (
        f'{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}'
    )
    run_paper(
        output.resolve(),
        mode=args.mode,
        resume=args.resume,
        endpoint=args.ollama_url,
        run_id=args.run_id,
        prepared=args.prepared,
    )


if __name__ == "__main__":
    main()
