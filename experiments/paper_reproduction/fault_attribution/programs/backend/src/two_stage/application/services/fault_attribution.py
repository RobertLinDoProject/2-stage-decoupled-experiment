from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
from datetime import UTC, datetime
import random
import uuid
import zipfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Iterator

import pyarrow.parquet as pq

from two_stage.application.use_cases.decoupled_2_stage_experiment import (
    RULE_SOURCE_HUMAN,
    Decoupled2StageExperimentUseCase,
)
from two_stage.settings import Settings
from two_stage.application.services import fault_classification as classification


class FaultAttributionError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 409, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


FAULT_ATTRIBUTION_VERSION = "fault_attribution_v1"
FORMAL_EVALUATION_VERSION = "fault_attribution_formal_evaluation_v4"
FAULT_TYPES = ("non_adjacent_destination", "destination_capacity_overflow")
LABELS = ("NONE", "P", "D", "PD")
DIAGNOSES = ("NO_FAILURE", "P", "D", "PD", "UNRESOLVED")


def _fault_attribution_partition_worker(task: dict[str, Any]) -> dict[str, Any]:
    """Compute one immutable partition in a separate process.

    Workers only calculate rows. They never write job state or checkpoints;
    the parent process remains the single writer so cancellation, resume and
    result ordering stay safe.
    """
    try:
        service = FaultAttributionService(task["settings"])
        root = Path(str(task["root"]))
        topology = task["topology"]
        scenarios = task["scenarios"]
        fault_type = str(task["fault_type"])
        rows: list[dict[str, Any]] = []
        completed_keys: list[dict[str, str]] = []
        for m5 in task["m5_rows"]:
            topology_id = str(m5["topology_id"])
            regime = str(m5["ground_truth_regime"]).upper()
            if not scenarios:
                return {
                    "partition_id": task["partition_id"],
                    "error": {
                        "code": "SOURCE_SCENARIO_MISSING",
                        "message": f"No M4 scenario is available for {topology_id}/{regime}.",
                        "details": {"topology_id": topology_id, "regime": regime},
                    },
                }
            index = service._scenario_index(str(m5["pair_key"]))
            scenario = scenarios[index % len(scenarios)]
            for label in LABELS:
                rows.append(service._case(
                    root=root,
                    m5=m5,
                    scenario=scenario,
                    topology=topology,
                    model_name=str(task["model_name"]),
                    risk_threshold=float(task["risk_threshold"]),
                    fault_type=fault_type,
                    label=label,
                ))
            completed_keys.append({"pair_key": str(m5["pair_key"]), "fault_type": fault_type})
        return {
            "partition_id": task["partition_id"],
            "rows": rows,
            "completed_keys": completed_keys,
            "logical_case_count": len(completed_keys),
        }
    except FaultAttributionError as exc:
        return {
            "partition_id": task["partition_id"],
            "error": {"code": exc.code, "message": exc.message, "details": exc.details},
        }
    except Exception as exc:  # pragma: no cover - surfaced by the parent job
        return {
            "partition_id": task["partition_id"],
            "error": {"code": "FAULT_ATTRIBUTION_WORKER_ERROR", "message": str(exc), "details": {}},
        }


