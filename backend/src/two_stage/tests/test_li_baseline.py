from __future__ import annotations

import asyncio
import inspect
import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq

from two_stage.application.services import li_baseline as kernel
from two_stage.application.services.li_baseline_experiment import LiBaselineError, LiBaselineService
from two_stage.application.use_cases.decoupled_2_stage_experiment import (
    Decoupled2StageExperimentUseCase,
)
from two_stage.settings import Settings


def topology() -> dict:
    return {
        "capacity_by_node": {"A": 1000, "B": 1000, "C": 1000, "E": 0},
        "adjacency": {"A": ["B", "C", "E"], "B": ["A", "C"], "C": ["A", "B"], "E": []},
        "source_nodes": ["A", "B", "C"],
        "external_exits": ["E"],
        "edges": [
            {"source_id": s, "target_id": t, "edge_cost": i + 1, "traversal_cost": 0}
            for s, ts in {"A": ["B", "C", "E"], "B": ["A", "C"], "C": ["A", "B"]}.items()
            for i, t in enumerate(ts)
        ],
        "rules": {"allowed_node_types_as_destination": ["zone", "exit"]},
    }


def perception_rows() -> list[dict]:
    return [
        {
            "sample_id": f"{regime}-{i}",
            "dataset_id": "d",
            "split": "test",
            "model_id": model,
            "model_name": model,
            "ground_truth_regime": regime,
            "ground_truth_count": 100.0 + i,
            "predicted_count": 100.0 + i + (i % 3 - 1) * 20,
            "error": float((i % 3 - 1) * 20),
        }
        for model in ("m1", "m2")
        for regime in ("LOW", "MEDIUM", "HIGH")
        for i in range(10)
    ]


class BaselineKernelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.planner = Decoupled2StageExperimentUseCase.__new__(Decoupled2StageExperimentUseCase)

    def test_scene_split_is_grouped_and_independent_of_row_order(self) -> None:
        rows = perception_rows()
        split, calibration, evaluation = kernel.partition_residuals(rows, 114)
        shuffled = list(rows)
        random.Random(99).shuffle(shuffled)
        self.assertEqual(
            (split, calibration, evaluation), kernel.partition_residuals(shuffled, 114)
        )
        partition = {r["sample_id"]: r["partition"] for r in split["assignments"]}
        self.assertEqual(len(partition), 30)
        self.assertEqual(sum(p == "calibration" for p in partition.values()), 24)
        self.assertEqual(sum(p == "evaluation" for p in partition.values()), 6)
        for model in ("m1", "m2"):
            self.assertEqual(split["model_counts"][model]["evaluation"], 6)

    def test_split_rejects_conflicting_labels_and_error_sign(self) -> None:
        rows = perception_rows()
        rows[-1] = {**rows[-1], "error": 123.0}
        with self.assertRaises(ValueError):
            kernel.partition_residuals(rows, 114)
        rows = perception_rows()
        rows[-1] = {**rows[-1], "ground_truth_regime": "LOW"}
        with self.assertRaises(ValueError):
            kernel.partition_residuals(rows, 114)

    def test_sampler_sign_fallback_and_no_capacity_or_total_clipping(self) -> None:
        cal = {
            "cuts": [100, 500],
            "bins": [[], [], [-120.0]],
            "all": [-120.0],
            "minimum_bin_size": 20,
        }
        samples, meta = kernel.sample_populations({"A": 580, "B": 980}, cal, 10, 114)
        self.assertTrue(all(s == {"A": 700, "B": 1100} for s in samples))
        self.assertTrue(meta["nodes"]["A"]["fallback_to_model_pool"])
        self.assertEqual(
            (samples, meta), kernel.sample_populations({"A": 580, "B": 980}, cal, 10, 114)
        )
        positive = {**cal, "all": [1000.0]}
        self.assertEqual(kernel.sample_populations({"A": 580}, positive, 1, 0)[0], [{"A": 0}])
        self.assertNotIn("truth", inspect.signature(kernel.sample_populations).parameters)
        self.assertNotIn("evaluation", inspect.signature(kernel.sample_populations).parameters)
        self.assertNotIn("truth", inspect.signature(kernel.candidate_plans).parameters)

    def test_candidates_coordinate_capacity_and_retain_original(self) -> None:
        top = topology()
        observed = {"A": 900, "B": 900, "C": 600}
        plans, original, meta = kernel.candidate_plans(self.planner, top, observed, 0.82, 64)
        self.assertTrue(plans)
        self.assertLessEqual(len(plans), 64)
        self.assertTrue(meta["original_eligible"])
        self.assertIn(kernel.canonical_actions(original), [r["actions"] for r in plans])
        self.assertEqual(
            (plans, original, meta), kernel.candidate_plans(self.planner, top, observed, 0.82, 64)
        )
        for candidate in plans:
            self.assertTrue(
                kernel.demand_assessment(meta["requested"], candidate["actions"])["complete"]
            )
            self.assertTrue(
                self.planner._validate_actions(top, observed, candidate["actions"])["valid"]
            )
        one, _, _ = kernel.candidate_plans(self.planner, top, observed, 0.82, 1)
        self.assertEqual(len(one), 1)
        self.assertEqual(one[0]["actions"], kernel.canonical_actions(original))

    def test_split_ratios_and_greedy_multi_destination_variants(self) -> None:
        top = topology()
        plans, _, _ = kernel.candidate_plans(
            self.planner, top, {"A": 900, "B": 0, "C": 0}, 0.82, 64
        )
        flows = [r["actions"] for r in plans]
        self.assertIn(
            [
                {"source_id": "A", "target_id": "B", "move_count": 100},
                {"source_id": "A", "target_id": "C", "move_count": 100},
            ],
            flows,
        )
        self.assertIn([{"source_id": "A", "target_id": "C", "move_count": 200}], flows)
        # One original source can require spillover to three small destinations.
        top["capacity_by_node"]["B"] = 60
        top["capacity_by_node"]["C"] = 60
        top["external_exits"] = []
        top["capacity_by_node"]["E"] = 80
        plans, _, _ = kernel.candidate_plans(
            self.planner, top, {"A": 900, "B": 0, "C": 0}, 0.82, 64
        )
        self.assertTrue(any(len(r["actions"]) == 3 for r in plans))

    def test_empty_plan_and_no_complete_candidate_are_distinct(self) -> None:
        top = topology()
        plans, original, _ = kernel.candidate_plans(
            self.planner, top, {"A": 0, "B": 0, "C": 0}, 0.82, 64
        )
        self.assertEqual(original, [])
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["actions"], [])
        top["adjacency"]["A"] = []
        plans, _, _ = kernel.candidate_plans(
            self.planner, top, {"A": 900, "B": 0, "C": 0}, 0.82, 64
        )
        self.assertEqual(plans, [])

    def test_exact_joint_batch_validation_matches_m7_random_cases(self) -> None:
        top = topology()
        rng = random.Random(441)
        samples = [{n: rng.randint(-20, 1200) for n in ("A", "B", "C", "E")} for _ in range(120)]
        candidates = [
            {
                "actions": [
                    {
                        "source_id": rng.choice(["A", "B", "C"]),
                        "target_id": rng.choice(["A", "B", "C", "E"]),
                        "move_count": rng.randint(1, 1500),
                    }
                    for _ in range(rng.randrange(5))
                ]
            }
            for _ in range(80)
        ]
        candidates.extend(
            [
                {"actions": [{"source_id": "invalid", "target_id": "B", "move_count": 3}]},
                {"actions": [{"source_id": "A", "target_id": "unknown", "move_count": 3}]},
                {"actions": [{"source_id": "A", "target_id": "B", "move_count": "bad"}]},
            ]
        )
        expected = [
            sum(self.planner._validate_actions(top, s, c["actions"])["valid"] for s in samples)
            for c in candidates
        ]
        self.assertEqual(
            expected, kernel.candidate_pass_counts(self.planner, top, samples, candidates)
        )

    def test_gate_uses_shared_ranking_not_maximum_probability(self) -> None:
        candidates = [{"candidate_id": str(i)} for i in range(3)]
        nominal, safe = kernel.select_candidates(candidates, [900, 970, 990], 1000, 0.95)
        self.assertEqual(nominal, candidates[0])
        self.assertEqual(safe, candidates[1])
        self.assertIsNone(kernel.select_candidates(candidates, [900, 949, 0], 1000, 0.95)[1])
        self.assertEqual(
            kernel.select_candidates(candidates, [950, 0, 0], 1000, 0.95)[1], candidates[0]
        )


class BaselineJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.settings = Settings(
            app_env="test",
            local_artifact_root=self.temporary.name,
            current_project_data_root=self.temporary.name,
            current_project_config_root=self.temporary.name,
            live_gai_provider_enabled=False,
        )
        self.service = LiBaselineService(self.settings)
        self.run_id = "source-test"
        self.root = self.service._root(self.run_id)
        self.service._write(
            self.root / "M0/experiment_manifest.json",
            {
                "decision_policy_id": "capacity_aware_multi_source_rule_based",
                "decision_policy_version": "1.0.0",
                "risk_threshold": 0.82,
            },
        )
        self.service._write(
            self.root / "M9/run_summary.json", {"status": "SUCCEEDED", "config": {}}
        )
        self.service._write(self.root / "M3/human_manual_v1/fcu/topology_spec.json", topology())
        (self.root / "M1").mkdir()
        pq.write_table(
            pa.Table.from_pylist(perception_rows()), self.root / "M1/perception_results.parquet"
        )
        (self.root / "M4").mkdir()
        scenarios = [
            {
                "scenario_id": f"{regime}-{i}",
                "topology_id": "fcu",
                "ground_truth_regime": regime,
                "scenario_checksum": f"sum-{regime}-{i}",
                "scenario_gt_population": {"A": 900 - i * 10, "B": i * 20, "C": 0},
            }
            for regime in ("LOW", "MEDIUM", "HIGH")
            for i in range(2)
        ]
        (self.root / "M4/scenario_gt.jsonl").write_text(
            "\n".join(json.dumps(s) for s in scenarios), encoding="utf-8"
        )
        (self.root / "M5").mkdir()
        schedule = [
            {
                "trial_id": f"T::{regime}::{i}",
                "pair_key": f"PAIR::fcu__m1::{regime}::{i:04d}",
                "trial_type": "deployment",
                "topology_id": "fcu",
                "model_id": "m1",
                "ground_truth_regime": regime,
            }
            for regime in ("LOW", "MEDIUM", "HIGH")
            for i in range(3)
        ]
        pq.write_table(pa.Table.from_pylist(schedule), self.root / "M5/observation_trials.parquet")
        self.request = {"regimes": ["MEDIUM"], "sample_count": 25, "candidate_limit": 8}

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_end_to_end_parent_is_immutable_and_original_is_replayed(self) -> None:
        originals = {str(p): p.read_bytes() for p in self.root.glob("M*/*") if p.is_file()}
        preflight = self.service.preflight(self.run_id, self.request)
        self.assertEqual(preflight["trial_count"], 3)
        job = self.service.create_job(self.run_id, self.request)
        self.service.run_job(self.run_id, job["job_id"], lambda: False)
        self.assertEqual(self.service.get_job(self.run_id, job["job_id"])["status"], "SUCCEEDED")
        summary = self.service.get_summary(self.run_id, job["job_id"])
        self.assertEqual(summary["trial_count"], 3)
        for metric in summary["overall"]["methods"].values():
            self.assertEqual(metric["denominator"], 3)
        cases = self.service.get_cases(self.run_id, job["job_id"])["rows"]
        inputs = self.service._read(self.service._root(self.run_id, job["job_id"]) / "inputs.json")
        for row in cases:
            expected = kernel.clean_actions(
                self.service.planner._decide_actions(
                    topology(), row["observation_population"], 0.82
                )
            )
            self.assertEqual(expected, row["methods"]["original_m6"]["actions"])
            truth = inputs["scenarios"][row["scenario_id"]]["scenario_gt_population"]
            expected_valid = self.service.planner._validate_actions(topology(), truth, expected)[
                "valid"
            ]
            self.assertEqual(expected_valid, row["methods"]["original_m6"]["raw_m7_valid"])
        for p, data in originals.items():
            self.assertEqual(data, Path(p).read_bytes())
        for format in ("json", "csv", "md", "zip"):
            self.assertTrue(
                self.service.download_path(self.run_id, job["job_id"], format).is_file()
            )

    def test_abstention_has_null_m7_and_stays_in_denominator(self) -> None:
        job = self.service.create_job(self.run_id, self.request)
        with patch(
            "two_stage.application.services.li_baseline_experiment.kernel.candidate_pass_counts",
            side_effect=lambda planner, top, samples, candidates, cancel: [0] * len(candidates),
        ):
            self.service.run_job(self.run_id, job["job_id"], lambda: False)
        rows = self.service.get_cases(self.run_id, job["job_id"])["rows"]
        self.assertTrue(all(r["methods"]["li_inspired"]["raw_m7_valid"] is None for r in rows))
        self.assertTrue(all(r["methods"]["li_inspired"]["validation"] is None for r in rows))
        metrics = self.service.get_summary(self.run_id, job["job_id"])["overall"]["methods"][
            "li_inspired"
        ]
        self.assertEqual((metrics["numerator"], metrics["denominator"]), (0, 3))
        self.assertEqual(metrics["no_safe_candidate_count"], 3)

    def test_cancel_resume_uses_saved_trial_and_is_deterministic(self) -> None:
        job = self.service.create_job(self.run_id, self.request)
        job_root = self.service._root(self.run_id, job["job_id"])
        self.service.run_job(
            self.run_id, job["job_id"], lambda: (job_root / "checkpoints/000000.json").exists()
        )
        self.assertEqual(self.service.get_job(self.run_id, job["job_id"])["status"], "CANCELLED")
        saved = (job_root / "checkpoints/000000.json").read_bytes()
        self.service.run_job(self.run_id, job["job_id"], lambda: False)
        self.assertEqual(saved, (job_root / "checkpoints/000000.json").read_bytes())
        other = self.service.create_job(self.run_id, self.request)
        self.service.run_job(self.run_id, other["job_id"], lambda: False)
        a = self.service.get_cases(self.run_id, job["job_id"])["rows"]
        b = self.service.get_cases(self.run_id, other["job_id"])["rows"]
        for x, y in zip(a, b, strict=True):
            for field in (
                "observation_population",
                "sampling",
                "generation",
                "candidates",
                "methods",
            ):
                self.assertEqual(x[field], y[field])

    def test_changed_inputs_source_or_contract_cannot_resume(self) -> None:
        job = self.service.create_job(self.run_id, self.request)
        self.service._write(self.service._root(self.run_id, job["job_id"]) / "contract.json", {})
        with self.assertRaises(LiBaselineError):
            self.service.run_job(self.run_id, job["job_id"], lambda: False)
        job = self.service.create_job(self.run_id, self.request)
        (self.root / "M4/scenario_gt.jsonl").write_text("changed", encoding="utf-8")
        with self.assertRaises(LiBaselineError):
            self.service._assert_frozen(self.run_id, job["job_id"])

    def test_result_not_ready_and_path_traversal_are_rejected(self) -> None:
        job = self.service.create_job(self.run_id, self.request)
        with self.assertRaises(LiBaselineError):
            self.service.get_summary(self.run_id, job["job_id"])
        with self.assertRaises(LiBaselineError):
            self.service.get_job(self.run_id, "..")
        with self.assertRaises(LiBaselineError):
            self.service._require_source("..\\outside")

    def test_standalone_snapshots_and_job_parameters_are_frozen(self) -> None:
        job = self.service.create_job(self.run_id, self.request)
        root = self.service._root(self.run_id, job["job_id"])
        self.service._write(root / "calibration_snapshot.json", {})
        with self.assertRaises(LiBaselineError):
            self.service._assert_frozen(self.run_id, job["job_id"])
        job = self.service.create_job(self.run_id, self.request)
        self.service._update_job(self.run_id, job["job_id"], parameters={"sample_count": 1})
        with self.assertRaises(LiBaselineError):
            self.service._assert_frozen(self.run_id, job["job_id"])

    def test_asgi_preflight_background_job_summary_and_download(self) -> None:
        from two_stage.api.main import create_app
        from two_stage.application.services.run_execution import run_execution_manager

        app = create_app()

        async def request(method: str, path: str, body: dict | None = None):
            received = False
            sent = []

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {
                        "type": "http.request",
                        "body": json.dumps(body).encode() if body is not None else b"",
                        "more_body": False,
                    }
                await asyncio.sleep(60)
                return {"type": "http.disconnect"}

            async def send(message):
                sent.append(message)

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [(b"content-type", b"application/json")],
                "server": ("test", 80),
                "client": ("test", 1000),
            }
            await app(scope, receive, send)
            status = next(m["status"] for m in sent if m["type"] == "http.response.start")
            data = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
            return status, data

        with patch("two_stage.api.routers.li_baseline.get_settings", return_value=self.settings):
            base = f"/api/v1/decoupled-2-stage-experiment/runs/{self.run_id}/li-baseline"
            status, body = asyncio.run(request("POST", base + "/preflight", self.request))
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["trial_count"], 3)
            status, body = asyncio.run(request("POST", base + "/jobs", self.request))
            self.assertEqual(status, 202)
            job_id = json.loads(body)["job_id"]
            run_execution_manager._li_baseline_jobs[job_id].future.result(timeout=30)
            status, body = asyncio.run(request("GET", base + f"/jobs/{job_id}/summary"))
            self.assertEqual(status, 200, body)
            self.assertEqual(json.loads(body)["trial_count"], 3)
            self.assertEqual(asyncio.run(request("GET", base + f"/jobs/{job_id}/download"))[0], 200)
            self.assertEqual(
                asyncio.run(request("POST", base + "/jobs", {"sample_count": 0}))[0], 422
            )

    def test_grouped_statistics_keep_pairing_and_do_not_invent_single_group_ci(self) -> None:
        rows = []
        for index, flags in enumerate(
            ((True, True, False), (True, False, True), (False, True, True))
        ):
            rows.append(
                {
                    "topology_id": "fcu",
                    "scenario_id": str(index),
                    "methods": {
                        m: {
                            "effective_success": flags[i],
                            "has_output": True,
                            "raw_m7_valid": flags[i],
                            "output_status": "selected",
                            "demand": {"complete": True, "completion_ratio": 1},
                            "weighted_cost": 10,
                        }
                        for i, m in enumerate(kernel.METHODS)
                    },
                }
            )
        stats = self.service._statistics(rows, 114)
        self.assertEqual(stats, self.service._statistics(rows, 114))
        for pair in stats["paired_outcomes"]:
            self.assertEqual(
                sum(pair[k] for k in ("both_pass", "a_only_pass", "b_only_pass", "both_fail")), 3
            )
            self.assertEqual(pair["confidence_interval"]["status"], "available")
        one = self.service._statistics(rows[:1], 114)
        self.assertIsNone(one["methods"]["original_m6"]["confidence_interval"]["lower"])


if __name__ == "__main__":
    unittest.main()
