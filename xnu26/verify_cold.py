#!/usr/bin/env python3
"""Check the first 23G90 cache mapping by launchd in a traced QEMU run.

This is a path regression test. A successful run says nothing about the
task-cache signature, XPC availability, graphics, or hardware support.
"""
import argparse
import json
from pathlib import Path
import re
import runpy

boot = runpy.run_path(str(Path(__file__).with_name("verify_boot.py")))
require = boot["require"]
capture = boot["capture"]


def cache_names():
    # The three data/readonly/linkedit groups in the 23G90 cache index.
    suffix = {start + n: tag for start in (33, 70, 81)
              for n, tag in enumerate((".dylddata", ".dyldreadonly", ".dyldlinkedit"))}
    prefix = "dyld_shared_cache_arm64e"
    return [prefix] + [prefix + f".{n:02d}" + suffix.get(n, "") for n in range(1, 84)]


def verify(raw):
    live, log, size = boot["split_return"](raw)
    args = capture(r"^cmdline: (debug=.*)$", live)
    require(re.fullmatch(r"debug=0x8 serial=3 hakios_kver=ios26-launch-[0-9a-f]{8} "
                         r"-v cpus=1 rd=md0 ufs=0 virtio_blk=1 loader_return_after=45 "
                         r"systrace=2 systrace_name=launchd trace_open=launchd", args), "command line")
    require("RAM-ONLY: USB logs only" in live and "platform qemu-virt" in live, "platform")
    require(not re.search(r"IOS26_(?:TEST_|CHILD_|DYLD_|STOP:|PS_\w*FAILED)|no dyld cache|"
                          r"Library not loaded|pid 1 exited|Unable to find AMFI", live + log, re.I),
            "preloaded cache or failed boot")
    pos = 0
    for line in ("IOS26_PHASE: init pid 1",
                 "vfs_switch_root : done shuffling mount points with error: 0",
                 "IOS26_READ: /sbin/launchd 620432", "IOS26_READ: /usr/lib/dyld 1333584",
                 "IOS26_READ: /System/Library/xpc/launchd.plist 2280931",
                 "IOS26_READ: /System/Library/xpc/launchd.plist.sig 29458",
                 "IOS26_READ: /System/Cryptexes/OS/System/Library/Caches/com.apple.dyld/"
                 "dyld_shared_cache_arm64e 622592",
                 "IOS26_READ: /System/Cryptexes/App/usr/libexec/AuthenticationServicesAgent 352656",
                 "IOS26_CACHE: readonly union preserved=2 identical=86",
                 "IOS26_PHASE: root + OS + App + ramfs ready (129 entries)",
                 "IOS26_HW: hw.target rc=0 errno=0 value=V57AP",
                 "IOS26_HW: hw.product rc=0 errno=0 value=iPhone18,3",
                 "IOS26_PHASE: exec /sbin/launchd pid 1"):
        token = "\n" + line + "\n"
        require(live.count(token) == 1 and live.index(token) >= pos, line)
        pos = live.index(token) + len(token) - 1
    trace = live[pos:]
    require("Darwin Ignition Sequence" in trace and "Darwin Bootstrapper Version" in log,
            "original PID 1")
    # Read the live trace once. The kernel ring may wrap and repeats parts of it.
    markers = []
    for line in trace.splitlines():
        if "Darwin Bootstrapper Version" in line:
            markers.append("bootstrap")
        m = re.fullmatch(r'systrace: launchd\[1\] (\w+)\([^)]*\)(?: "([^"]*)")? = (-?\d+)', line)
        if not m:
            continue
        op, path, err = m.groups()
        if op == "shared_region_check_np":
            markers.append("check " + err)
        elif op == "open" and path == "/System/Library/Caches/com.apple.dyld/":
            markers.append("dir " + err)
        elif op == "openat" and path and path.startswith("dyld_shared_cache_arm64e"):
            require(err == "0", "cache open")
            markers.append(path)
        elif op == "shared_region_map_and_slide_2_np":
            markers.append("map " + err)
    require(markers == ["check 12", "dir 0", "check 12", *cache_names(),
                        "map 0", "check 0", "check 0", "bootstrap"], "PID 1 cold cache sequence")
    snapshots = re.findall(r"^IOS26_PS_BEGIN (\d+)\n(.*?)^IOS26_PS_END \1$", trace, re.M | re.S)
    require([i for i, _ in snapshots] == list("12345") and
            all(re.search(r"^ +1 +0 +0 +launchd$", ps, re.M) for _, ps in snapshots), "PID 1 snapshots")
    beat = int(capture(r"^QEMU XNULIVE4 heartbeat (\d+)$", live))
    require(beat >= 4 and log.count("--- loader_return_after expired ---") == 1, "heartbeat or timer")
    return dict(scope="23G90 PID 1 first cache mapping only", system_accepted=False,
                bytes=size, heartbeat=beat, cache_files=len(cache_names()), snapshots=len(snapshots),
                preboot_lookup_25="failed to lookup preboot: 25" in log,
                serial_sha256=boot["sha"](raw))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial", type=Path)
    ns = parser.parse_args()
    print(json.dumps(verify(ns.serial.read_bytes()), indent=2))
