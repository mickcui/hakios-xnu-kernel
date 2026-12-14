#!/usr/bin/env python3
"""Validate the optional 12377 health build and its QEMU wrong-board stop."""
import argparse
import json
from pathlib import Path
import re
import runpy
import subprocess

boot = runpy.run_path(str(Path(__file__).with_name("verify_boot.py")))
require, sha = boot["require"], boot["sha"]
TREE = "60c19640e55ba3fc6e9cad815c8690db2e66867d"


def output(*cmd):
    return subprocess.check_output(cmd, text=True, timeout=45).strip()


def kernel_check(linux):
    x = linux / "xnu-12377"
    ref = linux / "reference"
    board = x / "bsd/dev/board"
    obj = x / "BUILD/obj/DEVELOPMENT_ARM64_BCM2837"
    kernel = x / "BUILD/obj/mach.development.bcm2837"
    for tag in ("assembled", "HEAD"):
        require(output("git", "-C", x, "rev-parse", tag + "^{tree}") == TREE, "health tree")
    require(not output("git", "-C", x, "status", "--porcelain"), "modified XNU source")
    for name in ("drivers.c", "health_core.c", "fajita_health.c", "thermal_sdm845.c", "fajita_sensors.inc"):
        require((board/name).read_bytes() == (ref/"drivers/board"/name).read_bytes(), name)
    require((x/"osfmk/arm64/loader_return.c").read_bytes() ==
            (ref/"arch/arm64/kernel/loader_return.c").read_bytes(), "return source")
    for name, digest in {
        "kconfig.h": "05836675df17b5388ba575b852ad05c544af57210027701640840f959ae093d8",
        "board_table.h": "ac4541ac9b6e117a6d9585cfb353a8b802a60efd8c2b3bd9dbb387385f241590",
    }.items():
        require(sha((board/name).read_bytes()) == digest, name)
    require(not output("llvm-nm", "-u", kernel), "unresolved kernel symbols")
    symbols = set(re.findall(r"^[0-9a-f]+ \w (\S+)$", output("llvm-nm", kernel), re.M))
    edges = {
        "bsd/DEVELOPMENT/drivers.o": {"_fajita_health_init"},
        "bsd/DEVELOPMENT/fajita_health.o": {
            "_loader_health_stop", "_loader_health_ready", "_hakios_health_check",
            "_hakios_health_thermal_publish", "_hakios_health_battery_publish", "_hakios_thermal_sdm845",
        },
        "osfmk/DEVELOPMENT/loader_return.o": {"_fajita_health_quiesce"},
    }
    for name, required in edges.items():
        refs = set(output("llvm-nm", "-u", obj/name).splitlines())
        require(required <= refs and required <= symbols, name + " missing linked health hooks")
        if name.endswith("/drivers.o"):
            require(not refs & {"_hakios_battery_init", "_hakios_thermal_init", "_hakios_ufs_init",
                                "_hakios_adreno_init"}, "conflicting driver")
    return sha(kernel.read_bytes())


def arguments(cpu):
    return (f"-v cpus={cpu} rd=md0 ufs=0 loader_return_after=60 health_diag=1 battery=1 "
            "battery_bq=1 battery_stop=20 battery_stop_poll=5 thermal=1 thermal_stop=95")


def check_stop(raw, cpu, version):
    live, log, size = boot["split_return"](raw)
    command = f"debug=0x8 serial=3 hakios_kver={version} {arguments(cpu)}"
    require("battery_shared_pa=" not in live + log, "unexpected battery mailbox")
    require(boot["capture"](r"^cmdline: (debug=.*)$", live) == command, "health boot arguments")
    for text in ("RAM-ONLY: USB logs only", "platform qemu-virt", f"kernel.ver={version}\n",
                 f"cmdline: {len(command)} of 1023 characters\n", "Darwin Kernel Version 12377.121.6:"):
        require(text in live, "missing " + text)
    stop = "health26: stop reason=board samples=0 stop_failed=0 restore_failed=0"
    marker = "--- health26 protective stop ---"
    require("board: qemu-virt " in log and "made of fajita_health.config" in log, "wrong board/config")
    require(log.count(marker) == 1 and log.find("board: qemu-virt ") < log.find(stop) < log.index(marker),
            "missing or repeated protective stop")
    require(not re.search(r"health26: (?:begin|seq=|TSENS)|loader_return_after expired|"
                          r"the host asked for the end|user space: /sbin/launchd|load_init_program:|"
                          r"a shell on the console|does not start|could not hand stop", live + log, re.I),
            "sensor activity, normal boot or unrelated return")
    require(f"GenericARMPE: all {cpu} processors are running" in log, "CPU count")
    return dict(cpu=cpu, reason="board", bytes=size, serial_sha256=sha(raw))


def verify_stops(folder, controls, digest):
    base = boot["verify"](controls)
    require(base["kernel"] == digest, "kernel/control mismatch")
    results = []
    for cpu in (1, 4):
        prefix = folder/f"cpu{cpu}"
        version = "ios26-health-" + digest[:8]
        require(prefix.with_suffix(".rc").read_text().strip() == "0", "runner status")
        xnup = prefix.with_suffix(".xnup").read_bytes()
        require(boot["unpack"](xnup) == {
            "kernel": (controls/"hakios-kernel").read_bytes(),
            "ramdisk": (controls/"static-root.img").read_bytes(),
            "loader.efi": (controls/"xnuloader/loader.efi").read_bytes(),
            "kernel.ver": version.encode()+b"\0", "cmdline": arguments(cpu).encode()+b"\0",
        }, "health XNUP contents")
        raw = prefix.with_suffix(".serial.log").read_bytes()
        result = check_stop(raw, cpu, version)
        mutations = [(b"serial=3 ", b"serial=3 battery_shared_pa=0x0000000000000001 "),
                     (b"reason=board", b"reason=other"), (b"health26 protective", b"health26 fictitious"),
                     (b"== XNULOADER v3 ==", b"health26: seq=1"), (b"== XNULOADER v3 ==", b"panic("),
                     (b"== XNULOADER v3 ==", b"loader_return_after expired"),
                     (b"== END QEMU RETURN LOG ==", b"incomplete"), (b"health_diag=1", b"health_diag=0")]
        for old, new in mutations:
            require(old in raw, "ineffective mutation")
            try:
                check_stop(raw.replace(old, new), cpu, version)
            except ValueError:
                continue
            raise ValueError(f"false acceptance for {old}")
        results.append(dict(result, xnup_sha256=sha(xnup), negative_cases=len(mutations)))
    return results


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("linux", type=Path)
    cli.add_argument("--stops", type=Path, nargs=2, metavar=("DIR", "CONTROLS"))
    cli.add_argument("--args", type=int, choices=(1, 4))
    args = cli.parse_args()
    if args.args:
        print(arguments(args.args))
    else:
        digest = kernel_check(args.linux)
        info = dict(kernel=digest, tree=TREE, scope="linked health diagnostic, QEMU only")
        if args.stops:
            info["stops"] = verify_stops(*args.stops, digest)
        print(json.dumps(info, indent=2))
