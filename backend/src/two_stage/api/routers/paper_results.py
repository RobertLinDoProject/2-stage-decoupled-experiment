from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any
from urllib.request import urlopen

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from two_stage.application.services.run_execution import run_execution_manager
from two_stage.settings import get_settings

router = APIRouter(prefix="/paper-results")

TABLES: list[dict[str, Any]] = [
    {
        "id": "table_01",
        "label": "Table I",
        "title": "研究場域與情境摘要",
        "group": "實驗設定",
        "description": "列出各拓樸規模、出口與來源區、容量，以及 LOW／MEDIUM／HIGH 情境設定。",
        "datasets": [{"id": "table_01_topologies", "label": "拓樸摘要", "filename": "table_01_topologies.csv"}],
    },
    {
        "id": "table_02",
        "label": "Table II",
        "title": "節點容量",
        "group": "實驗設定",
        "description": "逐節點呈現拓樸節點類型、來源資格與容量設定。",
        "datasets": [{"id": "table_02_node_capacities", "label": "節點容量資料", "filename": "table_02_node_capacities.csv"}],
    },
    {
        "id": "table_03",
        "label": "Table III",
        "title": "路徑成本",
        "group": "實驗設定",
        "description": "呈現節點通行成本與有向邊成本；兩份資料分開檢視。",
        "datasets": [
            {"id": "table_03_node_costs", "label": "節點成本", "filename": "table_03_node_costs.csv"},
            {"id": "table_03_directed_costs", "label": "有向邊成本", "filename": "table_03_directed_costs.csv"},
        ],
    },
    {
        "id": "table_04",
        "label": "Table IV",
        "title": "端到端部署可靠度",
        "group": "端到端結果",
        "description": "依拓樸、感知模型與密度情境列出部署可靠度、配對差值及一致性指標。",
        "datasets": [{"id": "table_04_deployment_reliability", "label": "部署結果", "filename": "table_04_deployment_reliability.csv"}],
    },
    {
        "id": "table_05",
        "label": "Table V",
        "title": "決策介面結果",
        "group": "端到端結果",
        "description": "呈現各決策介面的配對可靠度與部署診斷指標。未執行的介面不會以 0 代替。",
        "datasets": [{"id": "table_05_decision_interfaces", "label": "介面比較", "filename": "table_05_decision_interfaces.csv"}],
    },
    {
        "id": "table_06",
        "label": "Table VI",
        "title": "Monte Carlo 安全驗證比較",
        "group": "基線比較",
        "description": "比較 Monte Carlo uncertainty-propagation baseline 與 Two-Stage safety validation。",
        "datasets": [{"id": "table_06_safety_comparison", "label": "安全指標比較", "filename": "table_06_safety_comparison.csv"}],
    },
    {
        "id": "table_07",
        "label": "Table VII",
        "title": "故障來源歸因",
        "group": "故障分析",
        "description": "呈現 perception／decision 故障來源分類、Precision、Recall 與 F1。",
        "datasets": [{"id": "table_07_fault_attribution", "label": "歸因結果", "filename": "table_07_fault_attribution.csv"}],
    },
    {
        "id": "table_08a",
        "label": "Table VIII-A",
        "title": "跨拓樸統計",
        "group": "統計分析",
        "description": "依拓樸彙整指標平均值、95% 信賴區間與整體檢定結果。",
        "datasets": [{"id": "table_08a_cross_topology", "label": "跨拓樸結果", "filename": "table_08a_cross_topology.csv"}],
    },
    {
        "id": "table_08b",
        "label": "Table VIII-B",
        "title": "跨介面統計",
        "group": "統計分析",
        "description": "彙整配對介面比較、信賴區間與多重比較結果。需有足夠的 live decision-interface 資料。",
        "datasets": [{"id": "table_08b_cross_interface", "label": "跨介面結果", "filename": "table_08b_cross_interface.csv"}],
    },
    {
        "id": "stagewise_effects",
        "label": "Supplementary",
        "title": "分階段故障效應",
        "group": "補充分析",
        "description": "展開受控 2×2 故障介入的配對轉移、因子效應、交互模式與分層結果。",
        "datasets": [
            {"id": "stagewise_paired_transitions", "label": "配對轉移", "path": "analyses/stagewise_failure_effects/c4_v9_paired_transitions.csv", "filename": "c4_v9_paired_transitions.csv"},
            {"id": "stagewise_factorial_effects", "label": "因子效應", "path": "analyses/stagewise_failure_effects/c4_v9_factorial_effects.csv", "filename": "c4_v9_factorial_effects.csv"},
            {"id": "stagewise_interaction_patterns", "label": "交互模式", "path": "analyses/stagewise_failure_effects/c4_v9_interaction_patterns.csv", "filename": "c4_v9_interaction_patterns.csv"},
            {"id": "stagewise_subgroup_effects", "label": "分層效應", "path": "analyses/stagewise_failure_effects/c4_v9_subgroup_effects.csv", "filename": "c4_v9_subgroup_effects.csv"},
        ],
    },
    {
        "id": "supplement_convergence",
        "label": "Supplementary A",
        "title": "Monte Carlo 收斂分析",
        "group": "補充分析",
        "description": "固定同一批輸入與安全事件，檢視 Monte Carlo 抽樣數增加時相對 Two-Stage 分數的變化。",
        "datasets": [{
            "id": "supplement_mc_convergence",
            "label": "收斂結果",
            "path": "analyses/baseline_comparison/convergence/c4_v8_route_a_convergence_results.csv",
            "filename": "c4_v8_route_a_convergence_results.csv",
        }],
    },
    {
        "id": "supplement_threshold_sensitivity",
        "label": "Supplementary B",
        "title": "安全門檻敏感度",
        "group": "補充分析",
        "description": "固定本次執行的分數與案例，只改變預先指定的 p_safe 門檻；不以測試標籤重新選擇門檻。",
        "datasets": [{
            "id": "supplement_threshold_sensitivity",
            "label": "門檻敏感度結果",
            "path": "analyses/baseline_comparison/threshold_sensitivity/c4_v8_threshold_sensitivity.csv",
            "filename": "c4_v8_threshold_sensitivity.csv",
        }],
    },
]

