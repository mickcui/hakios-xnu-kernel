#!/usr/bin/env python3
"""Exercise the real 23G90 one-core trace and reject corrupted or warmed runs."""
import argparse
from pathlib import Path
import re
import runpy

verify = runpy.run_path(str(Path(__file__).with_name("verify_cold.py")))["verify"]


def reject(raw, label):
    try:
        verify(raw)
    except ValueError as exc:
        print(f"{label}: rejected ({exc})")
        return
    raise AssertionError("accepted " + label)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial", type=Path)
    parser.add_argument("--reject", type=Path, action="append", default=[])
    args = parser.parse_args()
    raw = args.serial.read_bytes()
    print(verify(raw))
    substitutions = [
        (b"RAM-ONLY:", b"UNKNOWN:"),
        (b"ufs=0", b"ufs=1"),
        (b"platform qemu-virt", b"platform other"),
        (b"preserved=2 identical=86", b"preserved=2 identical=85"),
        (b"com.apple.dyld/\" = 0", b"com.apple.dyld/\" = 2"),
        (b"launchd.plist.sig 29458", b"launchd.plist.sig 0"),
        (b"dyld_shared_cache_arm64e.01\"", b"dyld_shared_cache_arm64e.02\""),
        (b".83.dyldlinkedit\" = 0", b".83.dyldlinkedit\" = 9"),
        (b"launchd[1] shared_region_map", b"launchd[2] shared_region_map"),
        (b"Darwin Bootstrapper Version", b"Unknown Bootstrapper Version"),
        (b"IOS26_PS_BEGIN 2", b"IOS26_PS_BEGIN 1"),
        (b"IOS26_PS_END 5", b"IOS26_PS_END 4"),
        (b"QEMU XNULIVE4 heartbeat ", b"QEMU XNULIVE4 heartbeat 0 "),
        (b"--- loader_return_after expired ---", b"--- loader_return_after skipped ---"),
        (b"== END QEMU RETURN LOG ==", b"truncated"),
    ]
    for before, after in substitutions:
        if before not in raw:
            raise AssertionError("no fixture for " + str(before))
        reject(raw.replace(before, after, 1), str(before))
    for tag in (b"IOS26_TEST_BEGIN:", b"IOS26_STOP:", b"pid 1 exited", b"== PANIC:",
                b"Unable to find AMFI", b"failed lookup"):
        reject(tag + b"\n" + raw, str(tag))
    for call, old, new in [(b"check", b"12", b"0"), (b"check", b"0", b"12"),
                           (b"map_and_slide_2", b"0", b"1")]:
        pattern = rb"(launchd\[1\] shared_region_" + call + rb"_np\([^)]*\) = )" + old + rb"\b"
        corrupted, count = re.subn(pattern, lambda m: m[1] + new, raw, count=1)
        if not count:
            raise AssertionError("no fixture for " + str(call))
        reject(corrupted, str(call + b"=" + new))
    for path in args.reject:
        reject(path.read_bytes(), path.parent.name)
    print(f"rejected {len(substitutions) + 9} synthetic cases and {len(args.reject)} real runs")


if __name__ == "__main__":
    main()
