from __future__ import annotations

import csv
import io
import json
import tempfile
import threading
import unittest
import zipfile
from unittest.mock import patch

from two_stage.application.services.fault_classification import classify, evaluate, SIZE
from two_stage.application.services.fault_attribution import FaultAttributionService, FORMAL_EVALUATION_VERSION
from two_stage.application.services.run_execution import RunExecutionManager
from two_stage.settings import Settings


class ClassificationTests(unittest.TestCase):
    def test_manual_confusion_matrix(self):
        # P: 2 correct, 1 abstention; D: 3 correct; PD: 1 P, 2 D, 4 correct, 1 abstention.
        counts = [2, 0, 0, 0, 1, 0, 3, 0, 0, 0, 1, 2, 4, 0, 1, 0, 0, 0, 0, 0]
        result = classify(counts)
        self.assertEqual(result['case_count'], 14)
        self.assertAlmostEqual(result['classes']['P']['precision']['value'], 2 / 3)
        self.assertAlmostEqual(result['classes']['P']['recall']['value'], 2 / 3)
        self.assertAlmostEqual(result['classes']['D']['precision']['value'], 3 / 5)
        self.assertEqual(result['classes']['PD']['fn'], 4)
        self.assertAlmostEqual(result['macro_f1']['value'], (2 / 3 + 3 / 4 + 2 / 3) / 3)

    def test_zero_denominators_and_missed_class(self):
        values = [0] * SIZE
        values[4] = 3
        result = classify(values)
        self.assertIsNone(result['classes']['P']['precision']['value'])
        self.assertEqual(result['classes']['P']['recall']['value'], 0)
        self.assertEqual(result['classes']['P']['f1']['value'], 0)
        self.assertIsNone(result['classes']['D']['f1']['value'])
        self.assertIsNone(result['macro_f1']['value'])
        # A class with no truth but false positive predictions has F1=0, not undefined.
        values[1] = 1
        self.assertEqual(classify(values)['classes']['D']['f1']['value'], 0)

    def test_bootstrap_reproducibility_and_degenerate_interval(self):
        values = [0] * SIZE
        values[0] = values[6] = values[12] = 2
        first = evaluate({'topology-a/scenario': values, 'topology-b/scenario': values}, iterations=40)
        self.assertEqual(first, evaluate({'topology-a/scenario': values, 'topology-b/scenario': values}, iterations=40))
        ci = first['macro_f1']['confidence_interval']
        self.assertEqual(ci['scenario_group_count'], 2)
        self.assertEqual(ci['valid_iterations'], 40)
        self.assertTrue(ci['degenerate'])
        self.assertEqual(ci['lower'], 1)
        single = evaluate({'one': values}, iterations=40)
        self.assertEqual(single['macro_f1']['confidence_interval']['reason'], 'fewer_than_two_independent_scenario_groups')

    def test_sparse_bootstrap_does_not_hide_invalid_replicates(self):
        values = [0] * SIZE
        values[0] = 1
        result = evaluate({'one': values, 'two': [0] * SIZE}, iterations=2000)
        ci = result['classes']['P']['precision']['confidence_interval']
        self.assertLess(ci['valid_iterations'], 1900)
        self.assertEqual(ci['minimum_valid_iterations'], 1900)
        self.assertEqual(ci['reason'], 'insufficient_valid_bootstrap_estimates')


class EvaluationLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(app_env='test', local_artifact_root=self.tmp.name,
                                 current_project_data_root=self.tmp.name, current_project_config_root=self.tmp.name,
                                 live_gai_provider_enabled=False)
        self.service = FaultAttributionService(self.settings)
        self.root = self.service._job_root('run', 'fault')
        self.service._write_json(self.root / 'job.json', {'status': 'SUCCEEDED', 'job_id': 'fault', 'source_run_id': 'run'})
        self.service._write_json(self.root / 'summary.json', {'status': 'complete', 'candidate_case_count': 2})
        self.service._write_json(self.root / 'formal_evaluation.json', {'status': 'available', 'version': 'old', 'strata': []})
        self.service._write_json(self.root / 'checkpoint_manifest.json', {'completed_partition_ids': ['part']})
        rows = []
        for scenario in ('s1', 's2'):
            for label in ('P', 'D', 'PD'):
                rows.append({'topology_id': 't', 'scenario_id': scenario, 'pair_key': scenario,
                    'model_id': 'm', 'ground_truth_regime': 'HIGH', 'fault_type': 'non_adjacent_destination',
                    'source_label': label, 'expected_diagnosis': label, 'diagnosis': label,
                    'observation_matches_truth': False, 'original_valid': False,
                    'checks': {'original': {'injection': {'injection_applied': True}}, 'both_replaced': {'valid': True}}})
        self.service._write_json(self.root / 'checkpoints' / 'part.json', {'rows': rows})

    def tearDown(self):
        self.tmp.cleanup()

    def test_get_and_download_are_read_only_for_legacy(self):
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        value = self.service.formal_evaluation('run', 'fault')
        self.assertTrue(value['needs_update'])
        self.assertEqual(self.service.formal_download_path('run', 'fault', 'json'), self.root / 'formal_evaluation.json')
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_publish_preserves_evidence_and_all_exports_agree(self):
        original = (self.root / 'checkpoints' / 'part.json').read_bytes()
        value = self.service.rebuild_formal_evaluation('run', 'fault')
        published = self.service._published_root(self.root)
        self.assertEqual(value['version'], FORMAL_EVALUATION_VERSION)
        self.assertEqual(value['overall']['failure_classification']['macro_f1']['value'], 1)
        self.assertEqual((self.root / 'checkpoints' / 'part.json').read_bytes(), original)
        self.assertEqual(json.loads((published / 'previous_evaluation' / 'formal_evaluation.json').read_text())['version'], 'old')
        self.assertEqual(self.service.formal_evaluation('run', 'fault')['update_state']['status'], 'SUCCEEDED')
        rows = list(csv.DictReader(io.StringIO((published / 'formal_evaluation.csv').read_text(encoding='utf-8-sig'))))
        self.assertEqual(rows[0]['scope'], 'overall')
        self.assertEqual(float(rows[0]['classification_macro_f1_value']), 1)
        self.assertIn('Macro-F1', (published / 'formal_evaluation.md').read_text())
        paired = value['overall']['paired_intervention_patterns']
        self.assertEqual(set(paired['source_effectiveness']), {'P', 'D', 'PD'})
        self.assertIn('applicability_breakdown', paired)
        with zipfile.ZipFile(published / 'fault-attribution-bundle.zip') as bundle:
            self.assertEqual(json.loads(bundle.read('formal_evaluation.json')), value)
            self.assertEqual(json.loads(bundle.read('summary.json')), self.service.get_summary('run', 'fault'))

    def test_failed_publish_keeps_previous_revision(self):
        before = self.service.formal_evaluation('run', 'fault')
        with patch.object(self.service, '_write_bundle', side_effect=RuntimeError('bundle failed')):
            with self.assertRaises(RuntimeError):
                self.service.rebuild_formal_evaluation('run', 'fault')
        self.assertEqual(self.service.formal_evaluation('run', 'fault')['version'], before['version'])
        self.assertFalse((self.root / 'formal_evaluation_current.json').exists())

    def test_paired_analysis_reports_coverage_and_mutually_exclusive_exclusions(self):
        def group(scenario: str, d_effective: bool, pd_effective: bool) -> tuple[str, dict[str, dict[str, object]]]:
            key = json.dumps(['fcu', 'model-a', 'LOW', 'non_adjacent_destination', scenario, f'{scenario}::pair'])
            rows = {
                'NONE': {'valid': True, 'injection_applied': True},
                'P': {'valid': False, 'injection_applied': True},
                'D': {'valid': d_effective, 'injection_applied': d_effective},
                'PD': {'valid': pd_effective, 'injection_applied': pd_effective},
            }
            return key, rows

        groups = dict([group('s1', False, False), group('s2', True, True)])
        result = self.service._paired_pattern_analysis(groups)
        self.assertEqual(result['candidate_group_count'], 2)
        self.assertEqual(result['eligible_group_count'], 1)
        self.assertEqual(result['source_effectiveness']['P']['effective_count'], 2)
        self.assertEqual(result['source_effectiveness']['D']['effective_count'], 1)
        self.assertEqual(result['source_effectiveness']['PD']['effective_count'], 1)
        self.assertEqual(result['ineligible_reasons']['p_not_effective'], 0)
        self.assertEqual(result['exclusion_categories']['d_and_pd_not_effective'], 1)
        self.assertEqual(result['applicability_breakdown'][0]['eligible_group_count'], 1)

    def test_serial_executor_deduplicates_and_restart_is_visible(self):
        manager = RunExecutionManager()
        gate = threading.Event()
        try:
            manager._executor.submit(gate.wait)
            manager.submit_formal_evaluation(self.settings, 'run', 'fault')
            future = manager._formal_jobs[('run', 'fault')]
            self.assertEqual(manager.submit_formal_evaluation(self.settings, 'run', 'fault')['status'], 'QUEUED')
            self.assertIs(manager._formal_jobs[('run', 'fault')], future)
            self.assertEqual(manager.get_formal_evaluation(self.settings, 'run', 'fault')['update_state']['status'], 'QUEUED')
            other = RunExecutionManager()
            try:
                self.assertEqual(other.get_formal_evaluation(self.settings, 'run', 'fault')['update_state']['status'], 'INTERRUPTED')
            finally:
                other._executor.shutdown()
            gate.set()
            future.result(timeout=20)
            self.assertEqual(manager.get_formal_evaluation(self.settings, 'run', 'fault')['update_state']['status'], 'SUCCEEDED')
        finally:
            gate.set()
            manager._executor.shutdown()

    def test_group_key_keeps_shared_scenario_together(self):
        acc = self.service._new_formal_accumulator()
        row = json.loads((self.root / 'checkpoints' / 'part.json').read_text())['rows'][0]
        for model in ('m1', 'm2'):
            self.service._accumulate_formal_row(acc, {**row, 'model_id': model})
        self.assertEqual(len(acc['classification_groups']), 1)
        self.assertEqual(sum(next(iter(acc['classification_groups'].values()))), 2)
        self.service._accumulate_formal_row(acc, {**row, 'topology_id': 'other'})
        self.assertEqual(len(acc['classification_groups']), 2)


if __name__ == '__main__':
    unittest.main()
