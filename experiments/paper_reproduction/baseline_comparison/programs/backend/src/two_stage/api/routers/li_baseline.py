from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from two_stage.application.services.li_baseline_experiment import LiBaselineError, LiBaselineService
from two_stage.application.services.run_execution import run_execution_manager
from two_stage.settings import get_settings

router = APIRouter(prefix="/decoupled-2-stage-experiment/runs/{run_id}/li-baseline")


class LiBaselineRequest(BaseModel):
    topology_ids: list[str] | None = None
    model_ids: list[str] | None = None
    regimes: list[Literal["LOW", "MEDIUM", "HIGH"]] | None = None
    candidate_limit: int = Field(default=64, ge=1, le=64)
    sample_count: int = Field(default=1000, ge=1, le=10000)
    safety_threshold: float = Field(default=0.95, gt=0, le=1)
    seed: int = Field(default=114, ge=0, le=2**32 - 1)
    max_trials_per_condition: int | None = Field(default=None, ge=1, le=500)


def fail(exc: LiBaselineError) -> None:
    raise HTTPException(
        exc.status_code, detail={"code": exc.code, "message": exc.message, **exc.details}
    ) from exc


@router.get("/capability")
def capability(run_id: str):
    return LiBaselineService(get_settings()).capability(run_id)


@router.post("/preflight")
def preflight(run_id: str, request: LiBaselineRequest):
    try:
        return LiBaselineService(get_settings()).preflight(run_id, request.model_dump())
    except LiBaselineError as exc:
        fail(exc)


@router.post("/jobs", status_code=202)
def create_job(run_id: str, request: LiBaselineRequest):
    try:
        return run_execution_manager.submit_li_baseline(
            get_settings(), run_id, request.model_dump()
        )
    except LiBaselineError as exc:
        fail(exc)


@router.get("/jobs")
def list_jobs(run_id: str):
    try:
        settings = get_settings()
        service = LiBaselineService(settings)
        return [
            run_execution_manager.reconcile_stale_li_baseline(settings, run_id, j["job_id"], j)
            for j in service.list_jobs(run_id)
        ]
    except LiBaselineError as exc:
        fail(exc)


@router.get("/jobs/{job_id}")
def get_job(run_id: str, job_id: str):
    try:
        settings = get_settings()
        payload = LiBaselineService(settings).get_job(run_id, job_id)
        return run_execution_manager.reconcile_stale_li_baseline(settings, run_id, job_id, payload)
    except LiBaselineError as exc:
        fail(exc)


@router.get("/jobs/{job_id}/summary")
def summary(run_id: str, job_id: str):
    try:
        return LiBaselineService(get_settings()).get_summary(run_id, job_id)
    except LiBaselineError as exc:
        fail(exc)


@router.get("/jobs/{job_id}/cases")
def cases(
    run_id: str,
    job_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    try:
        return LiBaselineService(get_settings()).get_cases(run_id, job_id, offset, limit)
    except LiBaselineError as exc:
        fail(exc)


@router.get("/jobs/{job_id}/download", response_model=None)
def download(run_id: str, job_id: str, format: Literal["json", "csv", "md", "zip"] = "md"):
    try:
        path = LiBaselineService(get_settings()).download_path(run_id, job_id, format)
        return FileResponse(path, filename=f"li-baseline-{job_id}.{format}")
    except LiBaselineError as exc:
        fail(exc)


@router.post("/jobs/{job_id}/cancel", status_code=202)
def cancel(run_id: str, job_id: str):
    try:
        if not run_execution_manager.cancel_li_baseline(get_settings(), run_id, job_id):
            raise LiBaselineError("JOB_NOT_RUNNING", "Job 目前沒有執行。")
        return JSONResponse(
            status_code=202, content={"status": "CANCEL_REQUESTED", "job_id": job_id}
        )
    except LiBaselineError as exc:
        fail(exc)


@router.post("/jobs/{job_id}/resume", status_code=202)
def resume(run_id: str, job_id: str):
    try:
        if not run_execution_manager.resume_li_baseline(get_settings(), run_id, job_id):
            raise LiBaselineError("JOB_NOT_RESUMABLE", "Job 目前不能續跑。")
        return {"status": "QUEUED", "job_id": job_id}
    except LiBaselineError as exc:
        fail(exc)
