#!/usr/bin/env python3
"""Host-only actual entry/command/guard tests. All subprocess and serial IO mocked.
Synthetic ELF/Image/DTB are format fixtures, NOT executable hardware evidence.
"""
import argparse
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('session', Path(__file__).with_name('smmu-attended-session.py'))
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)


def elf():
    data = bytearray(512)
    data[:6] = b'\x7fELF\x02\x01'
    struct.pack_into('<HH', data, 16, 2, 183)
    struct.pack_into('<Q', data, 32, 64)
    struct.pack_into('<HH', data, 54, 56, 1)
    struct.pack_into('<II6Q', data, 64, 1, 5, 0, 0x400000, 0, 512, 512, 4096)
    data[256:256+len(s.pack.RELEASE)] = s.pack.RELEASE.encode()
    return bytes(data)


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / 'bundle'
        self.bundle.mkdir()
        self.session = self.root / 'session'
        self.fastboot = self.root / 'fastboot.exe'
        self.fastboot.write_bytes(b'HOST MOCK EXECUTABLE HASH FIXTURE NEVER EXECUTED')
        self.serial = 'selected-A'
        self.process = patch.object(s.subprocess, 'run', side_effect=self.observation).start()
        self.addCleanup(patch.stopall)
        self.ports = Mock(return_value=[types.SimpleNamespace(device='COM27', vid=0x0525, pid=0xa4a7)])
        patch.dict(sys.modules, {'serial.tools': types.SimpleNamespace(list_ports=types.SimpleNamespace(comports=self.ports))}).start()
        self.dtb = b'\xd0\x0d\xfe\xed' + struct.pack('>I', 40) + bytes(32)
        self.config = b'CONFIG_IKCONFIG=y\nCONFIG_LOCALVERSION="-sdm845-smmu-ram-20261114"\n'
        image = bytearray(64)
        image[56:60] = b'ARM\x64'
        image += b'Linux version ' + s.pack.RELEASE.encode() + b' synthetic\0'
        image += b'IKCFG_ST' + gzip.compress(self.config, mtime=0) + b'IKCFG_ED'
        self.kernel = gzip.compress(bytes(image), mtime=0) + self.dtb
        _, self.ramdisk = s.pack.make_initramfs(elf())
        self.payloads = {'Image.gz-dtb': self.kernel, 'initramfs.cpio.gz': self.ramdisk,
                         'diagnostic.config': self.config, 'sdm845-oneplus-fajita.dtb': self.dtb,
                         'boot.img': s.pack.make_android_v0(self.kernel, self.ramdisk)}
        for name, data in self.payloads.items():
            (self.bundle / name).write_bytes(data)
        self.pin = self.rehash()

    def rehash(self):
        self.manifest = {'kernel_release': s.pack.RELEASE, 'cmdline': s.pack.CMDLINE,
                         'artifacts': {name: {'sha256': s.sha((self.bundle / name).read_bytes()),
                                              'bytes': (self.bundle / name).stat().st_size}
                                       for name in s.PAYLOADS}}
        return self.save_manifest()

    def save_manifest(self):
        data = json.dumps(self.manifest).encode()
        (self.bundle / 'manifest.json').write_bytes(data)
        return s.sha(data)

    def observation(self, argv, **kwargs):
        self.assertEqual(argv[:3], [str(self.fastboot), '-s', self.serial])
        self.assertFalse(kwargs['shell'])
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertIn(kwargs['timeout'], (10, 60))
        if argv[3] == 'devices':
            return subprocess.CompletedProcess(argv, 0, self.serial + '\tfastboot\n', '')
        if argv[3] == 'boot':
            self.assertTrue((self.session / 'boot-attempt.json').is_file())
            return subprocess.CompletedProcess(argv, 0, '', 'OKAY')
        values = {'serialno': self.serial, 'unlocked': 'yes', 'secure': 'yes',
                  'product': 'fixture-only', 'version-bootloader': 'fixture-only',
                  'max-download-size': '0x10000000'}
        return subprocess.CompletedProcess(argv, 0, '', '(bootloader) ' + argv[4] + ': ' + values[argv[4]] + '\n')

    def prepared(self, trial=False):
        state = s.prepare(self.bundle, self.pin, self.session, self.serial)
        self.attestation = self.root / 'manual.json'
        self.manual = {key: state[key] for key in ('session_id', 'serial', 'manifest_sha256')}
        self.manual.update(observed_at=s.now_text(), observer='host fixture person',
                           expected_fastboot_product='fixture-only',
                           boot_identity='host-fixture-cold-cycle-001',
                           identity_observation='synthetic identity observation',
                           unlock_observation='synthetic unlock observation',
                           physical_cold_start_observation='synthetic cold-start observation',
                           attended_observation='synthetic attendance observation',
                           ram_route_review='UNVERIFIED synthetic review; not authorization',
                           health={'observed_at': s.now_text(), 'boot_identity': 'host-fixture-cold-cycle-001',
                                   'measurement_source': 'synthetic test fixture only',
                                   'battery_percent': 20, 'chip_celsius': 94.9,
                                   'phase': 'PRE_TRANSITION_NURA'})
        if trial:
            review = self.root / 'route-review.txt'
            review.write_text('SYNTHETIC HOST FIXTURE ONLY. Human route review text not a real authorization. ' * 2)
            self.manual['ram_trial'] = {
                'scope': s.TRIAL_SCOPE, 'acknowledgement': s.TRIAL_LIMITS,
                'approval': 'AUTHORIZE_FIRST_RAM_TRIAL ' + state['session_id'] + ' ' + self.serial + ' ' + self.pin,
                'approved_at': s.now_text(), 'route_review_file': str(review),
                'route_review_sha256': s.sha(review.read_bytes()), 'accepted_health_window_seconds': 300,
                **{key: 'SYNTHETIC test review only; no phone authorized' for key in
                   ('native_initialization_and_adc_scope', 'no_partition_write_review',
                    'physical_recovery_plan', 'logging_plan', 'health_transition_review')}}
        self.save_manual()
        return state

    def save_manual(self):
        self.attestation.write_text(json.dumps(self.manual), encoding='utf-8')

    def preflight(self):
        return s.preflight(self.session, self.serial, self.fastboot, self.attestation,
                           'READ_ONLY_PREFLIGHT ' + self.serial)

    def attempt(self, state):
        return s.boot(self.session, self.serial, self.fastboot, self.attestation,
                      'BOOT_ONCE ' + state['session_id'] + ' ' + self.serial)

    def test_prepare_parses_real_package_not_flags(self):
        self.manifest.update(boot_authorized=True, phone_boot_eligible=True, hardware_verified=True)
        self.pin = self.save_manifest()
        state = self.prepared()
        self.assertFalse(state['boot_authorized'])
        self.assertFalse(state['hardware_safety_verified'])
        self.assertEqual(state['package_consistency'], 'PASS')
        self.process.assert_not_called()

    def test_pinning_tamper_missing_extra_and_duplicate(self):
        for name in sorted(s.PAYLOADS):
            path = self.bundle / name
            original = path.read_bytes()
            path.write_bytes(original + b'x')
            with self.subTest(name=name), self.assertRaises(s.Refused):
                s.verify_bundle(self.bundle, self.pin)
            path.write_bytes(original)
        with self.assertRaises(s.Refused): s.verify_bundle(self.bundle, '0' * 64)
        (self.bundle / 'extra.txt').write_text('not covered')
        with self.assertRaises(s.Refused): s.verify_bundle(self.bundle, self.pin)
        (self.bundle / 'extra.txt').unlink()
        self.manifest['artifacts'].pop('boot.img')
        with self.assertRaises(s.Refused): s.verify_bundle(self.bundle, self.save_manifest())
        data = b'{"kernel_release":"x","kernel_release":"x"}'
        (self.bundle / 'manifest.json').write_bytes(data)
        with self.assertRaises(s.Refused): s.verify_bundle(self.bundle, s.sha(data))

    def test_rehashed_fake_boot_payloads_rejected(self):
        candidates = [s.pack.make_android_v0(self.kernel, self.ramdisk, 'safe=true'),
                      s.pack.make_android_v0(b'fake kernel', self.ramdisk),
                      s.pack.make_android_v0(self.kernel, gzip.compress(b'fake archive'))]
        for data in candidates:
            (self.bundle / 'boot.img').write_bytes(data)
            pin = self.rehash()
            with self.assertRaises(s.Refused): s.verify_bundle(self.bundle, pin)

    def test_consistent_fake_kernel_rejected(self):
        (self.bundle / 'Image.gz-dtb').write_bytes(b'fake')
        (self.bundle / 'boot.img').write_bytes(s.pack.make_android_v0(b'fake', self.ramdisk))
        with self.assertRaises((ValueError, s.zlib.error)):
            s.verify_bundle(self.bundle, self.rehash())

    def test_embedded_config_and_dtb_not_json(self):
        for name in ('diagnostic.config', 'sdm845-oneplus-fajita.dtb'):
            original = (self.bundle / name).read_bytes()
            (self.bundle / name).write_bytes(original + b'bad')
            with self.assertRaises(s.Refused): s.verify_bundle(self.bundle, self.rehash())
            (self.bundle / name).write_bytes(original)

    def test_fixed_command_allowlist(self):
        for op in ('flash', 'erase', 'set_active', 'reboot', 'oem', 'shell'):
            with self.assertRaises(s.Refused): s.command(self.fastboot, self.serial, op)
        for serial in ('', '-s', 'x y', 'x\n', 'x;reboot'):
            with self.assertRaises(s.Refused): s.command(self.fastboot, serial, 'devices')
        with self.assertRaises(s.Refused): s.command(self.fastboot, self.serial, 'getvar', 'all')
        with self.assertRaises(s.Refused): s.command('fastboot', self.serial, 'devices')
        self.assertEqual(s.command(self.fastboot, self.serial, 'boot', self.bundle / 'boot.img'),
                         [str(self.fastboot), '-s', self.serial, 'boot', str(self.bundle / 'boot.img')])

    def test_preflight_exact_commands_and_no_replay(self):
        self.prepared()
        result = self.preflight()
        self.assertEqual(result['state'], 'PREFLIGHT_ONLY')
        self.assertFalse(result['boot_authorized'])
        self.assertEqual([c.args[0][3:] for c in self.process.call_args_list],
                         [['devices']] + [['getvar', key] for key in s.GETVARS])
        with self.assertRaises(FileExistsError): self.preflight()
        self.assertEqual(self.process.call_count, 7)

    def empty_version_observation(self, argv, **kwargs):
        if argv[3:] == ['getvar', 'version-bootloader']:
            return subprocess.CompletedProcess(argv, 0, '', 'version-bootloader: \nFinished. Total time: 0.001s\n')
        return self.observation(argv, **kwargs)

    def test_empty_version_default_refused(self):
        self.prepared(trial=True)
        self.process.side_effect = self.empty_version_observation
        with self.assertRaises(s.Refused): self.preflight()
        self.assertFalse((self.session / 'boot-attempt.json').exists())

    def test_empty_version_explicit_acceptance_remains_unknown(self):
        state = self.prepared(trial=True)
        self.manual['ram_trial']['bootloader_version_policy'] = s.EMPTY_VERSION_POLICY
        self.save_manual()
        self.process.side_effect = self.empty_version_observation
        result = self.preflight()
        self.assertEqual(result['bootloader_version_status'], 'UNKNOWN_USER_ACCEPTED')
        self.assertEqual(result['bootloader_version'], '')
        self.assertFalse(result['boot_authorized'])
        self.attempt(state)
        admission = s.json_read(self.session / 'boot-attempt.json')['admission']
        self.assertFalse(admission['hardware_verified'])
        self.assertEqual(admission['bootloader_version_status'], 'UNKNOWN_USER_ACCEPTED')
        with self.assertRaises(s.Refused): self.attempt(state)

    def test_empty_version_boolean_is_not_consent(self):
        self.prepared(trial=True)
        self.manual['ram_trial']['bootloader_version_policy'] = True
        self.save_manual()
        self.process.side_effect = self.empty_version_observation
        with self.assertRaises(s.Refused): self.preflight()

    def test_empty_version_null_trial_fails_closed(self):
        self.prepared(trial=True)
        self.manual['ram_trial'] = None
        self.save_manual()
        self.process.side_effect = self.empty_version_observation
        with self.assertRaises(s.Refused): self.preflight()
        self.assertEqual(s.json_read(self.session / 'preflight.json')['state'], 'PREFLIGHT_FAILED')

    def test_allow_empty_does_not_accept_missing_duplicate_or_other_getvar(self):
        self.assertEqual(s.getvar_value('version-bootloader: \n', 'version-bootloader', True), '')
        for text, name in [('', 'version-bootloader'),
                           ('version-bootloader:\nversion-bootloader:\n', 'version-bootloader'),
                           ('product:\n', 'product'), ('serialno:\n', 'serialno'),
                           ('max-download-size:\n', 'max-download-size')]:
            with self.subTest(name=name), self.assertRaises(s.Refused):
                s.getvar_value(text, name, True)

    def test_preflight_authorization_and_serial_binding(self):
        self.prepared()
        with self.assertRaises(s.Refused):
            s.preflight(self.session, 'different', self.fastboot, self.attestation, 'READ_ONLY_PREFLIGHT different')
        with self.assertRaises(s.Refused):
            s.preflight(self.session, self.serial, self.fastboot, self.attestation, 'yes')
        self.process.assert_not_called()

    def test_wrong_discovered_serial_stops(self):
        self.prepared()
        self.process.side_effect = None
        self.process.return_value = subprocess.CompletedProcess([], 0, 'OTHER\tfastboot\n', '')
        with self.assertRaises(s.Refused): self.preflight()
        self.assertEqual(self.process.call_count, 1)
        self.assertEqual(s.json_read(self.session / 'preflight.json')['state'], 'PREFLIGHT_FAILED')

    def test_preflight_timeout_preserved_no_retry(self):
        self.prepared()
        self.process.side_effect = subprocess.TimeoutExpired('mock', 10)
        with self.assertRaises(subprocess.TimeoutExpired): self.preflight()
        self.assertEqual(self.process.call_count, 1)
        self.assertEqual(s.json_read(self.session / 'preflight.json')['timeout_seconds'], 10)
        with self.assertRaises(FileExistsError): self.preflight()

    def test_health_stale_identity_boolean_and_thresholds(self):
        state = self.prepared()
        original = json.loads(json.dumps(self.manual))
        bads = [('battery_percent', 19.9), ('chip_celsius', 95), ('chip_celsius', True),
                ('boot_identity', 'other-boot'), ('observed_at', '2020-01-01T00:00:00+00:00')]
        for key, value in bads:
            self.manual = json.loads(json.dumps(original))
            self.manual['health'][key] = value
            self.save_manual()
            with self.subTest(key=key, value=value), self.assertRaises(s.Refused):
                s.review_attestation(self.attestation, state)
        self.manual = original
        self.manual['health'] = None
        self.save_manual()
        self.assertTrue(s.review_attestation(self.attestation, state)['health_status'].startswith('UNKNOWN'))
        self.manual['physical_cold_start_observation'] = True
        self.save_manual()
        with self.assertRaises(s.Refused): s.review_attestation(self.attestation, state)
        self.process.assert_not_called()

    def test_public_boot_stays_blocked_despite_manual_record(self):
        state = self.prepared()
        self.preflight()
        self.process.reset_mock()
        with self.assertRaisesRegex(s.Refused, 'lacks explicit human approval'): self.attempt(state)
        self.process.assert_not_called()
        self.assertFalse((self.session / 'boot-attempt.json').exists())

    def test_once_success_mock_only(self):
        state = self.prepared(trial=True)
        self.preflight()
        self.process.reset_mock()
        with self.subTest('production gate, IO mocked'):
            result = self.attempt(state)
            self.assertIn('NOT_KERNEL_OR_POWEROFF_VERIFIED', result['state'])
            with self.assertRaisesRegex(s.Refused, 'consumed'): self.attempt(state)
        self.assertEqual(self.process.call_count, 1)
        self.assertTrue(s.json_read(self.session / 'boot-attempt.json')['consumed_permanently'])

    def test_failed_boot_consumed_mock_only(self):
        state = self.prepared(trial=True)
        self.preflight()
        self.process.reset_mock()
        self.process.side_effect = None
        self.process.return_value = subprocess.CompletedProcess([], 1, 'partial', 'FAILED')
        with self.subTest('production gate, IO mocked'):
            with self.assertRaises(s.Refused): self.attempt(state)
            with self.assertRaisesRegex(s.Refused, 'consumed'): self.attempt(state)
        self.assertEqual(self.process.call_count, 1)
        self.assertEqual(s.json_read(self.session / 'boot-result.json')['returncode'], 1)

    def test_timeout_boot_consumed_mock_only(self):
        state = self.prepared(trial=True)
        self.preflight()
        self.process.reset_mock()
        def timeout(argv, **kwargs):
            self.assertTrue((self.session / 'boot-attempt.json').exists())
            raise subprocess.TimeoutExpired(argv, 60, output=b'partial transfer', stderr=b'timed out')
        self.process.side_effect = timeout
        with self.subTest('production gate, IO mocked'):
            with self.assertRaises(subprocess.TimeoutExpired): self.attempt(state)
            with self.assertRaisesRegex(s.Refused, 'consumed'): self.attempt(state)
        self.assertEqual(self.process.call_count, 1)
        self.assertTrue((self.session / 'boot-result.json').exists())

    def test_product_version_and_download_bounds(self):
        cases = [('product', 'other-device'), ('version-bootloader', ''),
                 ('max-download-size', 'unknown'), ('max-download-size', '1')]
        for number, (key, value) in enumerate(cases):
            self.session = self.root / ('session-' + str(number))
            self.prepared()
            def response(argv, **kwargs):
                result = self.observation(argv, **kwargs)
                if argv[3:] == ['getvar', key]:
                    result.stderr = '(bootloader) ' + key + ': ' + value + '\n'
                return result
            self.process.side_effect = response
            with self.subTest(key=key, value=value), self.assertRaises(s.Refused): self.preflight()
            self.assertEqual(s.json_read(self.session / 'preflight.json')['state'], 'PREFLIGHT_FAILED')

    def test_fastboot_executable_path_and_hash_pinned(self):
        state = self.prepared(trial=True)
        result = self.preflight()
        self.assertEqual(result['fastboot_sha256'], s.sha(self.fastboot.read_bytes()))
        self.process.reset_mock()
        other = self.root / 'other-fastboot.exe'
        other.write_bytes(self.fastboot.read_bytes())
        with self.assertRaisesRegex(s.Refused, 'path differs'):
            s.boot(self.session, self.serial, other, self.attestation,
                   'BOOT_ONCE ' + state['session_id'] + ' ' + self.serial)
        self.fastboot.write_bytes(b'changed executable')
        with self.assertRaisesRegex(s.Refused, 'executable changed'): self.attempt(state)
        self.process.assert_not_called()
        self.assertFalse((self.session / 'boot-attempt.json').exists())

    def test_valid_frame_survives_transport_error(self):
        payload = b'host fixture'
        frame = b'\nSMMU_RAM_BEGIN STATUS 12 ' + f'{s.zlib.crc32(payload):08x}'.encode() + b'\n' + payload + b'\nSMMU_RAM_END STATUS\n'
        device = Mock()
        device.read.side_effect = [frame, OSError('mock USB disconnect')]
        module = types.SimpleNamespace(Serial=Mock(return_value=device))
        with patch.dict(sys.modules, serial=module), patch.object(s.time, 'monotonic', side_effect=[0, 0, 0, 0.5]):
            result = s.receive_log('COM27', self.root / 'capture', 1, 'RECEIVE_ONLY_WITH_USB_CONTROLS COM27')
        self.assertTrue(result['decoded']['frame_integrity_ok'])
        self.assertEqual(result['capture']['state'], 'CAPTURE_TRANSPORT_ERROR')
        self.assertFalse(result['capture']['poweroff_confirmed'])
        self.assertFalse(result['decoded']['hardware_verified'])

    def test_trial_scope_binding_and_review_hash(self):
        state = self.prepared(trial=True)
        original = json.loads(json.dumps(self.manual))
        for key, value in [('scope', True), ('approval', 'yes'), ('acknowledgement', True),
                           ('route_review_sha256', '0' * 64), ('accepted_health_window_seconds', 301),
                           ('approved_at', '2020-01-01T00:00:00+00:00')]:
            self.manual = json.loads(json.dumps(original))
            self.manual['ram_trial'][key] = value
            self.save_manual()
            with self.subTest(key=key), self.assertRaises(s.Refused):
                s.trial_approval(s.review_attestation(self.attestation, state), state)
        self.process.assert_not_called()

    def test_unknown_health_cannot_approve_boot(self):
        state = self.prepared(trial=True)
        self.manual['health'] = None
        self.save_manual()
        self.preflight()
        self.process.reset_mock()
        with self.assertRaisesRegex(s.Refused, 'health unknown'): self.attempt(state)
        self.process.assert_not_called()

    def test_launch_error_consumes_before_attempt(self):
        state = self.prepared(trial=True)
        self.preflight()
        self.process.reset_mock()
        self.process.side_effect = OSError('mock missing executable')
        with self.assertRaises(OSError): self.attempt(state)
        with self.assertRaisesRegex(s.Refused, 'consumed'): self.attempt(state)
        self.assertEqual(self.process.call_count, 1)
        self.assertTrue((self.session / 'boot-attempt.json').exists())

    def test_wrong_getvar_serial_stops(self):
        self.prepared()
        def response(argv, **kwargs):
            result = self.observation(argv, **kwargs)
            if argv[3:] == ['getvar', 'serialno']:
                result.stderr = '(bootloader) serialno: DIFFERENT\n'
            return result
        self.process.side_effect = response
        with self.assertRaisesRegex(s.Refused, 'serial identity mismatch'): self.preflight()
        self.assertEqual(self.process.call_count, 3)

    def test_changed_bundle_after_preflight(self):
        state = self.prepared()
        self.preflight()
        self.process.reset_mock()
        (self.bundle / 'boot.img').write_bytes(b'changed')
        with self.subTest('production gate, IO mocked'):
            with self.assertRaises(s.Refused): self.attempt(state)
        self.process.assert_not_called()

    def test_marker_exclusive_before_process(self):
        state = self.prepared(trial=True)
        self.preflight()
        self.process.reset_mock()
        original = s.write_new
        def racing_marker(path, value):
            if Path(path).name == 'boot-attempt.json':
                Path(path).write_text('another contender reserved this session')
            return original(path, value)
        with self.subTest('production gate, IO mocked'), patch.object(s, 'write_new', side_effect=racing_marker):
            with self.assertRaises(FileExistsError): self.attempt(state)
        self.process.assert_not_called()
        self.assertTrue((self.session / 'boot-attempt.json').exists())

    def test_offline_log_decoder(self):
        payload = b'host fixture'
        framed = b'\nSMMU_RAM_BEGIN STATUS 12 ' + f'{s.zlib.crc32(payload):08x}'.encode() + b'\n' + payload + b'\nSMMU_RAM_END STATUS\n'
        capture = self.root / 'captured.bin'
        capture.write_bytes(framed)
        result = s.collect_log(capture, self.root / 'decoded.json')
        self.assertTrue(result['frame_integrity_ok'])
        self.assertFalse(result['hardware_verified'])
        self.assertFalse(result['serial_port_opened'])
        self.process.assert_not_called()

    def test_live_serial_mock_bounded_no_writes(self):
        device = Mock()
        device.read.return_value = b'fixture'
        module = types.SimpleNamespace(Serial=Mock(return_value=device))
        with patch.dict(sys.modules, serial=module), patch.object(s.time, 'monotonic', side_effect=[0, 0, 0, 2]):
            result = s.receive_log('COM27', self.root / 'capture', 1, 'RECEIVE_ONLY_WITH_USB_CONTROLS COM27')
        self.assertEqual(device.port, 'COM27')
        self.assertFalse(device.dtr)
        self.assertFalse(device.rts)
        device.open.assert_called_once_with()
        device.close.assert_called_once_with()
        device.write.assert_not_called()
        self.assertEqual(device.method_calls, [unittest.mock.call.open(), unittest.mock.call.read(4096), unittest.mock.call.close()])
        self.assertTrue(result['capture']['usb_control_writes_possible'])
        self.assertFalse(result['capture']['transport_hardware_verified'])
        self.process.assert_not_called()

    def test_live_serial_failure_preserves_capture(self):
        device = Mock()
        device.read.side_effect = [b'partial', OSError('mock disconnect')]
        module = types.SimpleNamespace(Serial=Mock(return_value=device))
        with patch.dict(sys.modules, serial=module), patch.object(s.time, 'monotonic', side_effect=[0, 0, 0, 0.5]):
            result = s.receive_log('COM27', self.root / 'capture', 1, 'RECEIVE_ONLY_WITH_USB_CONTROLS COM27')
        self.assertEqual(result['capture']['state'], 'CAPTURE_TRANSPORT_ERROR')
        self.assertEqual(result['capture']['error'], 'mock disconnect')
        self.assertFalse(result['capture']['poweroff_confirmed'])
        self.assertFalse(result['decoded']['frame_integrity_ok'])
        self.assertTrue((self.root / 'capture' / 'decoded.json').exists())
        self.assertEqual((self.root / 'capture' / 'capture.bin').read_bytes(), b'partial')
        device.close.assert_called_once()
        device.write.assert_not_called()

    def test_usb_unique_wait_and_ambiguity(self):
        device = Mock()
        device.read.return_value = b'fixture'
        module = types.SimpleNamespace(Serial=Mock(return_value=device))
        candidate = types.SimpleNamespace(device='COM27', vid=0x0525, pid=0xa4a7)
        other = types.SimpleNamespace(device='COM99', vid=0x9999, pid=0x1111)
        self.ports.side_effect = [[other], [other, candidate]]
        with patch.dict(sys.modules, serial=module), patch.object(s.time, 'monotonic', side_effect=[0, 0, 0, 0, 2]), patch.object(s.time, 'sleep'):
            s.receive_log('USB:0525:a4a7', self.root / 'capture', 1, 'RECEIVE_ONLY_WITH_USB_CONTROLS USB:0525:a4a7')
        self.assertEqual(device.port, 'COM27')
        device.write.assert_not_called()
        module.Serial.reset_mock()
        self.ports.side_effect = None
        self.ports.return_value = [candidate, candidate]
        with patch.dict(sys.modules, serial=module):
            with self.assertRaisesRegex(s.Refused, 'multiple'):
                s.receive_log('USB:0525:a4a7', self.root / 'ambiguous', 1, 'RECEIVE_ONLY_WITH_USB_CONTROLS USB:0525:a4a7')
        module.Serial.assert_not_called()

    def test_usb_wait_timeout_never_opens(self):
        module = types.SimpleNamespace(Serial=Mock())
        self.ports.return_value = []
        with patch.dict(sys.modules, serial=module), patch.object(s.time, 'monotonic', side_effect=[0, 31]):
            with self.assertRaisesRegex(s.Refused, 'wait bound'):
                s.receive_log('COM27', self.root / 'absent', 1, 'RECEIVE_ONLY_WITH_USB_CONTROLS COM27')
        module.Serial.assert_not_called()
        self.assertEqual((self.root / 'absent' / 'capture.bin').read_bytes(), b'')

    def test_serial_missing_dependency_or_permission_never_opens(self):
        with patch.dict(sys.modules, serial=None):
            with self.assertRaisesRegex(s.Refused, 'pyserial unavailable'):
                s.receive_log('COM27', self.root / 'capture', 1, 'RECEIVE_ONLY_WITH_USB_CONTROLS COM27')
        for port, duration, auth in [('COM27', 121, 'RECEIVE_ONLY_WITH_USB_CONTROLS COM27'),
                                     ('COM27', 1, 'yes'), ('/dev/ttyACM0', 1, 'yes')]:
            with self.assertRaises(s.Refused): s.receive_log(port, self.root / 'capture', duration, auth)
        self.process.assert_not_called()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence-dir', type=Path)
    args = parser.parse_args()
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests))
    text = stream.getvalue()
    print(text, end='')
    exitcode = 0 if result.wasSuccessful() else 1
    if args.evidence_dir:
        args.evidence_dir.mkdir(parents=True, exist_ok=False)
        s.write_new(args.evidence_dir / 'result.json', {
            'command': [sys.executable, '-I', *sys.argv], 'exitcode': exitcode,
            'at': s.now_text(), 'tests': result.testsRun, 'failures': len(result.failures),
            'errors': len(result.errors), 'phone_operations': 0, 'serial_opens_real': 0,
            'verification_level': 'HOST_SYNTHETIC_ALL_SUBPROCESS_AND_SERIAL_MOCKED',
            'production_boot_blockers': list(s.BOOT_BLOCKERS),
            'sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in
                       (Path(__file__), Path(s.__file__), Path(s.pack.__file__), Path(s.frames.__file__))}})
        with (args.evidence_dir / 'host-tests.log').open('x', encoding='utf-8') as output:
            output.write(text)
    raise SystemExit(exitcode)
