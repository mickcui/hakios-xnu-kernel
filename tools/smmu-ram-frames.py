#!/usr/bin/env python3
"""Offline decoder for captured PID1 logs. Never opens a serial port or sends data."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import zlib

MAX_LOG = 16 * 1024 * 1024
MARK = b'\nSMMU_RAM_BEGIN '
HEADER = re.compile(rb'\nSMMU_RAM_BEGIN (A_INFO|STATUS) ([1-9][0-9]{0,3}) ([0-9a-f]{8})\n')


def decode(data):
    if len(data) > MAX_LOG:
        raise ValueError('log exceeds size bound')
    frames, errors, pos = [], [], 0
    while True:
        start = data.find(MARK, pos)
        if start < 0:
            break
        match = HEADER.match(data, start)
        if not match:
            errors.append({'offset': start, 'reason': 'invalid_or_partial_header'})
            pos = start + len(MARK)
            continue
        tag = match[1].decode('ascii')
        size = int(match[2])
        end = match.end() + size
        footer = b'\nSMMU_RAM_END ' + match[1] + b'\n'
        if size > (2047 if tag == 'A_INFO' else 4096):
            reason = 'oversize_payload'
        elif end + len(footer) > len(data):
            reason = 'truncated_frame'
        elif data[end:end+len(footer)] != footer:
            reason = 'footer_mismatch'
        elif zlib.crc32(data[match.end():end]) != int(match[3], 16):
            reason = 'crc_mismatch'
        else:
            payload = data[match.end():end]
            frames.append({'offset': start, 'tag': tag, 'length': size,
                           'sha256': hashlib.sha256(payload).hexdigest(),
                           'payload_hex': payload.hex()})
            pos = end + len(footer)
            continue
        errors.append({'offset': start, 'reason': reason})
        pos = match.end()
    return {'frames': frames, 'errors': errors,
            'frame_integrity_ok': bool(frames) and not errors,
            'a_schema_validated': False, 'hardware_verified': False,
            'poweroff_confirmed': False, 'boot_authorized': False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('log', type=Path)
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args()
    with args.log.open('rb') as stream:
        result = decode(stream.read(MAX_LOG + 1))
    args.out.mkdir(parents=True, exist_ok=False)
    for number, frame in enumerate(result['frames']):
        (args.out / f'{number:03d}-{frame["tag"]}.bin').write_bytes(bytes.fromhex(frame['payload_hex']))
    (args.out / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({'frames': len(result['frames']), 'errors': result['errors']}))
    return 0 if result['frame_integrity_ok'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
