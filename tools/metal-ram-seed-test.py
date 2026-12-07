#!/usr/bin/env python3
"""Host tests for local recovery of an interrupted/overlapping RAM-only log stream."""
import base64
import hashlib
from pathlib import Path
import random
import runpy
import struct
import tempfile
import unittest
import zlib

seed = runpy.run_path(str(Path(__file__).with_name("metal-ram-seed.py")))
KEY = b"0123456789abcdef" * 2
DATA = b"HMCS" + random.Random(630).randbytes(1024)


def entry(key=KEY, data=DATA):
    return key + struct.pack("<I", len(data)) + data


def records(wire):
    digest = hashlib.sha256(wire).hexdigest().encode()
    return [b"[console]: hmseed1 %s %d %d %s\n" %
            (digest, len(wire), i, base64.b64encode(wire[i:i+192]))
            for i in range(0, len(wire), 192)]


class SeedTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.logs = [self.folder / name for name in ("live.1", "run.log")]
        self.out = self.folder / "seed"
        self.lines = records(zlib.compress(entry()))

    def install(self, first, second=()):
        for path, lines in zip(self.logs, (first, second)):
            path.write_bytes(b"".join(lines))
        return seed["install"](self.logs, self.out)

    def test_overlapping_reordered_snapshots(self):
        key2 = b"a" * 32
        wire = zlib.compress(entry() + entry(key2))
        lines = records(wire)
        self.assertEqual(self.install(lines[2:][::-1], lines[:3]),
                         (2, hashlib.sha256(wire).hexdigest()))
        for key in (KEY, key2):
            self.assertEqual((self.out / (key.decode()+".stage")).read_bytes(), DATA)
        with self.assertRaises(ValueError):
            self.install(lines)
        self.assertEqual(len(list(self.out.iterdir())), 2)

    def test_incomplete_or_mixed(self):
        for lines in ([], self.lines[1:], self.lines[:-1],
                      self.lines + records(zlib.compress(entry(b"b" * 32)))):
            with self.subTest(lines=len(lines)), self.assertRaises(ValueError):
                self.install(lines)
            self.assertFalse(self.out.exists())

    def test_conflict_or_wrong_digest(self):
        line = self.lines[-1]
        changed = line[:line.rindex(b" ")+1] + base64.b64encode(b"x" * len(base64.b64decode(line.split()[-1]))) + b"\n"
        for lines in (self.lines + [changed], self.lines[:-1] + [changed]):
            with self.assertRaises(ValueError):
                self.install(lines)
            self.assertFalse(self.out.exists())

    def test_invalid_archive(self):
        for raw in (b"", entry()[:-1], entry()*2, entry(b"../" + b"a"*29),
                    entry(data=b"invalid"), entry(data=b"HMCS"+bytes(1 << 20)),
                    bytes(seed["MAX_RAW"] + 1)):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                self.install(records(zlib.compress(raw)))
            self.assertFalse(self.out.exists())

    def test_bad_compression(self):
        for wire in (b"unexpected", zlib.compress(entry())[:-1], zlib.compress(entry()) + b"tail"):
            with self.assertRaises((ValueError, zlib.error)):
                self.install(records(wire))
            self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
