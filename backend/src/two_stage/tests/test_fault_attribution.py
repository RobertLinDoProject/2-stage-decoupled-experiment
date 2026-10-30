from __future__ import annotations

import json
import tempfile
import unittest

from two_stage.application.services.fault_attribution import FaultAttributionService
from two_stage.settings import Settings


class FaultAttributionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.service = FaultAttributionService(Settings(
            app_env="test",
            local_artifact_root=self.temporary.name,
            current_project_data_root=self.temporary.name,
            current_project_config_root=self.temporary.name,
            live_gai_provider_enabled=False,
        ))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_diagnosis_table_is_deterministic_and_label_blind(self) -> None:
        valid = True
        invalid = False
        self.assertEqual(self.service._diagnose({"original": invalid, "perception_replaced": valid, "decision_replaced": invalid, "both_replaced": valid}), "P")
        self.assertEqual(self.service._diagnose({"original": invalid, "perception_replaced": invalid, "decision_replaced": valid, "both_replaced": valid}), "D")
        self.assertEqual(self.service._diagnose({"original": invalid, "perception_replaced": invalid, "decision_replaced": invalid, "both_replaced": valid}), "PD")
        self.assertEqual(self.service._diagnose({"original": invalid, "perception_replaced": invalid, "decision_replaced": valid, "both_replaced": invalid}), "UNRESOLVED")
        self.assertEqual(self.service._diagnose({"original": valid, "perception_replaced": invalid, "decision_replaced": invalid, "both_replaced": invalid}), "NO_FAILURE")
        with self.assertRaises(ValueError):
            self.service._diagnose({"original": True, "perception_replaced": True, "decision_replaced": True, "both_replaced": True, "source_label": False})

    def test_diagnosis_contract_tests_use_manual_vectors(self) -> None:
        contract = self.service._diagnosis_contract_tests()
        self.assertEqual(contract["status"], "available")
        self.assertTrue(contract["label_independence"])
        self.assertTrue(contract["anonymous_order_independence"])
        self.assertTrue(contract["extra_fields_rejected"])

    def test_non_adjacent_injection_preserves_move_count_and_is_reproducible(self) -> None:
        topology = {
            "capacity_by_node": {"A": 10, "B": 10, "C": 10},
            "adjacency": {"A": ["B"], "B": ["A", "C"], "C": ["B"]},
            "edges": [
                {"source_id": "A", "target_id": "B", "edge_cost": 1},
                {"source_id": "B", "target_id": "A", "edge_cost": 1},
                {"source_id": "B", "target_id": "C", "edge_cost": 1},
                {"source_id": "C", "target_id": "B", "edge_cost": 1},
            ],
            "external_exits": [],
            "source_nodes": ["A", "B", "C"],
            "rules": {"allowed_node_types_as_destination": ["zone"]},
        }
        actions, first = self.service._actions(topology, {"A": 8, "B": 1, "C": 1}, 0.5, "non_adjacent_destination")
        again, second = self.service._actions(topology, {"A": 8, "B": 1, "C": 1}, 0.5, "non_adjacent_destination")
        self.assertEqual(actions, again)
        self.assertEqual(first["injection_applied"], second["injection_applied"])
        if actions:
            self.assertEqual(actions[0]["move_count"], first["original_actions"][0]["move_count"])

    def test_none_case_does_not_count_as_an_effective_injection(self) -> None:
        topology = {
            "capacity_by_node": {"A": 10, "B": 10},
            "adjacency": {"A": ["B"], "B": ["A"]},
            "edges": [{"source_id": "A", "target_id": "B", "edge_cost": 1}],
            "external_exits": [],
            "source_nodes": ["A", "B"],
            "rules": {"allowed_node_types_as_destination": ["zone"]},
        }
        case = self.service._case(
            root=self.service.storage_root,
            m5={"pair_key": "pair::0", "topology_id": "fcu", "ground_truth_regime": "LOW", "observation_population": {"A": 1}},
            scenario={"scenario_id": "scenario-1", "scenario_gt_population": {"A": 1}},
            topology=topology,
            model_name="model",
            risk_threshold=0.5,
            fault_type="non_adjacent_destination",
            label="NONE",
        )
        self.assertFalse(case["injection_applied"])

    def test_pd_requires_both_observation_and_decision_injection(self) -> None:
        row = {
            "source_label": "PD",
            "observation_matches_truth": True,
            "checks": {"original": {"injection": {"injection_applied": True}}},
            "diagnosis": "D",
        }
        status = self.service._effective_case_status(row)
        self.assertFalse(status["injection_applied"])
        self.assertFalse(status["scored"])
        row["observation_matches_truth"] = False
        status = self.service._effective_case_status(row)
        self.assertTrue(status["injection_applied"])
        self.assertTrue(status["scored"])

    def test_paired_patterns_keep_inapplicable_groups_out_of_denominator(self) -> None:
        group = {
            "NONE": {"valid": True, "injection_applied": True},
            "P": {"valid": False, "injection_applied": True},
            "D": {"valid": True, "injection_applied": True},
            "PD": {"valid": False, "injection_applied": True},
        }
        result = self.service._paired_pattern_analysis({
            json.dumps(["fcu", "m", "LOW", "fault", "s1", "p1"]): group,
            json.dumps(["fcu", "m", "LOW", "fault", "s2", "p2"]): {**group, "PD": {"valid": False, "injection_applied": False}},
        })
        self.assertEqual(result["complete_group_count"], 2)
        self.assertEqual(result["eligible_group_count"], 1)
        self.assertEqual(result["ineligible_group_count"], 1)
        self.assertEqual(result["pattern_counts"][0]["rate"]["numerator"], 1)

    def test_progress_total_counts_logical_fault_cases_not_four_diagnostic_rows(self) -> None:
        job_id = "fault-progress"
        job_root = self.service._job_root("run-progress", job_id)
        self.service._write_json(job_root / "job.json", {
            "job_id": job_id,
            "source_run_id": "run-progress",
            "status": "SUCCEEDED",
            "request": {"fault_types": ["non_adjacent_destination"]},
            "preflight": {
                "candidate_case_count": 50,
                "estimated_case_count": 100,
                "selection": {"fault_types": ["non_adjacent_destination"]},
            },
            "completed_case_count": 50,
            "total_case_count": 100,
        })

        repaired = self.service.get_job("run-progress", job_id)

        self.assertEqual(repaired["completed_case_count"], 50)
        self.assertEqual(repaired["total_case_count"], 50)
        self.assertEqual(repaired["preflight"]["estimated_case_count"], 50)

    def test_finalization_streams_checkpoint_rows_and_keeps_compact_scoring_data(self) -> None:
        job_root = self.service._job_root("run-stream", "fault-stream")
        checkpoint_dir = job_root / "checkpoints"
        checkpoint_dir.mkdir(parents=True)
        rows = [
            {
                "case_id": "case-none",
                "scenario_id": "scenario-1",
                "pair_key": "pair::0",
                "topology_id": "fcu",
                "model_id": "model",
                "ground_truth_regime": "LOW",
                "fault_type": "non_adjacent_destination",
                "source_label": "NONE",
                "expected_diagnosis": "NO_FAILURE",
                "injection_applied": False,
                "diagnosis": "NO_FAILURE",
                "scored": True,
                "original_valid": True,
                "checks": {"both_replaced": {"valid": True}},
                "observed_population": {"A": 1},
                "truth_population": {"A": 1},
            },
            {
                "case_id": "case-d",
                "scenario_id": "scenario-1",
                "pair_key": "pair::0",
                "topology_id": "fcu",
                "model_id": "model",
                "ground_truth_regime": "LOW",
                "fault_type": "non_adjacent_destination",
                "source_label": "D",
                "expected_diagnosis": "D",
                "injection_applied": True,
                "diagnosis": "D",
                "scored": True,
                "original_valid": False,
                "checks": {"both_replaced": {"valid": True}},
                "observed_population": {"A": 1},
                "truth_population": {"A": 1},
            },
        ]
        partition_id = "partition-1"
        self.service._write_json(checkpoint_dir / f"{partition_id}.json", {"partition_id": partition_id, "completed_keys": [{"pair_key": "pair::0", "fault_type": "non_adjacent_destination"}], "rows": rows})
        self.service._write_json(job_root / "checkpoint_manifest.json", {"version": 1, "completed_partition_ids": [partition_id], "completed_case_count": 1})

        counts, scoring_rows, case_count, effective, baseline_failures, not_applicable, not_failure, scored, unresolved, e2e_failures = self.service._write_case_outputs_from_checkpoints(job_root, {partition_id})

        self.assertEqual(case_count, 2)
        self.assertEqual(effective, 1)
        self.assertEqual(baseline_failures, 0)
        self.assertEqual(not_applicable, 0)
        self.assertEqual(not_failure, 0)
        self.assertEqual(scored, 2)
        self.assertEqual(unresolved, 0)
        self.assertEqual(e2e_failures, 1)
        self.assertEqual(counts["D"]["D"], 1)
        self.assertEqual(len(scoring_rows), 2)
        output_rows = json.loads((job_root / "cases.json").read_text(encoding="utf-8"))
        self.assertEqual({row["diagnosis"] for row in output_rows}, {"NO_FAILURE", "D"})
        self.assertTrue((job_root / "cases.csv").is_file())

    def test_evidence_audit_reports_available_evidence_and_remaining_requirements(self) -> None:
        job_root = self.service._job_root("run-audit", "fault-audit")
        checkpoint_dir = job_root / "checkpoints"
        checkpoint_dir.mkdir(parents=True)
        rows = [
            {
                "pair_key": "pair::0",
                "fault_type": "non_adjacent_destination",
                "source_label": "NONE",
                "expected_diagnosis": "NO_FAILURE",
                "diagnosis": "NO_FAILURE",
                "original_valid": True,
                "observation_matches_truth": True,
                "checks": {"original": {"injection": {"injection_applied": False}}},
            },
            {
                "pair_key": "pair::0",
                "fault_type": "non_adjacent_destination",
                "source_label": "D",
                "expected_diagnosis": "D",
                "diagnosis": "D",
                "original_valid": False,
                "observation_matches_truth": True,
                "checks": {"original": {"injection": {"injection_applied": True}}},
            },
        ]
        partition_id = "partition-1"
        self.service._write_json(checkpoint_dir / f"{partition_id}.json", {"partition_id": partition_id, "rows": rows})
        self.service._write_json(job_root / "checkpoint_manifest.json", {"version": 1, "completed_partition_ids": [partition_id]})
        self.service._write_json(job_root / "job.json", {"job_id": "fault-audit", "source_run_id": "run-audit", "status": "SUCCEEDED"})
        self.service._write_json(job_root / "summary.json", {"candidate_case_count": 1, "bootstrap": {}, "limitations": []})

        audit = self.service.evidence_audit("run-audit", "fault-audit")

        self.assertEqual(audit["status"], "PARTIAL")
        self.assertEqual(audit["case_count"], 2)
        self.assertEqual(audit["label_counts"], {"D": 1, "NONE": 1})
        self.assertEqual(audit["original_failure_counts"], {"D": 1})
        self.assertEqual(audit["effective_source_pair_counts"]["decision_injection_pairs"], 1)
        self.assertFalse(audit["blind_diagnosis_contract"]["invariance_test_recorded"])
        self.assertTrue(audit["missing_requirements"])

    def test_formal_evaluation_stratifies_and_writes_analysis_artifacts(self) -> None:
        job_root = self.service._job_root("run-formal", "fault-formal")
        checkpoint_dir = job_root / "checkpoints"
        checkpoint_dir.mkdir(parents=True)
        rows = []
        for scenario_id, diagnosis in (("scenario-1", "D"), ("scenario-2", "D")):
            rows.extend([
                {
                    "scenario_id": scenario_id,
                    "pair_key": f"{scenario_id}::pair",
                    "topology_id": "fcu",
                    "model_id": "model-a",
                    "ground_truth_regime": "LOW",
                    "fault_type": "non_adjacent_destination",
                    "source_label": "NONE",
                    "expected_diagnosis": "NO_FAILURE",
                    "diagnosis": "NO_FAILURE",
                    "scored": True,
                    "injection_applied": True,
                    "original_valid": True,
                    "checks": {"original": {"injection": {"injection_applied": False}}, "both_replaced": {"valid": True}},
                },
                {
                    "scenario_id": scenario_id,
                    "pair_key": f"{scenario_id}::pair",
                    "topology_id": "fcu",
                    "model_id": "model-a",
                    "ground_truth_regime": "LOW",
                    "fault_type": "non_adjacent_destination",
                    "source_label": "D",
                    "expected_diagnosis": "D",
                    "diagnosis": diagnosis,
                    "scored": True,
                    "injection_applied": True,
                    "original_valid": False,
                    "checks": {"original": {"injection": {"injection_applied": True}}, "both_replaced": {"valid": True}},
                },
            ])
        partition_id = "partition-1"
        self.service._write_json(checkpoint_dir / f"{partition_id}.json", {"partition_id": partition_id, "rows": rows})
        self.service._write_json(job_root / "checkpoint_manifest.json", {"version": 1, "completed_partition_ids": [partition_id]})
        self.service._write_json(job_root / "job.json", {"job_id": "fault-formal", "source_run_id": "run-formal", "status": "SUCCEEDED"})
        self.service._write_json(job_root / "summary.json", {"status": "complete", "candidate_case_count": 2, "artifacts": []})

        formal = self.service.rebuild_formal_evaluation("run-formal", "fault-formal")
        job_root = self.service._published_root(job_root)

        self.assertEqual(formal["status"], "available")
        self.assertEqual(len(formal["strata"]), 1)
        self.assertEqual(formal["overall"]["case_count"], 4)
        self.assertEqual(formal["overall"]["effective_injection_count"], 2)
        self.assertEqual(formal["conditional_failure_set"]["case_count"], 2)
        self.assertEqual(formal["overall"]["rates"]["failure_diagnosis_accuracy"]["value"], 1.0)
        self.assertEqual(formal["overall"]["bootstrap"]["scenario_group_count"], 2)
        self.assertTrue((job_root / "formal_evaluation.json").is_file())
        self.assertTrue((job_root / "formal_evaluation.csv").is_file())
        self.assertTrue((job_root / "formal_evaluation.md").is_file())


if __name__ == "__main__":
    unittest.main()
