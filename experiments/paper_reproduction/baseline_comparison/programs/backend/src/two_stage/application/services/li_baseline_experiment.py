"""Supplemental baseline jobs over immutable, successful published Runs."""

from __future__ import annotations

import csv
import inspect
import json
import math
import random
import re
import time
import uuid
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from two_stage.application.services import li_baseline as kernel
from two_stage.application.use_cases.decoupled_2_stage_experiment import (
    M6_DECISION_POLICY_ID,
    M6_DECISION_POLICY_VERSION,
    RULE_SOURCE_HUMAN,
    Decoupled2StageExperimentUseCase,
)
from two_stage.settings import Settings


class LiBaselineError(ValueError):
    def __init__(
        self, code: str, message: str, status_code: int = 409, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code, self.message, self.status_code, self.details = (
            code,
            message,
            status_code,
            details or {},
        )


class _Cancelled(Exception):
    pass


LIMITATIONS = [
    "第一版只比較固定搬移需求下的路由與分流，候選集合為有限搜索。",
    "安全率是條件式經驗誤差取樣近似，假設節點獨立，不提供正式機率安全保證。",
    "資料切分只隔離 baseline 校準與評估，不保證原感知模型未曾使用評估影像。",
    "沿用來源 Run 的人工拓樸與場景；新的共同觀測來自獨立評估誤差池，歷史 R_deploy 不直接沿用。",
    "主要指標是完成共同需求、有效輸出且 M7 Pass 的比例，並非原 M8 僅 valid 的指標。",
    "方法差異不能單獨證明 Two-Stage 框架的部署安全優勢。",
]


class LiBaselineService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.planner = Decoupled2StageExperimentUseCase(settings)
        self.storage_root = self.planner.storage_root

    @staticmethod
    def _read(path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8-sig"))

    @staticmethod
    def _write(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False), encoding="utf-8"
        )
        tmp.replace(path)

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat().replace("+00:00", "Z")

    def _root(self, run_id: str, job_id: str | None = None) -> Path:
        for identifier in (run_id, job_id):
            if identifier is not None and (
                not re.fullmatch(r"[A-Za-z0-9_.-]+", identifier) or identifier in {".", ".."}
            ):
                raise LiBaselineError("INVALID_IDENTIFIER", "Run／job 識別碼無效。", 400)
        root = self.storage_root / run_id
        return root if job_id is None else root / "li_baseline" / job_id

    def _require_source(self, run_id: str) -> tuple[Path, dict[str, Any]]:
        root = self._root(run_id)
        summary_path = root / "M9" / "run_summary.json"
        if not summary_path.is_file():
            raise LiBaselineError("RUN_NOT_FOUND", "找不到已完成的來源 Run。", 404)
        summary = self._read(summary_path)
        if summary.get("status") != "SUCCEEDED":
            raise LiBaselineError("SOURCE_RUN_NOT_SUCCEEDED", "Baseline 只接受完整成功的 Run。")
        required = [
            root / p
            for p in (
                "M0/experiment_manifest.json",
                "M1/perception_results.parquet",
                "M4/scenario_gt.jsonl",
                "M5/observation_trials.parquet",
            )
        ]
        if any(not p.is_file() for p in required):
            raise LiBaselineError("SOURCE_ARTIFACT_INCOMPLETE", "來源缺少 M0／M1／M4／M5 資料。")
        manifest = self._read(required[0])
        config = {**manifest, **summary.get("config", {})}
        if (
            config.get("decision_policy_id") != M6_DECISION_POLICY_ID
            or config.get("decision_policy_version") != M6_DECISION_POLICY_VERSION
        ):
            raise LiBaselineError(
                "UNSUPPORTED_M6_POLICY", "來源 Run 的 M6 policy 與目前可重播版本不同。"
            )
        threshold = float(config.get("risk_threshold", 0.82))
        if not 0 < threshold <= 1:
            raise LiBaselineError("SOURCE_DATA_INVALID", "來源風險門檻無效。")
        return root, config

    def capability(self, run_id: str) -> dict[str, Any]:
        try:
            root, _ = self._require_source(run_id)
            rows = pq.read_table(root / "M5/observation_trials.parquet").to_pylist()
            rows = [r for r in rows if r.get("trial_type") == "deployment"]
            topologies = sorted({str(r["topology_id"]) for r in rows})
            for t in topologies:
                self._topology_path(root, t)
            return {
                "available": bool(rows),
                "version": kernel.VERSION,
                "run_id": run_id,
                "topology_ids": topologies,
                "model_ids": sorted({str(r["model_id"]) for r in rows}),
                "regimes": sorted({str(r["ground_truth_regime"]) for r in rows}),
                "defaults": kernel.DEFAULTS,
                "methods": list(kernel.METHODS),
                "limitations": LIMITATIONS,
            }
        except LiBaselineError as exc:
            return {
                "available": False,
                "code": exc.code,
                "message": exc.message,
                "version": kernel.VERSION,
                "defaults": kernel.DEFAULTS,
            }

    @staticmethod
    def _topology_path(root: Path, topology_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", topology_id):
            raise LiBaselineError("SOURCE_DATA_INVALID", "拓樸識別碼無效。")
        for p in (
            root / "M3" / RULE_SOURCE_HUMAN / topology_id / "topology_spec.json",
            root / "M3" / topology_id / "topology_spec.json",
        ):
            if p.is_file():
                return p
        raise LiBaselineError("SOURCE_ARTIFACT_INCOMPLETE", f"缺少人工拓樸：{topology_id}")

    @staticmethod
    def _parameters(request: dict[str, Any]) -> dict[str, Any]:
        params = {k: request.get(k, v) for k, v in kernel.DEFAULTS.items()}
        for key, maximum in (("candidate_limit", 64), ("sample_count", 10000), ("seed", 2**32 - 1)):
            v = params[key]
            minimum = 0 if key == "seed" else 1
            if isinstance(v, bool) or not isinstance(v, int) or not minimum <= v <= maximum:
                raise LiBaselineError("INVALID_PARAMETERS", f"{key} 超出允許範圍。", 400)
        tau = params["safety_threshold"]
        if (
            isinstance(tau, bool)
            or not isinstance(tau, (int, float))
            or not math.isfinite(tau)
            or not 0 < tau <= 1
        ):
            raise LiBaselineError("INVALID_PARAMETERS", "安全門檻必須大於0且不超過1。", 400)
        return params

    def _prepare(self, run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        root, config = self._require_source(run_id)
        params = self._parameters(request)
        all_m5 = pq.read_table(root / "M5/observation_trials.parquet").to_pylist()
        all_m5 = [
            r
            for r in all_m5
            if r.get("trial_type") == "deployment"
            and r.get("rule_source_id", RULE_SOURCE_HUMAN) == RULE_SOURCE_HUMAN
        ]
        selections: dict[str, list[str]] = {}
        for field, key in (
            ("topology_ids", "topology_id"),
            ("model_ids", "model_id"),
            ("regimes", "ground_truth_regime"),
        ):
            available = sorted({str(r[key]) for r in all_m5})
            chosen = request.get(field)
            if chosen is None:
                chosen = available
            if not chosen or any(x not in available for x in chosen):
                raise LiBaselineError("INVALID_SELECTION", f"{field} 含無效或空白選項。", 400)
            selections[field] = sorted(set(chosen))
        m5 = [
            r
            for r in all_m5
            if r["topology_id"] in selections["topology_ids"]
            and r["model_id"] in selections["model_ids"]
            and r["ground_truth_regime"] in selections["regimes"]
        ]
        limit = request.get("max_trials_per_condition")
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500
        ):
            raise LiBaselineError("INVALID_PARAMETERS", "試跑數上限必須為1至500。", 400)
        m5.sort(
            key=lambda r: (
                r["topology_id"],
                r["model_id"],
                r["ground_truth_regime"],
                str(r.get("pair_key", r.get("pair_id", r["trial_id"]))),
            )
        )
        counters: Counter[Any] = Counter()
        selected = []
        for row in m5:
            key = (row["topology_id"], row["model_id"], row["ground_truth_regime"])
            if limit is None or counters[key] < limit:
                selected.append(row)
                counters[key] += 1
        if not selected:
            raise LiBaselineError("EMPTY_SELECTION", "選取範圍沒有部署 trial。")
        perception = pq.read_table(root / "M1/perception_results.parquet").to_pylist()
        try:
            split, calibration, evaluation = kernel.partition_residuals(perception, params["seed"])
        except (ValueError, KeyError) as exc:
            raise LiBaselineError("PERCEPTION_DATA_INVALID", str(exc)) from exc
        scenarios = [
            json.loads(line)
            for line in (root / "M4/scenario_gt.jsonl").read_text(encoding="utf-8-sig").splitlines()
            if line.strip()
        ]
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        by_id = {}
        for scenario in scenarios:
            if scenario.get("rule_source_id", RULE_SOURCE_HUMAN) != RULE_SOURCE_HUMAN:
                continue
            groups[(str(scenario["topology_id"]), str(scenario["ground_truth_regime"]))].append(
                scenario
            )
            by_id[str(scenario["scenario_id"])] = scenario
        schedule = []
        used_scenarios = {}
        for i, row in enumerate(selected):
            model, topology, regime = (
                str(row["model_id"]),
                str(row["topology_id"]),
                str(row["ground_truth_regime"]),
            )
            if not evaluation.get(f"{model}|{regime}") or model not in calibration:
                raise LiBaselineError(
                    "RESIDUAL_POOL_EMPTY", f"校準或評估誤差不足：{model}/{regime}"
                )
            pair = str(row.get("pair_key", row.get("pair_id", row["trial_id"])))
            if row.get("scenario_id"):
                scenario = by_id.get(str(row["scenario_id"]))
            else:
                match = re.search(r"::(\d+)(?:::deployment)?$", pair)
                values = groups.get((topology, regime), [])
                if not match or not values:
                    raise LiBaselineError("SOURCE_SCHEDULE_INVALID", f"無法對應場景：{pair}")
                scenario = values[int(match.group(1)) % len(values)]
            if (
                scenario is None
                or str(scenario["topology_id"]) != topology
                or str(scenario["ground_truth_regime"]) != regime
            ):
                raise LiBaselineError("SOURCE_SCHEDULE_INVALID", f"場景配對錯誤：{pair}")
            if (
                row.get("scenario_checksum")
                and row["scenario_checksum"] != scenario["scenario_checksum"]
            ):
                raise LiBaselineError("SOURCE_LINEAGE_MISMATCH", "M4／M5 場景 checksum 不一致。")
            used_scenarios[scenario["scenario_id"]] = scenario
            schedule.append(
                {
                    "index": i,
                    "source_pair_id": pair,
                    "source_trial_id": row["trial_id"],
                    "topology_id": topology,
                    "model_id": model,
                    "regime": regime,
                    "scenario_id": scenario["scenario_id"],
                    "scenario_checksum": scenario["scenario_checksum"],
                }
            )
        topology_files = {t: self._topology_path(root, t) for t in selections["topology_ids"]}
        files = [
            root / f
            for f in (
                "M0/experiment_manifest.json",
                "M9/run_summary.json",
                "M1/perception_results.parquet",
                "M4/scenario_gt.jsonl",
                "M5/observation_trials.parquet",
            )
        ] + list(topology_files.values())
        source_checksums = {
            str(p.relative_to(root)).replace("\\", "/"): self.planner._sha256(p) for p in files
        }
        registry_path = self.planner.perception_root / "A2_perception_model_registry.csv"
        disclosure: dict[str, Any] = {
            "available": registry_path.is_file(),
            "source": "current A2 registry disclosure",
            "models": [],
        }
        if registry_path.is_file():
            with registry_path.open(encoding="utf-8-sig", newline="") as handle:
                disclosure["models"] = [
                    {
                        k: r.get(k)
                        for k in (
                            "perception_model_id",
                            "model_selection_split",
                            "checkpoint_or_weight_id",
                        )
                    }
                    for r in csv.DictReader(handle)
                    if r["perception_model_id"] in selections["model_ids"]
                ]
            disclosure["checksum"] = self.planner._sha256(registry_path)
        return {
            "parameters": params,
            "selection": {**selections, "max_trials_per_condition": limit},
            "risk_threshold": float(config.get("risk_threshold", 0.82)),
            "schedule": schedule,
            "scenarios": used_scenarios,
            "topologies": {t: self._read(p) for t, p in topology_files.items()},
            "split": split,
            "calibration": calibration,
            "evaluation": evaluation,
            "source_checksums": source_checksums,
            "model_selection_disclosure": disclosure,
            "model_names": {
                str(r["model_id"]): r.get("model_name", r["model_id"]) for r in perception
            },
            "code_checksum": self._code_checksum(),
        }

    @staticmethod
    def _code_checksum() -> str:
        return kernel.checksum(
            [
                Path(inspect.getfile(kernel)).read_text(encoding="utf-8"),
                Path(inspect.getfile(Decoupled2StageExperimentUseCase)).read_text(encoding="utf-8"),
                Path(__file__).read_text(encoding="utf-8"),
            ]
        )

    def preflight(self, run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        inputs = self._prepare(run_id, request)
        return {
            "status": "PASSED",
            "version": kernel.VERSION,
            "parameters": inputs["parameters"],
            "selection": inputs["selection"],
            "trial_count": len(inputs["schedule"]),
            "maximum_candidate_sample_evaluations": len(inputs["schedule"])
            * inputs["parameters"]["candidate_limit"]
            * inputs["parameters"]["sample_count"],
            "split_checksum": inputs["split"]["checksum"],
            "model_counts": inputs["split"]["model_counts"],
            "model_selection_disclosure": inputs["model_selection_disclosure"],
            "source_checksums": inputs["source_checksums"],
            "limitations": LIMITATIONS,
        }

    def create_job(self, run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        inputs = self._prepare(run_id, request)
        job_id = f"li-{uuid.uuid4().hex[:16]}"
        root = self._root(run_id, job_id)
        root.mkdir(parents=True, exist_ok=False)
        self._write(root / "inputs.json", inputs)
        self._write(root / "split_manifest.json", inputs["split"])
        self._write(root / "calibration_snapshot.json", inputs["calibration"])
        self._write(root / "evaluation_snapshot.json", inputs["evaluation"])
        contract = {
            "version": kernel.VERSION,
            "parameters": inputs["parameters"],
            "selection": inputs["selection"],
            "source_checksums": inputs["source_checksums"],
            "inputs_checksum": kernel.checksum(inputs),
            "split_checksum": inputs["split"]["checksum"],
            "code_checksum": inputs["code_checksum"],
            "candidate_rule": (
                "fixed-demand, source-priority beam; single, 25/50/75 pair, "
                "rotated/reversed greedy; original retained"
            ),
            "ranking": (
                "population-weighted cost, source/target priority allocation vector, "
                "canonical plan checksum"
            ),
            "sampling": (
                "calibration predicted-count quantile bins; min20 fallback model pool; "
                "independent nodes; no capacity/total clipping"
            ),
            "no_safe_candidate": "abstain; primary success=0; raw M7=null",
            "methods": list(kernel.METHODS),
            "limitations": LIMITATIONS,
        }
        self._write(root / "contract.json", contract)
        job = {
            "run_id": run_id,
            "job_id": job_id,
            "version": kernel.VERSION,
            "status": "QUEUED",
            "created_at": self._now(),
            "updated_at": self._now(),
            "completed_trials": 0,
            "total_trials": len(inputs["schedule"]),
            "parameters": inputs["parameters"],
            "selection": inputs["selection"],
            "contract_checksum": kernel.checksum(contract),
            "message": "Baseline 實驗已排入背景執行。",
        }
        self._write(root / "job.json", job)
        return job

    def get_job(self, run_id: str, job_id: str) -> dict[str, Any]:
        p = self._root(run_id, job_id) / "job.json"
        if not p.is_file():
            raise LiBaselineError("JOB_NOT_FOUND", "找不到 baseline job。", 404)
        return self._read(p)

    def list_jobs(self, run_id: str) -> list[dict[str, Any]]:
        self._require_source(run_id)
        root = self._root(run_id) / "li_baseline"
        return sorted(
            [self._read(p) for p in root.glob("*/job.json")],
            key=lambda j: j["created_at"],
            reverse=True,
        )

    def _update_job(self, run_id: str, job_id: str, **updates: Any) -> dict[str, Any]:
        job = {**self.get_job(run_id, job_id), **updates, "updated_at": self._now()}
        self._write(self._root(run_id, job_id) / "job.json", job)
        return job

    def _assert_frozen(self, run_id: str, job_id: str) -> dict[str, Any]:
        root = self._root(run_id, job_id)
        job = self.get_job(run_id, job_id)
        contract = self._read(root / "contract.json")
        inputs = self._read(root / "inputs.json")
        if (
            kernel.checksum(contract) != job["contract_checksum"]
            or kernel.checksum(inputs) != contract["inputs_checksum"]
            or job.get("parameters") != contract["parameters"]
            or job.get("selection") != contract["selection"]
        ):
            raise LiBaselineError("FROZEN_INPUT_CHANGED", "凍結契約或輸入已變更，請建立新的 job。")
        for name, key in (
            ("split_manifest.json", "split"),
            ("calibration_snapshot.json", "calibration"),
            ("evaluation_snapshot.json", "evaluation"),
        ):
            if kernel.checksum(self._read(root / name)) != kernel.checksum(inputs[key]):
                raise LiBaselineError("FROZEN_INPUT_CHANGED", f"凍結快照已變更：{name}")
        if self._code_checksum() != contract["code_checksum"]:
            raise LiBaselineError(
                "CODE_VERSION_CHANGED", "演算法版本已變更，不能混用舊 checkpoint，請建立新 job。"
            )
        source = self._root(run_id)
        for name, digest in contract["source_checksums"].items():
            p = source / name
            if not p.is_file() or self.planner._sha256(p) != digest:
                raise LiBaselineError("SOURCE_CHANGED", f"來源資料已變更：{name}")
        return inputs

    def _trial(
        self, inputs: dict[str, Any], case: dict[str, Any], cancel: Callable[[], None]
    ) -> dict[str, Any]:
        started = time.perf_counter()
        p = inputs["parameters"]
        scenario = inputs["scenarios"][case["scenario_id"]]
        topology = inputs["topologies"][case["topology_id"]]
        truth = {str(k): int(v) for k, v in scenario["scenario_gt_population"].items()}
        truth = dict(sorted(truth.items(), key=lambda item: self.planner._natural_key(item[0])))
        observation_seed = self.planner._seed_value(
            p["seed"], kernel.VERSION, "evaluation_observation", case["source_pair_id"]
        )
        sampling_seed = self.planner._seed_value(
            p["seed"], kernel.VERSION, "calibration_population", case["source_pair_id"]
        )
        observation, evaluated_residuals = self.planner._build_observation(
            truth,
            inputs["evaluation"][f"{case['model_id']}|{case['regime']}"],
            random.Random(observation_seed),
        )
        # Only the following public values cross into the decision kernels.
        candidates, original, generation = kernel.candidate_plans(
            self.planner,
            topology,
            observation,
            inputs["risk_threshold"],
            p["candidate_limit"],
            cancel,
        )
        samples, sampling = kernel.sample_populations(
            observation, inputs["calibration"][case["model_id"]], p["sample_count"], sampling_seed
        )
        counts = kernel.candidate_pass_counts(self.planner, topology, samples, candidates, cancel)
        nominal, safe = kernel.select_candidates(
            candidates, counts, p["sample_count"], p["safety_threshold"]
        )
        for candidate, count in zip(candidates, counts, strict=True):
            candidate.update(safe_sample_count=count, estimated_p_safe=count / p["sample_count"])
        methods = {}
        for method, selected in (
            ("original_m6", {"actions": original}),
            ("shared_nominal", nominal),
            ("li_inspired", safe),
        ):
            cancel()
            if selected is None:
                methods[method] = {
                    "output_status": "no_complete_candidate"
                    if not candidates
                    else "no_safe_candidate",
                    "has_output": False,
                    "actions": None,
                    "candidate_id": None,
                    "raw_m7_valid": None,
                    "validation": None,
                    "demand": kernel.demand_assessment(generation["requested"], []),
                    "effective_success": False,
                    "weighted_cost": None,
                }
            else:
                actions = selected["actions"]
                demand = kernel.demand_assessment(generation["requested"], actions)
                validation = self.planner._validate_actions(topology, truth, actions)
                methods[method] = {
                    "output_status": "unfulfilled_demand"
                    if not demand["complete"]
                    else ("no_action_required" if not actions else "selected"),
                    "has_output": True,
                    "actions": actions,
                    "candidate_id": selected.get("candidate_id"),
                    "raw_m7_valid": bool(validation["valid"]),
                    "validation": validation,
                    "demand": demand,
                    "effective_success": bool(demand["complete"] and validation["valid"]),
                    "weighted_cost": kernel.weighted_cost(self.planner, topology, actions),
                }
        return {
            **case,
            "observation_seed": observation_seed,
            "observation_population": observation,
            "observation_checksum": kernel.checksum(observation),
            "evaluation_residuals": evaluated_residuals,
            "generation": generation,
            "sampling": sampling,
            "candidates": candidates,
            "candidate_count": len(candidates),
            "safe_candidate_count": sum(
                n >= math.ceil(p["safety_threshold"] * p["sample_count"] - 1e-12) for n in counts
            ),
            "methods": methods,
            "elapsed_seconds": time.perf_counter() - started,
        }

    def run_job(self, run_id: str, job_id: str, cancel_check: Callable[[], bool]) -> None:
        inputs = self._assert_frozen(run_id, job_id)
        root = self._root(run_id, job_id)
        self._update_job(
            run_id, job_id, status="RUNNING", message="產生獨立評估觀測與共同候選，計算三種方法。"
        )

        def cancel() -> None:
            if cancel_check():
                raise _Cancelled()

        try:
            for case in inputs["schedule"]:
                cancel()
                path = root / "checkpoints" / f"{case['index']:06d}.json"
                if path.is_file():
                    saved = self._read(path)
                    if (
                        saved.get("case_checksum")
                        != kernel.checksum({k: v for k, v in saved.items() if k != "case_checksum"})
                        or saved.get("source_trial_id") != case["source_trial_id"]
                    ):
                        raise LiBaselineError(
                            "CHECKPOINT_INVALID", "Checkpoint 損毀或 trial 身分不符。"
                        )
                else:
                    saved = self._trial(inputs, case, cancel)
                    saved["case_checksum"] = kernel.checksum(saved)
                    self._write(path, saved)
                self._update_job(run_id, job_id, completed_trials=case["index"] + 1)
            cancel()
            self._update_job(
                run_id,
                job_id,
                status="FINALIZING",
                message="整理配對結果、分組信賴區間與下載報告。",
            )
            summary = self._finalize(root, inputs, cancel)
            self._write(root / "summary.json", summary)
            self._write_report(root, summary)
            with zipfile.ZipFile(
                root / "li-baseline-bundle.zip", "w", zipfile.ZIP_DEFLATED
            ) as bundle:
                for p in sorted(root.rglob("*")):
                    cancel()
                    if (
                        p.is_file()
                        and p.suffix != ".zip"
                        and not p.name.startswith(".")
                        and p.name != "job.json"
                    ):
                        bundle.write(p, p.relative_to(root))
            cancel()
            self._update_job(
                run_id, job_id, status="SUCCEEDED", message="Baseline 額外實驗已完成。"
            )
        except _Cancelled:
            self._update_job(
                run_id,
                job_id,
                status="CANCELLED",
                message="已取消；完整 trial checkpoint 保留，可續跑。",
            )

    def _checkpoint_rows(self, root: Path, inputs: dict[str, Any]):
        for case in inputs["schedule"]:
            record = self._read(root / "checkpoints" / f"{case['index']:06d}.json")
            if record.get("case_checksum") != kernel.checksum(
                {k: v for k, v in record.items() if k != "case_checksum"}
            ):
                raise LiBaselineError("CHECKPOINT_INVALID", "Checkpoint checksum 不一致。")
            yield record

    def _finalize(
        self, root: Path, inputs: dict[str, Any], cancel: Callable[[], None]
    ) -> dict[str, Any]:
        scores = []
        columns = [
            "source_trial_id",
            "source_pair_id",
            "topology_id",
            "model_id",
            "regime",
            "scenario_id",
            "method",
            "output_status",
            "has_output",
            "raw_m7_valid",
            "demand_complete",
            "effective_success",
            "requested_count",
            "fulfilled_count",
            "weighted_cost",
            "candidate_count",
            "safe_candidate_count",
            "observation_seed",
            "population_seed",
        ]
        with (root / "cases.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            for row in self._checkpoint_rows(root, inputs):
                cancel()
                scores.append(
                    {
                        k: row[k]
                        for k in ("topology_id", "model_id", "regime", "scenario_id", "methods")
                    }
                )
                # Keep compact scores only during statistics, not candidate evidence.
                scores[-1]["methods"] = {
                    m: {
                        k: r[k]
                        for k in (
                            "has_output",
                            "raw_m7_valid",
                            "output_status",
                            "effective_success",
                            "demand",
                            "weighted_cost",
                        )
                    }
                    | {
                        "violation_flags": {
                            flag: value
                            for flag, value in (r["validation"] or {}).items()
                            if flag.endswith("violation") and isinstance(value, bool)
                        }
                    }
                    for m, r in row["methods"].items()
                }
                for method, result in row["methods"].items():
                    writer.writerow(
                        {
                            **{k: row[k] for k in columns if k in row},
                            "method": method,
                            "output_status": result["output_status"],
                            "has_output": result["has_output"],
                            "raw_m7_valid": result["raw_m7_valid"],
                            "demand_complete": result["demand"]["complete"],
                            "effective_success": result["effective_success"],
                            "requested_count": result["demand"]["requested_count"],
                            "fulfilled_count": result["demand"]["fulfilled_count"],
                            "weighted_cost": result["weighted_cost"],
                            "population_seed": row["sampling"]["seed"],
                        }
                    )
        strata: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in scores:
            strata[(row["topology_id"], row["model_id"], row["regime"])].append(row)
        summary = {
            "version": kernel.VERSION,
            "trial_count": len(scores),
            "parameters": inputs["parameters"],
            "selection": inputs["selection"],
            "split_checksum": inputs["split"]["checksum"],
            "model_counts": inputs["split"]["model_counts"],
            "source_checksums": inputs["source_checksums"],
            "model_selection_disclosure": inputs["model_selection_disclosure"],
            "limitations": LIMITATIONS,
            "metric_definition": (
                "effective_success = has_output AND demand_complete AND raw_m7_valid; "
                "denominator = all planned trials"
            ),
            "bootstrap": {
                "iterations": 2000,
                "seed": inputs["parameters"]["seed"],
                "resampling_unit": "topology_id + scenario_id",
                "percentiles": [0.025, 0.975],
            },
            "overall": self._statistics(scores, inputs["parameters"]["seed"], cancel),
            "strata": [],
        }
        for key, rows in sorted(strata.items()):
            cancel()
            summary["strata"].append(
                {
                    "topology_id": key[0],
                    "model_id": key[1],
                    "regime": key[2],
                    **self._statistics(rows, inputs["parameters"]["seed"], cancel),
                }
            )
        return summary

    @staticmethod
    def _statistics(
        rows: list[dict[str, Any]], seed: int, cancel: Callable[[], None] = lambda: None
    ) -> dict[str, Any]:
        n = len(rows)
        methods = {}
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            groups[(row["topology_id"], row["scenario_id"])].append(row)
        for m in kernel.METHODS:
            results = [r["methods"][m] for r in rows]
            output = sum(r["has_output"] for r in results)
            successes = sum(r["effective_success"] for r in results)
            costs = [r["weighted_cost"] for r in results if r["weighted_cost"] is not None]
            methods[m] = {
                "numerator": successes,
                "denominator": n,
                "effective_plan_rate": successes / n,
                "output_count": output,
                "output_rate": output / n,
                "no_safe_candidate_count": sum(
                    r["output_status"] == "no_safe_candidate" for r in results
                ),
                "no_safe_candidate_rate": sum(
                    r["output_status"] == "no_safe_candidate" for r in results
                )
                / n,
                "status_counts": dict(Counter(r["output_status"] for r in results)),
                "raw_m7_pass_count": sum(r["raw_m7_valid"] is True for r in results),
                "raw_m7_evaluated_count": output,
                "raw_m7_pass_rate_of_outputs": (
                    sum(r["raw_m7_valid"] is True for r in results) / output if output else None
                ),
                "violation_counts": {
                    flag: sum(r.get("violation_flags", {}).get(flag, False) for r in results)
                    for flag in sorted(
                        {flag for r in results for flag in r.get("violation_flags", {})}
                    )
                },
                "demand_complete_count": sum(
                    r["has_output"] and r["demand"]["complete"] for r in results
                ),
                "mean_demand_completion": sum(
                    r["demand"]["completion_ratio"] if r["has_output"] else 0 for r in results
                )
                / n,
                "mean_weighted_cost_of_outputs": sum(costs) / len(costs) if costs else None,
            }
        pairs = []
        pair_keys = list(itertools_pairs())
        for a, b in pair_keys:
            counts: Counter[str] = Counter()
            for r in rows:
                x, y = r["methods"][a]["effective_success"], r["methods"][b]["effective_success"]
                counts[
                    "both_pass"
                    if x and y
                    else "a_only_pass"
                    if x
                    else "b_only_pass"
                    if y
                    else "both_fail"
                ] += 1
            pairs.append(
                {
                    "a": a,
                    "b": b,
                    "denominator": n,
                    **{
                        k: counts[k]
                        for k in ("both_pass", "a_only_pass", "b_only_pass", "both_fail")
                    },
                    "difference_b_minus_a": methods[b]["effective_plan_rate"]
                    - methods[a]["effective_plan_rate"],
                }
            )
        if len(groups) < 2:
            for r in list(methods.values()) + pairs:
                r["confidence_interval"] = {
                    "status": "insufficient_scenario_groups",
                    "lower": None,
                    "upper": None,
                }
        else:
            clustered = [
                (
                    len(group),
                    [
                        sum(r["methods"][m]["effective_success"] for r in group)
                        for m in kernel.METHODS
                    ],
                )
                for _, group in sorted(groups.items())
            ]
            rng = random.Random(seed)
            bootstrap: list[list[float]] = [[] for _ in kernel.METHODS]
            differences: list[list[float]] = [[] for _ in pair_keys]
            for i in range(2000):
                if i % 100 == 0:
                    cancel()
                chosen = [clustered[rng.randrange(len(clustered))] for _ in clustered]
                total = sum(g[0] for g in chosen)
                rates = [sum(g[1][j] for g in chosen) / total for j in range(len(kernel.METHODS))]
                for j, value in enumerate(rates):
                    bootstrap[j].append(value)
                for j, (a, b) in enumerate(pair_keys):
                    differences[j].append(
                        rates[kernel.METHODS.index(b)] - rates[kernel.METHODS.index(a)]
                    )
            for target, values in zip(
                list(methods.values()) + pairs, bootstrap + differences, strict=True
            ):
                values.sort()
                target["confidence_interval"] = {
                    "status": "available",
                    "lower": values[math.floor(0.025 * (len(values) - 1))],
                    "upper": values[math.floor(0.975 * (len(values) - 1))],
                }
        return {
            "trial_count": n,
            "scenario_group_count": len(groups),
            "methods": methods,
            "paired_outcomes": pairs,
        }

    @staticmethod
    def _write_report(root: Path, summary: dict[str, Any]) -> None:
        lines = [
            "# Li-inspired 額外實驗",
            "",
            f"Protocol: {summary['version']}",
            f"配對 trials：{summary['trial_count']}",
            "",
            "主要指標：完成共同搬移需求、有效輸出且真值 M7 Pass／全部預定 trials。",
            "",
            "| 方法 | 成功／全部 | 有效方案通過率 | 95% 場景分組區間 | 輸出率 | 無安全候選 |",
            "|---|---:|---:|---|---:|---:|",
        ]
        for m, r in summary["overall"]["methods"].items():
            ci = r["confidence_interval"]
            interval = (
                f"{ci['lower']:.2%}–{ci['upper']:.2%}"
                if ci["status"] == "available"
                else "場景群組不足"
            )
            lines.append(
                f"| {m} | {r['numerator']}/{r['denominator']} "
                f"| {r['effective_plan_rate']:.2%} | {interval} "
                f"| {r['output_rate']:.2%} | {r['no_safe_candidate_count']} |"
            )
        lines.extend(
            [
                "",
                "## 配對成敗",
                "",
                "| A | B | Both Pass | A-only | B-only | Both Fail | B−A |",
                "|---|---|---:|---:|---:|---:|---:|",
            ]
        )
        for r in summary["overall"]["paired_outcomes"]:
            lines.append(
                f"| {r['a']} | {r['b']} | {r['both_pass']} | {r['a_only_pass']} "
                f"| {r['b_only_pass']} | {r['both_fail']} "
                f"| {r['difference_b_minus_a']:.2%} |"
            )
        lines.extend(
            [
                "",
                "## 固定設定",
                "",
                "```json",
                json.dumps(summary["parameters"], ensure_ascii=False, indent=2),
                "```",
                "",
                "## 資料切分與原模型選擇紀錄",
                "",
                "```json",
                json.dumps(
                    {
                        "counts": summary["model_counts"],
                        "disclosure": summary["model_selection_disclosure"],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                "```",
                "",
                "## 適用範圍",
                "",
            ]
        )
        lines.extend(f"- {s}" for s in summary["limitations"])
        (root / "report.md").write_text("\n".join(lines), encoding="utf-8")

    def get_summary(self, run_id: str, job_id: str) -> dict[str, Any]:
        if self.get_job(run_id, job_id)["status"] != "SUCCEEDED":
            raise LiBaselineError("RESULT_NOT_READY", "完整實驗尚未完成，不能發布正式統計。")
        return self._read(self._root(run_id, job_id) / "summary.json")

    def get_cases(
        self, run_id: str, job_id: str, offset: int = 0, limit: int = 20
    ) -> dict[str, Any]:
        job = self.get_job(run_id, job_id)
        if offset < 0 or not 1 <= limit <= 100:
            raise LiBaselineError("INVALID_PAGINATION", "分頁參數無效。", 400)
        root = self._root(run_id, job_id)
        inputs = self._read(root / "inputs.json")
        rows = []
        for case in inputs["schedule"][offset : offset + limit]:
            p = root / "checkpoints" / f"{case['index']:06d}.json"
            if p.is_file():
                rows.append(self._read(p))
        return {"offset": offset, "limit": limit, "total": job["total_trials"], "rows": rows}

    def download_path(self, run_id: str, job_id: str, format: str) -> Path:
        self.get_summary(run_id, job_id)
        names = {
            "json": "summary.json",
            "csv": "cases.csv",
            "md": "report.md",
            "zip": "li-baseline-bundle.zip",
        }
        if format not in names:
            raise LiBaselineError("INVALID_FORMAT", "不支援的下載格式。", 400)
        return self._root(run_id, job_id) / names[format]


def itertools_pairs():
    for i, method in enumerate(kernel.METHODS):
        for other in kernel.METHODS[i + 1 :]:
            yield method, other
