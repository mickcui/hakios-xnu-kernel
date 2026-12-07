#!/usr/bin/env python3
"""Host-only tests of actual offline inventory and observational limits."""
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).with_name('smmu-snapshot-check.py')
spec = importlib.util.spec_from_file_location('snapshot_check', TOOL)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def sample():
    return {'schema': 1, 'session': 'host-fixture-not-phone', 'origin': 'test-fixture',
            'source': 'synthetic unit test',
            'registers': {'scr0': 0x2f0406, 'idr0': 0x4c017e4c, 'idr1': 0x5000002d, 'gfsr': 0},
            'slots': [{'index': i, 'smr': 0, 's2cr': 0x200ff} for i in range(76)], 'contexts': []}


class InventoryTests(unittest.TestCase):
    def test_geometry_is_inventory_not_ownership(self):
        result = module.assess(sample())
        self.assertEqual((result['num_mapping_groups_observed'], result['num_context_banks_observed']), (76, 45))
        self.assertTrue(result['complete_non_exid_stream_snapshot'])
        self.assertFalse(result['slot9_ownership_proven'])
        self.assertFalse(result['write_authorized'])
        self.assertFalse(result['context_bank_programming_required_for_probe'])

    def test_current_capture_still_not_a_lease(self):
        data = sample(); data['origin'] = 'current-capture'
        result = module.assess(data)
        self.assertIn('NO_SESSION_EXCLUSIVE_LEASE', result['blockers'])
        self.assertFalse(result['write_authorized'])

    def test_forged_authorization_field_is_rejected(self):
        for field in ('owner_proven', 'write_authorized', 'cold_boot_confirmed', 'force'):
            with self.subTest(field=field):
                data = sample(); data[field] = True
                with self.assertRaises(ValueError): module.assess(data)

    def test_partial_r4_has_no_invented_capabilities(self):
        data = sample(); data['origin'] = 'historical'; data['registers'] = {}
        data['slots'] = data['slots'][9:15]
        result = module.assess(data)
        self.assertIsNone(result['num_mapping_groups_observed'])
        self.assertIsNone(result['num_context_banks_observed'])
        self.assertIsNone(result['slots'][0]['valid'])
        self.assertIn('VALIDITY_MODE_UNKNOWN', result['blockers'])

    def test_no_cross_session_merge_input(self):
        with self.assertRaises(ValueError): module.assess([sample(), sample()])

    def test_historical_table_is_not_current(self):
        data = sample(); data['origin'] = 'historical'
        self.assertIn('NOT_CURRENT_SESSION_EVIDENCE', module.assess(data)['blockers'])

    def test_exid_does_not_use_smr_valid_rule(self):
        data = sample(); data['registers']['scr0'] |= 8
        result = module.assess(data)
        self.assertTrue(all(row['valid'] is None for row in result['slots']))
        self.assertFalse(result['complete_non_exid_stream_snapshot'])

    def test_slot9_can_belong_to_wifi_in_another_session(self):
        data = sample(); data['slots'][9] = {'index': 9, 'smr': 0x80010040, 's2cr': 44}
        result = module.assess(data)
        self.assertEqual(result['active_trans_cb_references'], [44])
        self.assertIn('SLOT9_NOT_PROVEN_INVALID', result['blockers'])
        self.assertEqual(result['camss_matching_entries'], [])

    def test_fault_ff_does_not_reference_cb255(self):
        result = module.assess(sample())
        self.assertEqual(result['active_trans_cb_references'], [])
        self.assertNotIn('ACTIVE_TRANS_CB_OUT_OF_RANGE', result['blockers'])

    def test_active_trans_bad_context(self):
        data = sample(); data['slots'][0] = {'index': 0, 'smr': 0x80000300, 's2cr': 255}
        self.assertIn('ACTIVE_TRANS_CB_OUT_OF_RANGE', module.assess(data)['blockers'])

    def test_disabled_context_is_not_ownership(self):
        data = sample(); data['contexts'] = [{'index': 44, 'sctlr': 0, 'fsr': 0}]
        self.assertFalse(module.assess(data)['contexts'][0]['ownership_proven'])

    def test_camera_mask_expansion(self):
        data = sample(); data['slots'][1] = {'index': 1, 'smr': 0x80080810, 's2cr': 0x200ff}
        self.assertEqual(module.assess(data)['camss_matching_entries'], [{'index': 1, 'camera_sids': [0x810, 0x818]}])

    def test_duplicate_and_out_of_range_indices(self):
        for entry in ({'index': 9, 'smr': 0, 's2cr': 0}, {'index': 127, 'smr': 0, 's2cr': 0}):
            with self.subTest(entry=entry):
                data = sample(); data['slots'].append(entry)
                with self.assertRaises(ValueError): module.assess(data)

    def test_integer_validation_rejects_bool_negative_and_wide(self):
        for value in (True, -1, 0x100000000, '0x200ff'):
            with self.subTest(value=value):
                data = sample(); data['slots'][9]['s2cr'] = value
                with self.assertRaises(ValueError): module.assess(data)

    def test_all_ones_never_becomes_a_snapshot(self):
        for field in ('smr', 's2cr'):
            data = sample(); data['slots'][9][field] = 0xffffffff
            with self.assertRaises(ValueError): module.assess(data)
        data = sample(); data['registers']['idr0'] = 0xffffffff
        with self.assertRaises(ValueError): module.assess(data)

    def test_global_fault_does_not_get_acknowledged(self):
        data = sample(); data['registers']['gfsr'] = 2; original = copy.deepcopy(data)
        result = module.assess(data)
        self.assertIn('GLOBAL_FAULT_PRESENT_NO_ACK', result['blockers'])
        self.assertEqual(data, original)

    def test_missing_slot_and_partial_inventory(self):
        data = sample(); data['slots'] = []
        result = module.assess(data)
        self.assertIn('SLOT9_NOT_OBSERVED', result['blockers'])
        self.assertFalse(result['complete_non_exid_stream_snapshot'])

    def test_wrong_baseline_is_not_silently_normalized(self):
        data = sample(); data['slots'][9]['s2cr'] = 0x20000
        self.assertIn('SLOT9_NOT_PROPOSED_BASELINE', module.assess(data)['blockers'])

    def test_oversized_geometry_not_silently_clamped(self):
        data = sample(); data['registers']['idr0'] = (1 << 27) | 129
        result = module.assess(data)
        self.assertIn('UNSUPPORTED_MAPPING_GEOMETRY', result['blockers'])
        self.assertEqual(result['num_mapping_groups_observed'], 129)

    def test_fault_result_cannot_distinguish_conversion_from_ignored_write(self):
        old, requested = 0x200ff, 0x100ff
        rewrite_model = (requested & ~0x30000) | 0x20000
        ignore_model = old
        self.assertEqual(rewrite_model, ignore_model)
        result = module.classify_probe_readback(rewrite_model)
        self.assertEqual(result['outcome'], 'FAULT_READBACK_CONVERSION_OR_IGNORE')
        self.assertFalse(result['conversion_proven'])
        self.assertFalse(result['full_quirk_proven'])
        self.assertFalse(result['restore_proven'])

    def test_bypass_readback_excludes_conversion_for_that_observation_only(self):
        result = module.classify_probe_readback(0x100ff)
        self.assertEqual(result['outcome'], 'BYPASS_ACCEPTED_CONVERSION_NOT_OBSERVED')
        self.assertFalse(result['write_authorized'])

    def test_unexpected_probe_fields_are_inconclusive(self):
        for value in (0, 0x300ff, 0x20000, 0x10000, 0xffffffff):
            with self.subTest(value=value):
                self.assertEqual(module.classify_probe_readback(value)['outcome'], 'INCONCLUSIVE')

    def test_cli_report_success_not_admission(self):
        with tempfile.TemporaryDirectory(prefix='smmu-inventory-') as td:
            path = Path(td) / 'snapshot.json'; path.write_text(json.dumps(sample()), encoding='utf-8')
            result = subprocess.run([sys.executable, '-I', str(TOOL), str(path)], capture_output=True, check=True)
            self.assertFalse(json.loads(result.stdout)['write_authorized'])

    def test_cli_duplicate_json_and_size_bound(self):
        with tempfile.TemporaryDirectory(prefix='smmu-inventory-') as td:
            path = Path(td) / 'snapshot.json'
            for text in ('{"schema":1,"schema":1}', ' ' * (module.MAX_INPUT + 1)):
                path.write_text(text, encoding='utf-8')
                result = subprocess.run([sys.executable, '-I', str(TOOL), str(path)], capture_output=True)
                self.assertEqual(result.returncode, 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
