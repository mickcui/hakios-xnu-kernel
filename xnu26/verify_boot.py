#!/usr/bin/env python3
"""Check the pinned XNU 12377 static PID 1 test, including its returned log."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unpack(data):
    magic, size = struct.unpack_from("<II", data)
    require(magic == 0x50554E58 and size == len(data) - 8, "XNUP header")
    entries = {}
    pos = 8
    while pos + 24 <= len(data):
        key, length, reserved = struct.unpack_from("<16sII", data, pos)
        pos += 24
        name = key.rstrip(b"\0").decode("ascii")
        require(not reserved and name not in entries, "XNUP duplicate or reserved field")
        if not name:
            require(not length and pos == len(data), "XNUP terminator")
            return entries
        end = pos + length
        require(end <= len(data), "XNUP length")
        entries[name] = data[pos:end]
        pos = end + (-length % 16)
        require(not any(data[end:pos]), "XNUP padding")
    raise ValueError("missing XNUP terminator")


def capture(pattern, text):
    rows = re.findall(pattern, text, re.M)
    require(len(rows) == 1, f"expected one match for {pattern!r}, got {len(rows)}")
    return rows[0]


def check_stage0(live, root_size, tools_size):
    # The upstream shell prints a fixed /sbin/launchd label even after exec.
    # Require the distinct PID 1 and data markers from our diagnostic init.
    position = 0
    for token in ("load_init_program: attempting to load /sbin/launchd\n",
                  "IOS26_STAGE0: /redwood/sbin/init pid 1\n",
                  "IOS26_STAGE0: /private/var fresh write and read OK\n",
                  "a shell on the console:", "\nIOS26_VAR_FROM_PID1\n", "\nIOS26_XNUP_OK\n"):
        require(live.count(token) == 1 and live.find(token) >= position, f"missing or unordered {token!r}")
        position = live.index(token) + len(token)
    for mount, length in (("/", root_size), ("/redwood", tools_size)):
        source, kb = capture(rf"^{mount}: apfs from ([^,\n]+), (\d+) KB, 0 KB free, read only$", live)
        require(int(kb) * 1024 == length, f"{mount} size")
        require(source == ("root_device" if mount == "/" else "/dev/md1"), f"{mount} source")
    capture(r"^/private/var: ramfs from ramfs, \d+ KB, \d+ KB free$", live)
    for name, size, fnv in (("CoreServices/SystemVersion.plist", 572, "72b0215fe02a83a4"),
                            ("xpc/launchd.plist", 2280931, "00cc076c561d5edb"),
                            ("xpc/launchd.plist.sig", 29458, "50e08e916b7dad21")):
        capture(rf"^/System/Library/{re.escape(name)}: {size} bytes in \d+ ms, fnv1a {fnv}$", live)


def check_dyld(live):
    capture(r"^/private/preboot/Cryptexes/OS: apfs from /dev/rvblk0, 5138432 KB, 0 KB free, read only$", live)
    capture(r"^/System/Cryptexes/OS/System/Library/Caches/com\.apple\.dyld/dyld_shared_cache_arm64e: "
            r".* 622592 bytes, owner 0:80$", live)
    require(not re.search(r"ended by signal|does not start|not mounted|Library not loaded|no dyld cache|"
                          r"EXC_CORPSE_NOTIFY|not waited for", live, re.I), "dynamic execution failed")
    ordered = re.findall(r"^IOS26_(?:CHILD|DYLD)_ARM64E?_OK$|^run: pid \d+ exited with \d+$", live, re.M)
    require(len(ordered) == 6, "dynamic program and child markers")
    for i, arch in enumerate(("ARM64E", "ARM64")):
        child, parent, status = ordered[i * 3:i * 3 + 3]
        require(child == f"IOS26_CHILD_{arch}_OK" and parent == f"IOS26_DYLD_{arch}_OK"
                and status.endswith(" exited with 0"), f"{arch} spawn or exit")


def split_return(raw):
    text = raw.replace(b"\r\n", b"\n").decode("utf-8", errors="replace")
    require(text.count("== QEMU RETURN LOG ==\n") == 1, "no unique returned log")
    live, log = text.split("== QEMU RETURN LOG ==\n")
    require(log.endswith("\n== END QEMU RETURN LOG ==\n"), "incomplete return")
    log = log.removesuffix("\n== END QEMU RETURN LOG ==\n")
    size = int(capture(r"^returned (\d+) 0$", live))
    require(size == len(log.encode()) == int(capture(r"kernel returned: log at \w+, (\d+) bytes", live)),
            "returned kernel log length mismatch")
    live = live.replace("\r", "")
    require(not re.search(r"== (?:EARLY )?PANIC|panic\(|kernel panic|early (?:kernel )?exception|"
                          r"SIG(?:SEGV|BUS|ILL|TRAP|ABRT)|failed lookup|invalid kernel log|REFUSED:|"
                          r"TRUNCATED:|quarantine|kernel hung|crash report|STOPPED AT CHECKPOINT|"
                          r"IOS26_STAGE0 FAILED|stage0: cannot|before this kernel.s build|no time given: the calendar", text, re.I),
            "panic, exception, crash or aborted boot")
    return live, log, size


def check_log(raw, cpu, version, args, *, tools_size=4194304, system_size=None, dyld=False):
    live, log, size = split_return(raw)
    require("health26" not in live + log, "unexpected health diagnostic")
    combined = f"debug=0x8 serial=3 hakios_kver={version} {args}"
    for line in ("RAM-ONLY: USB logs only", "platform qemu-virt", f"kernel.ver={version}\n",
                 f"cmdline: {len(combined)} of 1023 characters\n", f"cmdline: {combined}\n",
                 "Darwin Kernel Version 12377.121.6:", "BSD root: md0", f"  processors {cpu}\n",
                 "hw.board.name: qemu-virt\n", "\nIOS26_XNUP_OK\n", "vm: pages of 16 KB:"):
        require(line in live, f"missing {line!r}")
    if system_size is not None:
        check_stage0(live, system_size, tools_size)
        if dyld:
            check_dyld(live)
    else:
        require("/: apfs from root_device, 4096 KB, 0 KB free, read only" in live, "static root")
    require(live.count("user space: /sbin/launchd, pid 1,") == 1, "PID 1")
    # The pinned sysctl_sysctl_bootargs omits the RAM root after the kernel has mounted it.
    require(capture(r"^kern.bootargs: (.*)$", live).split() ==
            combined.replace("rd=md0", "").split(), "boot arguments as reported by kern.bootargs")
    times = [int(s) for s in re.findall(r"^up 0 min (\d+) s,", live, re.M)]
    require(len(times) == 2 and times[0] < times[1], "uptime did not advance")
    beat = int(capture(r"^QEMU XNULIVE4 heartbeat (\d+)$", live))
    require(beat >= (4 if dyld else 2) and log.count("--- loader_return_after expired ---") == 1, "heartbeat / timer")
    require(f"GenericARMPE: all {cpu} processors are running" in log, "processors not running")
    gic = re.findall(r"gic: v3, .*?cpu (\d+)'s redistributor .*?virtual timer on PPI (\d+)", log)
    require(sorted(gic) == [(str(n), "27") for n in range(cpu)], "GIC CPU or timer selection")
    isar, pitch = capture(r"QEMU ID_AA64ISAR1_EL1=([\da-f]+) stride=(\d+)", live)
    require(int(pitch) == 4512 and "display 1125 x 2436 " in live, "ramfb pitch or size")
    def numbers(pattern):
        return [int(a, 16) for a in capture(pattern, live)]
    base, length = numbers(r"phys window (\w+) size (\w+), claim status 0")
    low, high = numbers(r"kernel loaded at pa (\w+)\.\.(\w+)")
    rd, rd_size = numbers(r"ramdisk at pa (\w+) size (\w+)")
    dt, dt_len, ba, top = numbers(r"device tree (\w+) len (\w+), boot_args (\w+), top (\w+)")
    disk_end = rd + rd_size
    if system_size is not None:
        system, size0 = numbers(r"resident image at pa (\w+) size (\w+): it is the root \(md0\), the payload ramdisk is md1")
        require(disk_end <= system == base + 0x08000000 and size0 == system_size, "resident layout")
        disk_end = system + size0
    require(base <= low < high == rd and disk_end == dt and dt < dt + dt_len <= ba
            and ba + 16384 == top <= base + length and rd_size == tools_size, "physical layout")
    require(f"max_mem_actual {length:#x} " in live, "boot_args memory size")
    notes = [line for line in log.splitlines() if re.search(
        r"failed|not found|warning|warn:|exception|unknown|not supported|unable|denied|missing|error", line, re.I)]
    return dict(cpus=cpu, heartbeat=beat, uptime=times, ppi=gic, isar1=isar, pitch=int(pitch),
                window=length, returned_bytes=size, review=notes, serial_sha256=sha(raw))


def verify(folder, stage0=False, *, dyld=False):
    stage0 = stage0 or dyld
    kernel = (folder / "hakios-kernel").read_bytes()
    loader = (folder / "xnuloader/loader.efi").read_bytes()
    disk = (folder / ("root.apfs" if stage0 else "static-root.img")).read_bytes()
    kind = "dyld" if dyld else "stage0" if stage0 else "qemu"
    version = f"ios26-{kind}-" + sha(kernel)[:8]
    entries = {"kernel": kernel, "ramdisk": disk, "loader.efi": loader, "kernel.ver": version.encode() + b"\0"}
    info = dict(scope="QEMU static PID 1 only", kernel=sha(kernel), loader=sha(loader), disk=sha(disk))
    if stage0:
        entries["resident"] = (folder / "system.apfs").read_bytes()
        info.update(scope="QEMU stage0 and static diagnostic init only", system=sha(entries["resident"]))
        if dyld:
            loader_hash = sha((folder / "system/usr/lib/dyld").read_bytes())
            require(loader_hash == "92c99614bc15a6e4fac1e985fbdd649bdf5de86ba2c5735d7a234ab715d30f72", "23G90 dyld")
            info.update(scope="QEMU static PID 1, 23G90 dyld, ARM64E and ARM64 posix_spawn", dyld=loader_hash)
    else:
        require(len(disk) == 4194304, "static disk size")
    results = []
    for cpu in (1, 4):
        prefix = folder / f"cpu{cpu}"
        require(prefix.with_suffix(".rc").read_text().strip() == "0", "QEMU runner exit")
        args = f"-v cpus={cpu} rd=md0 ufs=0 "
        args += "virtio_blk=1 loader_return_after=40" if dyld else "loader_return_after=18"
        payload = prefix.with_suffix(".xnup").read_bytes()
        require(unpack(payload) == {**entries, "cmdline": args.encode() + b"\0"}, "XNUP entry contents")
        result = check_log(prefix.with_suffix(".serial.log").read_bytes(), cpu, version, args,
                           tools_size=len(disk), system_size=len(entries["resident"]) if stage0 else None, dyld=dyld)
        results.append(dict(payload_sha256=sha(payload), **result))
    return dict(**info, runs=results)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--stage0", action="store_true")
    mode.add_argument("--dyld", action="store_true")
    args = cli.parse_args()
    print(json.dumps(verify(args.folder, args.stage0, dyld=args.dyld), indent=2))
