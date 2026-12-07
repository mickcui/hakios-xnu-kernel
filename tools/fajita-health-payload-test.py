#!/usr/bin/env python3
"""Host fixtures only; exercises the real mkpayload CLI and health packager."""
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('health_payload', Path(__file__).with_name('fajita-health-payload.py'))
hp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hp)


class PayloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='health-host-fixture-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.kernel = self.base / 'fixture-kernel'
        self.root = self.base / 'fixture-root'
        self.loader = self.base / 'fixture-loader'
        self.policy = self.base / 'fixture-policy'
        for path in (self.kernel, self.root, self.loader, self.policy):
            path.write_bytes(b'\xcf\xfa\xed\xfe' + path.name.encode() * 20)
        self.kh, self.rh = hp.sha256(self.kernel), hp.sha256(self.root)
        # Production pins are never relaxed on disk. These are isolated fixtures,
        # not a claim that a synthetic kernel/root/loader is safe on a phone.
        for name, value in (('ROOT_SHA256', self.rh),
                            ('LOADER_SHA256', hp.sha256(self.loader)),
                            ('POLICY_SHA256', hp.sha256(self.policy))):
            p = patch.object(hp, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.output = self.base / 'new-output'

    def pack(self, **changes):
        args = dict(kernel=self.kernel, kernel_hash=self.kh, root=self.root,
                    root_hash=self.rh, loader=self.loader, policy=self.policy,
                    output=self.output, epoch='1794700800', version='health-host-fixture')
        args.update(changes)
        return hp.package(**args)

    def test_real_api_exact_and_repeatable(self):
        before = [hp.sha256(p) for p in (self.kernel, self.root, self.loader, self.policy)]
        report = self.pack()
        second = self.pack(output=self.base / 'second-output')
        self.assertEqual(report['payload_sha256'], second['payload_sha256'])
        self.assertEqual(before, [hp.sha256(p) for p in (self.kernel, self.root, self.loader, self.policy)])
        entries = hp.parse_payload((self.output / 'health-local-only.xnup').read_bytes())
        self.assertEqual(entries['kernel'], self.kernel.read_bytes())
        self.assertEqual(entries['ramdisk'], self.root.read_bytes())
        self.assertEqual(entries['cmdline'], (report['payload_cmdline'] + '\0').encode())
        self.assertEqual(entries['kernel.ver'], b'health-host-fixture\0')
        self.assertIsNone(report['system_image'])
        self.assertTrue(report['requires_no_resident_system_image'])
        self.assertEqual(json.loads((self.output / 'packaging-process.json').read_text())['exit_code'], 0)

    def test_bad_arguments_fail_before_output(self):
        bad = ('cam=1', 'cam_power=1', 'gpu=1', 'adsp=1', 'sound=1', 'mic=1',
               'modem=1', 'wifi=0', 'bt=1', 'haptic=1', 'torch=1', 'ufs=2',
               'ufs_write=0', 'apfs_write=1', 'root_apfs=ufs_darwin', 'rd=disk0',
               'var_store=1', 'health_diag=2', 'loader_return_after=120',
               'battery_stop=0', 'thermal_stop=0', 'hello_wait=0', 'epoch=1',
               'gpu=0', 'unrecognized=1', 'bad\targ=1', 'bad\narg=1')
        for token in bad:
            with self.subTest(token=token), self.assertRaises(ValueError):
                self.pack(args=hp.HEALTH_ARGS + ' ' + token)
        for token in hp.HEALTH_ARGS.split():
            with self.subTest(missing=token), self.assertRaises(ValueError):
                self.pack(args=' '.join(t for t in hp.HEALTH_ARGS.split() if t != token))
        self.assertFalse(self.output.exists())

    def test_bad_hashes_fail_before_output(self):
        for key in ('kernel_hash', 'root_hash'):
            for value in ('0' * 64, 'bad', 'A' * 64):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.pack(**{key: value})
        with self.assertRaisesRegex(ValueError, 'old linkcheck'):
            self.pack(kernel_hash=hp.OLD_LINKCHECK_SHA256)
        for path in (self.kernel, self.root, self.loader, self.policy):
            old = path.read_bytes()
            path.write_bytes(old + b'changed')
            with self.subTest(changed=path.name), self.assertRaises(ValueError):
                self.pack()
            path.write_bytes(old)
        self.assertFalse(self.output.exists())

    def test_output_exclusive_and_parent_required(self):
        self.output.mkdir()
        keep = self.output / 'do-not-overwrite'
        keep.write_bytes(b'keep')
        with self.assertRaises(ValueError):
            self.pack()
        self.assertEqual(keep.read_bytes(), b'keep')
        with self.assertRaises(ValueError):
            self.pack(output=self.base / 'missing-parent' / 'new')

    def test_epoch_and_version_validation(self):
        for value in ('0', '1794700800\n', ' 1794700800', '17947008000', '-1794700800'):
            with self.subTest(epoch=value), self.assertRaises(ValueError):
                self.pack(epoch=value)
        for value in ('', 'version cam=1', 'x\0', 'x' * 81, '非ascii'):
            with self.subTest(version=value), self.assertRaises(ValueError):
                self.pack(version=value)
        self.assertFalse(self.output.exists())

    def test_payload_corruption_rejected(self):
        report = self.pack()
        path = self.output / 'health-local-only.xnup'
        raw = path.read_bytes()
        for changed in (b'NOPE' + raw[4:], raw[:-1], raw + b'\0',
                        raw[:28] + struct.pack('<I', 1) + raw[32:]):
            with self.assertRaises(ValueError):
                hp.parse_payload(changed)
        corrupt = bytearray(raw)
        corrupt[32] ^= 1
        path.write_bytes(corrupt)
        with self.assertRaisesRegex(ValueError, 'embedded kernel hash'):
            hp.verify_payload(path, self.kh, self.rh, report['payload_cmdline'], 'health-host-fixture')

    def test_packaging_failure_preserves_evidence(self):
        failure = type('Result', (), dict(returncode=3, stdout='', stderr='fixture-failure'))()
        with patch.object(hp.subprocess, 'run', return_value=failure):
            with self.assertRaises(RuntimeError):
                self.pack()
        self.assertEqual(json.loads((self.output / 'packaging-process.json').read_text())['exit_code'], 3)
        self.assertFalse((self.output / 'manifest.json').exists())

    def test_post_packaging_input_change_rejected(self):
        run = hp.subprocess.run
        def change_input(*args, **kwargs):
            result = run(*args, **kwargs)
            self.kernel.write_bytes(self.kernel.read_bytes() + b'change')
            return result
        with patch.object(hp.subprocess, 'run', side_effect=change_input):
            with self.assertRaises(ValueError):
                self.pack()
        self.assertFalse((self.output / 'manifest.json').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
