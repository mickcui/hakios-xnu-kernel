#!/usr/bin/env python3
"""Check the device-local backend, its default-off state and firmware exemption."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools/hakios-config.py'
spec = importlib.util.spec_from_file_location('haptic_config', TOOL)
hc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hc)


def run(*args):
    result = subprocess.run([sys.executable, str(TOOL), *map(str, args)], text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def main():
    assert not hc.drivers_built({})['HAKIOS_HAPTIC_PMI8998']
    assert hc.firmware_for('HAPTIC', {}) == 'fw-haptic'
    assert hc.firmware_for('HAPTIC', {'HAKIOS_HAPTIC_PMI8998': 'y'}) is None
    with tempfile.TemporaryDirectory(prefix='haptic-config-test-') as directory:
        cfg = Path(directory) / 'haptic.config'
        run('defconfig', 'fajita', '--config', cfg)
        baseline = hc.load(str(cfg))
        assert not hc.drivers_built(baseline)['HAKIOS_HAPTIC_PMI8998']
        assert not hc.drivers_built(baseline)['HAKIOS_HAPTIC']
        run('defconfig', 'fajita', 'fajita-haptic', '--config', cfg)
        run('check', '--config', cfg)
        assert 'haptic=1' in run('args', '--config', cfg).split()
        assert 'fw-haptic' not in run('show', '--config', cfg)
        config = hc.load(str(cfg))
        assert hc.drivers_built(config)['HAKIOS_HAPTIC_PMI8998']
        assert hc.drivers_built(config)['HAKIOS_HAPTIC']
        config['HAPTIC'] = '5'
        problems, args = hc.check(config)
        assert not problems and 'haptic=5' in args
        config['HAKIOS_HAPTIC'] = 'n'
        problems, _ = hc.check(config)
        assert any('requires' in p and 'HAPTIC' in p for p in problems), problems
    print('Haptic config: default-off, survey, service, provider dependency and firmware exemption PASS')


if __name__ == '__main__':
    main()
