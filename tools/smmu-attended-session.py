#!/usr/bin/env python3
"""Fail-closed Windows/host session entry. Run with the existing Python and -I.

prepare: offline consistency checks; not hardware admission.
preflight: explicitly authorized, serial-selected fastboot observations only.
boot: one attempt only after explicit, fresh human first-RAM-trial approval.
This is NOT verified ABL compatibility, automatic recovery or hardware readiness.
log: offline decoder or separately authorized bounded receive on one named COM
port or unique USB 0525:a4a7 match (installed pyserial required). Discovery reads
only port metadata; no command bytes/getty/other port opens. Opening
ACM may issue DTR/RTS/ioctl/USB controls; it is NOT zero-write USB.

Manifest contract: kernel_release, cmdline, artifacts mapping exactly five payload
names to {sha256, bytes}. The manifest itself is externally pinned by SHA256 (a
self-hash is impossible). Hash agreement is integrity, NOT provenance or safety.
Manual records are unverified human attestations, never hardware measurements
made by this tool. Generic JSON booleans and xl markers cannot enable boot;
a detailed per-session manual approval plus explicit CLI confirmation is required.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time
import uuid
import zlib

sys.dont_write_bytecode = True


def sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack = sibling('smmu-ram-pack')
frames = sibling('smmu-ram-frames')
PAYLOADS = {'boot.img', 'Image.gz-dtb', 'initramfs.cpio.gz', 'diagnostic.config',
            'sdm845-oneplus-fajita.dtb'}
GETVARS = ('product', 'serialno', 'unlocked', 'secure', 'version-bootloader', 'max-download-size')
# First-trial limitations: a human may explicitly approve a compatibility trial,
# but these never become HARDWARE_VERIFIED as a result of that approval.
BOOT_BLOCKERS = ('PENDING_FRESH_FIRST_RAM_TRIAL_USER_APPROVAL',
                 'ABL_NATIVE_LINUX_RAM_ROUTE_UNVERIFIED',
                 'LIVE_LOG_TRANSPORT_UNVERIFIED', 'BOUNDED_EXIT_RECOVERY_UNVERIFIED')
TRIAL_SCOPE = 'STOCK_ABL_FASTBOOT_BOOT_RAM_ONLY_FIRST_COMPATIBILITY_TRIAL'
TRIAL_LIMITS = 'ABL placement, live USB logging and automatic recovery are unverified; physical cold shutdown may be required.'
MAX_FILE = 96 * 1024 * 1024
MAX_AGE = 300


class Refused(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_bounded(path, limit=MAX_FILE):
    path = Path(path)
    require(not path.is_symlink() and not path.is_junction(), 'links/junctions are not evidence files')
    require(path.is_file(), 'regular file required: ' + str(path))
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, 'file exceeds bound')
    return data


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'duplicate JSON key: ' + key)
        result[key] = value
    return result


def json_read(path):
    return json.loads(read_bounded(path, 1024 * 1024), object_pairs_hook=unique_object,
                      parse_constant=lambda value: (_ for _ in ()).throw(Refused('nonfinite JSON')))


def write_new(path, value):
    # Exclusive, flushed records. In particular boot-attempt.json is NEVER removed.
    with Path(path).open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def now_text():
    return datetime.now(timezone.utc).isoformat()


def fresh(text, now=None):
    require(isinstance(text, str), 'timestamp required')
    instant = datetime.fromisoformat(text)
    require(instant.tzinfo is not None, 'timestamp must include timezone')
    age = ((now or datetime.now(timezone.utc)) - instant).total_seconds()
    require(0 <= age <= MAX_AGE, 'evidence is stale or from the future')


def inflate(data, limit):
    decoder = zlib.decompressobj(31)
    raw = decoder.decompress(data, limit + 1)
    require(len(raw) <= limit and decoder.eof and not decoder.unconsumed_tail,
            'truncated or oversized gzip')
    return raw, decoder.unused_data


def verify_bundle(directory, manifest_hash):
    directory = Path(directory)
    require(directory.is_dir() and not directory.is_symlink() and not directory.is_junction(),
            'bundle must be a real directory')
    require(re.fullmatch('[0-9a-f]{64}', manifest_hash or '') is not None, 'external manifest SHA256 required')
    require({p.name for p in directory.iterdir()} == PAYLOADS | {'manifest.json'},
            'bundle must contain exactly five payloads and manifest.json')
    manifest_bytes = read_bounded(directory / 'manifest.json', 1024 * 1024)
    require(sha(manifest_bytes) == manifest_hash, 'manifest pin mismatch')
    manifest = json.loads(manifest_bytes, object_pairs_hook=unique_object)
    require(isinstance(manifest, dict), 'manifest must be an object')
    require(manifest.get('kernel_release') == pack.RELEASE, 'manifest release mismatch')
    require(manifest.get('cmdline') == pack.CMDLINE, 'manifest cmdline mismatch')
    artifacts = manifest.get('artifacts')
    require(isinstance(artifacts, dict) and set(artifacts) == PAYLOADS, 'incomplete artifact coverage')
    contents = {}
    for name in sorted(PAYLOADS):
        row = artifacts[name]
        require(isinstance(row, dict) and set(row) == {'sha256', 'bytes'}, 'invalid artifact record')
        blob = read_bounded(directory / name)
        require(type(row['bytes']) is int and row['bytes'] == len(blob) and row['sha256'] == sha(blob),
                'artifact size/hash mismatch: ' + name)
        contents[name] = blob
    boot = pack.inspect_android_v0(contents['boot.img'])
    require(boot['cmdline'] == pack.CMDLINE, 'actual boot cmdline mismatch')
    require(boot['kernel'] == contents['Image.gz-dtb'], 'actual boot kernel mismatch')
    require(boot['ramdisk'] == contents['initramfs.cpio.gz'], 'actual boot ramdisk mismatch')
    kernel, dtb = inflate(boot['kernel'], 128 * 1024 * 1024)
    require(dtb == contents['sdm845-oneplus-fajita.dtb'], 'appended DTB mismatch')
    require(len(dtb) >= 40 and dtb[:4] == b'\xd0\x0d\xfe\xed' and
            struct.unpack_from('>I', dtb, 4)[0] == len(dtb), 'invalid DTB envelope')
    require(len(kernel) >= 64 and kernel[56:60] == b'ARM\x64', 'ARM64 Image header missing')
    require(b'Linux version ' + pack.RELEASE.encode() + b' ' in kernel, 'kernel release marker mismatch')
    require(kernel.count(b'IKCFG_ST') == 1 and kernel.count(b'IKCFG_ED') == 1,
            'unique embedded kernel config required')
    start = kernel.index(b'IKCFG_ST') + 8
    end = kernel.index(b'IKCFG_ED')
    require(start < end, 'embedded config markers out of order')
    config, trailing = inflate(kernel[start:end], 4 * 1024 * 1024)
    require(not trailing and config == contents['diagnostic.config'], 'embedded config mismatch')
    raw, trailing = inflate(boot['ramdisk'], pack.MAX_INIT + 65536)
    require(not trailing, 'extra gzip ramdisk member or trailing data')
    rows = pack.inspect_newc(raw)
    pos, init = 0, None
    for row in rows:
        namesz = int(raw[pos+94:pos+102], 16)
        payload = (pos + 110 + namesz + 3) & ~3
        if row['name'] == 'init':
            init = raw[payload:payload+row['size']]
        pos = (payload + row['size'] + 3) & ~3
    require(init is not None, 'missing init')
    pack.validate_archive(raw, init)
    return {'manifest_sha256': manifest_hash, 'artifacts': artifacts,
            'kernel_release': pack.RELEASE, 'cmdline': boot['cmdline'],
            'package_consistency': 'PASS', 'provenance_verified': False,
            'hardware_safety_verified': False, 'boot_authorized': False}


def serial_value(serial):
    require(isinstance(serial, str) and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', serial),
            'explicit safe serial required')
    return serial


def command(fastboot, serial, operation, argument=None):
    serial_value(serial)
    require(Path(fastboot).is_absolute(), 'use explicit absolute fastboot executable path')
    require((operation == 'devices' and argument is None) or
            (operation == 'getvar' and argument in GETVARS) or
            (operation == 'boot' and argument is not None and Path(argument).is_absolute()),
            'operation outside fixed allowlist')
    return [str(fastboot), '-s', serial, operation] + ([] if argument is None else [str(argument)])


def prepare(bundle, manifest_hash, session, serial):
    serial_value(serial)
    verified = verify_bundle(bundle, manifest_hash)
    session = Path(session)
    session.mkdir(parents=True, exist_ok=False)
    record = {'schema': 1, 'session_id': str(uuid.uuid4()), 'created_at': now_text(),
              'serial': serial, 'bundle': str(Path(bundle).resolve()), **verified,
              'state': 'PREPARED_PREFLIGHT_ONLY', 'boot_blockers': list(BOOT_BLOCKERS)}
    write_new(session / 'prepared.json', record)
    return record


def load_session(session, serial):
    state = json_read(Path(session) / 'prepared.json')
    require(state['serial'] == serial_value(serial), 'serial differs from prepared session')
    verified = verify_bundle(state['bundle'], state['manifest_sha256'])
    require(state['artifacts'] == verified['artifacts'], 'prepared artifact inventory changed')
    require(not (Path(session) / 'boot-attempt.json').exists(),
            'session already consumed; no retry, physically cold-start only after new user authorization')
    return state


def review_attestation(path, state):
    """Validate binding/freshness, not truth. Missing health never becomes safe."""
    record = json_read(path)
    require(isinstance(record, dict), 'manual record must be an object')
    for key in ('session_id', 'serial', 'manifest_sha256'):
        require(record.get(key) == state[key], 'manual record binding mismatch: ' + key)
    fresh(record.get('observed_at'))
    for key in ('observer', 'boot_identity', 'identity_observation', 'unlock_observation',
                'physical_cold_start_observation', 'attended_observation', 'ram_route_review'):
        require(isinstance(record.get(key), str) and len(record[key].strip()) >= 8,
                'explicit human observation/reference required: ' + key)
    health = record.get('health')
    status = 'UNKNOWN_STOP_BOOTLOADER_TEMPERATURE_NOT_AVAILABLE'
    if health is not None:
        require(isinstance(health, dict), 'health must be a measured record or null')
        require(health.get('boot_identity') == record['boot_identity'], 'health boot identity mismatch')
        fresh(health.get('observed_at'))
        require(isinstance(health.get('measurement_source'), str) and
                len(health['measurement_source'].strip()) >= 8, 'real measurement source required')
        battery, temperature = health.get('battery_percent'), health.get('chip_celsius')
        require(all(type(v) in (float, int) and math.isfinite(v) for v in (battery, temperature)),
                'numeric real health readings required; booleans/defaults are not measurements')
        require(20 <= battery <= 100 and 0 <= temperature < 95, 'health threshold violated')
        status = 'HUMAN_REPORTED_IN_RANGE_NOT_INDEPENDENTLY_VERIFIED'
    return {'record_sha256': sha(read_bounded(path, 1024 * 1024)), 'health_status': status,
            'boot_identity': record['boot_identity'], 'hardware_verified': False,
            'observed_at': record['observed_at'], 'manual_attestation': record}


def timeout_evidence(error):
    def text(value):
        return value.decode('utf-8', 'replace') if isinstance(value, bytes) else value
    return {'timeout_seconds': error.timeout, 'argv': error.cmd,
            'partial_stdout': text(error.stdout), 'partial_stderr': text(error.stderr)}


def invoke(argv, timeout):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding='utf-8', errors='replace', timeout=timeout,
                          shell=False, check=False)


EMPTY_VERSION_POLICY = 'ACCEPT_EMPTY_BOOTLOADER_VERSION_AS_UNKNOWN'


def getvar_value(text, name, allow_empty=False):
    values = re.findall(r'(?m)^(?:\(bootloader\)\s*)?' + re.escape(name) + r':[ \t]*([^\r\n]*)$', text)
    require(len(values) == 1, 'missing/ambiguous getvar: ' + name)
    require(values[0].strip() or (allow_empty and name == 'version-bootloader'),
            'empty getvar: ' + name)
    return values[0].strip()


def preflight(session, serial, fastboot, attestation, authorization):
    require(authorization == 'READ_ONLY_PREFLIGHT ' + serial, 'fresh explicit read-only authorization required')
    state = load_session(session, serial)
    manual = review_attestation(attestation, state)
    expected_product = manual['manual_attestation'].get('expected_fastboot_product')
    require(isinstance(expected_product, str) and re.fullmatch(r'[A-Za-z0-9_.-]+', expected_product),
            'explicit expected_fastboot_product required from现场 identity review')
    require(Path(fastboot).is_absolute(), 'absolute fastboot path required')
    executable_hash = sha(read_bounded(fastboot))
    record = {'started_at': now_text(), 'manual_review': manual, 'observations': [],
              'fastboot_path': str(Path(fastboot).resolve()), 'fastboot_sha256': executable_hash,
              'state': 'PREFLIGHT_ONLY', 'boot_authorized': False,
              'boot_blockers': list(BOOT_BLOCKERS)}
    # A fresh session cannot be replayed for observations; no automatic retries.
    write_new(Path(session) / 'preflight-started.json', {'at': now_text(), 'serial': serial})
    try:
        for operation, arg in [('devices', None)] + [('getvar', key) for key in GETVARS]:
            argv = command(fastboot, serial, operation, arg)
            result = invoke(argv, 10)
            row = {'argv': argv, 'returncode': result.returncode,
                   'stdout': result.stdout, 'stderr': result.stderr}
            record['observations'].append(row)
            require(result.returncode == 0, 'fastboot observation failed; stop without retry')
            text = result.stdout + '\n' + result.stderr
            if operation == 'devices':
                selected = [line.split() for line in result.stdout.splitlines() if line.strip()]
                require(selected == [[serial, 'fastboot']], 'device list must be exactly the selected serial')
            else:
                value = getvar_value(text, arg, allow_empty=(arg == 'version-bootloader'))
                row['parsed_value'] = value
                if arg == 'version-bootloader':
                    record['bootloader_version'] = value
                    record['bootloader_version_status'] = 'REPORTED_NOT_AUTHENTICATED'
                    if not value:
                        trial = manual['manual_attestation'].get('ram_trial')
                        require(isinstance(trial, dict) and trial.get('bootloader_version_policy') == EMPTY_VERSION_POLICY,
                                'empty bootloader version requires explicit session-bound user acceptance as unknown')
                        record['bootloader_version_status'] = 'UNKNOWN_USER_ACCEPTED'
                elif arg == 'product':
                    require(value == expected_product, 'fastboot product identity mismatch')
                elif arg == 'serialno':
                    require(value == serial, 'fastboot serial identity mismatch')
                elif arg == 'unlocked':
                    require(value in ('yes', 'true'), 'unlock not affirmatively observed')
                elif arg == 'max-download-size':
                    require(re.fullmatch(r'(?:0[xX][0-9a-fA-F]+|[0-9]+)', value),
                            'max-download-size unknown/invalid')
                    maximum = int(value, 16 if value.lower().startswith('0x') else 10)
                    require(maximum >= state['artifacts']['boot.img']['bytes'],
                            'boot.img exceeds max-download-size')
                    record['max_download_bytes'] = maximum
    except (OSError, subprocess.TimeoutExpired, Refused) as error:
        record['state'] = 'PREFLIGHT_FAILED'
        record['error'] = str(error)
        if isinstance(error, subprocess.TimeoutExpired):
            record.update(timeout_evidence(error))
        raise
    finally:
        record['finished_at'] = now_text()
        write_new(Path(session) / 'preflight.json', record)
    return record


def trial_approval(manual, state):
    """Explicit recorded human decision, not cryptographic user authentication.

    Input evidence must be reviewed by the attending user. This program cannot
    establish a file author's identity or turn a statement into hardware proof.
    """
    record = manual['manual_attestation']
    trial = record.get('ram_trial')
    require(isinstance(trial, dict), 'first RAM trial lacks explicit human approval record')
    require(trial.get('scope') == TRIAL_SCOPE, 'stock ABL RAM-only first-trial scope required')
    require(trial.get('acknowledgement') == TRIAL_LIMITS, 'unverified-route/recovery limitations must be acknowledged')
    require(trial.get('approval') == 'AUTHORIZE_FIRST_RAM_TRIAL ' + state['session_id'] + ' ' + state['serial'] + ' ' + state['manifest_sha256'],
            'approval must explicitly bind this session, serial and manifest')
    fresh(trial.get('approved_at'))
    for key in ('native_initialization_and_adc_scope', 'no_partition_write_review',
                'physical_recovery_plan', 'logging_plan', 'health_transition_review'):
        require(isinstance(trial.get(key), str) and len(trial[key].strip()) >= 16,
                'specific human scope/review reference required: ' + key)
    # A separate, hash-pinned local review is required, not safe=true in JSON.
    review_path = Path(trial.get('route_review_file', ''))
    require(review_path.is_absolute(), 'absolute local route review evidence path required')
    review = read_bounded(review_path, 1024 * 1024)
    require(len(review) >= 64 and sha(review) == trial.get('route_review_sha256'),
            'missing/changed native RAM route review evidence')
    health = record['health']
    require(health.get('phase') in ('PRE_TRANSITION_NURA', 'CURRENT_DEVICE_MEASUREMENT'),
            'health phase must distinguish Nura before transition from current device readings')
    require(type(trial.get('accepted_health_window_seconds')) is int and
            1 <= trial['accepted_health_window_seconds'] <= MAX_AGE,
            'explicit accepted transition window of 1..300 seconds required')
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(health['observed_at'])).total_seconds()
    require(0 <= age <= trial['accepted_health_window_seconds'], 'health outside approved transition window')
    return {'admission': 'HUMAN_APPROVED_FIRST_RAM_COMPATIBILITY_TRIAL',
            'route_review_sha256': sha(review), 'hardware_verified': False,
            'health_phase': health['phase'], 'limitations': TRIAL_LIMITS,
            'approval_record_sha256': manual['record_sha256']}


def boot(session, serial, fastboot, attestation, authorization):
    state = load_session(session, serial)
    require(authorization == 'BOOT_ONCE ' + state['session_id'] + ' ' + serial,
            'fresh per-session explicit boot authorization required')
    manual = review_attestation(attestation, state)
    prior = json_read(Path(session) / 'preflight.json')
    require(prior.get('state') == 'PREFLIGHT_ONLY', 'successful fresh preflight required')
    fresh(prior.get('finished_at'))
    require(Path(fastboot).is_absolute() and str(Path(fastboot).resolve()) == prior.get('fastboot_path'),
            'fastboot path differs from preflight')
    require(sha(read_bounded(fastboot)) == prior.get('fastboot_sha256'),
            'fastboot executable changed since preflight')
    require(prior.get('manual_review', {}).get('record_sha256') == manual['record_sha256'],
            'manual review changed since preflight')
    require(manual['health_status'] == 'HUMAN_REPORTED_IN_RANGE_NOT_INDEPENDENTLY_VERIFIED',
            'health unknown: obtain fresh real device readings; manual safe=true cannot override')
    admission = trial_approval(manual, state)
    if prior.get('bootloader_version_status') == 'UNKNOWN_USER_ACCEPTED':
        require(manual['manual_attestation']['ram_trial'].get('bootloader_version_policy') == EMPTY_VERSION_POLICY,
                'unknown bootloader version acceptance missing at boot')
    admission['bootloader_version_status'] = prior.get('bootloader_version_status', 'UNKNOWN')
    # No implicit approval, generic --force, environment bypass or xl marker.
    # Approval records explicitly retain first-trial/hardware-unverified status.
    argv = command(fastboot, serial, 'boot', Path(state['bundle']) / 'boot.img')
    write_new(Path(session) / 'boot-attempt.json',
              {'at': now_text(), 'session_id': state['session_id'], 'serial': serial,
               'manifest_sha256': state['manifest_sha256'], 'argv': argv,
               'consumed_permanently': True, 'retries': 0, 'admission': admission})
    outcome = {'at': now_text(), 'state': 'ATTEMPT_FAILED_OR_UNKNOWN', 'consumed_permanently': True}
    try:
        result = invoke(argv, 60)
        outcome.update(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)
        if result.returncode == 0:
            outcome['state'] = 'FASTBOOT_RETURNED_NOT_KERNEL_OR_POWEROFF_VERIFIED'
        else:
            raise Refused('fastboot boot failed; session consumed, no retry')
        return outcome
    except (OSError, subprocess.TimeoutExpired) as error:
        outcome['error'] = str(error)
        if isinstance(error, subprocess.TimeoutExpired):
            outcome.update(timeout_evidence(error))
        raise
    finally:
        write_new(Path(session) / 'boot-result.json', outcome)


def collect_log(capture, output):
    data = read_bounded(capture, frames.MAX_LOG)
    result = frames.decode(data)
    result.update(input_sha256=sha(data), collection='OFFLINE_FILE_ONLY',
                  serial_port_opened=False, command_bytes_sent=0,
                  live_transport_verified=False,
                  limitation='This decode opens no serial port. Live ACM capture can issue DTR/ioctl/USB control writes; not zero-write USB.')
    write_new(output, result)
    return result


def receive_log(port, output, seconds, authorization, wait_seconds=30):
    require(isinstance(port, str) and (re.fullmatch(r'COM[1-9][0-9]{0,3}', port) or port == 'USB:0525:a4a7'),
            'explicit COM port or exact USB:0525:a4a7 selector required')
    require(type(wait_seconds) is int and 1 <= wait_seconds <= 120, 'port wait must be 1..120 seconds')
    require(type(seconds) is int and 1 <= seconds <= 120, 'capture duration must be 1..120 seconds')
    require(authorization == 'RECEIVE_ONLY_WITH_USB_CONTROLS ' + port,
            'explicit approval of receive-only capture and possible DTR/ioctl required')
    try:
        import serial
        from serial.tools import list_ports
    except ImportError as error:
        raise Refused('pyserial unavailable; live capture blocked; no package installed. Use offline log.') from error
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    record = {'port': port, 'seconds': seconds, 'started_at': now_text(),
              'command_bytes_sent': 0, 'getty': False,
              'port_enumeration': 'USB_VID_PID_METADATA_ONLY_NO_OTHER_PORT_OPENS',
              'wait_seconds': wait_seconds, 'usb_vid': '0525', 'usb_pid': 'a4a7',
              'usb_control_writes_possible': True, 'dtr_requested': False, 'rts_requested': False,
              'transport_hardware_verified': False,
              'warning': 'Host open/read/close can issue DTR/RTS/ioctl/USB control writes; not zero-write USB.',
              'state': 'CAPTURE_FAILED_OR_UNKNOWN'}
    write_new(output / 'capture-started.json', record)
    device, data, decoded = None, bytearray(), None
    try:
        wait_deadline = time.monotonic() + wait_seconds
        while True:
            candidates = [p for p in list_ports.comports() if (p.vid, p.pid) == (0x0525, 0xa4a7)]
            require(len(candidates) <= 1, 'multiple 0525:a4a7 candidates; refuse ambiguous device')
            if candidates:
                chosen = candidates[0].device
                require(re.fullmatch(r'COM[1-9][0-9]{0,3}', chosen), 'non-Windows USB port refused')
                require(port == 'USB:0525:a4a7' or chosen == port, 'USB diagnostic device differs from selected COM port')
                record['selected_port'] = chosen
                break
            require(time.monotonic() < wait_deadline, 'diagnostic USB port did not appear within wait bound')
            time.sleep(0.1)
        # Construct closed; set line requests before opening. OS/driver behavior
        # is not guaranteed glitch-free. No write(), reset or flush operation.
        device = serial.Serial(port=None, baudrate=115200, timeout=0.25,
                               xonxoff=False, rtscts=False, dsrdtr=False)
        device.dtr = False
        device.rts = False
        device.port = chosen
        deadline = time.monotonic() + seconds
        device.open()
        while time.monotonic() < deadline and len(data) < frames.MAX_LOG:
            try:
                data.extend(device.read(min(4096, frames.MAX_LOG - len(data))))
            except Exception as error:
                record.update(state='CAPTURE_TRANSPORT_ERROR', error=str(error),
                              error_type=type(error).__name__, poweroff_confirmed=False)
                break
        if record['state'] != 'CAPTURE_TRANSPORT_ERROR':
            record['state'] = 'CAPTURE_BOUND_REACHED' if len(data) == frames.MAX_LOG else 'CAPTURE_FINISHED'
    except Exception as error:
        record['error'] = str(error)
        raise
    finally:
        try:
            if device is not None:
                device.close()
        finally:
            with (output / 'capture.bin').open('xb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            record.update(finished_at=now_text(), bytes=len(data), sha256=sha(data), poweroff_confirmed=False)
            try:
                decoded = collect_log(output / 'capture.bin', output / 'decoded.json')
                record['frame_integrity_ok'] = decoded['frame_integrity_ok']
            except Exception as decode_error:
                record['decode_error'] = str(decode_error)
            write_new(output / 'capture.json', record)
    return {'capture': record, 'decoded': decoded}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    p = sub.add_parser('prepare')
    p.add_argument('--bundle', required=True, type=Path)
    p.add_argument('--manifest-sha256', required=True)
    p.add_argument('--session', required=True, type=Path)
    p.add_argument('--serial', required=True)
    for name in ('preflight', 'boot'):
        p = sub.add_parser(name)
        p.add_argument('--session', required=True, type=Path)
        p.add_argument('--serial', required=True)
        p.add_argument('--fastboot', required=True, type=Path)
        p.add_argument('--attestation', required=True, type=Path)
        p.add_argument('--authorization', required=True)
    p = sub.add_parser('log')
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument('--capture', type=Path)
    source.add_argument('--port')
    p.add_argument('--out', required=True, type=Path)
    p.add_argument('--seconds', type=int, default=30)
    p.add_argument('--wait-seconds', type=int, default=30)
    p.add_argument('--authorization')
    args = parser.parse_args(argv)
    if args.action == 'prepare':
        result = prepare(args.bundle, args.manifest_sha256, args.session, args.serial)
    elif args.action == 'log':
        result = (collect_log(args.capture, args.out) if args.capture else
                  receive_log(args.port, args.out, args.seconds, args.authorization, args.wait_seconds))
    else:
        result = globals()[args.action](args.session, args.serial, args.fastboot,
                                       args.attestation, args.authorization)
    print(json.dumps(result, indent=2))
    if args.action == 'log' and args.port and (result['capture']['state'] == 'CAPTURE_TRANSPORT_ERROR' or
                                               result['capture'].get('decode_error')):
        return 3
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, KeyError, TypeError, zlib.error, subprocess.TimeoutExpired) as error:
        print(json.dumps({'state': 'REFUSED_OR_FAILED', 'error': str(error),
                          'boot_authorized': False}), file=sys.stderr)
        raise SystemExit(3)
