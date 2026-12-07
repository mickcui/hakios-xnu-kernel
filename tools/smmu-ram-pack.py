#!/usr/bin/env python3
"""Offline RAM-initramfs/container builder with a fail-closed profile gate.
No USB/SSH/fastboot execution, installation or permission override options.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import stat
import struct
import re

RELEASE = '6.14.0-rc5-sdm845-smmu-ram-20261114'
CMDLINE = ('console=ttyMSM0,115200 rdinit=/init arm_smmu.sw_state=1 smmu_ram_diag=1 '
           'panic=0 clk_ignore_unused regulator_ignore_unused pd_ignore_unused')
MAX_INIT = 16 * 1024 * 1024
MAX_KERNEL = 64 * 1024 * 1024
PAGE = 4096


class AdmissionError(ValueError):
    pass


def static_aarch64(data):
    if not 64 <= len(data) <= MAX_INIT or data[:6] != b'\x7fELF\x02\x01':
        raise AdmissionError('init must be a bounded ELF64 little-endian file')
    kind, machine = struct.unpack_from('<HH', data, 16)
    if kind != 2 or machine != 183:
        raise AdmissionError('init must be an AArch64 ET_EXEC static executable')
    phoff = struct.unpack_from('<Q', data, 32)[0]
    phsize, count = struct.unpack_from('<HH', data, 54)
    if phsize != 56 or not 1 <= count <= 128 or phoff + phsize * count > len(data):
        raise AdmissionError('invalid program header envelope')
    loads = 0
    for n in range(count):
        kind, flags, offset, addr, _, filesz, memsz, align = struct.unpack_from('<II6Q', data, phoff + n * phsize)
        if kind in (2, 3):
            raise AdmissionError('init must not have PT_DYNAMIC or PT_INTERP')
        if offset + filesz > len(data):
            raise AdmissionError('segment outside ELF file')
        if kind == 1:
            loads += 1
            if filesz > memsz:
                raise AdmissionError('invalid load segment size')
    if not loads:
        raise AdmissionError('ELF has no load segment')


def cpio_entry(name, mode, data=b'', ino=1, rdev=(0, 0)):
    if not name or name.startswith('/') or '..' in name.split('/') or '\0' in name:
        raise AdmissionError('unsafe archive name')
    encoded = name.encode('ascii') + b'\0'
    fields = (ino, mode, 0, 0, 1, 0, len(data), 0, 0, rdev[0], rdev[1], len(encoded), 0)
    header = b'070701' + b''.join(f'{value:08x}'.encode() for value in fields)
    prefix = header + encoded
    prefix += b'\0' * (-len(prefix) % 4)
    return prefix + data + b'\0' * (-len(data) % 4)


def make_initramfs(init):
    static_aarch64(init)
    if RELEASE.encode() not in init:
        raise AdmissionError('init release marker does not match the fixed profile')
    records = []
    for number, name in enumerate(('dev', 'proc', 'sys', 'run', 'tmp'), 1):
        records.append(cpio_entry(name, stat.S_IFDIR | (0o1777 if name == 'tmp' else 0o755), ino=number))
    records.append(cpio_entry('dev/console', stat.S_IFCHR | 0o600, ino=6, rdev=(5, 1)))
    records.append(cpio_entry('init', stat.S_IFREG | 0o755, init, ino=7))
    records.append(cpio_entry('TRAILER!!!', 0, ino=8))
    archive = b''.join(records)
    archive += b'\0' * (-len(archive) % 512)
    return archive, gzip.compress(archive, compresslevel=9, mtime=0)


def inspect_newc(data):
    if not data or len(data) > MAX_INIT + 65536:
        raise AdmissionError('invalid cpio size')
    result, pos = [], 0
    while pos < len(data):
        if data[pos:] == b'\0' * (len(data) - pos):
            break
        if data[pos:pos+6] != b'070701' or pos + 110 > len(data):
            raise AdmissionError('invalid newc header')
        try:
            fields = [int(data[pos+6+i*8:pos+14+i*8], 16) for i in range(13)]
        except ValueError as error:
            raise AdmissionError('invalid newc integer') from error
        if fields[1] > 0xffff:
            raise AdmissionError('newc mode outside permitted range')
        namesz, size = fields[11], fields[6]
        start = pos + 110
        if not 1 <= namesz <= 128 or start + namesz > len(data) or data[start+namesz-1] != 0:
            raise AdmissionError('invalid newc name')
        name = data[start:start+namesz-1].decode('ascii')
        payload = (start + namesz + 3) & ~3
        if payload + size > len(data):
            raise AdmissionError('truncated newc payload')
        result.append({'name': name, 'mode': fields[1], 'uid': fields[2], 'gid': fields[3],
                       'size': size, 'rdev': [fields[9], fields[10]],
                       'sha256': hashlib.sha256(data[payload:payload+size]).hexdigest()})
        pos = (payload + size + 3) & ~3
        if name == 'TRAILER!!!':
            if any(data[pos:]):
                raise AdmissionError('unexpected content after trailer')
            return result
        if len(result) > 16:
            raise AdmissionError('too many entries')
    raise AdmissionError('missing trailer')


def validate_archive(data, init):
    rows = inspect_newc(data)
    expected = ['dev', 'proc', 'sys', 'run', 'tmp', 'dev/console', 'init', 'TRAILER!!!']
    if [row['name'] for row in rows] != expected:
        raise AdmissionError('archive is not the exact minimal whitelist')
    if any(row['uid'] or row['gid'] for row in rows):
        raise AdmissionError('archive ownership mismatch')
    for row in rows[:5]:
        if stat.S_IFMT(row['mode']) != stat.S_IFDIR or row['size']:
            raise AdmissionError('invalid directory entry')
    if rows[5]['mode'] != stat.S_IFCHR | 0o600 or rows[5]['rdev'] != [5, 1] or rows[5]['size']:
        raise AdmissionError('invalid console entry')
    if rows[6]['mode'] != stat.S_IFREG | 0o755 or rows[6]['sha256'] != hashlib.sha256(init).hexdigest():
        raise AdmissionError('invalid init entry')
    if rows[7]['size']:
        raise AdmissionError('invalid trailer')
    canonical, _ = make_initramfs(init)
    if data != canonical:
        raise AdmissionError('noncanonical metadata, padding or content')
    return rows


def make_android_v0(kernel, ramdisk, cmdline=CMDLINE):
    """Pure format primitive; production caller must run the admission gate first."""
    if not kernel or not ramdisk or len(kernel) > MAX_KERNEL or len(ramdisk) > MAX_INIT:
        raise AdmissionError('payload size out of bounds')
    try:
        text = cmdline.encode('ascii')
    except UnicodeEncodeError as error:
        raise AdmissionError('ASCII command line required') from error
    if b'\0' in text or len(text) > 1534:
        raise AdmissionError('invalid command line size or NUL')
    first, extra = text[:511], text[511:]
    identity = hashlib.sha1(kernel + struct.pack('<I', len(kernel)) + ramdisk + struct.pack('<I', len(ramdisk)) + struct.pack('<I', 0)).digest()
    header = (b'ANDROID!' + struct.pack('<10I', len(kernel), 0x8000, len(ramdisk), 0x01000000,
              0, 0x00f00000, 0x100, PAGE, 0, 0) + bytes(16)
              + first.ljust(512, b'\0') + identity.ljust(32, b'\0') + extra.ljust(1024, b'\0'))
    pad = lambda payload: payload + bytes(-len(payload) % PAGE)
    return pad(header) + pad(kernel) + pad(ramdisk)


def inspect_android_v0(image):
    if len(image) < PAGE or image[:8] != b'ANDROID!':
        raise AdmissionError('invalid Android header')
    fields = struct.unpack_from('<10I', image, 8)
    ksize, kaddr, rsize, raddr, ssize, saddr, tags, page, version, os_version = fields
    if (kaddr, raddr, ssize, saddr, tags, page, version, os_version) != (0x8000, 0x01000000, 0, 0x00f00000, 0x100, PAGE, 0, 0):
        raise AdmissionError('container differs from reviewed candidate header profile')
    if not 1 <= ksize <= MAX_KERNEL or not 1 <= rsize <= MAX_INIT:
        raise AdmissionError('invalid payload lengths')
    rstart = PAGE + ((ksize + PAGE - 1) // PAGE) * PAGE
    end = rstart + ((rsize + PAGE - 1) // PAGE) * PAGE
    if len(image) != end:
        raise AdmissionError('unexpected/truncated container size')
    kernel = image[PAGE:PAGE+ksize]
    ramdisk = image[rstart:rstart+rsize]
    if any(image[1632:PAGE]) or any(image[PAGE+ksize:rstart]) or any(image[rstart+rsize:]):
        raise AdmissionError('nonzero padding')
    identity = hashlib.sha1(kernel + struct.pack('<I', ksize) + ramdisk + struct.pack('<I', rsize) + struct.pack('<I', 0)).digest()
    if image[576:608] != identity.ljust(32, b'\0'):
        raise AdmissionError('payload identity mismatch')
    text = image[64:576].split(b'\0', 1)[0] + image[608:1632].split(b'\0', 1)[0]
    if make_android_v0(kernel, ramdisk, text.decode('ascii')) != image:
        raise AdmissionError('noncanonical header or command line')
    return {'kernel': kernel, 'ramdisk': ramdisk, 'cmdline': text.decode('ascii'),
            'header_version': version, 'page_size': page, 'ramdisk_offset': rstart,
            'physical_placement_verified': False, 'boot_authorized': False}


def profile_gate(proof, kernel_manifest, init_manifest):
    if not all(isinstance(item, dict) for item in (proof, kernel_manifest, init_manifest)):
        raise AdmissionError('manifest must be an object')
    findings = proof.get('blocking_findings')
    if not isinstance(findings, list):
        raise AdmissionError('explicit blocking_findings list required')
    blockers = list(findings)
    if not all(isinstance(proof.get(key), str) and re.fullmatch('[0-9a-f]{64}', proof[key])
               for key in ('resolved_config_sha256', 'derived_dtb_sha256')):
        blockers.append({'id': 'PROFILE_HASH_MISSING_OR_INVALID'})
    if proof.get('software_checks_passed') is not True:
        blockers.append({'id': 'PROFILE_CHECKS_INCOMPLETE'})
    if proof.get('phone_boot_eligible') is not True:
        blockers.append({'id': 'PROFILE_NOT_ELIGIBLE'})
    if kernel_manifest.get('kernel_release') != RELEASE or init_manifest.get('kernel_release') != RELEASE:
        blockers.append({'id': 'RELEASE_MISMATCH'})
    if kernel_manifest.get('config_sha256') != proof.get('resolved_config_sha256'):
        blockers.append({'id': 'KERNEL_PROFILE_CONFIG_MISMATCH'})
    if not proof.get('derived_dtb_sha256'):
        blockers.append({'id': 'DT_PROOF_MISSING'})
    if kernel_manifest.get('artifacts', {}).get('sdm845-oneplus-fajita.dtb', {}).get('sha256') != proof.get('derived_dtb_sha256'):
        blockers.append({'id': 'KERNEL_PROFILE_DTB_MISMATCH'})
    return {'state': 'BLOCKED_SAFETY' if blockers else 'SOFTWARE_PACKAGING_CANDIDATE',
            'blocking_findings': blockers, 'hardware_write_authorized': False,
            'boot_authorized': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    init = sub.add_parser('initramfs')
    init.add_argument('--init', type=Path, required=True)
    init.add_argument('--out', type=Path, required=True)
    check = sub.add_parser('check')
    check.add_argument('--profile-proof', type=Path, required=True)
    check.add_argument('--kernel-manifest', type=Path, required=True)
    check.add_argument('--init-manifest', type=Path, required=True)
    check.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    if args.command == 'initramfs':
        with args.init.open('rb') as source:
            data = source.read(MAX_INIT + 1)
        raw, compressed = make_initramfs(data)
        rows = validate_archive(raw, data)
        assert gzip.decompress(compressed) == raw
        (args.out / 'initramfs.cpio').write_bytes(raw)
        (args.out / 'initramfs.cpio.gz').write_bytes(compressed)
        result = {'kernel_release': RELEASE, 'init_sha256': hashlib.sha256(data).hexdigest(),
                  'cpio_sha256': hashlib.sha256(raw).hexdigest(), 'gzip_sha256': hashlib.sha256(compressed).hexdigest(),
                  'members': rows, 'phone_boot_eligible': False, 'boot_authorized': False}
    else:
        result = profile_gate(json.loads(args.profile_proof.read_text()), json.loads(args.kernel_manifest.read_text()),
                              json.loads(args.init_manifest.read_text()))
    (args.out / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))
    if args.command == 'check' and result['state'] == 'BLOCKED_SAFETY':
        return 3
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (AdmissionError, OSError, ValueError) as error:
        raise SystemExit(f'smmu-ram-pack: {error}')
