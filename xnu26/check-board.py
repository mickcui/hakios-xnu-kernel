#!/usr/bin/env python3
"""Compare local SDM845 DTBs with the kernel profile and the tested loader's source."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def inspect(dtb):
    def get(node, prop, kind="s"):
        return subprocess.check_output(["fdtget", "-t", kind, dtb, node, prop], text=True, timeout=10).strip()

    def cells(node, prop):
        return list(map(int, get(node, prop, "u").split()))

    require(get("/", "compatible").split() == ["oneplus,fajita", "qcom,sdm845"], "board identity")
    gic = "/soc@0/interrupt-controller@17a00000"
    require(get(gic, "compatible") == "arm,gic-v3", "GIC type")
    reg = cells(gic, "reg")
    require(len(reg) == 8 and reg[::2] == [0] * 4 and reg[3] == 65536, "GIC ranges")
    require(get("/timer", "compatible") == "arm,armv8-timer", "timer type")
    irqs = cells("/timer", "interrupts")
    require(len(irqs) == 12 and irqs[6:9] == [1, 3, 8], "virtual timer PPI")
    nodes = subprocess.check_output(["fdtget", "-l", dtb, "/cpus"], text=True, timeout=10).split()
    ids = sorted(int(n[4:], 16) for n in nodes if n.startswith("cpu@"))
    require(ids == [i << 8 for i in range(8)], "CPU affinity")
    capacities = []
    for n in ids:
        node = f"/cpus/cpu@{n:x}"
        require(get(node, "enable-method") == "psci" and cells(node, "reg") == [0, n], node)
        capacities.append(int(get(node, "capacity-dmips-mhz", "u")))
    require(len(set(capacities)) == 2 and min(capacities) > 0, "CPU capacities")
    mask = sum(1 << i for i, capacity in enumerate(capacities) if capacity == min(capacities))
    return dict(gic_dist=reg[1], gic_redist=reg[5], gic_redist_size=reg[7], vtimer_intid=irqs[7]+16,
                cores=len(ids), core_shift=8, small_cores=mask, psci=get("/psci", "method"))


def compare(profile, source, facts):
    require('features = <>;' in profile and 'type = "none";' in profile and 'loader {' not in profile,
            "expected identification only")
    block = source.split("static const struct platform platform_fajita = {", 1)[1].split("};", 1)[0]
    block = re.sub(r"/\*.*?\*/", "", block, flags=re.S)
    require('.name = "fajita"' in block and 'dt_prop_str(&w, "darwin-board", plat->name);' in source,
            "board handoff")
    require('dt_prop_u32(&w, "vtimer-intid", plat->vtimer_intid);' in source, "timer handoff")
    for key, expected in facts.items():
        if key == "psci":
            require(expected == "smc" and 'psci = "smc";' in profile and ".psci_hvc" not in block,
                    "PSCI method")
            continue
        if key != "vtimer_intid":
            values = re.findall(rf"^\s*{key.replace('_', '-')} = <(\w+)>;", profile, re.M)
            require([int(v, 0) for v in values] == [expected], f"profile {key}")
        if key == "gic_redist_size":
            require(f"plat->gic_redist - plat->io_base, {expected:#x} }}" in source, key)
        else:
            values = re.findall(rf"\.{key}\s*=\s*(\w+)", block)
            require([int(v, 0) for v in values] == [expected], f"loader {key}")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("linux", type=Path, help="pinned Linux replay directory")
    cli.add_argument("loader", type=Path, help="patched loader.c from test-loader.sh")
    cli.add_argument("dtb", nargs="+", type=Path, help="local device trees")
    args = cli.parse_args()
    tool = args.linux.resolve() / "reference/tools/boards.py"
    environment = dict(os.environ, HAKIOS_DEVICES=str(Path(__file__).resolve().parent / "boards"))
    profile = subprocess.check_output([sys.executable, "-I", "-B", tool, "show", "fajita"],
                                      text=True, env=environment)
    source = args.loader.read_text()
    results = []
    for path in args.dtb:
        facts = inspect(path)
        compare(profile, source, facts)
        results.append(dict(dtb_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), **facts))
    print(json.dumps(dict(scope="static DT and source only", checks=results), indent=2))


if __name__ == "__main__":
    main()
