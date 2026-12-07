#!/usr/bin/env python3
"""Run xl's actual result handler with mocked loader calls; never access a device."""
from pathlib import Path
import os
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / 'xl').read_text()
run_function = source[source.index('run() { # run <oem command>'):source.index('\ndisplaytrace() {')]
harness = r'''
set -u
mkdir logs
PHONE="$PWD/phone"
XL_RAM_ONLY=1
XL_REBOOT_AFTER=${TEST_REBOOT:-}
XL_RAM_PROFILE=${TEST_PROFILE:-}
state() { printf 'loader\n'; }
enter() { return 0; }
live_loader() { return 0; }
fb() {
    printf '%s\n' "$*" >> calls
    case "$*" in
        'getvar result') printf 'result: %s 0 0\n' "$TEST_RESULT" ;;
        'getvar wifi-session-used') printf 'wifi-session-used: %s\n' "${TEST_USED-0}" ;;
        'oem selftest') return 0 ;;
        *) printf 'Unexpected mocked loader command\n' >&2; return 90 ;;
    esac
}
fetch_log() { printf 'mock loader result\n' > "$1"; }
'''
for result, expected, marker, reboot in [
    ('not-started', 2, False, ''),
    ('not-started', 2, False, '1'),
    ('returned', 0, True, ''),
    ('hung', 2, True, ''),
    ('no-such-core', 2, True, ''),
]:
    with tempfile.TemporaryDirectory(prefix='hakios-xl-result-') as directory:
        folder = Path(directory)
        script = folder / 'test.sh'
        script.write_text(harness + run_function + '\nrun "oem selftest" selftest\n')
        completed = subprocess.run(['bash', str(script)], cwd=folder,
            env=dict(os.environ, TEST_RESULT=result, TEST_REBOOT=reboot),
            capture_output=True, text=True, timeout=10)
        assert completed.returncode == expected, (result, completed.stdout, completed.stderr)
        assert (folder / 'phone.ran').exists() == marker, result
        assert (folder / 'calls').read_text().splitlines() == ['oem selftest', 'getvar result'], result
        assert (folder / 'logs/last.log').is_file(), result
for used in ['1', '', '10']:
    with tempfile.TemporaryDirectory(prefix='hakios-xl-used-') as directory:
        folder = Path(directory)
        script = folder / 'test.sh'
        script.write_text(harness + run_function + '\nrun "oem selftest" selftest\n')
        completed = subprocess.run(['bash', str(script)], cwd=folder,
            env=dict(os.environ, TEST_RESULT='returned', TEST_PROFILE='wifi-read-only-v1', TEST_USED=used),
            capture_output=True, text=True, timeout=10)
        assert completed.returncode == 2, completed.stderr
        assert (folder / 'calls').read_text().splitlines() == ['getvar wifi-session-used']
        assert not (folder / 'phone.ran').exists()
print('PASS: 8 production xl result/session cases; refusal is nonzero, no false run marker, no retries/reboots')
