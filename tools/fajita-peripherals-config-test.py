#!/usr/bin/env python3
"""Default-off, independent opt-in profiles, dependencies and exit glue."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools/hakios-config.py'
spec = importlib.util.spec_from_file_location('peripheral_config', TOOL)
hc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hc)


def run(*args):
    result = subprocess.run([sys.executable, str(TOOL), *map(str, args)], text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def main():
    result = subprocess.run([sys.executable, str(ROOT / 'tools/hakios-device.py'), 'check', 'fajita'], text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    status = (ROOT / 'devices/fajita/device.conf').read_text()
    states = {words[1]: words[2] for line in status.splitlines()
              if len(words := line.split()) >= 3 and words[0] == 'status'}
    assert states.get('slider') in {'missing', 'partial'}
    assert states.get('bluetooth') == 'missing' and states.get('torch') == 'missing'
    features = {'fajita-bluetooth': ('HAKIOS_BT_FAJITA', 'bt=1'),
                'fajita-slider': ('HAKIOS_SLIDER_FAJITA', 'slider=1'),
                'fajita-torch': ('HAKIOS_TORCH_PMI8998', 'torch=1')}
    for symbol, _ in features.values():
        assert not hc.drivers_built({})[symbol]
    with tempfile.TemporaryDirectory(prefix='fajita-peripherals-config-') as directory:
        cfg = Path(directory) / 'test.config'
        run('defconfig', 'fajita', '--config', cfg)
        baseline = hc.load(str(cfg))
        built = hc.drivers_built(baseline)
        for symbol, _ in features.values():
            assert not built[symbol]
        baseline_args = run('args', '--config', cfg).split()
        assert not any(a.split('=')[0] in {'bt', 'slider', 'slider_configure', 'torch', 'flash_fajita'} for a in baseline_args)
        for fragment, (symbol, arg) in features.items():
            run('defconfig', 'fajita', fragment, '--config', cfg)
            run('check', '--config', cfg)
            config = hc.load(str(cfg))
            built = hc.drivers_built(config)
            args = run('args', '--config', cfg).split()
            assert built[symbol] and arg in args
            for other, _ in features.values():
                assert built[other] == (other == symbol)
            assert 'ufs_write=1' not in args and 'flash_fajita=1' not in args and 'slider_configure=1' not in args
            if fragment == 'fajita-torch':
                for dependency in ('TORCH', 'BATTERY', 'THERMAL'):
                    bad = dict(config, **{'HAKIOS_' + dependency: 'n'})
                    problems, _ = hc.check(bad)
                    assert any('requires' in p and dependency in p for p in problems), problems
        run('defconfig', 'fajita', *features, '--config', cfg)
        run('check', '--config', cfg)
        built = hc.drivers_built(hc.load(str(cfg)))
        assert all(built[symbol] for symbol, _ in features.values())
        run('defconfig', 'fajita', 'fajita-slider-configure', '--config', cfg)
        run('check', '--config', cfg)
        args = run('args', '--config', cfg).split()
        assert 'slider=1' in args and 'slider_configure=1' in args
        built = hc.drivers_built(hc.load(str(cfg)))
        assert built['HAKIOS_SLIDER_FAJITA'] and not built['HAKIOS_BT_FAJITA'] and not built['HAKIOS_TORCH_PMI8998']
    hub = (ROOT / 'drivers/input/hakios.input.c').read_text()
    assert 'hakios_slider_init();' in hub
    assert 't.type > HAKIOS_BUTTON_UP' in hub  # unprivileged writes cannot forge absolute switch state
    stubs = (ROOT / 'drivers/core/hakios.stubs.c').read_text()
    assert '#ifndef HAKIOS_SLIDER_FAJITA\nvoid hakios_slider_init(void) {}' in stubs
    shutdown = (ROOT / 'xnu/files/osfmk/arm64/loader_return.c').read_text()
    assert 'loader_stop_native_media(void)\n{\n\thakios_slider_stop();' in shutdown
    body = shutdown[shutdown.index('\nloader_return(void)'):]
    assert body.index('hakios_slider_quiesce();') < body.index('psci_smp_stop_others();')
    assert body.index('psci_smp_stop_others();') < body.index('hakios_slider_restore_after_stop();')
    assert 'if (slider_pending || loader_native_media_unsafe' in body
    assert 'uint32_t hakios_slider_restore_after_stop(void) { return 0; }' in stubs
    provenance = (ROOT / 'tools/provenance.allow').read_text()
    assert 'devices/fajita/drivers/led/hakios.fajita_torch.c' in provenance
    print('PASS: peripheral profiles default off, independent survey modes, dependencies, no flash/storage authorization, input/exit glue')


if __name__ == '__main__':
    main()
