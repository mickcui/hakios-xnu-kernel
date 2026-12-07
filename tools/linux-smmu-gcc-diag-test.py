#!/usr/bin/env python3
"""Compile actual patched GCC gate/probe with host mocks; no hardware access."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

HARNESS = r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#define __init
#define __ro_after_init
#define early_param(name, fn)
#define GFP_KERNEL 0
#define ARRAY_SIZE(a) (sizeof(a)/sizeof((a)[0]))
#define IS_ERR(p) ((p) == (void *)-5)
#define PTR_ERR(p) (-5)
#include "clock-ids.h"
struct device { void *of_node; };
struct platform_device { struct device dev; };
struct regmap { int unused; };
struct clk_regmap { int id; };
struct qcom_cc_desc { struct clk_regmap **clks; unsigned num_clks; void *gdscs; unsigned num_gdscs; };
static struct clk_regmap objects[256];
static struct clk_regmap *gcc_sdm845_clocks[256];
static const struct qcom_cc_desc gcc_sdm845_desc = { gcc_sdm845_clocks, 256, (void *)1234, 13 };
static const struct qcom_cc_desc wrong_desc = { 0 };
static const int gcc_dfs_clocks[] = {1,2};
static struct regmap map;
static int scenario, maps, writes, registrations, dfs, allocations;
static void *allocated[4];
static int of_machine_is_compatible(const char *s) { assert(!strcmp(s,"oneplus,fajita")); return scenario != 5; }
static int of_device_is_compatible(void *n, const char *s) { assert(!strcmp(s,"qcom,gcc-sdm845")); return scenario != 6; }
static const void *of_device_get_match_data(struct device *d) { return scenario == 7 ? &wrong_desc : &gcc_sdm845_desc; }
static void *devm_kmemdup(struct device *d, const void *p, size_t n, int flags) {
    ++allocations;
    if ((scenario == 8 && allocations == 1) || (scenario == 9 && allocations == 2)) return NULL;
    void *copy = malloc(n); assert(copy); memcpy(copy,p,n); allocated[allocations-1]=copy; return copy;
}
static struct regmap *qcom_cc_map(struct platform_device *p, const struct qcom_cc_desc *d) {
    ++maps; return scenario == 10 || scenario == 13 ? (void *)-5 : &map;
}
static int regmap_update_bits(struct regmap *p, unsigned reg, unsigned mask, unsigned value) {
    assert(p == &map && mask == 3 && value == 3);
    assert(reg == (writes ? 0x71028 : 0x09ffc)); ++writes; return 0;
}
static int qcom_cc_register_rcg_dfs(struct regmap *p, const int *clocks, size_t n) {
    ++dfs; return scenario == 11 || scenario == 14 ? -EIO : 0;
}
static int qcom_cc_really_probe(struct device *dev, const struct qcom_cc_desc *d, struct regmap *p) {
    ++registrations;
    int active = 0;
#ifdef CONFIG_SDM845_GCC_SMMU_DIAG
    active = scenario != 0 && scenario != 13 && scenario != 14;
#endif
    assert(d->num_clks == 256 && d->gdscs == (void *)1234 && d->num_gdscs == 13);
    assert((d != &gcc_sdm845_desc) == active);
    for (unsigned i=0;i<256;i++) {
        int excluded = i==GCC_CAMERA_AHB_CLK || i==GCC_CAMERA_AXI_CLK || i==GCC_CAMERA_XO_CLK;
        assert(d->clks[i] == (active && excluded ? NULL : &objects[i]));
    }
    return scenario == 12 ? -EIO : 0;
}
#include "gcc-sdm845-diag.h"
@PROBE@
int main(int argc, char **argv) {
    assert(argc == 2); scenario = atoi(argv[1]);
    for (unsigned i=0;i<256;i++) gcc_sdm845_clocks[i]=&objects[i];
    int expected=0;
#ifdef CONFIG_SDM845_GCC_SMMU_DIAG
    if (scenario != 0 && scenario != 13 && scenario != 14) {
        char *arg = scenario == 2 ? "bad" : scenario == 3 ? NULL : scenario == 17 ? "" : scenario == 18 ? "0" : scenario == 19 ? "2" : "1";
        int rc = gcc_sdm845_diag_setup(arg);
        if (scenario==2 || scenario==3 || scenario>=17) { assert(rc==-EINVAL); expected=-EINVAL; }
        else assert(rc==0);
        if (scenario==4 || scenario==15 || scenario==16) {
            assert(gcc_sdm845_diag_setup(scenario==15 ? "bad" : "1")==-EINVAL);
            assert(gcc_sdm845_diag_setup("1")==-EINVAL); expected=-EINVAL;
        }
    }
    if (scenario==5 || scenario==6) expected=-ENODEV;
    if (scenario==7) expected=-EINVAL;
    if (scenario==8 || scenario==9) expected=-ENOMEM;
#endif
    if (scenario==10 || scenario==13) expected=-5;
    if (scenario==11 || scenario==12 || scenario==14) expected=-EIO;
    struct platform_device dev = {{(void *)1}};
    assert(gcc_sdm845_probe(&dev)==expected);
    for (unsigned i=0;i<256;i++) assert(gcc_sdm845_clocks[i]==&objects[i]);
#ifdef CONFIG_SDM845_GCC_SMMU_DIAG
    if (scenario!=0 && scenario!=13 && scenario!=14) assert(writes==0);
    if (expected==-EINVAL || expected==-ENODEV || expected==-ENOMEM) assert(maps==0 && dfs==0 && registrations==0);
#else
    assert(allocations==0);
#endif
    if (scenario==0 || scenario==14) assert(writes==2);
    if (scenario==13) assert(writes==0);
    if (scenario==10 || scenario==11 || scenario==13 || scenario==14) assert(registrations==0);
    for (unsigned i=0;i<4;i++) free(allocated[i]);
    puts("PASS"); return 0;
}
'''


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', type=Path, required=True)
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    source = (args.input / 'gcc-sdm845.c').read_text()
    start = source.index('static int gcc_sdm845_probe(')
    end = source.index('\n}\n', start) + 3
    header = (args.input / 'gcc-sdm845-diag.h').read_bytes()
    (args.out / 'gcc-sdm845-diag.h').write_bytes(header)
    (args.out / 'clock-ids.h').write_bytes((args.source / 'include/dt-bindings/clock/qcom,gcc-sdm845.h').read_bytes())
    (args.out / 'host.c').write_text(HARNESS.replace('@PROBE@', source[start:end]))
    commands = []
    def run(label, argv):
        r = subprocess.run(list(map(str, argv)), cwd=args.out, capture_output=True)
        (args.out / (label + '.log')).write_bytes(r.stdout + r.stderr)
        commands.append(dict(argv=list(map(str, argv)), exit=r.returncode))
        (args.out / 'commands.json').write_text(json.dumps(commands, indent=2))
        if r.returncode: raise RuntimeError(label)
    count = 0
    for mode in ('n', 'y'):
        cmd = ['clang-21', '-g', '-O1', '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
               str(args.out / 'host.c'), '-o', str(args.out / ('host-' + mode))]
        if mode == 'y': cmd += ['-DCONFIG_SDM845_GCC_SMMU_DIAG=1']
        run('compile-' + mode, cmd)
        cases = range(20) if mode == 'y' else [0, 1, 10, 11, 12, 13, 14]
        for case in cases:
            run(f'case-{mode}-{case}', [args.out / ('host-' + mode), str(case)])
            count += 1
    result = dict(actual_gate_and_probe_cases=count, sanitizers='ASan+UBSan', exit=0,
                  header_sha256=hashlib.sha256(header).hexdigest(), hardware_tested=False,
                  limits='Mocks do not exercise real common.c, clock core, GDSC, RPMh or firmware.')
    (args.out / 'result.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result))

if __name__ == '__main__':
    main()
