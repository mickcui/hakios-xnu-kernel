#!/bin/bash
# Apply just the fajita port to a fresh Linux replay, outside the working tree.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd -P)
[ "$#" = 1 ] || { echo "usage: bash prepare.sh LINUX_REPLAY_DIR" >&2; exit 2; }
cd "$1"
test -d reference && test ! -e reference/.git && test -d xnu-12377/.git || exit 1
python3 -I -B - <<'PY'
import json
from pathlib import Path
import subprocess

manifest = json.loads(Path('replay.json').read_text())
for field, value in {
    'profile': 'linux',
    'apple': 'ac9718fb1af618d5ce8678d0dc6e8a58f252216f',
    'reference': 'f6255b626910bede2f147b91f763af359119fd9f',
    'tree': '3cfeafbe3b3b7da0aa0e68409d170aca35d38e35',
}.items():
    if manifest.get(field) != value:
        raise SystemExit('unexpected replay ' + field)
def git(*args):
    return subprocess.check_output(['git', '-C', 'xnu-12377', *args], text=True).strip()
if git('rev-parse', 'HEAD^{tree}') != manifest['tree'] or git('status', '--porcelain'):
    raise SystemExit('expected a fresh assembled tree')
PY
cd reference
sha256sum -c - <<'SHA'
70e015b5130d44aac3a9862fb4f01b2467312b013d69d2533080a45ec3cccfc9  arch/arm64/kernel/gic_v3_irq.c
666366e1744b6e830f9a68f2418dff0accf9b67da7330eb194da95fddfd020d4  workbench/gic_v3_irq_test.c
56ade632d9ffb9d2cbb111515489de65114d5ca349f4ceb59c5139f7df88d06a  tools/qemu-kernel.sh
SHA
patches=("$here/patches/0001-gic-vtimer.patch" "$here/patches/0003-qemu-final-log.patch")
sha256sum "${patches[@]}"
git apply --whitespace=error --check "${patches[@]}"
git apply --whitespace=error "${patches[@]}"
kernel/assemble.sh --update "$PWD/../xnu-12377"
cmp arch/arm64/kernel/gic_v3_irq.c ../xnu-12377/osfmk/arm64/gic_v3_irq.c
sha256sum arch/arm64/kernel/gic_v3_irq.c workbench/gic_v3_irq_test.c
git -C ../xnu-12377 rev-parse 'assembled^{tree}'
