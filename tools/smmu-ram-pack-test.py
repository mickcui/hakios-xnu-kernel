#!/usr/bin/env python3
"""Offline synthetic container and captured-frame tests; no hardware IO."""
import copy
import gzip
import importlib.util
from pathlib import Path
import struct
import unittest
import zlib


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


p = load('smmu-ram-pack')
f = load('smmu-ram-frames')


def elf():
    data = bytearray(512)
    data[:6] = b'\x7fELF\x02\x01'
    struct.pack_into('<HH', data, 16, 2, 183)
    struct.pack_into('<Q', data, 32, 64)
    struct.pack_into('<HH', data, 54, 56, 1)
    struct.pack_into('<II6Q', data, 64, 1, 5, 0, 0x400000, 0, 512, 512, 4096)
    data[256:256+len(p.RELEASE)] = p.RELEASE.encode()
    return bytes(data)


def frame(payload=b'example', tag=b'STATUS'):
    return b'\nSMMU_RAM_BEGIN ' + tag + f' {len(payload)} {zlib.crc32(payload):08x}\n'.encode() + payload + b'\nSMMU_RAM_END ' + tag + b'\n'


class Tests(unittest.TestCase):
    def test_static_elf(self):
        p.static_aarch64(elf())
        for offset, fmt, values in [(16, '<H', (3,)), (18, '<H', (62,)),
                                    (32, '<Q', (99999,)), (54, '<H', (8,)),
                                    (56, '<H', (0,)), (64, '<I', (2,)),
                                    (64, '<I', (3,)), (64, '<I', (0,)),
                                    (96, '<Q', (513,)), (104, '<Q', (1,))]:
            data = bytearray(elf()); struct.pack_into(fmt, data, offset, *values)
            with self.subTest(offset=offset, values=values), self.assertRaises(p.AdmissionError):
                p.static_aarch64(data)
        for data in (b'', elf()[:63], b'x' * 512, elf()[:119]):
            with self.assertRaises(p.AdmissionError): p.static_aarch64(data)

    def test_archive(self):
        raw, packed = p.make_initramfs(elf())
        self.assertEqual(gzip.decompress(packed), raw)
        self.assertEqual(p.make_initramfs(elf()), (raw, packed))
        self.assertEqual(len(p.validate_archive(raw, elf())), 8)
        for data in (raw[:-512], raw + b'x', raw + b'\0',
                     p.cpio_entry('unexpected', 0) + raw):
            with self.assertRaises(p.AdmissionError): p.validate_archive(data, elf())
        for offset in (6, 14, 22, 30, 38, 46, 70, 102, 113):
            data = bytearray(raw); data[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                p.validate_archive(data, elf())
        for name in ('/init', '../init', 'dev/../init', 'x\0y', ''):
            with self.assertRaises(p.AdmissionError): p.cpio_entry(name, 0)
        with self.assertRaises(p.AdmissionError): p.make_initramfs(elf().replace(p.RELEASE.encode(), b'x' * len(p.RELEASE)))

    def test_android(self):
        for size in (1, 4095, 4096, 4097):
            for length in (0, 511, 512, 1534):
                data = p.make_android_v0(b'k' * size, b'r' * size, 'a' * length)
                parsed = p.inspect_android_v0(data)
                self.assertEqual(parsed['kernel'], b'k' * size)
                self.assertEqual(parsed['ramdisk'], b'r' * size)
                self.assertEqual(parsed['cmdline'], 'a' * length)
                self.assertFalse(parsed['boot_authorized'])
        data = p.make_android_v0(b'kernel', b'ramdisk')
        for offset in (0, 8, 12, 36, 40, 48, 576, 1632, 4096, 4103, 8192):
            bad = bytearray(data); bad[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(p.AdmissionError): p.inspect_android_v0(bad)
        for bad in (data[:-1], data + b'\0', b''):
            with self.assertRaises(p.AdmissionError): p.inspect_android_v0(bad)
        for text in ('x' * 1535, 'x\0y', '中文'):
            with self.assertRaises(p.AdmissionError): p.make_android_v0(b'k', b'r', text)

    def test_gate(self):
        proof = dict(blocking_findings=[], software_checks_passed=True, phone_boot_eligible=True,
                     resolved_config_sha256='a' * 64, derived_dtb_sha256='b' * 64)
        kernel = dict(kernel_release=p.RELEASE, config_sha256='a' * 64,
                      artifacts={'sdm845-oneplus-fajita.dtb': {'sha256': 'b' * 64}})
        init = dict(kernel_release=p.RELEASE)
        good = p.profile_gate(proof, kernel, init)
        self.assertEqual(good['state'], 'SOFTWARE_PACKAGING_CANDIDATE')
        self.assertFalse(good['boot_authorized'])
        for key in proof:
            bad = copy.deepcopy(proof)
            if key == 'blocking_findings': bad[key] = [{'id': 'GCC_CAMERA_AHB_CRITICAL'}]
            else: bad.pop(key)
            self.assertEqual(p.profile_gate(bad, kernel, init)['state'], 'BLOCKED_SAFETY')
        for bad in ({}, dict(kernel_release='wrong'), dict(kernel, config_sha256='c' * 64)):
            self.assertEqual(p.profile_gate(proof, bad, init)['state'], 'BLOCKED_SAFETY')
        for bad in (None, [], {}):
            with self.assertRaises(p.AdmissionError): p.profile_gate(bad, kernel, init)

    def test_frames(self):
        good = frame()
        self.assertTrue(f.decode(b'kernel noise' + good)['frame_integrity_ok'])
        self.assertEqual(len(f.decode(good + good)['frames']), 2)
        self.assertFalse(f.decode(b'')['frame_integrity_ok'])
        for data in (good[:-1], good.replace(b'example', b'Example'),
                     good.replace(b'END STATUS', b'END A_INFO'),
                     good.replace(b' 7 ', b' 9999 '), good[:25]):
            self.assertTrue(f.decode(data)['errors'])
        self.assertEqual(len(f.decode(good[:-4] + good)['frames']), 1)
        payload = b'embedded' + frame()
        self.assertEqual(len(f.decode(frame(payload))['frames']), 1)
        self.assertFalse(f.decode(good)['poweroff_confirmed'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
