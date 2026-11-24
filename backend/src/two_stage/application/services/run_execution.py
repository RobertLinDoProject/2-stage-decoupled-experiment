from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from two_stage.application.use_cases.decoupled_2_stage_experiment import (
    COMPARISON_PROFILE_ID,
    RULE_SOURCE_HUMAN,
    Decoupled2StageExperimentUseCase,
    ExperimentFailure,
)
from two_stage.settings import Settings


@dataclass
class RunJob:
    run_id: str
    cancel_event: threading.Event
    future: Future[Any]


class RunExecutionManager:
    """Serial background executor for long experiment and paper-reproduction runs."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="decoupled-run")
        self._jobs: dict[str, RunJob] = {}
        self._boundary_jobs: dict[str, RunJob] = {}
        self._fault_attribution_jobs: dict[str, RunJob] = {}
        self._formal_jobs: dict[tuple[str, str], Future[Any]] = {}
        self._li_baseline_jobs: dict[str, RunJob] = {}
        self._paper_reproduction_jobs: dict[str, RunJob] = {}
        self._lock = threading.Lock()






    def submit_li_baseline(self, settings: Settings, run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        from two_stage.application.services.li_baseline_experiment import LiBaselineService

        created = LiBaselineService(settings).create_job(run_id, request)
        job_id = str(created["job_id"])
        event = threading.Event()
        future = self._executor.submit(self._execute_li_baseline, settings, run_id, job_id, event)
        with self._lock:
            self._li_baseline_jobs[job_id] = RunJob(run_id, event, future)
        return created

    def submit_paper_reproduction(self, settings: Settings) -> dict[str, Any]:
        """Queue the complete registered paper workflow and persist its progress manifest."""
        output_root = Path(settings.local_artifact_root).expanduser().resolve() / "paper_runs"
        directory_id = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
        output = output_root / directory_id
        output.mkdir(parents=True, exist_ok=False)
        paper_run_id = f"paper-{secrets.token_hex(10)}"
        manifest = {
            "schema": 2,
            "run_id": paper_run_id,
            "status": "queued",
            "current_stage": "queued",
            "completed_stages": [],
            "experiment": {"mode": "paper", "end_to_end_request": {}},
            "updated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        self._write_paper_manifest(output / "experiment_manifest.json", manifest)
        endpoint = os.getenv("PAPER_OLLAMA_URL", "http://host.docker.internal:11434/api/chat")
        cancel_event = threading.Event()
        future = self._executor.submit(
            self._execute_paper_reproduction,
            output,
            paper_run_id,
            endpoint,
        )
        with self._lock:
            self._paper_reproduction_jobs[directory_id] = RunJob(
                run_id=paper_run_id,
                cancel_event=cancel_event,
                future=future,
            )
        return {
            "directory_id": directory_id,
            "run_id": paper_run_id,
            "status": "queued",
            "message": "完整論文實驗已排入背景執行。",
        }

    @staticmethod
    def _write_paper_manifest(path: Path, payload: dict[str, Any]) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        temporary.replace(path)

    @classmethod
    def _execute_paper_reproduction(cls, output: Path, paper_run_id: str, endpoint: str) -> None:
        manifest_path = output / "experiment_manifest.json"
        try:
            project_root = Path(os.getenv("PAPER_REPRODUCTION_ROOT", "/repo")).expanduser().resolve()
            runner_path = project_root / "experiments" / "paper_reproduction" / "run.py"
            if not runner_path.is_file():
                raise FileNotFoundError(f"Paper reproduction runner is unavailable: {runner_path}")
            subprocess.run(
                [
                    sys.executable,
                    str(runner_path),
                    "--mode",
                    "paper",
                    "--output",
                    str(output),
                    "--ollama-url",
                    endpoint,
                    "--run-id",
                    paper_run_id,
                    "--prepared",
                ],
                cwd=project_root,
                check=True,
            )
        except Exception as exc:
            try:
                state = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                state = {
                    "schema": 2,
                    "run_id": paper_run_id,
                    "experiment": {"mode": "paper", "end_to_end_request": {}},
                    "completed_stages": [],
                }
            state.update(
                status="failed",
                current_stage=state.get("current_stage") or "setup",
                updated_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            )
            state.setdefault("error", str(exc) or type(exc).__name__)
            cls._write_paper_manifest(manifest_path, state)

    def paper_reproduction_active(self, directory_id: str) -> bool:
        with self._lock:
            job = self._paper_reproduction_jobs.get(directory_id)
        return job is not None and not job.future.done()

    def reconcile_stale_li_baseline(self, settings: Settings, run_id: str, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("status") not in {"QUEUED", "RUNNING", "FINALIZING", "CANCEL_REQUESTED"}:
            return payload
        with self._lock:
            job = self._li_baseline_jobs.get(job_id)
        if job is not None and not job.future.done():
            return payload
        try:
            updated = datetime.fromisoformat(str(payload["updated_at"]).replace("Z", "+00:00"))
            if datetime.now(UTC) - updated < timedelta(seconds=10):
                return payload
        except (KeyError, ValueError):
            pass
        from two_stage.application.services.li_baseline_experiment import LiBaselineService

        return LiBaselineService(settings)._update_job(run_id, job_id, status="INTERRUPTED_RESUMABLE", message="背景程序已中斷，完整 trial 可續跑。")

    def cancel_li_baseline(self, settings: Settings, run_id: str, job_id: str) -> bool:
        from two_stage.application.services.li_baseline_experiment import LiBaselineService

        service = LiBaselineService(settings)
        state = service.get_job(run_id, job_id)
        with self._lock:
            job = self._li_baseline_jobs.get(job_id)
        if job is None or job.future.done() or state["status"] not in {"QUEUED", "RUNNING", "FINALIZING", "CANCEL_REQUESTED"}:
            return False
        job.cancel_event.set()
        cancelled = job.future.cancel()
        service._update_job(run_id, job_id, status="CANCELLED" if cancelled else "CANCEL_REQUESTED", message="已要求取消；完整 trial checkpoint 保留。")
        return True

    def resume_li_baseline(self, settings: Settings, run_id: str, job_id: str) -> bool:
        from two_stage.application.services.li_baseline_experiment import LiBaselineService

        service = LiBaselineService(settings)
        state = self.reconcile_stale_li_baseline(settings, run_id, job_id, service.get_job(run_id, job_id))
        with self._lock:
            current = self._li_baseline_jobs.get(job_id)
            if current is not None and not current.future.done():
                return False
            if state["status"] not in {"CANCELLED", "FAILED", "INTERRUPTED_RESUMABLE"}:
                return False
            service._assert_frozen(run_id, job_id)
            service._update_job(run_id, job_id, status="QUEUED", message="Baseline 已排入續跑。")
            event = threading.Event()
            future = self._executor.submit(self._execute_li_baseline, settings, run_id, job_id, event)
            self._li_baseline_jobs[job_id] = RunJob(run_id, event, future)
        return True





    @staticmethod
    def _execute_li_baseline(settings: Settings, run_id: str, job_id: str, event: threading.Event) -> None:
        from two_stage.application.services.li_baseline_experiment import LiBaselineError, LiBaselineService

        service = LiBaselineService(settings)
        try:
            service.run_job(run_id, job_id, event.is_set)
        except Exception as exc:
            service._update_job(run_id, job_id, status="FAILED", failure_code=exc.code if isinstance(exc, LiBaselineError) else "LI_BASELINE_INTERNAL_ERROR", message=str(exc))


    def _is_active(self, run_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(run_id)
        return job is not None and not job.future.done()

    def reconcile_stale_run(self, settings: Settings, payload: dict[str, Any], *, stale_after_seconds: int = 10) -> dict[str, Any]:
        """Expose interrupted worker state instead of leaving a stale RUNNING status."""
        run_id = str(payload.get("run_id", ""))
        status = str(payload.get("status", ""))
        if not run_id or status not in {"RUNNING", "QUEUED", "PREFLIGHT", "FREEZING_INPUTS"} or self._is_active(run_id):
            return payload

        updated_at = str(payload.get("updated_at", ""))
        try:
            last_update = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            if datetime.now(UTC) - last_update < timedelta(seconds=stale_after_seconds):
                return payload
        except ValueError:
            return payload

        service = Decoupled2StageExperimentUseCase(settings)
        interrupted = {
            **payload,
            "status": "INTERRUPTED_RESUMABLE",
            "message": "API worker no longer owns this Run. The Run is resumable and no new result was published.",
            "interrupted_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        service._write_json(service._run_root(run_id) / "run_progress.json", interrupted)
        return interrupted

    def submit_boundary(self, settings: Settings, run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Queue a read-only Boundary Sweep on the same serial worker."""
        from two_stage.application.services.perception_error_boundary import PerceptionErrorBoundaryService

        service = PerceptionErrorBoundaryService(settings)
        created = service.create_boundary_job(run_id, request)
        job_id = str(created["job_id"])
        cancel_event = threading.Event()
        future = self._executor.submit(self._execute_boundary, settings, run_id, job_id, cancel_event)
        with self._lock:
            self._boundary_jobs[job_id] = RunJob(run_id=run_id, cancel_event=cancel_event, future=future)
        return created

    def cancel_boundary(self, job_id: str) -> bool:
        with self._lock:
            job = self._boundary_jobs.get(job_id)
        if job is None or job.future.done():
            return False
        job.cancel_event.set()
        return True

    def resume_boundary(self, settings: Settings, run_id: str, job_id: str) -> bool:
        from two_stage.application.services.perception_error_boundary import PerceptionErrorBoundaryService

        with self._lock:
            current = self._boundary_jobs.get(job_id)
            if current is not None and not current.future.done():
                return False
        service = PerceptionErrorBoundaryService(settings)
        job_root = service.storage_root / run_id / "boundary_analysis" / job_id
        if not job_root.is_dir():
            return False
        cancel_event = threading.Event()
        future = self._executor.submit(self._execute_boundary, settings, run_id, job_id, cancel_event)
        with self._lock:
            self._boundary_jobs[job_id] = RunJob(run_id=run_id, cancel_event=cancel_event, future=future)
        return True

    def submit_formal_evaluation(self, settings: Settings, run_id: str, job_id: str) -> dict[str, Any]:
        from two_stage.application.services.fault_attribution import FaultAttributionService, FaultAttributionError
        service = FaultAttributionService(settings)
        if service._load_job(run_id, job_id).get("status") != "SUCCEEDED":
            raise FaultAttributionError("FORMAL_EVALUATION_NOT_READY", "A completed fault job is required.")
        key = (run_id, job_id)
        with self._lock:
            current = self._formal_jobs.get(key)
            if current is not None and not current.done():
                return service.evaluation_state(run_id, job_id)
            state = service.set_evaluation_state(run_id, job_id, "QUEUED")
            self._formal_jobs[key] = self._executor.submit(self._execute_formal_evaluation, settings, run_id, job_id)
            return state

    def _execute_formal_evaluation(self, settings: Settings, run_id: str, job_id: str) -> None:
        from two_stage.application.services.fault_attribution import FaultAttributionService
        service = FaultAttributionService(settings)
        try:
            service.rebuild_formal_evaluation(run_id, job_id)
        except Exception as exc:
            service.set_evaluation_state(run_id, job_id, "FAILED", message=str(exc))

    def get_formal_evaluation(self, settings: Settings, run_id: str, job_id: str) -> dict[str, Any]:
        from two_stage.application.services.fault_attribution import FaultAttributionService
        value = FaultAttributionService(settings).formal_evaluation(run_id, job_id)
        with self._lock:
            current = self._formal_jobs.get((run_id, job_id))
            active = current is not None and not current.done()
        if value["update_state"]["status"] in {"QUEUED", "RUNNING", "FINALIZING"} and not active:
            value["update_state"] = {**value["update_state"], "status": "INTERRUPTED", "message": "評估程序已中斷，可重新更新；原結果仍保留。"}
        return value

    def submit_fault_attribution(self, settings: Settings, run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        from two_stage.application.services.fault_attribution import FaultAttributionService

        service = FaultAttributionService(settings)
        created = service.create_job(run_id, request)
        job_id = str(created["job_id"])
        cancel_event = threading.Event()
        future = self._executor.submit(self._execute_fault_attribution, settings, run_id, job_id, cancel_event)
        with self._lock:
            self._fault_attribution_jobs[job_id] = RunJob(run_id=run_id, cancel_event=cancel_event, future=future)
        return created

    def cancel_fault_attribution(self, job_id: str) -> bool:
        with self._lock:
            job = self._fault_attribution_jobs.get(job_id)
        if job is None or job.future.done():
            return False
        job.cancel_event.set()
        return True

    def reconcile_stale_fault_attribution(self, settings: Settings, run_id: str, job_id: str, payload: dict[str, Any], *, stale_after_seconds: int = 10) -> dict[str, Any]:
        """Expose a fault job interrupted by an API restart as resumable."""
        status = str(payload.get("status", ""))
        if status not in {"QUEUED", "RUNNING", "FINALIZING"}:
            return payload
        with self._lock:
            current = self._fault_attribution_jobs.get(job_id)
        if current is not None and not current.future.done():
            return payload
        updated_at = str(payload.get("updated_at", ""))
        try:
            last_update = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            if datetime.now(UTC) - last_update < timedelta(seconds=stale_after_seconds):
                return payload
        except ValueError:
            return payload
        from two_stage.application.services.fault_attribution import FaultAttributionService

        service = FaultAttributionService(settings)
        return service._update_job(
            run_id,
            job_id,
            status="INTERRUPTED_RESUMABLE",
            message="API worker 已中斷；已完成的分片保留，可從 checkpoint 續跑結果整理。",
        )

    def resume_fault_attribution(self, settings: Settings, run_id: str, job_id: str) -> bool:
        from two_stage.application.services.fault_attribution import FaultAttributionService

        with self._lock:
            current = self._fault_attribution_jobs.get(job_id)
            if current is not None and not current.future.done():
                return False
        service = FaultAttributionService(settings)
        job = service.get_job(run_id, job_id)
        if str(job.get("status")) not in {"CANCELLED", "FAILED", "FINALIZING", "INTERRUPTED_RESUMABLE"}:
            return False
        cancel_event = threading.Event()
        future = self._executor.submit(self._execute_fault_attribution, settings, run_id, job_id, cancel_event)
        with self._lock:
            self._fault_attribution_jobs[job_id] = RunJob(run_id=run_id, cancel_event=cancel_event, future=future)
        return True

    def _execute_fault_attribution(self, settings: Settings, run_id: str, job_id: str, cancel_event: threading.Event) -> None:
        from two_stage.application.services.fault_attribution import FaultAttributionError, FaultAttributionService

        service = FaultAttributionService(settings)
        try:
            service.run_job(run_id, job_id, cancel_event.is_set)
        except FaultAttributionError as exc:
            try:
                service._update_job(run_id, job_id, status="FAILED", failure_code=exc.code, message=exc.message, failure_details=exc.details)
            except Exception:
                pass
        except Exception as exc:
            try:
                service._update_job(run_id, job_id, status="FAILED", failure_code="FAULT_ATTRIBUTION_INTERNAL_ERROR", message=str(exc))
            except Exception:
                pass

    def _execute_boundary(self, settings: Settings, run_id: str, job_id: str, cancel_event: threading.Event) -> None:
        from two_stage.application.services.perception_error_boundary import BoundaryServiceError, PerceptionErrorBoundaryService

        service = PerceptionErrorBoundaryService(settings)
        try:
            service.run_boundary_job(settings, run_id, job_id, cancel_event.is_set)
        except BoundaryServiceError as exc:
            job_root = service.storage_root / run_id / "boundary_analysis" / job_id
            if job_root.is_dir():
                service._write_job(job_root, {**service._read_job(job_root), "status": "FAILED", "failure_code": exc.code, "message": exc.message, "failure_details": exc.details})
        except Exception as exc:
            job_root = service.storage_root / run_id / "boundary_analysis" / job_id
            if job_root.is_dir():
                service._write_job(job_root, {**service._read_job(job_root), "status": "FAILED", "failure_code": "BOUNDARY_INTERNAL_ERROR", "message": str(exc)})

    def submit(self, settings: Settings, request: dict[str, Any]) -> str:
        service = Decoupled2StageExperimentUseCase(settings)
        budget_report = service.ensure_gai_budget_sufficient_for_request(request)
        if budget_report is not None:
            request = {
                **request,
                "planned_gai_calls": int(budget_report.get("planned_calls", 0) or 0),
                "effective_gai_budget": int(budget_report.get("effective_budget", budget_report.get("budget_max_requests_per_run", 0)) or 0),
                "gai_budget_estimation_method": str(budget_report.get("estimation_method") or "m6_context_candidate_capacity_upper_bound"),
                "gai_budget_hard_limit": int(budget_report.get("budget_hard_limit", settings.gai_budget_hard_limit) or settings.gai_budget_hard_limit),
            }
        comparison = (
            tuple(request.get("rule_source_ids") or (RULE_SOURCE_HUMAN,)) != (RULE_SOURCE_HUMAN,)
            or tuple(request.get("selected_interfaces") or ("rule_based",)) != ("rule_based",)
        )
        split = str(request.get("split", "test"))
        if comparison:
            split = f"{split}-rule-source-comparison"
        run_id = service._make_run_id(
            int(request.get("root_seed", 114)),
            int(request.get("trial_count_per_condition", 30)),
            int(request.get("scenarios_per_regime", 8)),
            split,
        )
        cancel_event = threading.Event()
        run_root = service._run_root(run_id)
        run_root.mkdir(parents=True, exist_ok=False)
        service._write_progress(
            run_root,
            status="RUNNING",
            stage_id="QUEUED",
            message="Run queued for background execution.",
            config={**request, "profile_id": COMPARISON_PROFILE_ID if comparison else "decoupled_2_stage_experiment_v1"},
        )
        future = self._executor.submit(self._execute, settings, request, run_id, cancel_event)
        job = RunJob(run_id=run_id, cancel_event=cancel_event, future=future)
        with self._lock:
            self._jobs[run_id] = job
        return run_id

    def cancel(self, run_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(run_id)
        if job is None or job.future.done():
            return False
        job.cancel_event.set()
        return True

    def resume(self, settings: Settings, run_id: str, request: dict[str, Any]) -> bool:
        """Resume using the frozen request and same run id after a checkpoint stop.

        Stage files are deterministically regenerated into the same run root;
        published M8/M9 outputs are still written only after completion.
        """
        with self._lock:
            existing = self._jobs.get(run_id)
            if existing is not None and not existing.future.done():
                return False
        service = Decoupled2StageExperimentUseCase(settings)
        budget_report = service.ensure_gai_budget_sufficient_for_request(request)
        if budget_report is not None:
            request = {
                **request,
                "planned_gai_calls": int(budget_report.get("planned_calls", 0) or 0),
                "effective_gai_budget": int(budget_report.get("effective_budget", budget_report.get("budget_max_requests_per_run", 0)) or 0),
                "gai_budget_estimation_method": str(budget_report.get("estimation_method") or "m6_context_candidate_capacity_upper_bound"),
                "gai_budget_hard_limit": int(budget_report.get("budget_hard_limit", settings.gai_budget_hard_limit) or settings.gai_budget_hard_limit),
            }
        cancel_event = threading.Event()
        future = self._executor.submit(self._execute, settings, request, run_id, cancel_event)
        with self._lock:
            self._jobs[run_id] = RunJob(run_id=run_id, cancel_event=cancel_event, future=future)
        return True

    def _execute(
        self,
        settings: Settings,
        request: dict[str, Any],
        run_id: str,
        cancel_event: threading.Event,
    ) -> None:
        service = Decoupled2StageExperimentUseCase(settings)
        try:
            service.run(
                run_purpose=str(request.get("run_purpose", "exploratory")),
                trial_count_per_condition=int(request.get("trial_count_per_condition", 30)),
                scenarios_per_regime=int(request.get("scenarios_per_regime", 8)),
                root_seed=int(request.get("root_seed", 114)),
                split=str(request.get("split", "test")),
                risk_f_beta=float(request.get("risk_f_beta", 2.0)),
                risk_threshold=float(request.get("risk_threshold", 0.82)),
                scenario_alpha=float(request.get("scenario_alpha", 2.0)),
                scenario_beta=float(request.get("scenario_beta", 2.0)),
                rho=float(request.get("rho", 0.55)),
                hotspot_selection=str(request.get("hotspot_selection", "top_capacity_quartile")),
                rule_source_ids=list(request.get("rule_source_ids") or [RULE_SOURCE_HUMAN]),
                selected_topology_ids=request.get("selected_topology_ids"),
                selected_model_ids=request.get("selected_model_ids"),
                selected_regimes=request.get("selected_regimes"),
                selected_interfaces=request.get("selected_interfaces"),
                gai_provider=request.get("gai_provider"),
                planned_gai_calls=request.get("planned_gai_calls"),
                effective_gai_budget=request.get("effective_gai_budget"),
                gai_budget_estimation_method=request.get("gai_budget_estimation_method"),
                gai_budget_hard_limit=request.get("gai_budget_hard_limit"),
                run_id=run_id,
                cancel_check=cancel_event.is_set,
                enforce_gai_budget=False,
            )
        except ExperimentFailure:
            return
        except Exception as exc:  # Persist an API-visible terminal state.
            progress_path = service._run_root(run_id) / "run_progress.json"
            service._write_json(progress_path, {
                "run_id": run_id,
                "status": "FAILED",
                "stage_id": "UNKNOWN",
                "message": str(exc),
                "updated_at": service._now(),
                "config": request,
                "gai": service._gai_runtime_payload(service._run_root(run_id)),
            })


run_execution_manager = RunExecutionManager()