DATASET_INDEX = {
    dataset["id"]: (table, dataset)
    for table in TABLES
    for dataset in table["datasets"]
}
FIGURES = [
    {
        "id": "figure_05",
        "label": "Figure 5",
        "title": "感知模型平均絕對誤差",
        "description": "依感知模型與密度情境呈現 MAE。",
        "image": "figure_05_perception_mae.png",
        "data": "figure_05_perception_mae.csv",
    },
    {
        "id": "figure_06",
        "label": "Figure 6",
        "title": "Monte Carlo 抽樣預算",
        "description": "呈現抽樣預算變化與安全比較結果。",
        "image": "figure_06_monte_carlo_budgets.png",
        "data": "figure_06_monte_carlo_budgets.csv",
    },
]
RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
PAPER_MODEL = "mistral:7b-instruct-v0.3-q4_K_M"


def _paper_runs_root() -> Path:
    return (Path(get_settings().local_artifact_root).expanduser().resolve() / "paper_runs").resolve()


def _paper_ollama_preflight() -> str:
    endpoint = os.getenv("PAPER_OLLAMA_URL", "http://host.docker.internal:11434/api/chat").rstrip("/")
    if endpoint.endswith("/api/chat"):
        base_url = endpoint[:-len("/api/chat")]
    else:
        base_url = endpoint.rsplit("/", 1)[0]
    try:
        with urlopen(f"{base_url}/api/version", timeout=5) as response:
            version = json.loads(response.read().decode("utf-8"))
        with urlopen(f"{base_url}/api/tags", timeout=5) as response:
            tags = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Paper reproduction needs a reachable Ollama server: {exc}",
        ) from exc
    available_models = [str(item.get("name", "")) for item in tags.get("models", []) if isinstance(item, dict)]
    if PAPER_MODEL not in available_models:
        raise HTTPException(
            status_code=503,
            detail=f"Required Ollama model is missing: {PAPER_MODEL}. Available models: {', '.join(available_models) or 'none'}",
        )
    return str(version.get("version", "unknown"))


