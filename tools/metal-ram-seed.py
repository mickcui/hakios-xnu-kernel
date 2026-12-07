#!/usr/bin/env python3
"""Recover the stage seed from one metal_ram_export run and its overlapping live logs."""
import argparse
import base64
import hashlib
import os
from pathlib import Path
import re
import tempfile
import zlib


CHUNK = 192
MAX_WIRE = 2 << 20
MAX_RAW = 16 << 20
RECORD = re.compile(rb"hmseed1 ([0-9a-f]{64}) ([0-9]{1,7}) ([0-9]{1,7}) ([A-Za-z0-9+/=]{1,256})$")


def recover(logs):
    identity = None
    parts = {}
    for log in logs:
        with log.open("rb") as stream:
            for line in iter(lambda: stream.readline(65536), b""):
                record = RECORD.search(line.rstrip(b"\r\n"))
                if not record:
                    continue
                digest, length, offset, encoded = record.groups()
                length, offset = int(length), int(offset)
                if not 0 < length <= MAX_WIRE or offset >= length or offset % CHUNK:
                    raise ValueError("invalid chunk bounds")
                part = base64.b64decode(encoded, validate=True)
                if len(part) != min(CHUNK, length - offset):
                    raise ValueError("truncated chunk")
                if identity is not None and identity != (digest, length):
                    raise ValueError("logs contain different exports")
                identity = digest, length
                if parts.setdefault(offset, part) != part:
                    raise ValueError("conflicting chunks at offset %d" % offset)
    if identity is None:
        raise ValueError("no hmseed1 records")
    digest, length = identity
    if len(parts) != (length + CHUNK - 1) // CHUNK:
        raise ValueError("incomplete export: supply the live snapshots from the same run")
    wire = b"".join(parts[i] for i in range(0, length, CHUNK))
    if hashlib.sha256(wire).hexdigest().encode() != digest:
        raise ValueError("export SHA-256 mismatch")
    decoder = zlib.decompressobj()
    raw = decoder.decompress(wire, MAX_RAW + 1)
    if len(raw) > MAX_RAW or not decoder.eof or decoder.unused_data:
        raise ValueError("invalid or oversized compressed snapshot")
    return raw, digest.decode()


def stages(raw):
    pos = 0
    files = {}
    while pos < len(raw):
        key = raw[pos:pos + 32]
        size = int.from_bytes(raw[pos + 32:pos + 36], "little")
        pos += 36
        if not re.fullmatch(b"[a-f0-9]{32}", key) or not 4 < size <= 1 << 20 or pos + size > len(raw):
            raise ValueError("invalid stage name or length")
        if key in files or len(files) >= 1024 or raw[pos:pos + 4] != b"HMCS":
            raise ValueError("duplicate, excessive or non-HMCS stage")
        files[key] = memoryview(raw)[pos:pos + size]
        pos += size
    if not files:
        raise ValueError("empty seed")
    return files


def install(logs, out):
    if os.path.lexists(out):
        raise ValueError("output already exists: %s" % out)
    raw, digest = recover(logs)
    files = stages(raw)
    # Validate the full snapshot before publishing even its first stage.
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        ready = Path(temp) / "seed"
        ready.mkdir()
        for key, data in files.items():
            (ready / (key.decode() + ".stage")).write_bytes(data)
        ready.rename(out)
    return len(files), digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="new seed directory in an existing parent")
    parser.add_argument("logs", nargs="+", type=Path, help="local main/live logs of one trusted diagnostic run")
    args = parser.parse_args()
    try:
        count, digest = install(args.logs, args.out)
    except (OSError, ValueError, zlib.error) as exc:
        parser.exit(1, f"metal-ram-seed: {exc}\n")
    print(f"{count} stages, compressed snapshot SHA-256 {digest}")


if __name__ == "__main__":
    main()
