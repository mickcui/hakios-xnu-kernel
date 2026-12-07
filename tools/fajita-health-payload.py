#!/usr/bin/env python3
"""Host-only, frozen 60-second health XNUP packaging. No device/USB/network API.

Use python -I. Output directory MUST NOT exist. This is local preparation, not
permission to run. The raw mockfs root requires a fresh loader with NO resident
system image; do not upload system.apfs. A hardware run needs separate consent.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
LOADER_SHA256 = '837dc5ebf6a6e27b1ade46dd0b9633fb6466640d54bfc67c1ffe54358a2b2496'
POLICY_SHA256 = 'af518043fc21999a5b841f672dac9669e2a3e838166295d5ec51b7bb5292bf39'
ROOT_SHA256 = 'a8afc4af0d8efd4ddba07f63db04126b34f4b00286a66877f821619d84d222e1'
OLD_LINKCHECK_SHA256 = 'cd8d5aca602cf852f522a1870e549bbaf6c3e77cef20d4350c6c19dc38502f0f'
# An exact allowlist, stricter than the generic loader's storage/radio denylist.
HEALTH_ARGS = ('bootcpu=7 cpus=8 ddr=0 gpu=0 cpufreq=0 touchscreen=0 cam=0 '
               'thermal=1 thermal_stop=95 battery=1 battery_bq=1 battery_stop=20 '
               'battery_stop_poll=5 ufs=0 health_diag=1 hello_wait=120')
# tools/mkubootimg.py PAYLOAD_MAX and the loader's advertised max-download-size.
PAYLOAD_MAX = 0x04000000 - 0x100000


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def check_hash(path, expected):
    if not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('expected SHA256 must be 64 lowercase hex digits')
    if not Path(path).is_file() or sha256(path) != expected:
        raise ValueError('input SHA256 mismatch: ' + str(path))


def command_line(epoch, args):
    if args != HEALTH_ARGS:
        raise ValueError('arguments differ from frozen health allowlist')
    if not re.fullmatch(r'[1-9][0-9]{9}', str(epoch)):
        raise ValueError('epoch must be an explicit ten-digit Unix timestamp')
    return f'loader_return_after=60 epoch={epoch} sb_delay=8 {args}'


def full_line_model(cmdline, version):
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,80}', version):
        raise ValueError('unsafe or oversized kernel version metadata')
    # This is a LENGTH MODEL, not a real battery mailbox address. 64 extra
    # characters cover optional serial/watchdog prefixes in the saved source.
    result = ('debug=0x8 rd=md0 battery_shared_pa=0x' + '0' * 16 +
              ' hakios_kver=' + version + ' ' + cmdline)
    if len(result) + 64 > 607:
        raise ValueError('command line lacks conservative loader prefix headroom')
    return result


def parse_payload(raw):
    if len(raw) < 32 or len(raw) > PAYLOAD_MAX:
        raise ValueError('XNUP size outside loader bounds')
    magic, length = struct.unpack_from('<II', raw)
    if magic != 0x50554e58 or length != len(raw) - 8:
        raise ValueError('XNUP magic/length mismatch')
    entries, offset = {}, 8
    while offset + 24 <= len(raw):
        name, size, reserved = struct.unpack_from('<16sII', raw, offset)
        offset += 24
        if name == b'\0' * 16:
            if size or reserved or offset != len(raw):
                raise ValueError('invalid terminator/trailing bytes')
            return entries
        if b'\0' not in name or any(name[name.index(0):]):
            raise ValueError('noncanonical entry name')
        name = name.split(b'\0', 1)[0].decode('ascii')
        padded = size + (-size) % 16
        if reserved or name in entries or offset + padded > len(raw):
            raise ValueError('invalid/duplicate/truncated entry')
        entries[name] = raw[offset:offset + size]
        if any(raw[offset + size:offset + padded]):
            raise ValueError('nonzero XNUP padding')
        offset += padded
    raise ValueError('missing XNUP terminator')


def verify_payload(path, kernel_hash, root_hash, cmdline, version):
    raw = Path(path).read_bytes()
    entries = parse_payload(raw)
    if set(entries) != {'kernel', 'ramdisk', 'cmdline', 'kernel.ver'}:
        raise ValueError('unexpected or missing XNUP entries')
    for name, expected in (('kernel', kernel_hash), ('ramdisk', root_hash)):
        if hashlib.sha256(entries[name]).hexdigest() != expected:
            raise ValueError('embedded ' + name + ' hash mismatch')
    if entries['cmdline'] != cmdline.encode('ascii') + b'\0':
        raise ValueError('embedded command line differs')
    if entries['kernel.ver'] != version.encode('ascii') + b'\0':
        raise ValueError('embedded kernel version differs')
    return len(raw)


def package(kernel, kernel_hash, root, root_hash, loader, policy, output,
            epoch, version, args=HEALTH_ARGS):
    kernel, root, loader, policy, output = map(Path, (kernel, root, loader, policy, output))
    cmdline = command_line(epoch, args)
    model = full_line_model(cmdline, version)
    if kernel_hash == OLD_LINKCHECK_SHA256:
        raise ValueError('old linkcheck kernel is not the new diagnostic kernel')
    if root_hash != ROOT_SHA256:
        raise ValueError('root is not the audited no-jobs raw hello root')
    inputs = ((kernel, kernel_hash), (root, root_hash),
              (loader, LOADER_SHA256), (policy, POLICY_SHA256))
    for path, expected in inputs:
        check_hash(path, expected)
    for path in (kernel, root):
        with path.open('rb') as stream:
            if stream.read(4) != b'\xcf\xfa\xed\xfe':
                raise ValueError('kernel/root is not a Mach-O image')
    # Include entry headers, padding, terminator, command line and metadata.
    size = 8 + 24 + sum(24 + ((n + 15) // 16) * 16 for n in
                        (kernel.stat().st_size, root.stat().st_size,
                         len(cmdline) + 1, len(version) + 1))
    if size > PAYLOAD_MAX:
        raise ValueError('payload would exceed loader capacity')
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError('output must be a new directory below an existing parent')
    output.mkdir()  # exclusive creation; preserve partial evidence on failure
    payload = output / 'health-local-only.xnup'
    tool = REPO / 'xnuloader/mkpayload.py'
    tool_hash = sha256(tool)
    command = [sys.executable, '-I', str(tool), '-o', str(payload),
               'kernel=' + str(kernel.resolve()), 'ramdisk=' + str(root.resolve()),
               '--cmdline', cmdline, '--kernel-version', version]
    result = subprocess.run(command, cwd=REPO, text=True, capture_output=True)
    (output / 'packaging-process.json').write_text(json.dumps({
        'command': command, 'exit_code': result.returncode,
        'stdout': result.stdout, 'stderr': result.stderr}, indent=2) + '\n', encoding='utf-8')
    if result.returncode:
        raise RuntimeError('existing mkpayload API failed; see packaging-process.json')
    actual_size = verify_payload(payload, kernel_hash, root_hash, cmdline, version)
    if actual_size != size:
        raise ValueError('unexpected XNUP size')
    for path, expected in inputs:
        check_hash(path, expected)
    check_hash(tool, tool_hash)
    report = {
        'state': 'local-preparation-only-not-authorized-for-phone',
        'phone_commands_issued': 0, 'requested_runtime_seconds': 60,
        'partition_writes_allowed': False, 'system_image': None,
        'requires_no_resident_system_image': True,
        'root_kind': 'raw Mach-O mockfs /sbin/launchd; no APFS or launchd jobs',
        'hello_wait_seconds': 120,
        'inputs': [{'path': str(p.resolve()), 'sha256': h} for p, h in inputs],
        'mkpayload_sha256': tool_hash, 'payload_sha256': sha256(payload),
        'payload_bytes': actual_size, 'payload_cmdline': cmdline,
        'kernel_version_metadata': version,
        'kernel_version_scope': 'caller-provided build label; kernel identity is SHA256',
        'policy_test_input': model, 'estimated_full_cmdline_chars': len(model),
        'additional_prefix_reserve_chars': 64, 'max_cmdline_chars': 607,
        'policy_scope': 'saved preprocessed source only; separate host C test required; not binary/source equivalence proof',
        'limitations': ['No target execution or hardware safety proof',
                        'Loader return at 60 seconds is requested, not a hardware watchdog',
                        'hello may exit/panic if bootargs sysctl fails; otherwise exits after 120 seconds if return fails; either is FAILURE',
                        'Reviewed md0 path resolves RAM or panics; historical allocation-failure setconf path still selects sd0a, so no absolute no-fallback claim',
                        'A real run requires fresh consent, physical cold boot, actual loader state/args and health checks',
                        'Do not upload this preparation payload; regenerate with a fresh epoch for an authorized run'],
    }
    (output / 'manifest.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ('kernel', 'root', 'loader', 'policy-source', 'output-dir'):
        ap.add_argument('--' + name, type=Path, required=True)
    for name in ('kernel-sha256', 'root-sha256', 'kernel-version', 'epoch'):
        ap.add_argument('--' + name, required=True)
    ap.add_argument('--args', default=HEALTH_ARGS)
    a = ap.parse_args()
    try:
        r = package(a.kernel, a.kernel_sha256, a.root, a.root_sha256, a.loader,
                    a.policy_source, a.output_dir, a.epoch, a.kernel_version, a.args)
    except (ValueError, OSError, RuntimeError) as exc:
        ap.exit(1, 'REFUSED: ' + str(exc) + '\n')
    print('PASS: local XNUP verified,', r['payload_bytes'], 'bytes; no phone contacted')


if __name__ == '__main__':
    main()
