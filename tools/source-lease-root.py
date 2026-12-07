#!/usr/bin/env python3
"""Create a NEW small RAM image from the verified baseline, replacing only its Metal executable.
Never writes the input image or system image. Run with python -I on Linux (symlinks).
"""
import argparse
import hashlib
import importlib.util
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('trusted_apfs_reader', ROOT / 'tools/apfs/apfs.py')
apfs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(apfs)
PLUGIN = '/lib/HakiosMetal.bundle/HakiosMetal'
BASE_SHA = '8f6def30d2bd5d6a24f979b5fdcab45b7cfa4e1d041566603c0bcc34bd650971'

def digest(data): return hashlib.sha256(data).hexdigest()
def census(image):
    vol = apfs.pick_volume(apfs.Container(str(image)), None)
    result = {}
    for path, name, oid, dtype in apfs.walk(vol, apfs.ROOT_DIR_INO_NUM):
        parts = PurePosixPath(path).parts
        if not path.startswith('/') or '..' in parts or any(c in path for c in '\t\r\n'):
            raise ValueError('unsafe baseline path')
        inode = vol.inode(oid)
        if not (inode.is_dir or inode.is_reg or inode.is_link) or inode.size > (128 << 20):
            raise ValueError('unsupported baseline entry')
        data = b'' if inode.is_dir else inode.contents()
        if path in result: raise ValueError('duplicate baseline path')
        result[path] = (inode.mode, inode.owner, inode.group, data)
        if len(result) > 10000: raise ValueError('oversized baseline tree')
    return result

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', type=Path, required=True)
    p.add_argument('--plugin', type=Path, required=True)
    p.add_argument('--work', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    a = p.parse_args()
    if digest(a.base.read_bytes()) != BASE_SHA: raise ValueError('baseline hash mismatch')
    if a.out.exists() or a.work.exists(): raise ValueError('outputs must be new')
    entries = census(a.base)
    if PLUGIN not in entries: raise ValueError('baseline has no Metal plugin path')
    executable = a.plugin.read_bytes()
    if len(executable) < 4096 or executable[:4] != b'\xcf\xfa\xed\xfe': raise ValueError('not an arm64 Mach-O plugin')
    original = entries[PLUGIN]
    entries[PLUGIN] = (stat.S_IFREG | 0o755, original[1], original[2], executable)
    a.work.mkdir()
    tree = a.work / 'root'; tree.mkdir(mode=0o755)
    for path, (mode, uid, gid, data) in entries.items():
        if stat.S_ISDIR(mode): (tree / path.lstrip('/')).mkdir(parents=True, exist_ok=True)
    manifest = []
    for path, (mode, uid, gid, data) in entries.items():
        dst = tree / path.lstrip('/')
        if any(parent.is_symlink() for parent in dst.parents): raise ValueError('symlink ancestor')
        if stat.S_ISLNK(mode):
            os.symlink(os.fsdecode(data), dst)
        elif stat.S_ISREG(mode):
            with dst.open('xb') as f: f.write(data)
        if not stat.S_ISLNK(mode): os.chmod(dst, stat.S_IMODE(mode))
        manifest.append(f'{mode:o}\t{uid}\t{gid}\t{path.lstrip("/")}\n')
    meta = a.work / 'root.manifest'; meta.write_text(''.join(manifest))
    subprocess.run([sys.executable, '-I', str(ROOT/'tools/apfs/mkapfs.py'), '-z', '--plain', 'fw',
                    '-o', str(a.out), f'redwood={tree},manifest={meta}'], check=True)
    actual = census(a.out)
    if actual != entries: raise ValueError('rebuilt root differs from expected tree')
    if digest(a.base.read_bytes()) != BASE_SHA: raise ValueError('baseline changed')
    print(f'PASS: {len(entries)} entries preserved; only {PLUGIN} replaced; baseline unchanged')
    print('new root SHA256', digest(a.out.read_bytes()))
    print('plugin SHA256', digest(executable))

if __name__ == '__main__': main()
