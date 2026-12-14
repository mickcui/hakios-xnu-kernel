#!/usr/bin/env python3
"""Prepare a 23G90 cache path check and the one link on a new QEMU tools disk."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy

CACHE = "/System/Library/Caches/com.apple.dyld"
PREFIX = "dyld_shared_cache_arm64e"
VOLUME = "48f22bc4e265db11d42f5604f36e77cbac94b5ab372ecf9dceb88079a1aa346d"
TABLE = "8f14734214258abfa96cbba5fa954cd2ef7bd7739c29a5d2a9d3d433239d056f"


def make_table(report):
    names = runpy.run_path(str(Path(__file__).with_name("verify_cold.py")))["cache_names"]()
    if (report["scope"] != "static_cache_layout" or report["build"] != "23G90"
            or report["systemos_sha256"] != VOLUME or report["cache"] != CACHE + "/" + PREFIX
            or report["subcaches"] != 83 or len(report["members"]) != len(names)):
        raise ValueError("unexpected SystemOS cache report")
    # Only fixed names enter the header. verify_cache.py measures logical sizes
    # after decompression. The atlas size is from the same volume's directory.
    sizes = {n: report["members"][n.removeprefix(PREFIX) or "main"]["bytes"] for n in names}
    sizes[PREFIX + ".symbols"] = report["symbols"]["bytes"]
    sizes[PREFIX + ".atlas"] = 2790670
    if not all(type(n) is int and 0 < n < 2**32 for n in sizes.values()):
        raise ValueError("invalid logical size")
    data = "".join(f'    {{ OS CACHE_DIR "/{n}", {size} }},\n'
                   for n, size in sorted(sizes.items())).encode("ascii")
    if hashlib.sha256(data).hexdigest() != TABLE:
        raise ValueError("unexpected 23G90 cache file lengths")
    return data


def prepare(report, output):
    data = make_table(report)
    output.mkdir(mode=0o700)
    links = output / "root" / "cache-links"
    links.mkdir(parents=True)
    (links / "com.apple.dyld").symlink_to("/System/Cryptexes/OS" + CACHE)
    (output / "cache-paths.h").write_bytes(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="JSON output of verify_cache.py")
    parser.add_argument("output", type=Path, help="new private build directory on Linux")
    args = parser.parse_args()
    prepare(json.loads(args.report.read_bytes()), args.output)
