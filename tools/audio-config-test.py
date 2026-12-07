#!/usr/bin/env python3
"""Host-only audio configuration and MBN packaging tests (Linux/WSL)."""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('hc_audio', ROOT / 'tools/hakios-config.py')
hc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hc)
checks = 0


def check(condition, message):
    global checks
    if not condition:
        raise AssertionError(message)
    checks += 1


base = hc.overlay({}, hc.resolve(str(ROOT), ['fajita']))
probe = hc.overlay({}, hc.resolve(str(ROOT), ['fajita', 'fajita-audio']))
for symbol in ('AUDIO_SDM845', 'ADSP', 'SPEAKER', 'SOUND', 'MIC'):
    check(base.get('HAKIOS_' + symbol) != 'y', 'default enables ' + symbol)
problems, args = hc.check(probe)
check(not problems, str(problems))
check(probe.get('HAKIOS_AUDIO_SDM845') == 'y', 'backend not built')
check('audio_probe=1' in args and 'audio_after=20' in args, str(args))
for name in ('adsp', 'adsp_step', 'sound', 'speaker_probe', 'mic', 'ufs', 'ufs_native', 'ufs_write', 'wifi', 'modem'):
    check(not any(arg.startswith(name + '=') for arg in args), 'unexpected ' + name)
without_backend = dict(probe)
without_backend.pop('HAKIOS_AUDIO_SDM845', None)
check(any('HAKIOS_AUDIO_SDM845' in p for p in hc.check(without_backend)[0]), 'missing backend accepted')
without_probe = dict(probe)
without_probe.pop('AUDIO_PROBE', None)
check(any('AUDIO_PROBE' in p for p in hc.check(without_probe)[0]), 'orphan delay accepted')

text = (ROOT / 'userland/build.sh').read_text()
# Extract by starting at the exact MBN conditional rather than running build.sh.
blocks = [m.group(0) for m in re.finditer(
    r'^([ \t]*)if \[ (?:-n "\$ADSP" \] && \[ )?-f ../fw-audio/adsp\.mbn \]; then\n.*?^\1fi\n', text, re.M | re.S)]
check(len(blocks) == 3, 'expected root, flashboot, system MBN branches')
for block in blocks:
    destination = re.search(r'\b(root|flashboot|sysroot)/fw/', block).group(1)
    for firmware in (False, True):
        for enabled in ('', '1'):
            with tempfile.TemporaryDirectory(prefix='audio-package-') as td:
                work = Path(td) / 'userland'
                work.mkdir()
                fw = Path(td) / 'fw-audio'
                fw.mkdir()
                if firmware:
                    (fw / 'adsp.mbn').write_bytes(b'test-single-file-mbn')
                subprocess.run(['bash', '-eu', '-c', block], cwd=work,
                               env={**os.environ, 'ADSP': enabled}, check=True)
                copied = work / destination / 'fw/adsp.mbn'
                expected = firmware and (destination != 'root' or bool(enabled))
                check(copied.exists() == expected, f'{destination}: firmware={firmware} ADSP={enabled}')
                if expected:
                    check(copied.read_bytes() == b'test-single-file-mbn', destination + ' changed bytes')
check('thermal_stop=95' in args and 'battery_stop=20' in args, 'missing thermal/battery limits')
with tempfile.TemporaryDirectory(prefix='audio-loader-policy-') as td:
    source, exe = Path(td) / 'policy.c', Path(td) / 'policy'
    import json
    command = 'rd=md0 ' + ' '.join(args)
    source.write_text('#include <assert.h>\n#define LOADER_RAM_ONLY 1\n#include "ramonly.h"\n'
                      'int main(void) {\n'
                      f'assert(ramonly_cmdline_safe({json.dumps(command)}));\n'
                      f'assert(ramonly_cmdline_safe({json.dumps(command.replace("audio_probe=1", "audio_probe=2"))}));\n'
                      'assert(!ramonly_cmdline_safe("audio_probe=2 ufs=2"));\n'
                      'assert(!ramonly_cmdline_safe("audio_probe=2 mi8rp_step=8"));\n'
                      'assert(!ramonly_cmdline_safe("audio_probe=2 wifi_station=1"));\n'
                      'assert(!ramonly_cmdline_safe("audio_probe=2 var_store=1"));\n'
                      '}\n')
    subprocess.run(['clang', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function',
                    '-I', str(ROOT / 'xnuloader'), str(source), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
    checks += 6
print(f'audio-config: {checks} checks passed (configuration, MBN packaging and RAM-only policy)')
