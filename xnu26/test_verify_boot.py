#!/usr/bin/env python3
"""Exercise the result checker against single, dual and dynamic QEMU captures."""
import argparse
from pathlib import Path
import re
import runpy
import struct

boot = runpy.run_path(str(Path(__file__).with_name("verify_boot.py")))


def reject(fn, why, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError as error:
        if why not in str(error):
            raise
        return
    raise AssertionError(f"accepted bad input: {why}")


def test(folder, dual, dyld=False):
    result = boot["verify"](folder, dual, dyld=dyld)
    kind = "dyld" if dyld else "stage0" if dual else "qemu"
    version = f"ios26-{kind}-" + result["kernel"][:8]
    options = {}
    if dual:
        options = dict(dyld=dyld, tools_size=(folder / "root.apfs").stat().st_size,
                       system_size=(folder / "system.apfs").stat().st_size)
    for cpu in (1, 4):
        raw = (folder / f"cpu{cpu}.serial.log").read_bytes()
        args = f"-v cpus={cpu} rd=md0 ufs=0 "
        args += "virtio_blk=1 loader_return_after=40" if dyld else "loader_return_after=18"
        mutations = [
            (rb"returned \d+ 0", b"returned 1 0", "length mismatch"),
            (rb"heartbeat \d+", b"heartbeat 1", "heartbeat"),
            (rb"== END QEMU RETURN LOG ==", b"incomplete", "incomplete return"),
            (rb"== XNULOADER v3 ==", b"== PANIC: test", "panic"),
            (rb"== XNULOADER v3 ==", b"failed lookup", "panic"),
            (rb"== XNULOADER v3 ==", b"health26: begin", "unexpected health diagnostic"),
            (rb"== XNULOADER v3 ==", b"before this kernel's build", "panic"),
            (rb"virtual timer on PPI 27", b"virtual timer on PPI 19", "GIC"),
            (rb"all [14] processors are running", b"all 0 processors are running", "processors"),
            (rb"stride=4512", b"stride=4500", "pitch"),
            (rb"ramdisk at pa \w+ size \w+", b"ramdisk at pa 0 size 0", "layout"),
            (rb"cmdline: debug=", b"cmdline: other=", "missing"),
            (rb"user space: /sbin/launchd, pid 1,", b"user space: /sbin/launchd, pid 2,", "PID 1"),
        ]
        if dual:
            mutations += [
                (rb"from /dev/md1,", b"from /dev/md0,", "source"),
                (rb"/private/var: ramfs", b"/private/var: other", "expected one"),
                (rb"IOS26_VAR_FROM_PID1", b"IOS26_VAR_NO_DATA", "missing or unordered"),
                (rb"00cc076c561d5edb", b"00cc076c561d5edc", "expected one"),
                (rb"resident image at pa \w+", b"resident image at pa 0", "resident layout"),
            ]
        if dyld:
            mutations += [
                (rb"heartbeat \d+", b"heartbeat 3", "heartbeat"),
                (rb"5138432 KB, 0 KB free, read only", b"5138432 KB, 0 KB free, writable", "expected one"),
                (rb"622592 bytes, owner", b"622591 bytes, owner", "expected one"),
                (rb"IOS26_CHILD_ARM64E_OK", b"no child", "dynamic program"),
                (rb"IOS26_DYLD_ARM64_OK", b"no parent", "dynamic program"),
                (rb"IOS26_CHILD_ARM64_OK", b"IOS26_CHILD_ARM64E_OK", "ARM64 spawn"),
                (rb"run: pid \d+ exited with 0", b"run: pid 2 exited with 1", "ARM64E spawn"),
                (rb"IOS26_DYLD_ARM64E_OK", b"ended by signal 6", "dynamic execution failed"),
                (rb"IOS26_CHILD_ARM64_OK", b"Library not loaded", "dynamic execution failed"),
            ]
        for pattern, replacement, why in mutations:
            # Mutate all copies, keeping the returned log length intact for kernel-only messages.
            bad = re.sub(pattern, replacement, raw, count=0 if why in ("processors", "GIC") else 1)
            if bad == raw:
                raise AssertionError(f"fixture did not exercise {pattern}")
            reject(boot["check_log"], why, bad, cpu, version, args, **options)
        print(f"cpu={cpu}, kind={kind}: valid capture and {len(mutations)} rejections")


def test_entries():
    def pack(entries):
        body = b"".join(struct.pack("<16sII", key, len(data), 0) + data + bytes(-len(data) % 16)
                        for key, data in entries) + bytes(24)
        return struct.pack("<II", 0x50554E58, len(body)) + body

    unpack = boot["unpack"]
    data = pack([(b"kernel", b"x")])
    reject(unpack, "header", data[:-1])
    reject(unpack, "duplicate", pack([(b"kernel", b"x"), (b"kernel", b"x")]))
    reject(unpack, "padding", data[:33] + b"x" + data[34:])
    reject(unpack, "length", data[:24] + b"\xff" * 4 + data[28:])
    reject(unpack, "terminator", data[:-24] + b"x" + bytes(23))
    print("XNUP: 5 rejections")


def test_panic(path):
    """A fully returned guest may have panicked after the last live output."""
    raw = path.read_bytes()
    live, returned = raw.split(b"== QEMU RETURN LOG ==")
    if b"== PANIC:" not in returned:
        raise AssertionError("expected a real panic in the returned log")
    header = live.replace(b"\r", b"").decode(errors="replace")
    version = boot["capture"](r"^\s*kernel\.ver=(\S+)$", header)
    args = boot["capture"](r"^cmdline: .* hakios_kver=\S+ (.+)$", header)
    cpu = int(boot["capture"](r"\bcpus=(\d+)\b", args))
    reject(boot["check_log"], "panic, exception, crash or aborted boot", raw, cpu, version, args)
    print(f"cpu={cpu}, {path.parent.name}: rejected returned panic")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("single", type=Path)
    cli.add_argument("dual", type=Path)
    cli.add_argument("dynamic", type=Path, nargs="?")
    cli.add_argument("--panic-log", type=Path, action="append", default=[])
    args = cli.parse_args()
    test_entries()
    test(args.single, False)
    test(args.dual, True)
    if args.dynamic:
        test(args.dynamic, True, dyld=True)
    for path in args.panic_log:
        test_panic(path)