class FaultAttributionService:
    """Controlled, rule-based fault attribution over a published Run.

    The source Run is immutable. The service replays the deterministic rule
    planner against frozen M4/M5 inputs and stores all supplemental evidence
    under a separate fault_attribution directory.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.use_case = Decoupled2StageExperimentUseCase(settings)
        self.storage_root = self.use_case.storage_root

    def _run_root(self, run_id: str) -> Path:
        return self.storage_root / run_id

    def _job_root(self, run_id: str, job_id: str) -> Path:
        return self._run_root(run_id) / "fault_attribution" / job_id

    def _read_json(self, path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def _write_json(self, path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
        temporary.replace(path)

    def _write_csv(self, path: Path, rows: list[dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fields = list(rows[0]) if rows else []
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            if fields:
                writer.writeheader()
                writer.writerows(rows)

    def _flatten_case_row(self, row: dict[str, Any]) -> dict[str, Any]:
        flat = {key: value for key, value in row.items() if key not in {"checks", "observed_population", "truth_population"}}
        flat["checks"] = json.dumps(row.get("checks", {}), ensure_ascii=False, sort_keys=True)
        flat["observed_population"] = json.dumps(row.get("observed_population", {}), ensure_ascii=False, sort_keys=True)
        flat["truth_population"] = json.dumps(row.get("truth_population", {}), ensure_ascii=False, sort_keys=True)
        return flat

    def _iter_checkpoint_rows(self, job_root: Path, completed_partitions: set[str] | None = None) -> Iterator[dict[str, Any]]:
        """Yield checkpoint rows one partition at a time.

        A partition contains at most ``FAULT_ATTRIBUTION_BATCH_SIZE`` source
        observations and four derived labels per observation.  Keeping only
        one decoded partition in memory prevents large runs from duplicating
        multi-gigabyte population evidence during finalization or resume.
        """
        manifest_path = job_root / "checkpoint_manifest.json"
        checkpoint_dir = job_root / "checkpoints"
        if not manifest_path.is_file():
            return
        manifest = self._read_json(manifest_path)
        partition_ids = completed_partitions or {str(value) for value in manifest.get("completed_partition_ids", [])}
        for partition_id in sorted(partition_ids):
            path = checkpoint_dir / f"{partition_id}.json"
            if not path.is_file():
                raise FaultAttributionError("CHECKPOINT_INVALID", f"Checkpoint partition is missing: {partition_id}")
            payload = self._read_json(path)
            partition_rows = payload.get("rows", [])
            partition_rows.sort(key=lambda row: (
                str(row.get("topology_id")),
                str(row.get("model_id")),
                str(row.get("ground_truth_regime")),
                str(row.get("pair_key")),
                str(row.get("fault_type")),
                str(row.get("source_label")),
            ))
            yield from partition_rows

    def _write_case_outputs_from_checkpoints(self, job_root: Path, completed_partitions: set[str]) -> tuple[dict[str, dict[str, int]], list[dict[str, Any]], int, int, int, int, int, int, int, int]:
        """Stream complete case artifacts and retain only compact scoring rows."""
        json_path = job_root / "cases.json"
        csv_path = job_root / "cases.csv"
        json_tmp = json_path.with_name(f".{json_path.name}.tmp")
        csv_tmp = csv_path.with_name(f".{csv_path.name}.tmp")
        counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        scoring_rows: list[dict[str, Any]] = []
        case_count = effective_injection_count = baseline_failure_count = not_applicable_count = not_failure_count = scored_case_count = unresolved_count = e2e_failure_count = 0
        csv_writer: csv.DictWriter[str] | None = None
        try:
            with json_tmp.open("w", encoding="utf-8") as json_handle, csv_tmp.open("w", encoding="utf-8-sig", newline="") as csv_handle:
                json_handle.write("[")
                first_json = True
                for row in self._iter_checkpoint_rows(job_root, completed_partitions):
                    if not first_json:
                        json_handle.write(",")
                    json.dump(row, json_handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    first_json = False
                    flat = self._flatten_case_row(row)
                    if csv_writer is None:
                        csv_writer = csv.DictWriter(csv_handle, fieldnames=list(flat), extrasaction="ignore")
                        csv_writer.writeheader()
                    csv_writer.writerow(flat)

                    label = str(row.get("source_label"))
                    diagnosis = str(row.get("diagnosis"))
                    counts[label][diagnosis] += 1
                    case_count += 1
                    injection_applied = bool(row.get("injection_applied"))
                    original_valid = bool(row.get("original_valid"))
                    if injection_applied:
                        effective_injection_count += 1
                    if not bool(row.get("checks", {}).get("both_replaced", {}).get("valid")):
                        baseline_failure_count += 1
                    if label != "NONE" and not injection_applied:
                        not_applicable_count += 1
                    if label != "NONE" and injection_applied and original_valid:
                        not_failure_count += 1
                    if not original_valid:
                        e2e_failure_count += 1
                    scored = bool(row.get("scored"))
                    if scored:
                        scored_case_count += 1
                    if diagnosis == "UNRESOLVED":
                        unresolved_count += 1
                    scoring_rows.append({
                        "scenario_id": row.get("scenario_id"),
                        "source_label": label,
                        "diagnosis": diagnosis,
                        "expected_diagnosis": row.get("expected_diagnosis"),
                        "scored": scored,
                    })
                json_handle.write("]")
            json_tmp.replace(json_path)
            csv_tmp.replace(csv_path)
        finally:
            json_tmp.unlink(missing_ok=True)
            csv_tmp.unlink(missing_ok=True)
        return counts, scoring_rows, case_count, effective_injection_count, baseline_failure_count, not_applicable_count, not_failure_count, scored_case_count, unresolved_count, e2e_failure_count

    def _sha256(self, path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _checksum(self, payload: Any) -> str:
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    def _require_source(self, run_id: str) -> Path:
        root = self._run_root(run_id)
        if not root.is_dir():
            raise FaultAttributionError("RUN_NOT_FOUND", f"Published Run not found: {run_id}", 404)
        progress = root / "run_progress.json"
        status = ""
        if progress.is_file():
            status = str(self._read_json(progress).get("status", "")).upper()
        summary = root / "M9" / "run_summary.json"
        if summary.is_file():
            status = str(self._read_json(summary).get("status", status)).upper()
        if status and status != "SUCCEEDED":
            raise FaultAttributionError("SOURCE_RUN_NOT_SUCCEEDED", f"Source Run status is {status}; a SUCCEEDED Run is required.")
        required = [
            root / "M4" / "scenario_gt.jsonl",
            root / "M5" / "observation_trials.parquet",
            root / "M7" / "decision_validation_trials.parquet",
            root / "M3" / RULE_SOURCE_HUMAN,
        ]
        missing = [str(path.relative_to(root)) for path in required if not path.exists()]
        if missing:
            raise FaultAttributionError("SOURCE_ARTIFACT_INCOMPLETE", "Required M3/M4/M5/M7 artifacts are missing.", details={"missing": missing})
        return root

    def _rows(self, path: Path) -> list[dict[str, Any]]:
        return [dict(row) for row in pq.read_table(path).to_pylist()]

    def _population(self, value: Any) -> dict[str, int]:
        if isinstance(value, str):
            value = json.loads(value)
        return {str(key): int(float(item)) for key, item in dict(value or {}).items()}

    def _scenario_index(self, pair_key: str) -> int:
        try:
            return int(str(pair_key).rsplit("::", 1)[-1])
        except ValueError as exc:
            raise FaultAttributionError("SOURCE_DATA_INVALID", f"Cannot derive trial index from pair_key: {pair_key}") from exc

    def _load_topology(self, root: Path, topology_id: str) -> dict[str, Any]:
        path = root / "M3" / RULE_SOURCE_HUMAN / topology_id / "topology_spec.json"
        if not path.is_file():
            raise FaultAttributionError("SOURCE_ARTIFACT_INCOMPLETE", f"Topology artifact is missing: {path}")
        return self._read_json(path)

    def _load_scenarios(self, root: Path, topology_id: str, regime: str) -> list[dict[str, Any]]:
        rows = [json.loads(line) for line in (root / "M4" / "scenario_gt.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row.get("topology_id") == topology_id and str(row.get("ground_truth_regime", "")).upper() == regime]

    def capability(self, run_id: str) -> dict[str, Any]:
        try:
            root = self._require_source(run_id)
        except FaultAttributionError as exc:
            return {"available": False, "run_id": run_id, "code": exc.code, "message": exc.message, **exc.details}
        m5 = self._rows(root / "M5" / "observation_trials.parquet")
        scenarios = [json.loads(line) for line in (root / "M4" / "scenario_gt.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        topology_ids = sorted({str(row.get("topology_id")) for row in m5})
        model_ids = sorted({str(row.get("model_id")) for row in m5})
        regimes = sorted({str(row.get("ground_truth_regime", "")).upper() for row in m5})
        return {
            "available": bool(m5 and scenarios),
            "run_id": run_id,
            "version": FAULT_ATTRIBUTION_VERSION,
            "rule_source_id": RULE_SOURCE_HUMAN,
            "decision_interface": "rule_based",
            "topology_ids": topology_ids,
            "model_ids": model_ids,
            "regimes": regimes,
            "fault_types": list(FAULT_TYPES),
            "scenario_count": len(scenarios),
            "limitations": [
                "Offline diagnostic using M4 truth and a reference rule-based planner.",
                "Results do not extend to GAI or real-world deployment.",
            ],
        }

    def preflight(self, run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        root = self._require_source(run_id)
        capability = self.capability(run_id)
        topology_ids = request.get("topology_ids") or capability["topology_ids"]
        model_ids = request.get("model_ids") or capability["model_ids"]
        regimes = [str(value).upper() for value in (request.get("regimes") or capability["regimes"])]
        fault_types = request.get("fault_types") or list(FAULT_TYPES)
        invalid = [value for value in fault_types if value not in FAULT_TYPES]
        if invalid:
            raise FaultAttributionError("INVALID_FAULT_TYPE", f"Unsupported fault type: {invalid[0]}", details={"supported": list(FAULT_TYPES)})
        m5 = [row for row in self._rows(root / "M5" / "observation_trials.parquet") if row.get("topology_id") in topology_ids and row.get("model_id") in model_ids and str(row.get("ground_truth_regime", "")).upper() in regimes and row.get("trial_type") == "deployment"]
        # A progress unit is one source observation paired with one fault
        # type.  Each unit expands into the four diagnostic labels (NONE/P/D/PD)
        # later, so those derived rows must not be counted as additional work
        # units.
        logical_case_count = len(m5) * len(fault_types)
        return {
            "status": "PASSED",
            "source_run_id": run_id,
            "version": FAULT_ATTRIBUTION_VERSION,
            "rule_source_id": RULE_SOURCE_HUMAN,
            "decision_interface": "rule_based",
            "selection": {"topology_ids": topology_ids, "model_ids": model_ids, "regimes": regimes, "fault_types": fault_types},
            "candidate_case_count": len(m5),
            "estimated_case_count": logical_case_count,
            "source_checksums": {
                "M4/scenario_gt.jsonl": self._sha256(root / "M4" / "scenario_gt.jsonl"),
                "M5/observation_trials.parquet": self._sha256(root / "M5" / "observation_trials.parquet"),
                "M7/decision_validation_trials.parquet": self._sha256(root / "M7" / "decision_validation_trials.parquet"),
            },
            "replay": {"status": "DETERMINISTIC_RULE_BASED_REPLAY_REQUIRED", "checked_during_execution": True},
        }

    def create_job(self, run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        check = self.preflight(run_id, request)
        job_id = f"fault-{uuid.uuid4().hex[:12]}"
        root = self._job_root(run_id, job_id)
        root.mkdir(parents=True, exist_ok=False)
        payload = {
            "job_id": job_id,
            "source_run_id": run_id,
            "status": "QUEUED",
            "version": FAULT_ATTRIBUTION_VERSION,
            "request": request,
            "preflight": check,
            "completed_case_count": 0,
            "updated_at": self.use_case._now(),
        }
        self._write_json(root / "job.json", payload)
        return payload

    def _load_job(self, run_id: str, job_id: str) -> dict[str, Any]:
        root = self._job_root(run_id, job_id)
        if not (root / "job.json").is_file():
            raise FaultAttributionError("JOB_NOT_FOUND", f"Fault attribution job not found: {job_id}", 404)
        return self._read_json(root / "job.json")

    def _normalise_progress(self, run_id: str, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Repair progress totals written by the pre-fix implementation.

        Older jobs used ``candidate_count * (1 + fault_type_count)`` as their
        total while incrementing once per ``candidate × fault_type``.  That
        produced terminal jobs such as ``SUCCEEDED 50/100`` even though all
        diagnostic rows were complete.  Keep the stored result intact and
        expose a corrected logical-work total for both old and new jobs.
        """
        preflight = payload.get("preflight") or {}
        candidate_count = preflight.get("candidate_case_count")
        fault_types = (payload.get("request") or {}).get("fault_types") or (preflight.get("selection") or {}).get("fault_types") or []
        if not isinstance(candidate_count, int) or not isinstance(fault_types, list) or not fault_types:
            return payload
        expected_total = candidate_count * len(fault_types)
        if payload.get("total_case_count") == expected_total and preflight.get("estimated_case_count") == expected_total:
            return payload
        repaired_preflight = dict(preflight)
        repaired_preflight["estimated_case_count"] = expected_total
        repaired = {**payload, "preflight": repaired_preflight, "total_case_count": expected_total}
        self._write_json(self._job_root(run_id, job_id) / "job.json", repaired)
        return repaired

    def get_job(self, run_id: str, job_id: str) -> dict[str, Any]:
        return self._normalise_progress(run_id, job_id, self._load_job(run_id, job_id))

    def list_jobs(self, run_id: str) -> list[dict[str, Any]]:
        root = self._run_root(run_id) / "fault_attribution"
        if not root.is_dir():
            return []
        jobs = []
        for path in sorted(root.iterdir()):
            if (path / "job.json").is_file():
                jobs.append(self._normalise_progress(run_id, path.name, self._read_json(path / "job.json")))
        return jobs

    def _update_job(self, run_id: str, job_id: str, **updates: Any) -> dict[str, Any]:
        payload = {**self._load_job(run_id, job_id), **updates, "updated_at": self.use_case._now()}
        self._write_json(self._job_root(run_id, job_id) / "job.json", payload)
        return payload

    def _actions(self, topology: dict[str, Any], population: dict[str, int], risk_threshold: float, fault_type: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        clean = self.use_case._decide_actions(topology, population, risk_threshold)
        if not fault_type:
            return clean, {"injection_applied": False, "reason": "no_fault_requested", "original_actions": clean, "modified_actions": clean}
        actions = [dict(action, priority_metadata=dict(action.get("priority_metadata", {}))) for action in clean]
        capacity = {str(key): int(value) for key, value in topology.get("capacity_by_node", {}).items()}
        adjacency = {str(key): {str(item) for item in value} for key, value in topology.get("adjacency", {}).items()}
        exits = {str(item) for item in topology.get("external_exits", [])}
        if fault_type == "non_adjacent_destination":
            candidates = sorted(node for node in capacity if node not in exits)
            for index, action in enumerate(actions):
                source = str(action["source_id"]); current = str(action["target_id"])
                target = next((node for node in candidates if node != source and node != current and node not in adjacency.get(source, set())), None)
                if target:
                    before = [dict(item) for item in actions]
                    actions[index]["target_id"] = target
                    actions[index]["priority_metadata"]["fault_injection"] = fault_type
                    return actions, {"injection_applied": True, "reason": "", "action_index": index, "original_actions": before, "modified_actions": actions}
            return clean, {"injection_applied": False, "reason": "no_action_has_a_non_adjacent_destination", "original_actions": clean, "modified_actions": clean}
        if fault_type == "destination_capacity_overflow":
            for index, action in enumerate(actions):
                source = str(action["source_id"]); target = str(action["target_id"])
                if target in exits or target not in capacity or target not in adjacency.get(source, set()):
                    continue
                required = max(int(action["move_count"]) + 1, int(capacity[target]) - int(population.get(target, 0)) + 1)
                if required <= int(population.get(source, 0)):
                    before = [dict(item) for item in actions]
                    actions[index]["move_count"] = required
                    actions[index]["priority_metadata"]["fault_injection"] = fault_type
                    return actions, {"injection_applied": True, "reason": "", "action_index": index, "original_actions": before, "modified_actions": actions}
            return clean, {"injection_applied": False, "reason": "no_eligible_capacity_overflow_action", "original_actions": clean, "modified_actions": clean}
        raise FaultAttributionError("INVALID_FAULT_TYPE", f"Unsupported fault type: {fault_type}")

    def _check(self, topology: dict[str, Any], truth: dict[str, int], population: dict[str, int], fault_type: str | None, risk_threshold: float) -> dict[str, Any]:
        actions, injection = self._actions(topology, population, risk_threshold, fault_type)
        validation = self.use_case._validate_actions(topology, truth, actions)
        return {"valid": bool(validation["valid"]), "actions": actions, "validation": validation, "injection": injection, "action_checksum": self._checksum(actions)}

    def _diagnose(self, inputs: dict[str, bool]) -> str:
        """Diagnose from validation booleans only.

        Source labels, injection metadata and modified actions are deliberately
        outside this DTO.  The controller and scorer retain those fields for
        auditing, but the diagnostic rule never receives them.
        """
        required = {"original", "perception_replaced", "decision_replaced", "both_replaced"}
        if set(inputs) != required or not all(isinstance(value, bool) for value in inputs.values()):
            raise ValueError("Diagnosis DTO must contain only four boolean validation results.")
        original = inputs["original"]
        perception = bool(inputs["perception_replaced"])
        decision = bool(inputs["decision_replaced"])
        both = bool(inputs["both_replaced"])
        if original:
            return "NO_FAILURE"
        if perception and not decision and both:
            return "P"
        if not perception and decision and both:
            return "D"
        if not perception and not decision and both:
            return "PD"
        return "UNRESOLVED"

    def _diagnosis_inputs(self, checks: dict[str, dict[str, Any]]) -> dict[str, bool]:
        return {name: bool(value.get("valid")) for name, value in checks.items() if name in {"original", "perception_replaced", "decision_replaced", "both_replaced"}}

    def _effective_case_status(self, row: dict[str, Any]) -> dict[str, Any]:
        """Recompute scoring eligibility from source evidence.

        Historical checkpoints contain a legacy ``scored`` flag that counted
        NONE rows as effective injections.  Formal evaluation must derive the
        denominator from the source label and the actual injection evidence.
        """
        label = str(row.get("source_label"))
        checks = row.get("checks") or {}
        observation_changed = row.get("observation_matches_truth") is False
        decision_changed = bool(((checks.get("original") or {}).get("injection") or {}).get("injection_applied"))
        if label == "NONE":
            injection_applied = False
            scored = True
        elif label == "P":
            injection_applied = observation_changed
            scored = observation_changed
        elif label == "D":
            injection_applied = decision_changed
            scored = decision_changed
        elif label == "PD":
            # A combined source is effective only when both interventions are
            # observable in the original case.  A PD row whose perception is
            # identical to truth is a partial injection and is excluded from
            # the combined-fault denominator.
            injection_applied = observation_changed and decision_changed
            scored = injection_applied
        else:
            injection_applied = False
            scored = False
        inputs = self._diagnosis_inputs(checks)
        diagnosis = self._diagnose(inputs) if len(inputs) == 4 else str(row.get("diagnosis"))
        return {
            "label": label,
            "injection_applied": injection_applied,
            "scored": scored,
            "diagnosis": diagnosis,
            "diagnosis_inputs": inputs,
        }

    def _case(self, *, root: Path, m5: dict[str, Any], scenario: dict[str, Any], topology: dict[str, Any], model_name: str, risk_threshold: float, fault_type: str, label: str) -> dict[str, Any]:
        truth = self._population(scenario.get("scenario_gt_population"))
        observation = self._population(m5.get("observation_population"))
        current = observation if label in {"P", "PD"} else truth
        current_fault = fault_type if label in {"D", "PD"} else None
        checks = {
            "original": self._check(topology, truth, current, current_fault, risk_threshold),
            "perception_replaced": self._check(topology, truth, truth, current_fault, risk_threshold),
            "decision_replaced": self._check(topology, truth, current, None, risk_threshold),
            "both_replaced": self._check(topology, truth, truth, None, risk_threshold),
        }
        diagnosis_inputs = self._diagnosis_inputs(checks)
        applied = bool(current_fault) and bool(checks["original"]["injection"].get("injection_applied"))
        if not current_fault:
            # NONE has no injected fault.  P is effective only when the
            # frozen observation actually differs from M4 truth.
            applied = label == "P" and observation != truth
        elif label == "PD":
            # The decision mutation may be applicable even when the frozen
            # perception happens to equal truth.  That is not an effective
            # combined injection and must remain outside the PD denominator.
            applied = applied and observation != truth
        expected = "NO_FAILURE" if label == "NONE" else label
        return {
            "case_id": uuid.uuid4().hex,
            "scenario_id": scenario.get("scenario_id"),
            "pair_key": m5.get("pair_key"),
            "topology_id": m5.get("topology_id"),
            "model_id": m5.get("model_id"),
            "model_name": model_name,
            "ground_truth_regime": str(m5.get("ground_truth_regime", "")).upper(),
            "fault_type": fault_type,
            "source_label": label,
            "expected_diagnosis": expected,
            "injection_applied": applied,
            "observation_matches_truth": observation == truth,
            "checks": {key: {"valid": value["valid"], "action_checksum": value["action_checksum"], "violation_reasons": value["validation"].get("violation_reasons", []), "injection": value["injection"]} for key, value in checks.items()},
            "diagnosis": self._diagnose(diagnosis_inputs),
            "diagnosis_inputs": diagnosis_inputs,
            "diagnosis_contract_version": "validation_boolean_dto_v1",
            "scored": label == "NONE" or applied,
            "original_valid": checks["original"]["valid"],
            "observed_population": observation,
            "truth_population": truth,
        }

    def _bootstrap(self, rows: list[dict[str, Any]], seed: int = 114, iterations: int = 2000) -> dict[str, Any]:
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            groups[str(row.get("scenario_id"))].append(row)
        if len(groups) < 2:
            return {"status": "unavailable", "reason": "fewer_than_two_independent_scenario_groups", "iterations": iterations, "seed": seed}
        keys = list(groups)
        rng = random.Random(seed)
        values: list[float] = []
        for _ in range(iterations):
            sampled = [row for key in (rng.choice(keys) for _ in keys) for row in groups[key]]
            eligible = [row for row in sampled if row.get("scored")]
            if not eligible:
                continue
            values.append(sum(row["diagnosis"] == row["expected_diagnosis"] for row in eligible) / len(eligible))
        if len(values) < 2:
            return {"status": "unavailable", "reason": "insufficient_valid_bootstrap_estimates", "iterations": iterations, "seed": seed}
        values.sort()
        return {"status": "available", "seed": seed, "iterations": iterations, "valid_iterations": len(values), "point": sum(row["diagnosis"] == row["expected_diagnosis"] for row in rows if row.get("scored")) / max(1, sum(bool(row.get("scored")) for row in rows)), "lower": values[int(0.025 * (len(values) - 1))], "upper": values[int(0.975 * (len(values) - 1))]}

    def _rate(self, numerator: int, denominator: int) -> dict[str, Any]:
        if denominator <= 0:
            return {"status": "unavailable", "reason": "zero_denominator", "numerator": numerator, "denominator": denominator}
        return {"status": "available", "value": numerator / denominator, "numerator": numerator, "denominator": denominator}

    def _bootstrap_formal_metrics(self, groups: dict[str, dict[str, int]], seed: int = 114, iterations: int = 2000) -> dict[str, Any]:
        metric_definitions = {
            "diagnosis_accuracy": ("correct", "scored"),
            "failure_diagnosis_accuracy": ("failure_correct", "failure_scored"),
            "unresolved_rate": ("unresolved", "scored"),
        }
        group_count = len(groups)
        unavailable_reason = "fewer_than_two_independent_scenario_groups" if group_count < 2 else None
        keys = sorted(groups)
        values = {name: [] for name in metric_definitions}
        if group_count >= 2:
            rng = random.Random(seed)
            for _ in range(iterations):
                sampled = [groups[rng.choice(keys)] for _ in keys]
                totals = {name: sum(group.get(field, 0) for group in sampled) for name, (field, _denominator) in metric_definitions.items()}
                denominators = {name: sum(group.get(denominator, 0) for group in sampled) for name, (_field, denominator) in metric_definitions.items()}
                for name in metric_definitions:
                    if denominators[name] > 0:
                        values[name].append(totals[name] / denominators[name])

        result: dict[str, Any] = {
            "seed": seed,
            "iterations": iterations,
            "scenario_group_count": group_count,
        }
        for name, (field, denominator_field) in metric_definitions.items():
            denominator = sum(group.get(denominator_field, 0) for group in groups.values())
            numerator = sum(group.get(field, 0) for group in groups.values())
            metric: dict[str, Any] = self._rate(numerator, denominator)
            metric.update({"seed": seed, "iterations": iterations, "scenario_group_count": group_count})
            samples = sorted(values[name])
            if unavailable_reason:
                metric = {"status": "unavailable", "reason": unavailable_reason, "numerator": numerator, "denominator": denominator, "seed": seed, "iterations": iterations, "scenario_group_count": group_count}
            elif len(samples) < 2:
                metric = {"status": "unavailable", "reason": "insufficient_valid_bootstrap_estimates", "numerator": numerator, "denominator": denominator, "seed": seed, "iterations": iterations, "valid_iterations": len(samples), "scenario_group_count": group_count}
            else:
                metric.update({"lower": samples[int(0.025 * (len(samples) - 1))], "upper": samples[int(0.975 * (len(samples) - 1))], "valid_iterations": len(samples)})
            result[name] = metric
        return result

    def _new_formal_accumulator(self) -> dict[str, Any]:
        return {
            "classification_groups": {},
            "case_count": 0,
            "scored_case_count": 0,
            "effective_injection_count": 0,
            "baseline_failure_count": 0,
            "not_applicable_count": 0,
            "not_failure_count": 0,
            "unresolved_count": 0,
            "scored_unresolved_count": 0,
            "e2e_failure_count": 0,
            "diagnosis_match_count": 0,
            "failure_scored_count": 0,
            "failure_diagnosis_match_count": 0,
            "label_counts": defaultdict(int),
            "original_failure_counts": defaultdict(int),
            "confusion_matrix": defaultdict(lambda: defaultdict(int)),
            "scored_confusion_matrix": defaultdict(lambda: defaultdict(int)),
            "source_metrics": defaultdict(lambda: {
                "case_count": 0,
                "scored_case_count": 0,
                "original_failure_count": 0,
                "failure_scored_count": 0,
                "diagnosis_match_count": 0,
                "failure_diagnosis_match_count": 0,
                "unresolved_count": 0,
                "scored_unresolved_count": 0,
            }),
            "pair_keys": set(),
            "groups": defaultdict(lambda: {"scored": 0, "correct": 0, "failure_scored": 0, "failure_correct": 0, "unresolved": 0}),
            "paired_groups": {},
        }

    @staticmethod
    def _paired_group_key(row: dict[str, Any]) -> str:
        return json.dumps([
            str(row.get("topology_id")),
            str(row.get("model_id")),
            str(row.get("ground_truth_regime", "")).upper(),
            str(row.get("fault_type")),
            str(row.get("scenario_id")),
            str(row.get("pair_key")),
        ], ensure_ascii=False)

    def _paired_pattern_analysis(self, paired_groups: dict[str, dict[str, dict[str, Any]]]) -> dict[str, Any]:
        """Summarise matched NONE/P/D/PD pass/fail intervention patterns.

        This analysis is intentionally separate from source-label
        classification.  It reports the paired intervention design and only
        uses groups where all three injected sources were effective.
        """
        required = set(LABELS)
        pattern_counts: defaultdict[str, int] = defaultdict(int)
        ineligible_reasons: defaultdict[str, int] = defaultdict(int)
        exclusion_categories: defaultdict[str, int] = defaultdict(int)
        source_effective_counts: defaultdict[str, int] = defaultdict(int)
        applicability: defaultdict[tuple[str, str, str], dict[str, Any]] = defaultdict(
            lambda: {
                "candidate_group_count": 0,
                "complete_group_count": 0,
                "eligible_group_count": 0,
                "ineligible_group_count": 0,
                "source_effective_counts": defaultdict(int),
                "exclusion_categories": defaultdict(int),
            }
        )
        complete_count = 0
        eligible_count = 0
        for paired_key, group in paired_groups.items():
            # The paired key is [topology, model, regime, fault, scenario, pair].
            # The applicability table intentionally aggregates over model and
            # observation so the UI can show a readable topology x density x
            # fault coverage summary.
            parsed_key = json.loads(paired_key)
            bucket = applicability[(str(parsed_key[0]), str(parsed_key[2]), str(parsed_key[3]))]
            bucket["candidate_group_count"] += 1
            if set(group) != required:
                ineligible_reasons["incomplete_source_groups"] += 1
                bucket["ineligible_group_count"] += 1
                exclusion_categories["incomplete_source_groups"] += 1
                bucket["exclusion_categories"]["incomplete_source_groups"] += 1
                continue
            complete_count += 1
            bucket["complete_group_count"] += 1
            effective = [label for label in ("P", "D", "PD") if group[label]["injection_applied"]]
            for label in ("P", "D", "PD"):
                if group[label]["injection_applied"]:
                    source_effective_counts[label] += 1
                    bucket["source_effective_counts"][label] += 1
            if len(effective) != 3:
                ineligible_reasons["source_injection_not_effective"] += 1
                bucket["ineligible_group_count"] += 1
                ineffective = [label for label in ("P", "D", "PD") if not group[label]["injection_applied"]]
                for label in ("P", "D", "PD"):
                    if not group[label]["injection_applied"]:
                        ineligible_reasons[f"{label.lower()}_not_effective"] += 1
                if set(ineffective) == {"D", "PD"}:
                    category = "d_and_pd_not_effective"
                elif len(ineffective) == 1:
                    category = f"{ineffective[0].lower()}_only_not_effective"
                else:
                    category = "_and_".join(label.lower() for label in ineffective) + "_not_effective"
                exclusion_categories[category] += 1
                bucket["exclusion_categories"][category] += 1
                continue
            eligible_count += 1
            bucket["eligible_group_count"] += 1
            pattern_counts["|".join(f"{label}={'PASS' if group[label]['valid'] else 'FAIL'}" for label in LABELS)] += 1

        eligible_patterns: list[tuple[str, str]] = []
        for key, group in paired_groups.items():
            if set(group) != required:
                continue
            if all(group[label]["injection_applied"] for label in ("P", "D", "PD")):
                parsed = json.loads(key)
                pattern = "|".join(f"{label}={'PASS' if group[label]['valid'] else 'FAIL'}" for label in LABELS)
                eligible_patterns.append((json.dumps([parsed[0], parsed[4]], ensure_ascii=False), pattern))

        # Resample complete paired intervention vectors by topology/scene so
        # the four derived rows from one observation never become independent
        # bootstrap observations.
        scenes: dict[str, list[str]] = defaultdict(list)
        for scene_key, pattern in eligible_patterns:
            scenes[scene_key].append(pattern)
        bootstrap_values: dict[str, list[float]] = defaultdict(list)
        rng = random.Random(114)
        scene_items = list(scenes.values())
        if len(scene_items) >= 2:
            for _ in range(2000):
                sampled = [scene_items[rng.randrange(len(scene_items))] for _ in scene_items]
                totals: defaultdict[str, int] = defaultdict(int)
                denominator_sample = sum(len(items) for items in sampled)
                for items in sampled:
                    for pattern in items:
                        totals[pattern] += 1
                if denominator_sample:
                    for pattern in pattern_counts:
                        bootstrap_values[pattern].append(totals[pattern] / denominator_sample)

        patterns = []
        for pattern, count in sorted(pattern_counts.items()):
            rate = self._rate(count, eligible_count)
            samples = sorted(bootstrap_values.get(pattern, []))
            ci: dict[str, Any] = {"status": "unavailable", "reason": "fewer_than_two_scene_groups", "iterations": 2000, "valid_iterations": len(samples), "scenario_group_count": len(scene_items), "seed": 114}
            if len(scene_items) >= 2 and len(samples) >= 1900:
                lower = classification.percentile(samples, 0.025)
                upper = classification.percentile(samples, 0.975)
                ci = {"status": "available", "lower": lower, "upper": upper, "iterations": 2000, "valid_iterations": len(samples), "scenario_group_count": len(scene_items), "seed": 114, "degenerate": lower == upper}
            rate["confidence_interval"] = ci
            patterns.append({"pattern": pattern, "count": count, "rate": rate})

        # Keep zero counts explicit.  This prevents the UI and the report from
        # implying that P was never checked merely because no P exclusion was
        # observed in this run.
        for label in ("P", "D", "PD"):
            ineligible_reasons.setdefault(f"{label.lower()}_not_effective", 0)

        def coverage_row(bucket: dict[str, Any]) -> dict[str, Any]:
            complete = int(bucket["complete_group_count"])
            effective = {
                label: {
                    "effective_count": int(bucket["source_effective_counts"].get(label, 0)),
                    "rate": self._rate(int(bucket["source_effective_counts"].get(label, 0)), complete),
                }
                for label in ("P", "D", "PD")
            }
            return {
                "topology_id": bucket["topology_id"],
                "ground_truth_regime": bucket["ground_truth_regime"],
                "fault_type": bucket["fault_type"],
                "candidate_group_count": int(bucket["candidate_group_count"]),
                "complete_group_count": complete,
                "eligible_group_count": int(bucket["eligible_group_count"]),
                "ineligible_group_count": int(bucket["ineligible_group_count"]),
                "eligible_rate": self._rate(int(bucket["eligible_group_count"]), int(bucket["candidate_group_count"])),
                "source_effectiveness": effective,
                "exclusion_categories": dict(sorted(bucket["exclusion_categories"].items())),
            }

        applicability_rows: list[dict[str, Any]] = []
        for (topology_id, regime, fault_type), bucket in sorted(applicability.items()):
            bucket["topology_id"] = topology_id
            bucket["ground_truth_regime"] = regime
            bucket["fault_type"] = fault_type
            applicability_rows.append(coverage_row(bucket))

        source_effectiveness = {
            label: {
                "effective_count": source_effective_counts[label],
                "rate": self._rate(source_effective_counts[label], complete_count),
            }
            for label in ("P", "D", "PD")
        }
        return {
            "definition": "每個拓樸／模型／密度／故障／場景／觀測配對的 NONE、P、D、PD 四組驗證結果；只將四組完整且 P、D、PD 注入均實際成立的配對納入模式分母。",
            "source_labels": list(LABELS),
            "candidate_group_count": len(paired_groups),
            "complete_group_count": complete_count,
            "eligible_group_count": eligible_count,
            "ineligible_group_count": len(paired_groups) - eligible_count,
            "ineligible_reasons": dict(sorted(ineligible_reasons.items())),
            "exclusion_categories": dict(sorted(exclusion_categories.items())),
            "source_effectiveness": source_effectiveness,
            "applicability_breakdown": applicability_rows,
            "pattern_counts": patterns,
            "bootstrap_parameters": {"seed": 114, "iterations": 2000, "resampling_unit": "topology_id + scenario_id", "minimum_valid_iterations": 1900},
        }

    def _accumulate_formal_row(self, accumulator: dict[str, Any], row: dict[str, Any]) -> None:
        status = self._effective_case_status(row)
        label = str(status["label"])
        diagnosis = str(status["diagnosis"])
        expected = str(row.get("expected_diagnosis"))
        scored = bool(status["scored"])
        original_failure = not bool(row.get("original_valid"))
        correct = diagnosis == expected
        unresolved = diagnosis == "UNRESOLVED"
        injection_applied = bool(status["injection_applied"])
        baseline_failure = not bool((row.get("checks") or {}).get("both_replaced", {}).get("valid"))
        accumulator["case_count"] += 1
        accumulator["scored_case_count"] += int(scored)
        accumulator["effective_injection_count"] += int(injection_applied)
        accumulator["baseline_failure_count"] += int(baseline_failure)
        accumulator["not_applicable_count"] += int(label != "NONE" and not injection_applied)
        accumulator["not_failure_count"] += int(label != "NONE" and injection_applied and not original_failure)
        accumulator["unresolved_count"] += int(unresolved)
        accumulator["scored_unresolved_count"] += int(scored and unresolved)
        accumulator["e2e_failure_count"] += int(original_failure)
        accumulator["diagnosis_match_count"] += int(scored and correct)
        accumulator["failure_scored_count"] += int(scored and original_failure)
        accumulator["failure_diagnosis_match_count"] += int(scored and original_failure and correct)
        accumulator["label_counts"][label] += 1
        accumulator["original_failure_counts"][label] += int(original_failure)
        accumulator["confusion_matrix"][label][diagnosis] += 1
        if scored:
            accumulator["scored_confusion_matrix"][label][diagnosis] += 1
        source = accumulator["source_metrics"][label]
        source["case_count"] += 1
        source["scored_case_count"] += int(scored)
        source["original_failure_count"] += int(original_failure)
        source["failure_scored_count"] += int(scored and original_failure)
        source["diagnosis_match_count"] += int(scored and correct)
        source["failure_diagnosis_match_count"] += int(scored and original_failure and correct)
        source["unresolved_count"] += int(unresolved)
        source["scored_unresolved_count"] += int(scored and unresolved)
        accumulator["pair_keys"].add((str(row.get("pair_key")), str(row.get("fault_type"))))
        group_key = json.dumps([str(row.get("topology_id")), str(row.get("scenario_id"))])
        vector = accumulator["classification_groups"].setdefault(group_key, [0] * classification.SIZE)
        if scored and original_failure and label in classification.SOURCES:
            vector[classification.SOURCES.index(label) * 5 + classification.OUTPUTS.index(diagnosis)] += 1
        group = accumulator["groups"][group_key]
        group["scored"] += int(scored)
        group["correct"] += int(scored and correct)
        group["failure_scored"] += int(scored and original_failure)
        group["failure_correct"] += int(scored and original_failure and correct)
        group["unresolved"] += int(scored and unresolved)
        paired_key = self._paired_group_key(row)
        paired = accumulator["paired_groups"].setdefault(paired_key, {})
        paired[label] = {
            "valid": bool(row.get("original_valid")),
            "injection_applied": injection_applied if label != "NONE" else True,
            "observation_changed": row.get("observation_matches_truth") is False,
            "decision_changed": bool(((row.get("checks") or {}).get("original") or {}).get("injection", {}).get("injection_applied")),
        }

    def _formal_metrics(self, accumulator: dict[str, Any]) -> dict[str, Any]:
        source_metrics: dict[str, Any] = {}
        for label in sorted(accumulator["source_metrics"]):
            source = dict(accumulator["source_metrics"][label])
            source["rates"] = {
                "diagnosis_accuracy": self._rate(source["diagnosis_match_count"], source["scored_case_count"]),
                "failure_diagnosis_accuracy": self._rate(source["failure_diagnosis_match_count"], source["failure_scored_count"]),
                "unresolved_rate": self._rate(source["scored_unresolved_count"], source["scored_case_count"]),
            }
            source_metrics[label] = source
        return {
            "case_count": accumulator["case_count"],
            "scored_case_count": accumulator["scored_case_count"],
            "pair_count": len(accumulator["pair_keys"]),
            "scenario_group_count": len(accumulator["groups"]),
            "effective_injection_count": accumulator["effective_injection_count"],
            "baseline_failure_count": accumulator["baseline_failure_count"],
            "not_applicable_count": accumulator["not_applicable_count"],
            "not_failure_count": accumulator["not_failure_count"],
            "unresolved_count": accumulator["unresolved_count"],
            "e2e_failure_count": accumulator["e2e_failure_count"],
            "label_counts": dict(sorted(accumulator["label_counts"].items())),
            "original_failure_counts": dict(sorted(accumulator["original_failure_counts"].items())),
            "confusion_matrix": {label: dict(sorted(values.items())) for label, values in sorted(accumulator["confusion_matrix"].items())},
            "scored_confusion_matrix": {label: dict(sorted(values.items())) for label, values in sorted(accumulator["scored_confusion_matrix"].items())},
            "rates": {
                "diagnosis_accuracy": self._rate(accumulator["diagnosis_match_count"], accumulator["scored_case_count"]),
                "failure_diagnosis_accuracy": self._rate(accumulator["failure_diagnosis_match_count"], accumulator["failure_scored_count"]),
                "unresolved_rate": self._rate(accumulator["scored_unresolved_count"], accumulator["scored_case_count"]),
                "e2e_failure_rate": self._rate(accumulator["e2e_failure_count"], accumulator["case_count"]),
                "effective_injection_rate": self._rate(accumulator["effective_injection_count"], accumulator["case_count"]),
            },
            "source_metrics": source_metrics,
            "failure_classification": classification.evaluate(accumulator["classification_groups"]),
            "paired_intervention_patterns": self._paired_pattern_analysis(accumulator["paired_groups"]),
            "bootstrap": self._bootstrap_formal_metrics(accumulator["groups"]),
        }

    def _build_formal_evaluation(self, job_root: Path, source_run_id: str, job_id: str, candidate_case_count: int) -> dict[str, Any]:
        overall = self._new_formal_accumulator()
        strata: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for row in self._iter_checkpoint_rows(job_root):
            topology_id = str(row.get("topology_id"))
            model_id = str(row.get("model_id"))
            regime = str(row.get("ground_truth_regime", "")).upper()
            fault_type = str(row.get("fault_type"))
            key = (topology_id, model_id, regime, fault_type)
            accumulator = strata.setdefault(key, self._new_formal_accumulator())
            self._accumulate_formal_row(accumulator, row)
            self._accumulate_formal_row(overall, row)
        if not strata:
            return {
                "status": "unavailable",
                "reason": "no_checkpoint_case_rows",
                "version": FORMAL_EVALUATION_VERSION,
                "source_run_id": source_run_id,
                "job_id": job_id,
                "candidate_case_count": candidate_case_count,
                "stratification": ["topology_id", "model_id", "ground_truth_regime", "fault_type"],
                "strata": [],
            }
        formal_strata: list[dict[str, Any]] = []
        for (topology_id, model_id, regime, fault_type), accumulator in sorted(strata.items()):
            formal_strata.append({
                "topology_id": topology_id,
                "model_id": model_id,
                "ground_truth_regime": regime,
                "fault_type": fault_type,
                **self._formal_metrics(accumulator),
            })
        overall_metrics = self._formal_metrics(overall)
        conditional_count = overall["failure_scored_count"]
        return {
            "status": "available",
            "version": FORMAL_EVALUATION_VERSION,
            "source_run_id": source_run_id,
            "job_id": job_id,
            "candidate_case_count": candidate_case_count,
            "stratification": ["topology_id", "model_id", "ground_truth_regime", "fault_type"],
            "bootstrap_parameters": {"seed": 114, "iterations": 2000, "resampling_unit": "scenario_id within each stratum"},
            "complete_result": {"definition": "所有 checkpoint 案例，包含控制組、未造成失敗與無法判定案例。", "case_count": overall_metrics["case_count"], "metrics": overall_metrics},
            "conditional_failure_set": {"definition": "原始流程失敗且實際注入成立（scored=true）的案例；不取代完整結果。", "case_count": conditional_count, "diagnosis_accuracy": overall_metrics["rates"]["failure_diagnosis_accuracy"], "bootstrap": overall_metrics["bootstrap"]["failure_diagnosis_accuracy"]},
            "overall": overall_metrics,
            "strata": formal_strata,
            "limitations": ["分層結果依賴本工作選定的拓樸、模型、密度與故障類型。", "單一來源 P／D 的 100% Recall 受到正常控制組與確定性替換流程的結構影響，不能單獨視為廣泛診斷能力。", "四組配對模式以每個來源場景／觀測為單位，衍生案例彼此相依，不可當成獨立樣本。", "PD 僅在感知觀測與決策注入均實際成立時納入配對模式與正式計分；不適用案例另行計數。", "bootstrap 以同一 scenario_id 群組重抽；分母為零或獨立場景少於兩組時標示 unavailable。", "本評估仍是受控離線 rule-based 實驗，不延伸至 GAI 或真實部署。"],
        }

    def _formal_csv_rows(self, formal: dict[str, Any]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in [{"scope": "overall", **formal.get("overall", {})}, *[{"scope": "stratum", **item} for item in formal.get("strata", [])]]:
            rates = item.get("rates", {})
            bootstrap = item.get("bootstrap", {})
            row: dict[str, Any] = {
                "scope": item.get("scope"),
                "topology_id": item.get("topology_id"),
                "model_id": item.get("model_id"),
                "ground_truth_regime": item.get("ground_truth_regime"),
                "fault_type": item.get("fault_type"),
                "case_count": item.get("case_count"),
                "scored_case_count": item.get("scored_case_count"),
                "pair_count": item.get("pair_count"),
                "scenario_group_count": item.get("scenario_group_count"),
                "original_failure_count": item.get("e2e_failure_count"),
                "not_applicable_count": item.get("not_applicable_count"),
                "not_failure_count": item.get("not_failure_count"),
                "unresolved_count": item.get("unresolved_count"),
            }
            for metric_name in ("diagnosis_accuracy", "failure_diagnosis_accuracy", "unresolved_rate"):
                metric = rates.get(metric_name, {})
                bootstrap_metric = bootstrap.get(metric_name, {})
                row[f"{metric_name}"] = metric.get("value")
                row[f"{metric_name}_numerator"] = metric.get("numerator")
                row[f"{metric_name}_denominator"] = metric.get("denominator")
                row[f"{metric_name}_ci_lower"] = bootstrap_metric.get("lower")
                row[f"{metric_name}_ci_upper"] = bootstrap_metric.get("upper")
            extra = item.get("failure_classification", {})
            row["classification_case_count"] = extra.get("case_count")
            if extra:
                for name, metric in classification.flattened(extra).items():
                    for field in ("value", "status", "reason", "numerator", "denominator"):
                        row[f"classification_{name}_{field}"] = metric.get(field)
                    for field in ("status", "reason", "lower", "upper", "valid_iterations", "degenerate"):
                        row[f"classification_{name}_ci_{field}"] = metric["confidence_interval"].get(field)
                for label, values in extra["classes"].items():
                    for field in ("tp", "fp", "fn", "support", "predicted_count"):
                        row[f"classification_{label}_{field}"] = values[field]
            paired = item.get("paired_intervention_patterns", {})
            row["paired_candidate_group_count"] = paired.get("candidate_group_count")
            row["paired_complete_group_count"] = paired.get("complete_group_count")
            row["paired_eligible_group_count"] = paired.get("eligible_group_count")
            row["paired_ineligible_group_count"] = paired.get("ineligible_group_count")
            row["paired_eligible_rate"] = (paired.get("eligible_group_count", 0) / paired.get("candidate_group_count", 1)
                                             if paired.get("candidate_group_count") else None)
            row["paired_ineligible_reasons"] = json.dumps(paired.get("ineligible_reasons", {}), ensure_ascii=False, separators=(",", ":")) if paired else None
            row["paired_exclusion_categories"] = json.dumps(paired.get("exclusion_categories", {}), ensure_ascii=False, separators=(",", ":")) if paired else None
            row["paired_source_effectiveness"] = json.dumps(paired.get("source_effectiveness", {}), ensure_ascii=False, separators=(",", ":")) if paired else None
            row["paired_applicability_breakdown"] = json.dumps(paired.get("applicability_breakdown", []), ensure_ascii=False, separators=(",", ":")) if paired else None
            row["paired_pattern_counts"] = json.dumps(paired.get("pattern_counts", []), ensure_ascii=False, separators=(",", ":")) if paired else None
            rows.append(row)
        return rows

    def _write_bundle(self, job_root: Path, source_root: Path | None = None) -> None:
        names = ("job.json", "checkpoint_manifest.json", "cases.json", "cases.csv", "summary.json", "report.md", "formal_evaluation.json", "formal_evaluation.csv", "formal_evaluation.md", "diagnosis_contract_tests.json")
        bundle = job_root / "fault-attribution-bundle.zip"
        temporary = bundle.with_name(f".{bundle.name}.tmp")
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in names:
                path = job_root / name
                if not path.is_file() and source_root is not None:
                    path = source_root / name
                if path.is_file():
                    archive.write(path, arcname=name)
        temporary.replace(bundle)

    def _write_formal_evaluation_artifacts(self, job_root: Path, formal: dict[str, Any]) -> None:
        self._write_json(job_root / "formal_evaluation.json", formal)
        self._write_csv(job_root / "formal_evaluation.csv", self._formal_csv_rows(formal))
        lines = [
            "# Fault Attribution Formal Evaluation",
            "",
            f"Status: `{formal.get('status')}`",
            f"Candidate source cases: `{formal.get('candidate_case_count', 0):,}`",
            "",
            "## Complete result",
            "",
            "This table includes every checkpoint case; conditional failure results are reported separately.",
            "",
            "| Topology | Model | Regime | Fault | Cases | Scored | Diagnosis accuracy | Failure accuracy | Unresolved | 95% CI (diagnosis) |",
            "|---|---|---|---|---:|---:|---:|---:|---:|---|",
        ]
        for item in formal.get("strata", []):
            rates = item.get("rates", {})
            diagnosis = rates.get("diagnosis_accuracy", {}).get("value")
            failure = rates.get("failure_diagnosis_accuracy", {}).get("value")
            unresolved = rates.get("unresolved_rate", {}).get("value")
            ci = item.get("bootstrap", {}).get("diagnosis_accuracy", {})
            ci_text = "unavailable" if ci.get("status") != "available" else f"{ci.get('lower', 0):.4f}-{ci.get('upper', 0):.4f}"
            fmt = lambda value: "unavailable" if value is None else f"{value:.4f}"
            lines.append(f"| {item.get('topology_id')} | {item.get('model_id')} | {item.get('ground_truth_regime')} | {item.get('fault_type')} | {item.get('case_count', 0):,} | {item.get('scored_case_count', 0):,} | {fmt(diagnosis)} | {fmt(failure)} | {fmt(unresolved)} | {ci_text} |")
        lines.extend(["", "## Conditional failure set", "", str(formal.get("conditional_failure_set", {})), "", "## Limitations", ""])
        lines.extend(f"- {item}" for item in formal.get("limitations", []))
        def metric_fmt(metric: dict[str, Any]) -> str:
            value = metric.get("value")
            return "unavailable" if value is None else f"{value:.4f}"

        for title, item in [("Overall", formal.get("overall", {})), *[(" / ".join(str(s.get(k)) for k in ("topology_id", "model_id", "ground_truth_regime", "fault_type")), s) for s in formal.get("strata", [])]]:
            extra = item.get("failure_classification")
            if not extra:
                continue
            lines.extend(["", f"## Failure-source classification - {title}", "", extra["definition"],
                          f"Cases: {extra['case_count']}; Macro-F1 (P/D/PD only): {metric_fmt(extra['macro_f1'])}",
                          "", "| Source | Support | Predicted | TP | FP | FN | Precision | Recall | F1 |",
                          "|---|---:|---:|---:|---:|---:|---|---|---|"])
            for label, values in extra["classes"].items():
                lines.append(f"| {label} | {values['support']} | {values['predicted_count']} | {values['tp']} | {values['fp']} | {values['fn']} | {metric_fmt(values['precision'])} | {metric_fmt(values['recall'])} | {metric_fmt(values['f1'])} |")
            for name, metric in classification.flattened(extra).items():
                ci = metric["confidence_interval"]
                lines.append(f"- {name}: {metric_fmt(metric)}; 95% CI: {ci.get('lower')}-{ci.get('upper')}; status: {ci['status']}; reason: {ci.get('reason', '')}; valid bootstrap: {ci['valid_iterations']}/{ci['iterations']}; degenerate: {ci.get('degenerate', False)}")
        for title, item in [("Overall", formal.get("overall", {})), *[(" / ".join(str(s.get(k)) for k in ("topology_id", "model_id", "ground_truth_regime", "fault_type")), s) for s in formal.get("strata", [])]]:
            paired = item.get("paired_intervention_patterns")
            if not paired:
                continue
            lines.extend(["", f"## Paired intervention patterns - {title}", "", paired["definition"],
                          f"Candidate groups: {paired['candidate_group_count']}; complete: {paired['complete_group_count']}; eligible: {paired['eligible_group_count']}; excluded: {paired['ineligible_group_count']}",
                          "", "| Pattern (NONE/P/D/PD) | Count | Rate |", "|---|---:|---:|"])
            for pattern in paired.get("pattern_counts", []):
                lines.append(f"| {pattern['pattern']} | {pattern['count']} | {metric_fmt(pattern['rate'])} |")
            if paired.get("ineligible_reasons"):
                lines.append(f"- Exclusion reasons: {paired['ineligible_reasons']}")
            if paired.get("exclusion_categories"):
                lines.append(f"- Mutually exclusive exclusion categories: {paired['exclusion_categories']}")
            if paired.get("source_effectiveness"):
                lines.extend(["", "| Injection | Effective | Rate (complete groups) |", "|---|---:|---:|"])
                for label in ("P", "D", "PD"):
                    source = paired["source_effectiveness"].get(label, {})
                    lines.append(f"| {label} | {source.get('effective_count', 0)} | {metric_fmt(source.get('rate', {}))} |")
            if title == "Overall" and paired.get("applicability_breakdown"):
                lines.extend(["", "## Fault applicability by topology / density / fault", "", "| Topology | Density | Fault | Candidate | Eligible | Excluded | Eligibility rate |", "|---|---|---|---:|---:|---:|---:|"])
                for coverage in paired["applicability_breakdown"]:
                    lines.append(f"| {coverage.get('topology_id')} | {coverage.get('ground_truth_regime')} | {coverage.get('fault_type')} | {coverage.get('candidate_group_count', 0)} | {coverage.get('eligible_group_count', 0)} | {coverage.get('ineligible_group_count', 0)} | {metric_fmt(coverage.get('eligible_rate', {}))} |")
        lines.extend(["", "Precision/Recall here measure fault-source classification, not Risk Precision/Recall.",
                      "100% single-source recall does not imply zero false positives. Degenerate bootstrap intervals do not establish absence of uncertainty.",
                      "Macro-F1 is unavailable if any of the fixed P/D/PD class F1 denominators is zero. No classes are silently omitted.",
                      "Single-source P/D recall is interpreted as a controlled replacement sanity check; the paired intervention patterns are reported separately to expose combined-fault interaction and applicability limits."])
        # Keep this export readable on Windows installations whose default
        # code page is cp950.  The machine-readable JSON/CSV exports retain
        # the original Unicode evidence; this Markdown summary is deliberately
        # ASCII-safe so legacy readers do not fail before they can inspect the
        # metrics.
        report_text = ("\n".join(lines) + "\n").encode("ascii", errors="replace").decode("ascii")
        (job_root / "formal_evaluation.md").write_text(report_text, encoding="ascii")

    def _diagnosis_contract_tests(self) -> dict[str, Any]:
        vectors = [
            ({"original": True, "perception_replaced": False, "decision_replaced": False, "both_replaced": False}, "NO_FAILURE"),
            ({"original": False, "perception_replaced": True, "decision_replaced": False, "both_replaced": True}, "P"),
            ({"original": False, "perception_replaced": False, "decision_replaced": True, "both_replaced": True}, "D"),
            ({"original": False, "perception_replaced": False, "decision_replaced": False, "both_replaced": True}, "PD"),
            ({"original": False, "perception_replaced": True, "decision_replaced": True, "both_replaced": False}, "UNRESOLVED"),
        ]
        vector_results = [self._diagnose(inputs) == expected for inputs, expected in vectors]
        label_independence = all(self._diagnose(inputs) == expected for inputs, expected in vectors)
        order_independence = all(self._diagnose({key: inputs[key] for key in reversed(tuple(inputs))}) == expected for inputs, expected in vectors)
        extra_fields_rejected = False
        try:
            self._diagnose({**vectors[0][0], "source_label": "D"})
        except ValueError:
            extra_fields_rejected = True
        passed = all(vector_results) and label_independence and order_independence and extra_fields_rejected
        return {
            "status": "available" if passed else "failed",
            "version": "diagnosis_boolean_dto_contract_v1",
            "manual_vectors": len(vectors),
            "vector_results": vector_results,
            "label_independence": label_independence,
            "anonymous_order_independence": order_independence,
            "extra_fields_rejected": extra_fields_rejected,
            "source_label_and_injection_metadata_provided_to_diagnoser": False,
        }

    def _apply_formal_summary(self, summary: dict[str, Any], formal: dict[str, Any]) -> None:
        if formal.get("status") != "available":
            return
        overall = formal["overall"]
        summary.update({
            "case_count": overall["case_count"],
            "effective_injection_count": overall["effective_injection_count"],
            "baseline_failure_count": overall["baseline_failure_count"],
            "not_applicable_count": overall["not_applicable_count"],
            "not_failure_count": overall["not_failure_count"],
            "scored_case_count": overall["scored_case_count"],
            "unresolved_count": overall["unresolved_count"],
            "confusion_matrix": overall["confusion_matrix"],
            "e2e_only": {
                "failure_rate": overall["rates"]["e2e_failure_rate"].get("value"),
                "source_diagnosis": "not_provided",
                "note": "E2E-only reports final validation failure and does not provide a fault-source diagnosis.",
            },
        })
        metric = overall["bootstrap"].get("diagnosis_accuracy", {})
        summary["bootstrap"] = {
            "status": metric.get("status"),
            "seed": metric.get("seed"),
            "iterations": metric.get("iterations"),
            "valid_iterations": metric.get("valid_iterations"),
            "point": metric.get("value"),
            "lower": metric.get("lower"),
            "upper": metric.get("upper"),
            "reason": metric.get("reason"),
        }

    def _parallel_worker_count(self, task_count: int) -> int:
        try:
            requested = int(os.getenv("FAULT_ATTRIBUTION_WORKERS", "4"))
        except ValueError:
            requested = 4
        return max(1, min(requested, task_count, os.cpu_count() or 1))

    def _partition_id(self, topology_id: str, model_id: str, regime: str, fault_type: str, offset: int) -> str:
        raw = "|".join((topology_id, model_id, regime, fault_type, str(offset)))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]

    def _load_parallel_checkpoint(self, job_root: Path) -> tuple[list[dict[str, Any]], set[tuple[str, str]], set[str]]:
        """Load partition checkpoints, with one-time support for legacy files."""
        checkpoint_dir = job_root / "checkpoints"
        manifest_path = job_root / "checkpoint_manifest.json"
        legacy_path = job_root / "cases.checkpoint.json"
        rows: list[dict[str, Any]] = []
        completed_keys: set[tuple[str, str]] = set()
        completed_partitions: set[str] = set()

        if manifest_path.is_file():
            manifest = self._read_json(manifest_path)
            completed_partitions = {str(value) for value in manifest.get("completed_partition_ids", [])}
            for partition_id in sorted(completed_partitions):
                path = checkpoint_dir / f"{partition_id}.json"
                if not path.is_file():
                    raise FaultAttributionError("CHECKPOINT_INVALID", f"Checkpoint partition is missing: {partition_id}")
                payload = self._read_json(path)
                completed_keys.update((str(item["pair_key"]), str(item["fault_type"])) for item in payload.get("completed_keys", []))
                # Do not retain the full evidence rows here.  They are read
                # one partition at a time during finalization.
            return [], completed_keys, completed_partitions

        if legacy_path.is_file():
            rows = self._read_json(legacy_path)
            completed_keys = {(str(row.get("pair_key")), str(row.get("fault_type"))) for row in rows}
            checkpoint_dir.mkdir(parents=True, exist_ok=True)
            legacy_partition = "legacy"
            self._write_json(checkpoint_dir / f"{legacy_partition}.json", {
                "partition_id": legacy_partition,
                "completed_keys": [{"pair_key": pair_key, "fault_type": fault_type} for pair_key, fault_type in sorted(completed_keys)],
                "rows": rows,
            })
            completed_partitions.add(legacy_partition)
            self._write_json(manifest_path, {
                "version": 1,
                "unit": "source_observation_x_fault_type",
                "completed_partition_ids": sorted(completed_partitions),
                "completed_case_count": len(completed_keys),
            })
        return rows, completed_keys, completed_partitions

    def _write_parallel_checkpoint(self, job_root: Path, partition_id: str, result: dict[str, Any], completed_partitions: set[str], completed_keys: set[tuple[str, str]]) -> None:
        checkpoint_dir = job_root / "checkpoints"
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "partition_id": partition_id,
            "completed_keys": result.get("completed_keys", []),
            "rows": result.get("rows", []),
        }
        path = checkpoint_dir / f"{partition_id}.json"
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
        temporary.replace(path)
        completed_partitions.add(partition_id)
        self._write_json(job_root / "checkpoint_manifest.json", {
            "version": 1,
            "unit": "source_observation_x_fault_type",
            "completed_partition_ids": sorted(completed_partitions),
            "completed_case_count": len(completed_keys),
        })

    def run_job(self, run_id: str, job_id: str, cancel_check: Callable[[], bool]) -> None:
        job = self._load_job(run_id, job_id)
        root = self._require_source(run_id)
        job_root = self._job_root(run_id, job_id)
        expected_checksums = dict((job.get("preflight") or {}).get("source_checksums") or {})
        current_checksums = {
            "M4/scenario_gt.jsonl": self._sha256(root / "M4" / "scenario_gt.jsonl"),
            "M5/observation_trials.parquet": self._sha256(root / "M5" / "observation_trials.parquet"),
            "M7/decision_validation_trials.parquet": self._sha256(root / "M7" / "decision_validation_trials.parquet"),
        }
        if expected_checksums and expected_checksums != current_checksums:
            raise FaultAttributionError("SOURCE_CHECKSUM_CHANGED", "Source artifacts changed after preflight; the job is blocked.", details={"expected": expected_checksums, "actual": current_checksums})
        request = job.get("request", {})
        topology_ids = request.get("topology_ids") or self.capability(run_id)["topology_ids"]
        model_ids = request.get("model_ids") or self.capability(run_id)["model_ids"]
        regimes = [str(value).upper() for value in (request.get("regimes") or self.capability(run_id)["regimes"])]
        fault_types = request.get("fault_types") or list(FAULT_TYPES)
        config = self._read_json(root / "run_progress.json").get("config", {}) if (root / "run_progress.json").is_file() else {}
        risk_threshold = float(config.get("risk_threshold", 0.82))
        m5_rows = [row for row in self._rows(root / "M5" / "observation_trials.parquet") if row.get("topology_id") in topology_ids and row.get("model_id") in model_ids and str(row.get("ground_truth_regime", "")).upper() in regimes and row.get("trial_type") == "deployment"]
        m7_rows = self._rows(root / "M7" / "decision_validation_trials.parquet")
        m7_valid = {
            (str(row.get("topology_id")), str(row.get("model_id")), str(row.get("ground_truth_regime", "")).upper(), int(row.get("trial_index", -1))): bool(row.get("valid"))
            for row in m7_rows
            if row.get("rule_source_id") == RULE_SOURCE_HUMAN and row.get("decision_interface") == "rule_based" and row.get("trial_type") == "ideal"
        }
        scenarios_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        scenario_path = root / "M4" / "scenario_gt.jsonl"
        for line in scenario_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            scenario = json.loads(line)
            key = (str(scenario.get("topology_id")), str(scenario.get("ground_truth_regime", "")).upper())
            if key[0] in topology_ids and key[1] in regimes:
                scenarios_by_key[key].append(scenario)
        topologies = {topology_id: self._load_topology(root, topology_id) for topology_id in topology_ids}
        model_names = {str(row.get("model_id")): str(row.get("model_name", row.get("model_id"))) for row in self._rows(root / "M1" / "perception_results.parquet")} if (root / "M1" / "perception_results.parquet").is_file() else {}
        # Progress and checkpointing operate on one source observation paired
        # with one fault type.  The four labels generated for each pair are
        # derived diagnostic rows, not four separate work units.
        total = len(m5_rows) * len(fault_types)
        rows, completed_keys, completed_partitions = self._load_parallel_checkpoint(job_root)
        checkpoint_manifest = job_root / "checkpoint_manifest.json"
        if not checkpoint_manifest.is_file():
            self._write_json(checkpoint_manifest, {
                "version": 1,
                "unit": "source_observation_x_fault_type",
                "completed_partition_ids": [],
                "completed_case_count": len(completed_keys),
            })

        # Validate the historical rule-based replay once per source observation
        # before dispatching partitions. This prevents workers from silently
        # accepting a changed M7 reference and avoids repeating the same check
        # once per fault type.
        for m5 in m5_rows:
            topology_id = str(m5["topology_id"])
            regime = str(m5["ground_truth_regime"]).upper()
            index = self._scenario_index(str(m5["pair_key"]))
            scenarios = scenarios_by_key.get((topology_id, regime), [])
            if not scenarios:
                raise FaultAttributionError("SOURCE_SCENARIO_MISSING", f"No M4 scenario is available for {topology_id}/{regime}.")
            scenario = scenarios[index % len(scenarios)]
            replay_key = (topology_id, str(m5.get("model_id")), regime, index)
            if replay_key not in m7_valid:
                raise FaultAttributionError("REPLAY_ARTIFACT_MISSING", f"M7 ideal replay row is missing for {replay_key}.")
            replay_actions = self.use_case._decide_actions(topologies[topology_id], self._population(scenario.get("scenario_gt_population")), risk_threshold)
            replay_validation = self.use_case._validate_actions(topologies[topology_id], self._population(scenario.get("scenario_gt_population")), replay_actions)
            if bool(replay_validation["valid"]) != m7_valid[replay_key]:
                raise FaultAttributionError("REPLAY_MISMATCH", f"Current rule-based replay differs from the source M7 result for {replay_key}.")

        if cancel_check():
            self._write_json(job_root / "cases.checkpoint.json", rows)
            self._update_job(run_id, job_id, status="CANCELLED", total_case_count=total, completed_case_count=len(completed_keys), message="Fault attribution job cancelled.")
            return

        try:
            batch_size = max(1, int(os.getenv("FAULT_ATTRIBUTION_BATCH_SIZE", "25")))
        except ValueError:
            batch_size = 25
        grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for m5 in sorted(m5_rows, key=lambda item: (str(item.get("topology_id")), str(item.get("model_id")), str(item.get("ground_truth_regime", "")), str(item.get("pair_key")))):
            for fault_type in fault_types:
                grouped[(str(m5.get("topology_id")), str(m5.get("model_id")), str(m5.get("ground_truth_regime", "")).upper(), str(fault_type))].append(m5)

        tasks: list[dict[str, Any]] = []
        for group_key in sorted(grouped):
            topology_id, model_id, regime, fault_type = group_key
            group_rows = grouped[group_key]
            for offset in range(0, len(group_rows), batch_size):
                partition_id = self._partition_id(topology_id, model_id, regime, fault_type, offset)
                pending_rows = [
                    m5 for m5 in group_rows[offset : offset + batch_size]
                    if (str(m5.get("pair_key")), fault_type) not in completed_keys
                ]
                if not pending_rows or partition_id in completed_partitions:
                    continue
                tasks.append({
                    "partition_id": partition_id,
                    "settings": self.settings,
                    "root": str(root),
                    "topology": topologies[topology_id],
                    "scenarios": scenarios_by_key.get((topology_id, regime), []),
                    "model_name": model_names.get(model_id, model_id),
                    "risk_threshold": risk_threshold,
                    "fault_type": fault_type,
                    "m5_rows": pending_rows,
                })

        total_partition_count = len(tasks) + len(completed_partitions)
        worker_count = self._parallel_worker_count(len(tasks)) if tasks else 1
        self._update_job(
            run_id,
            job_id,
            status="RUNNING",
            total_case_count=total,
            completed_case_count=len(completed_keys),
            execution_mode="process_pool",
            parallel_workers=worker_count,
            parallel_batch_size=batch_size,
            partition_count=total_partition_count,
        )

        executor: ProcessPoolExecutor | None = None
        cancelled = False
        failed = False
        futures: dict[Any, str] = {}
        try:
            if tasks:
                executor = ProcessPoolExecutor(max_workers=worker_count)
                futures = {executor.submit(_fault_attribution_partition_worker, task): task["partition_id"] for task in tasks}
                for future in as_completed(futures):
                    if cancel_check():
                        cancelled = True
                        break
                    result = future.result()
                    if result.get("error"):
                        error = result["error"]
                        raise FaultAttributionError(str(error.get("code", "FAULT_ATTRIBUTION_WORKER_ERROR")), str(error.get("message", "Fault attribution worker failed.")), details=dict(error.get("details") or {}))
                    partition_id = str(result["partition_id"])
                    for item in result.get("completed_keys", []):
                        completed_keys.add((str(item["pair_key"]), str(item["fault_type"])))
                    self._write_parallel_checkpoint(job_root, partition_id, result, completed_partitions, completed_keys)
                    self._update_job(run_id, job_id, status="RUNNING", total_case_count=total, completed_case_count=len(completed_keys))
        except Exception:
            failed = True
            raise
        finally:
            if executor is not None:
                if cancelled or failed:
                    for future in futures:
                        future.cancel()
                    executor.shutdown(wait=True, cancel_futures=True)
                else:
                    executor.shutdown(wait=True)

        if cancelled:
            self._update_job(run_id, job_id, status="CANCELLED", total_case_count=total, completed_case_count=len(completed_keys), message="Fault attribution job cancelled.")
            return

        # Logical case computation is complete at this point, but the job is
        # still doing deterministic post-processing.  Expose this phase so
        # clients do not mistake a full progress bar for a stalled RUNNING job.
        self._update_job(
            run_id,
            job_id,
            status="FINALIZING",
            total_case_count=total,
            completed_case_count=len(completed_keys),
            message="案例計算完成，正在整理案例、bootstrap 與下載產物。",
        )

        (
            counts,
            scoring_rows,
            case_count,
            effective_injection_count,
            baseline_failure_count,
            not_applicable_count,
            not_failure_count,
            scored_case_count,
            unresolved_count,
            e2e_failure_count,
        ) = self._write_case_outputs_from_checkpoints(job_root, completed_partitions)
        summary: dict[str, Any] = {
            "status": "complete",
            "version": FAULT_ATTRIBUTION_VERSION,
            "source_run_id": run_id,
            "job_id": job_id,
            "rule_source_id": RULE_SOURCE_HUMAN,
            "decision_interface": "rule_based",
            "candidate_case_count": len(m5_rows),
            "case_count": case_count,
            "effective_injection_count": effective_injection_count,
            "baseline_failure_count": baseline_failure_count,
            "not_applicable_count": not_applicable_count,
            "not_failure_count": not_failure_count,
            "scored_case_count": scored_case_count,
            "unresolved_count": unresolved_count,
            "e2e_only": {
                "failure_rate": e2e_failure_count / max(1, case_count),
                "source_diagnosis": "not_provided",
                "note": "E2E-only reports final validation failure and does not provide a fault-source diagnosis.",
            },
            "confusion_matrix": {label: dict(counts[label]) for label in LABELS},
            "bootstrap": self._bootstrap(scoring_rows),
            "parallelism": {
                "execution_mode": "process_pool",
                "workers": worker_count,
                "batch_size": batch_size,
                "partition_count": total_partition_count,
            },
            "limitations": ["Diagnostic is offline and uses M4 truth plus a reference rule-based planner.", "This result does not extend to GAI or real-world deployment.", "Conditional subsets based on recovery patterns are reported separately and cannot establish general attribution."],
            "artifacts": ["job.json", "checkpoint_manifest.json", "cases.json", "cases.csv", "summary.json", "report.md", "formal_evaluation.json", "formal_evaluation.csv", "formal_evaluation.md", "diagnosis_contract_tests.json"],
        }
        self._write_json(job_root / "summary.json", summary)
        formal = self._build_formal_evaluation(job_root, run_id, job_id, len(m5_rows))
        self._write_formal_evaluation_artifacts(job_root, formal)
        self._write_json(job_root / "diagnosis_contract_tests.json", self._diagnosis_contract_tests())
        self._apply_formal_summary(summary, formal)
        summary["formal_evaluation"] = {
            "status": formal.get("status"),
            "version": formal.get("version"),
            "strata_count": len(formal.get("strata", [])),
            "artifact": "formal_evaluation.json",
        }
        summary["diagnosis_contract_tests"] = "diagnosis_contract_tests.json"
        self._write_json(job_root / "summary.json", summary)
        report = "# Fault Attribution Report\n\n" + json.dumps(summary, ensure_ascii=False, indent=2) + "\n\nThis is a controlled offline experiment; its findings are limited to the recorded scenarios and interventions.\n"
        (job_root / "report.md").write_text(report, encoding="utf-8")
        summary["artifacts"].append("fault-attribution-bundle.zip")
        self._write_json(job_root / "summary.json", summary)
        self._write_bundle(job_root)
        self._update_job(run_id, job_id, status="SUCCEEDED", completed_case_count=len(completed_keys), summary=summary)

    def get_summary(self, run_id: str, job_id: str) -> dict[str, Any]:
        self._load_job(run_id, job_id)
        path = self._published_root(self._job_root(run_id, job_id)) / "summary.json"
        if not path.is_file():
            raise FaultAttributionError("SUMMARY_NOT_READY", "Fault attribution summary is not available yet.")
        return self._read_json(path)

    def _published_root(self, job_root: Path) -> Path:
        pointer = job_root / "formal_evaluation_current.json"
        if not pointer.is_file():
            return job_root
        revision = str(self._read_json(pointer).get("revision", ""))
        if not revision or Path(revision).name != revision or any(c in revision for c in ("/", "\\", ":")):
            raise FaultAttributionError("INVALID_REVISION", "Invalid evaluation revision.")
        path = job_root / "evaluation_revisions" / revision
        if not (path / "formal_evaluation.json").is_file():
            raise FaultAttributionError("INVALID_REVISION", "Published evaluation revision is missing.")
        return path

    def evaluation_state(self, run_id: str, job_id: str) -> dict[str, Any]:
        path = self._job_root(run_id, job_id) / "formal_evaluation_state.json"
        return self._read_json(path) if path.is_file() else {"status": "IDLE"}

    def set_evaluation_state(self, run_id: str, job_id: str, status: str, **extra: Any) -> dict[str, Any]:
        value = {"status": status, "updated_at": datetime.now(UTC).isoformat(), **extra}
        self._write_json(self._job_root(run_id, job_id) / "formal_evaluation_state.json", value)
        return value

    def formal_evaluation(self, run_id: str, job_id: str) -> dict[str, Any]:
        """Read only: GET/download never performs evaluation or artifact writes."""
        self._load_job(run_id, job_id)
        path = self._published_root(self._job_root(run_id, job_id)) / "formal_evaluation.json"
        result = self._read_json(path) if path.is_file() else {"status": "unavailable", "strata": []}
        result["update_state"] = self.evaluation_state(run_id, job_id)
        result["needs_update"] = result.get("version") != FORMAL_EVALUATION_VERSION
        return result

    def rebuild_formal_evaluation(self, run_id: str, job_id: str) -> dict[str, Any]:
        job = self._load_job(run_id, job_id)
        if job.get("status") != "SUCCEEDED":
            raise FaultAttributionError("FORMAL_EVALUATION_NOT_READY", "A completed fault job is required.")
        root = self._job_root(run_id, job_id)
        published = self._published_root(root)
        summary = self._read_json(published / "summary.json")
        revision = datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
        stage = root / "evaluation_revisions" / revision
        stage.mkdir(parents=True)
        backup = stage / "previous_evaluation"
        backup.mkdir()
        for name in ("formal_evaluation.json", "formal_evaluation.csv", "formal_evaluation.md", "summary.json", "report.md", "diagnosis_contract_tests.json"):
            if (published / name).is_file():
                shutil.copy2(published / name, backup / name)
        self.set_evaluation_state(run_id, job_id, "RUNNING", revision=revision)
        formal = self._build_formal_evaluation(root, run_id, job_id, int(summary.get("candidate_case_count", 0)))
        self.set_evaluation_state(run_id, job_id, "FINALIZING", revision=revision)
        self._write_formal_evaluation_artifacts(stage, formal)
        self._apply_formal_summary(summary, formal)
        summary["formal_evaluation"] = {"status": formal["status"], "version": formal["version"],
            "strata_count": len(formal["strata"]), "artifact": "formal_evaluation.json"}
        self._write_json(stage / "summary.json", summary)
        (stage / "report.md").write_text("# Fault Attribution Report\n\n" + json.dumps(summary, ensure_ascii=False, indent=2) + "\n\nSee formal_evaluation.md for source Precision/Recall/F1 and Macro-F1. These controlled results do not establish deployment-time diagnostic accuracy.\n", encoding="utf-8")
        self._write_json(stage / "job.json", {**job, "summary": summary})
        # Keep original evidence immutable; bundle reads it directly without copying multi-GB files.
        self._write_bundle(stage, source_root=root)
        self._write_json(root / "formal_evaluation_current.json", {"revision": revision, "version": FORMAL_EVALUATION_VERSION})
        self.set_evaluation_state(run_id, job_id, "SUCCEEDED", revision=revision)
        return formal

    def formal_download_path(self, run_id: str, job_id: str, format_name: str) -> Path:
        if format_name not in {"json", "csv", "md"}:
            raise FaultAttributionError("UNSUPPORTED_FORMAT", "Formal evaluation format must be json, csv or md.", status_code=400)
        self._load_job(run_id, job_id)
        path = self._published_root(self._job_root(run_id, job_id)) / f"formal_evaluation.{format_name}"
        if not path.is_file():
            raise FaultAttributionError("FORMAL_EVALUATION_NOT_READY", "Formal evaluation artifact is not available yet.")
        return path

    def evidence_audit(self, run_id: str, job_id: str) -> dict[str, Any]:
        """Build an evidence audit from completed checkpoints.

        The audit is deliberately separate from the diagnostic score.  It
        reports what the existing run proves, what it does not record, and
        which additional validation is needed for broader study claims.
        """
        job = self._load_job(run_id, job_id)
        job_root = self._job_root(run_id, job_id)
        summary_path = job_root / "summary.json"
        if not summary_path.is_file():
            raise FaultAttributionError("SUMMARY_NOT_READY", "Fault attribution summary is not available yet.")
        summary = self._read_json(summary_path)
        labels = {"NONE", "P", "D", "PD"}
        label_counts: dict[str, int] = defaultdict(int)
        failure_counts: dict[str, int] = defaultdict(int)
        diagnosis_matches: dict[str, int] = defaultdict(int)
        failure_diagnosis_matches: dict[str, int] = defaultdict(int)
        diagnosis_totals: dict[str, int] = defaultdict(int)
        unresolved_counts: dict[str, int] = defaultdict(int)
        perception_pairs: set[tuple[str, str]] = set()
        decision_pairs: set[tuple[str, str]] = set()
        requested_pairs: set[tuple[str, str]] = set()
        diagnosis_contract_rows = 0
        diagnosis_contract_invalid_rows = 0
        row_count = 0
        for row in self._iter_checkpoint_rows(job_root):
            label = str(row.get("source_label"))
            if label not in labels:
                continue
            row_count += 1
            effective = self._effective_case_status(row)
            label_counts[label] += 1
            if not bool(row.get("original_valid")):
                failure_counts[label] += 1
            diagnosis = str(effective["diagnosis"])
            expected = str(row.get("expected_diagnosis"))
            diagnosis_totals[label] += 1
            if diagnosis == expected:
                diagnosis_matches[label] += 1
                if effective["scored"] and not bool(row.get("original_valid")):
                    failure_diagnosis_matches[label] += 1
            if effective["scored"] and diagnosis == "UNRESOLVED":
                unresolved_counts[label] += 1
            inputs = row.get("diagnosis_inputs")
            if row.get("diagnosis_contract_version") == "validation_boolean_dto_v1" and isinstance(inputs, dict) and set(inputs) == {"original", "perception_replaced", "decision_replaced", "both_replaced"} and all(isinstance(value, bool) for value in inputs.values()):
                diagnosis_contract_rows += 1
            else:
                diagnosis_contract_invalid_rows += 1
            pair_key = (str(row.get("pair_key")), str(row.get("fault_type")))
            checks = row.get("checks") or {}
            if label != "NONE":
                requested_pairs.add(pair_key)
            if label in {"P", "PD"} and not bool(row.get("observation_matches_truth")):
                perception_pairs.add(pair_key)
            if label in {"D", "PD"} and effective["injection_applied"]:
                decision_pairs.add(pair_key)

        # ``diagnosis_matches`` includes control rows and non-failing injected
        # rows.  Keep failure-only matches separate so the UI cannot present
        # the overall agreement as attribution accuracy.
        formal_path = self._published_root(job_root) / "formal_evaluation.json"
        formal_available = False
        formal_strata_count = 0
        formal_payload: dict[str, Any] = {}
        if formal_path.is_file():
            formal_payload = self._read_json(formal_path)
            formal_available = formal_payload.get("status") == "available"
            formal_strata_count = len(formal_payload.get("strata", []))
        contract_path = job_root / "diagnosis_contract_tests.json"
        contract_payload: dict[str, Any] = self._read_json(contract_path) if contract_path.is_file() else {}
        contract_available = contract_payload.get("status") == "available"
        missing: list[str] = []
        if not contract_available:
            missing.append("Diagnosis contract tests for label, anonymous-ID, and row-order invariance have not been recorded.")
        if diagnosis_contract_invalid_rows:
            missing.append(f"The checkpoint contains {diagnosis_contract_invalid_rows:,} rows without validation_boolean_dto_v1; rerun them or mark them as legacy derived data.")
        if not formal_available:
            missing.append("Formal evaluation strata by topology, model, density, and fault type are not available yet.")
        if not formal_available or not formal_payload.get("conditional_failure_set"):
            missing.append("The conditional failure set and complete candidate set are not yet reported separately.")
        publication_metrics_status = "available" if formal_available else "partial"
        publication_metrics_detail = f"Generated {formal_strata_count} strata, including complete and conditional-failure sets with scenario-group bootstrap." if formal_available else "Bootstrap and confusion-matrix results are available; stratified and complete-versus-conditional reports are still needed."
        blind_status = "available" if contract_available and not diagnosis_contract_invalid_rows else ("available_with_limits" if contract_available else "missing")
        evidence = [
            {"id": "controlled_faults", "label": "Controlled fault and no-fault conditions", "status": "available", "detail": f"Generated {label_counts.get('NONE', 0) + label_counts.get('P', 0) + label_counts.get('D', 0) + label_counts.get('PD', 0):,} derived cases."},
            {"id": "replacement_checks", "label": "Four-way replacement evidence", "status": "available", "detail": "Each case records original, perception-replaced, decision-replaced, and jointly replaced outcomes."},
            {"id": "known_labels", "label": "Known source-label comparison", "status": "available_with_limits", "detail": "Labels and diagnosis matrices are saved; formal evaluation separates effective injections and complete versus conditional sets."},
            {"id": "blind_validation", "label": "Label-blind independent validation", "status": blind_status, "detail": "Manual vectors, extra-field rejection, and order-invariance tests are saved; legacy checkpoint DTOs are reported as a limitation." if contract_available else "Diagnosis contract test records are not available yet."},
            {"id": "publication_metrics", "label": "Publication-ready quantitative evaluation", "status": publication_metrics_status, "detail": publication_metrics_detail},
        ]
        return {
            "status": "PARTIAL",
            "readiness": "Diagnostic evidence is available; broader claims require the listed validation.",
            "source_run_id": run_id,
            "job_id": job_id,
            "job_status": job.get("status"),
            "formal_evaluation_available": formal_available,
            "formal_evaluation_strata_count": formal_strata_count,
            "diagnosis_contract_test_status": contract_payload.get("status", "unavailable"),
            "diagnosis_contract_rows": diagnosis_contract_rows,
            "diagnosis_contract_invalid_rows": diagnosis_contract_invalid_rows,
            "case_count": row_count,
            "candidate_case_count": summary.get("candidate_case_count", 0),
            "label_counts": dict(sorted(label_counts.items())),
            "original_failure_counts": dict(sorted(failure_counts.items())),
            "diagnosis_match_counts": dict(sorted(diagnosis_matches.items())),
            "failure_diagnosis_match_counts": dict(sorted(failure_diagnosis_matches.items())),
            "diagnosis_totals": dict(sorted(diagnosis_totals.items())),
            "unresolved_counts": dict(sorted(unresolved_counts.items())),
            "effective_source_pair_counts": {
                "requested_fault_pairs": len(requested_pairs),
                "perception_changed_pairs": len(perception_pairs),
                "decision_injection_pairs": len(decision_pairs),
            },
            "blind_diagnosis_contract": {
                "diagnosis_function_inputs": ["original", "perception_replaced", "decision_replaced", "both_replaced"],
                "source_label_in_diagnosis_inputs": False,
                "injection_record_in_diagnosis_inputs": False,
                "invariance_test_recorded": contract_available,
                "row_level_contract_complete": diagnosis_contract_invalid_rows == 0,
            },
            "evidence": evidence,
            "missing_requirements": missing,
            "existing_summary_bootstrap": summary.get("bootstrap"),
            "limitations": summary.get("limitations", []),
        }

    def get_cases(self, run_id: str, job_id: str, *, offset: int = 0, limit: int = 100) -> dict[str, Any]:
        self._load_job(run_id, job_id)
        job_root = self._job_root(run_id, job_id)
        path = job_root / "cases.json"
        summary_path = job_root / "summary.json"
        if not path.is_file() and not summary_path.is_file():
            raise FaultAttributionError("CASES_NOT_READY", "Fault attribution cases are not available yet.")
        if summary_path.is_file() and (job_root / "checkpoint_manifest.json").is_file():
            summary = self._read_json(summary_path)
            selected: list[dict[str, Any]] = []
            end = offset + limit
            for index, row in enumerate(self._iter_checkpoint_rows(job_root)):
                if index >= end:
                    break
                if index >= offset:
                    selected.append(row)
            return {"job_id": job_id, "offset": offset, "limit": limit, "total": int(summary.get("case_count", 0)), "cases": selected}
        rows = self._read_json(path)
        return {"job_id": job_id, "offset": offset, "limit": limit, "total": len(rows), "cases": rows[offset : offset + limit]}

    def download_path(self, run_id: str, job_id: str, format_name: str) -> Path:
        self._load_job(run_id, job_id)
        names = {"json": "summary.json", "csv": "cases.csv", "md": "report.md", "zip": "fault-attribution-bundle.zip"}
        if format_name not in names:
            raise FaultAttributionError("INVALID_DOWNLOAD_FORMAT", "Supported formats are json, csv and md.", 400)
        root = self._job_root(run_id, job_id)
        path = (root if format_name == "csv" else self._published_root(root)) / names[format_name]
        if not path.is_file():
            raise FaultAttributionError("ARTIFACT_NOT_READY", "Requested artifact is not available yet.")
        return path