def _run_directory(run_directory: str) -> Path:
    if not RUN_ID_PATTERN.fullmatch(run_directory):
        raise HTTPException(status_code=404, detail="Paper experiment run was not found")
    root = _paper_runs_root()
    directory = (root / run_directory).resolve()
    if not directory.is_relative_to(root) or not directory.is_dir():
        raise HTTPException(status_code=404, detail="Paper experiment run was not found")
    if not (directory / "experiment_manifest.json").is_file():
        raise HTTPException(status_code=404, detail="Paper experiment manifest was not found")
    return directory


def _manifest(directory: Path) -> dict[str, Any]:
    try:
        value = json.loads((directory / "experiment_manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="Paper experiment manifest is unreadable") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail="Paper experiment manifest has an invalid format")
    return value


def _csv_metadata(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"available": False, "columns": [], "row_count": 0}
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            columns = next(reader, [])
            row_count = sum(1 for _ in reader)
    except (OSError, UnicodeError, csv.Error):
        return {"available": False, "columns": [], "row_count": 0, "error": "CSV 無法讀取"}
    return {"available": True, "columns": columns, "row_count": row_count, "bytes": path.stat().st_size}


def _dataset_path(directory: Path, dataset: dict[str, str]) -> Path:
    relative_path = Path(dataset.get("path", f"tables/{dataset['filename']}"))
    path = (directory / relative_path).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise HTTPException(status_code=404, detail="Paper table was not found")
    return path


def _table_catalog(directory: Path) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    for table in TABLES:
        datasets = []
        for dataset in table["datasets"]:
            metadata = _csv_metadata(_dataset_path(directory, dataset))
            datasets.append({**dataset, **metadata})
        tables.append({
            **table,
            "available": any(item["available"] for item in datasets),
            "complete": all(item["available"] for item in datasets),
            "datasets": datasets,
        })
    return tables


def _figure_catalog(directory: Path) -> list[dict[str, Any]]:
    return [
        {
            **figure,
            "available": (directory / "figures" / figure["image"]).is_file(),
            "data_available": (directory / "figures" / figure["data"]).is_file(),
        }
        for figure in FIGURES
    ]


def _run_summary(directory: Path) -> dict[str, Any]:
    manifest = _manifest(directory)
    experiment = manifest.get("experiment") if isinstance(manifest.get("experiment"), dict) else {}
    request = experiment.get("end_to_end_request") if isinstance(experiment.get("end_to_end_request"), dict) else {}
    completed_stages = manifest.get("completed_stages", [])
    mode = experiment.get("mode", "unknown")
    created_at = datetime.fromtimestamp(directory.stat().st_mtime, tz=timezone.utc).isoformat()
    stage_count = 10 + (1 if mode == "paper" else 0) + (2 if mode in {"paper", "smoke-live"} else 0)
    progress_path = directory / "artifacts" / "published" / "runs" / str(manifest.get("run_id", "")) / "run_progress.json"
    experiment_progress: dict[str, Any] | None = None
    if progress_path.is_file():
        try:
            candidate = json.loads(progress_path.read_text(encoding="utf-8"))
            if isinstance(candidate, dict):
                experiment_progress = {
                    "status": candidate.get("status"),
                    "stage_id": candidate.get("stage_id"),
                    "message": candidate.get("message"),
                }
        except (OSError, json.JSONDecodeError):
            experiment_progress = None
    completed_count = len(completed_stages) if isinstance(completed_stages, list) else 0
    return {
        "directory_id": directory.name,
        "run_id": manifest.get("run_id"),
        "mode": mode,
        "status": manifest.get("status", "incomplete"),
        "current_stage": manifest.get("current_stage"),
        "error": manifest.get("error"),
        "created_at": created_at,
        "completed_stages": completed_stages if isinstance(completed_stages, list) else [],
        "stage_count": stage_count,
        "progress_percent": round(100 * completed_count / stage_count) if stage_count else 0,
        "experiment_progress": experiment_progress,
        "configuration": {
            "root_seed": request.get("root_seed"),
            "trial_count_per_condition": request.get("trial_count_per_condition"),
            "scenarios_per_regime": request.get("scenarios_per_regime"),
            "topology_ids": request.get("selected_topology_ids", []),
            "model_ids": request.get("selected_model_ids", []),
            "regimes": request.get("selected_regimes", []),
            "interfaces": request.get("selected_interfaces", []),
        },
        "gai_execution": manifest.get("gai_execution", {}),
        "tables": _table_catalog(directory),
        "figures": _figure_catalog(directory),
    }


@router.post("/runs", status_code=202)
def start_paper_reproduction() -> JSONResponse:
    """Start the complete registered paper workflow as an API-visible background run."""
    ollama_version = _paper_ollama_preflight()
    submitted = run_execution_manager.submit_paper_reproduction(get_settings())
    submitted["ollama_version"] = ollama_version
    return JSONResponse(status_code=202, content=submitted)


@router.get("/runs")
def list_paper_runs() -> list[dict[str, Any]]:
    root = _paper_runs_root()
    if not root.is_dir():
        return []
    directories = sorted(
        (item for item in root.iterdir() if item.is_dir() and (item / "experiment_manifest.json").is_file()),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    return [
        {key: value for key, value in _run_summary(directory).items() if key not in {"tables", "figures"}}
        for directory in directories[:50]
    ]


@router.get("/runs/{run_directory}")
def get_paper_run(run_directory: str) -> dict[str, Any]:
    return _run_summary(_run_directory(run_directory))


@router.get("/runs/{run_directory}/tables/{dataset_id}")
def get_paper_table(
    run_directory: str,
    dataset_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    if dataset_id not in DATASET_INDEX:
        raise HTTPException(status_code=404, detail="Paper table was not found")
    table, dataset = DATASET_INDEX[dataset_id]
    path = _dataset_path(_run_directory(run_directory), dataset)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="This table was not produced by the selected run")
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            columns = reader.fieldnames or []
            rows = list(islice(reader, offset, offset + limit))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise HTTPException(status_code=422, detail="Paper table CSV is unreadable") from exc
    total = _csv_metadata(path)["row_count"]
    return {
        "table_id": table["id"],
        "dataset_id": dataset_id,
        "title": table["title"],
        "dataset_label": dataset["label"],
        "columns": columns,
        "rows": rows,
        "offset": offset,
        "limit": limit,
        "total": total,
    }


@router.get("/runs/{run_directory}/tables/{dataset_id}/download")
def download_paper_table(run_directory: str, dataset_id: str) -> FileResponse:
    if dataset_id not in DATASET_INDEX:
        raise HTTPException(status_code=404, detail="Paper table was not found")
    _, dataset = DATASET_INDEX[dataset_id]
    path = _dataset_path(_run_directory(run_directory), dataset)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="This table was not produced by the selected run")
    return FileResponse(path, media_type="text/csv", filename=dataset["filename"])


@router.get("/runs/{run_directory}/figures/{figure_id}")
def get_paper_figure(run_directory: str, figure_id: str) -> FileResponse:
    figure = next((item for item in FIGURES if item["id"] == figure_id), None)
    if figure is None:
        raise HTTPException(status_code=404, detail="Paper figure was not found")
    path = _run_directory(run_directory) / "figures" / figure["image"]
    if not path.is_file():
        raise HTTPException(status_code=404, detail="This figure was not produced by the selected run")
    return FileResponse(path, media_type="image/png", filename=figure["image"])


@router.get("/runs/{run_directory}/figures/{figure_id}/data")
def download_paper_figure_data(run_directory: str, figure_id: str) -> FileResponse:
    figure = next((item for item in FIGURES if item["id"] == figure_id), None)
    if figure is None:
        raise HTTPException(status_code=404, detail="Paper figure was not found")
    path = _run_directory(run_directory) / "figures" / figure["data"]
    if not path.is_file():
        raise HTTPException(status_code=404, detail="This figure's data was not produced by the selected run")
    return FileResponse(path, media_type="text/csv", filename=figure["data"])
