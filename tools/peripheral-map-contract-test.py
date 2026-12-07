#!/usr/bin/env python3
"""Negative controls: the host suites must reject permanent MMIO cleanup.

Build temporary mutations of actual drivers; never modify the working sources.
Run with Linux/WSL clang. Target API evidence: arm/io_map.c and
arm64/machine_routines.c in xnu-8796.121.2.
"""
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
CASES = [
    ('bluetooth', 'tools/bt-fajita-test.py',
     'devices/fajita/drivers/bluetooth/hakios.bt_fajita.c',
     'ml_io_map_unmappable(BT_GPIO_EAST, BT_GPIO_SIZE, VM_WIMG_IO)',
     'ml_io_map(BT_GPIO_EAST, BT_GPIO_SIZE)', 'mapped_unmappable'),
    ('slider', 'tools/slider-fajita-host-test.py',
     'devices/fajita/drivers/input/hakios.slider_fajita.c',
     'ml_io_map_unmappable(physical_page, pin_allocation_size[i], VM_WIMG_IO)',
     'ml_io_map(physical_page, pin_allocation_size[i])', 'permanent io_submap entries'),
    ('slider-offset-unmap', 'tools/slider-fajita-host-test.py',
     'devices/fajita/drivers/input/hakios.slider_fajita.c',
     'ml_io_unmap(pin_allocation[i], pin_allocation_size[i]);',
     'ml_io_unmap(pin_map[i], SLIDER_MAP_SIZE);', 'trunc_page'),
]
with tempfile.TemporaryDirectory(prefix='peripheral-map-contract-') as tmp:
    root = Path(tmp)
    files = ['tools/bt-fajita-test.py', 'tools/slider-fajita-host-test.py',
             'drivers/bluetooth/hakios.bt.c', 'devices/fajita/drivers/input/hakios.slider_fajita.c']
    files += [str(p.relative_to(ROOT)) for p in (ROOT / 'devices/fajita/drivers/bluetooth').glob('*') if p.suffix in ('.c', '.h')]
    for name in files:
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    for label, test, path, good, bad, expected in CASES:
        target = root / path
        original = target.read_text()
        assert original.count(good) == 1
        target.write_text(original.replace(good, bad))
        result = subprocess.run([sys.executable, '-I', str(root / test)], cwd=root, capture_output=True, text=True, timeout=90)
        assert result.returncode != 0 and expected in result.stderr, (label, result.stdout, result.stderr)
        print('PASS:', label, 'suite rejects the original mapping/cleanup contract violation')
        target.write_text(original)
