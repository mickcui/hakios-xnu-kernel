#!/usr/bin/env python3
"""Compile and exercise the ACTUAL RAM PID1 C using a complete fake OS boundary.

Run under existing Linux/WSL Python, never as PID1. No target init is executed.
All PID1 file IO/mount/clock/poweroff/signal/isolation calls are replaced in C.
No phone, mount namespace, block devices, or root privileges are required.
An empty --out directory is required; logs, exact commands/exit codes, source
snapshots, sanitizer binaries and SHA256 evidence remain there.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import re
import zlib

BASE = {
    "schema_version": 1,
    "producer": "arm-smmu-sw-state-a/1",
    "reference_commit": "a4a685e21b3a97d5b2ee39ac612929c1a868fd20",
    "instance": 1,
    "source": "linux_software_state",
    "coverage_scope": "probe_metadata",
    "coverage_complete": True,
    "dynamic_tables": "not_exported",
    "hardware_readback_collected": False,
    "firmware_ownership_proven": False,
    "write_authorized": False,
    "board": "oneplus,fajita",
    "compatible": "qcom,sdm845-smmu-500",
    "linux_version": "SMMUv2",
    "linux_model": "MMU-500",
    "linux_features": "0x00000001",
    "num_mapping_groups": 76,
    "num_context_banks": 45,
    "num_s2_context_banks": 0,
    "streamid_mask": "0x7fff",
    "smr_mask_mask": "0x7fff",
    "bypass_quirk": False,
    "bypass_cbndx": None,
}
CMDLINE = "console=ttyMSM0,115200 rdinit=/init arm_smmu.sw_state=1 smmu_ram_diag=1 panic=0 clk_ignore_unused regulator_ignore_unused pd_ignore_unused"
RELEASE = "6.14.0-test-smmu-ram-isolated"

HARNESS = r'''
#define SMMU_RAM_TEST 1
#include "smmu-ram-init.c"
#include <stdlib.h>

static void die(const char *why) { fprintf(stderr, "HARNESS_FAIL %s\n", why); exit(99); }
#define CHECK(x) do { if (!(x)) die(#x); } while (0)
struct fake_fd { int active, output, result; const char *data; size_t off; };
static struct fake_fd fds[128];
static char generated[128][160];
static int64_t fake_ms;
static int calls, mounts_count, poweroffs, isolated, opens, reads, closes;
static int health_cycles, current_fd, output_calls, result_written, captured;
static char result_buf[INFO_MAX], output_buf[30000];
static size_t result_n, output_n;
static const char *scenario, *override_path, *override_value, *op_error;
static int fail_at, op_count, pid_value = 1;
static int op_fail(const char *op) {
    if (op_error && !strcmp(op_error, op) && ++op_count == fail_at) { errno = EIO; return 1; }
    return 0;
}
static int named(const char *s) { return !strcmp(scenario, s); }
static const char *fixture(const char *p, int fd) {
    size_t z; char check[128];
    if (override_path && !strcmp(p, override_path)) return override_value;
    if (!strcmp(p, read_paths[0])) return "OnePlus 6T";
    if (!strcmp(p, read_paths[1])) return SMMU_EXPECT_RELEASE "\n";
    if (!strcmp(p, read_paths[2])) return GOOD_CMDLINE "\n";
    if (!strcmp(p, read_paths[3])) {
        if (named("boot-change") && info_opens) return "11111111-2222-3333-4444-555555555555\n";
        if (named("boot-change-late") && fake_ms > 3000) return "11111111-2222-3333-4444-555555555555\n";
        return "00000000-0000-0000-0000-000000000001\n";
    }
    if (!strcmp(p, read_paths[4])) { ++health_cycles; return "Battery\n"; }
    if (!strcmp(p, read_paths[5])) return "1\n";
    if (!strcmp(p, read_paths[6])) {
        if (named("low-late") && fake_ms > 3000) return "19\n";
        return "20\n";
    }
    if (!strcmp(p, read_paths[7])) return "234\n";
    if (!strcmp(p, read_paths[8])) { ++captured; return GOOD_INFO; }
    for (z = 0; z <= THERMAL_SCAN_MAX; ++z) {
        snprintf(check, sizeof(check), "/sys/class/thermal/thermal_zone%zu/type", z);
        if (!strcmp(p, check)) {
            if (named("thermal-missing") && z == 0) { errno = ENOENT; return NULL; }
            if (named("thermal-sparse") && z == 0) { errno = ENOENT; return NULL; }
            if (named("thermal-sparse") && z == 40) return thermal_types[0];
            if (z >= NZONES) { errno = ENOENT; return NULL; }
            if (named("thermal-permutation")) return thermal_types[NZONES-1-z];
            if (named("thermal-duplicate") && z == 1) return thermal_types[0];
            return thermal_types[z];
        }
        snprintf(check, sizeof(check), "/sys/class/thermal/thermal_zone%zu/temp", z);
        if (!strcmp(p, check)) {
            if (named("hot-late") && fake_ms > 3000) return "95000\n";
            if (named("health-io-late") && fake_ms > 3000) { errno = EIO; return NULL; }
            snprintf(generated[fd], sizeof(generated[fd]), "%u\n", 94999u);
            return generated[fd];
        }
    }
    die("unlisted fixture"); return NULL;
}
static int io_open(const char *p, int f, mode_t m) {
    int fd; const char *d; ++calls; ++opens;
    CHECK((f & O_NONBLOCK) && (f & O_CLOEXEC) && (f & O_NOFOLLOW));
    if (op_fail("open")) return -1;
    for (fd = 3; fd < 128 && fds[fd].active; ++fd) {}
    CHECK(fd < 128);
    memset(&fds[fd], 0, sizeof(fds[fd]));
    if (!strcmp(p, "/dev/console") || !strcmp(p, "/dev/ttyGS0")) {
        CHECK((f & O_ACCMODE) == O_WRONLY && (f & O_NOCTTY) && !m);
        if (!strcmp(p, "/dev/ttyGS0") && (named("usb-absent") ||
            (named("usb-delayed") && fake_ms < 4000))) { errno = ENOENT; return -1; }
        if (named("console-absent") && !strcmp(p, "/dev/console")) { errno = ENOENT; return -1; }
        fds[fd].output = 1;
    } else if (!strcmp(p, "/run/smmu-result.json")) {
        CHECK((f & O_ACCMODE) == O_WRONLY && (f & O_EXCL) && (f & O_CREAT) && m == 0400);
        CHECK(!result_written++); fds[fd].result = 1;
        if (named("result-open")) { errno = ENOSPC; return -1; }
    } else {
        CHECK(read_allowed(p)); CHECK((f & O_ACCMODE) == O_RDONLY && !m);
        d = fixture(p, fd);
        if (!d) return -1;
        if (named("info-missing") && !strcmp(p, read_paths[8])) { errno = ENOENT; return -1; }
        fds[fd].data = d;
    }
    fds[fd].active = 1; current_fd = fd; return fd;
}
static ssize_t io_read(int f, void *p, size_t n) {
    size_t rem; ++calls; ++reads;
    CHECK(f >= 3 && f < 128 && fds[f].active && !fds[f].output && !fds[f].result);
    if (op_fail("read")) return -1;
    if (named("read-timeout")) fake_ms += IO_MS + 1;
    if (named("read-eagain")) { errno = EAGAIN; return -1; }
    if (named("read-eintr")) { errno = EINTR; return -1; }
    if (named("read-endless")) { memset(p, 'x', n > 8 ? 8 : n); return n > 8 ? 8 : (ssize_t)n; }
    rem = strlen(fds[f].data) - fds[f].off;
    if (rem > n) rem = n;
    if (named("short-read") && rem > 7) rem = 7;
    memcpy(p, fds[f].data + fds[f].off, rem); fds[f].off += rem;
    return (ssize_t)rem;
}
static ssize_t io_write(int f, const void *p, size_t n) {
    ++calls;
    CHECK(f >= 3 && f < 128 && fds[f].active && (fds[f].output || fds[f].result));
    if (op_fail("write")) return -1;
    if (fds[f].result) {
        if (named("result-write")) { errno = ENOSPC; return -1; }
        if (named("result-zero")) return 0;
        CHECK(result_n + n < sizeof(result_buf));
        memcpy(result_buf + result_n, p, n); result_n += n;
    } else {
        ++output_calls;
        if (named("output-blocked")) { errno = EAGAIN; return -1; }
        if (named("output-eintr")) { errno = EINTR; return -1; }
        if (named("output-zero")) return 0;
        if (named("output-error")) { errno = EIO; return -1; }
        if (named("short-write") && n > 13) n = 13;
        CHECK(output_n + n < sizeof(output_buf));
        memcpy(output_buf + output_n, p, n); output_n += n;
    }
    return (ssize_t)n;
}
static int io_close(int f) {
    ++calls; ++closes;
    CHECK(f >= 3 && f < 128 && fds[f].active);
    fds[f].active = 0;
    if (named("result-close") && fds[f].result) { errno = EIO; return -1; }
    return op_fail("close") ? -1 : 0;
}
static int io_stat(int f, struct stat *s) {
    ++calls; CHECK(f >= 3 && f < 128 && fds[f].active);
    if (op_fail("stat")) return -1;
    memset(s, 0, sizeof(*s)); s->st_mode = fds[f].output ? S_IFCHR : S_IFREG;
    if (named("block-file") && !fds[f].output) s->st_mode = S_IFBLK;
    if (named("output-regular") && fds[f].output) s->st_mode = S_IFREG;
    return 0;
}
static int io_output_raw(int f) {
    ++calls; CHECK(f >= 3 && f < 128 && fds[f].active && fds[f].output);
    return op_fail("raw") ? -1 : 0;
}
static int io_mount(const char *s, const char *p, const char *t, unsigned long f, const char *d) {
    static const char *const targets[] = { "/dev", "/proc", "/sys", "/sys/kernel/debug", "/run" };
    static const char *const types[] = { "devtmpfs", "proc", "sysfs", "debugfs", "tmpfs" };
    ++calls; CHECK(mounts_count < 5);
    CHECK(!strcmp(s, types[mounts_count]) && !strcmp(t, types[mounts_count]) && !strcmp(p, targets[mounts_count]));
    CHECK((f & (MS_NOSUID | MS_NOEXEC)) == (MS_NOSUID | MS_NOEXEC));
    if (mounts_count > 0) CHECK(f & MS_NODEV);
    if (mounts_count > 0 && mounts_count < 4) CHECK(f & MS_RDONLY);
    if (mounts_count == 4) CHECK(d && !strcmp(d, "size=64k,mode=0700"));
    ++mounts_count;
    if (named("startup-timeout")) fake_ms += STARTUP_MS;
    return op_fail("mount") ? -1 : 0;
}
static int io_mkdir(const char *p, mode_t m) {
    ++calls;
    CHECK(!strcmp(p, "/dev") || !strcmp(p, "/proc") || !strcmp(p, "/sys") || !strcmp(p, "/run"));
    CHECK(m == 0755 || m == 0555 || m == 0700);
    if (named("mkdir-exists")) { errno = EEXIST; return -1; }
    return op_fail("mkdir") ? -1 : 0;
}
static int64_t io_clock(void) {
    if (op_fail("clock")) return -1;
    if (named("clock-backwards") && fake_ms > 100) return 0;
    return fake_ms;
}
static int io_sleep(unsigned ms) {
    ++calls;
    if (named("sleep-error")) return -1;
    if (!named("clock-frozen")) fake_ms += ms;
    return 0;
}
static int io_pid(void) { return pid_value; }
static int io_signals(void) { ++calls; return op_fail("signals") ? -1 : 0; }
static int io_poweroff(void) {
    ++calls; CHECK(++poweroffs == 1);
    /* The status decision must predate the request, even if output is blocked. */
    CHECK(status_text != NULL);
    if (named("poweroff-zero")) return 0;
    errno = EPERM; return -1;
}
static void io_isolate(void) { ++isolated; }

static void parser_tests(void) {
    size_t i; char b[TEXT_MAX];
    for (i = 0; i < sizeof(json_tests)/sizeof(json_tests[0]); ++i) {
        int rc = valid_info(json_tests[i].text, strlen(json_tests[i].text));
        if ((rc == 0) != json_tests[i].ok) { fprintf(stderr, "JSON case %s\n", json_tests[i].name); die("json result"); }
    }
    for (i = 0; i < sizeof(arg_tests)/sizeof(arg_tests[0]); ++i) {
        CHECK(strlen(arg_tests[i].text) < sizeof(b)); strcpy(b, arg_tests[i].text);
        if ((valid_cmdline(b) == 0) != arg_tests[i].ok) { fprintf(stderr, "ARG case %s\n", arg_tests[i].name); die("arg result"); }
    }
    memset(b, ' ', sizeof(b)); CHECK(valid_info(b, sizeof(b)) != 0);
    memcpy(b, GOOD_INFO, sizeof(GOOD_INFO)); b[20] = 0;
    CHECK(valid_info(b, strlen(GOOD_INFO)) != 0);
    CHECK(crc32("123456789", 9) == UINT32_C(0xcbf43926));
    CHECK(!read_allowed("/dev/sda") && !read_allowed("/dev/mmcblk0") && !read_allowed("/dev/block/by-name/boot"));
    CHECK(!read_allowed("/dev/mem") && !read_allowed("/etc/shadow") && !read_allowed("/sys/kernel/debug/arm_smmu_sw/apps/snapshot"));
    CHECK(read_text("/dev/sda", b, sizeof(b), &i) == -1 && !opens);
    CHECK(!uuid_ok("invalid") && !uuid_ok("00000000_0000-0000-0000-000000000001"));
    printf("PASS parser JSON=%zu args=%zu CRC/storage/uuid\n", sizeof(json_tests)/sizeof(json_tests[0]), sizeof(arg_tests)/sizeof(arg_tests[0]));
}
int main(int argc, char **argv) {
    int rc, i; const char *expected;
    CHECK(argc >= 2); scenario = argv[1];
    if (named("parser")) { deadline_ms = WINDOW_MS; parser_tests(); return 0; }
    CHECK(argc >= 3); expected = argv[2];
    if (named("override")) { CHECK(argc == 5); override_path = argv[3]; override_value = argv[4]; }
    if (named("op-error")) { CHECK(argc == 5); op_error = argv[3]; fail_at = atoi(argv[4]); }
    if (named("non-pid1")) pid_value = 1000;
    rc = smmu_main();
    if (named("non-pid1")) { CHECK(rc == 126 && !calls && !opens && !poweroffs && !isolated); }
    else {
        if (strcmp(status_text, expected)) { fprintf(stderr, "expected=%s actual=%s\n", expected, status_text); die("status"); }
        CHECK(poweroffs == 1 && isolated == 1 && info_opens <= 1 && captured <= 1);
        CHECK(fake_ms <= WINDOW_MS + 1000);
        CHECK(calls < 100000 && output_calls < 512);
        for (i = 3; i < 128; ++i) CHECK(!fds[i].active);
        if (!strcmp(expected, "COLLECTED_WINDOW_COMPLETE")) {
            CHECK(rc == 0 && info_opens == 1 && result_n == strlen(GOOD_INFO));
            CHECK(!memcmp(result_buf, GOOD_INFO, result_n));
            CHECK(health_cycles >= 80 && fake_ms >= WINDOW_MS - 1000);
            CHECK(strstr(output_buf, "SMMU_RAM_BEGIN A_INFO") && strstr(output_buf, "SMMU_RAM_END A_INFO"));
            if (!named("short-write")) CHECK(strstr(output_buf, "POWER_OFF_UNCONFIRMED"));
        } else CHECK(rc == 1);
        if (named("boot-change") || named("boot-change-late")) CHECK(!strstr(output_buf, "11111111"));
    }
    if (named("success") || named("short-write") || named("poweroff-zero")) {
        printf("MOCK_CHANNEL_BYTES_BEGIN\n%s\nMOCK_CHANNEL_BYTES_END\n", output_buf);
    }
    printf("PASS %s status=%s rc=%d time_ms=%lld calls=%d mounts=%d opens=%d reads=%d closes=%d health=%d snapshot=%u poweroff=%d isolation=%d\n",
        scenario, status_text ? status_text : "NON_PID1", rc, (long long)fake_ms, calls, mounts_count, opens, reads, closes, health_cycles, info_opens, poweroffs, isolated);
    return 0;
}
'''


def cstr(s: str) -> str:
    return json.dumps(s, ensure_ascii=True)


def make_fixtures() -> tuple[str, int, int]:
    tests: list[tuple[str, str, bool]] = []
    def add(name: str, obj: object, ok: bool = False) -> None:
        tests.append((name, json.dumps(obj, separators=(",", ":")), ok))
    add("valid-false", BASE, True)
    for cb in (0, 44):
        add(f"valid-true-{cb}", BASE | {"bypass_quirk": True, "bypass_cbndx": cb}, True)
    for key in BASE:
        add(f"missing-{key}", {k: v for k, v in BASE.items() if k != key})
        body = json.dumps(BASE, separators=(",", ":"))
        tests.append((f"duplicate-{key}", body[:-1] + "," + json.dumps(key) + ":" + json.dumps(BASE[key]) + "}", False))
        add(f"wrong-type-{key}", BASE | {key: []})
    replacements = {
        "schema_version": [0, 2, "1", True], "producer": ["unknown"],
        "reference_commit": ["a" * 40], "instance": [0, -1, 2**64, "1", 1.5],
        "source": ["hardware"], "coverage_scope": ["tracked_linux_allocations"],
        "coverage_complete": [False], "dynamic_tables": ["exported"],
        "hardware_readback_collected": [True], "firmware_ownership_proven": [True],
        "write_authorized": [True], "board": ["wrong"], "compatible": ["wrong"],
        "linux_version": ["SMMUv3"], "linux_model": ["other"],
        "linux_features": ["0x0000000g", "0xfffffffff", 1],
        "num_mapping_groups": [0, 129, -1], "num_context_banks": [0, 129, -1],
        "num_s2_context_banks": [46, -1], "streamid_mask": ["0x10000", "0xgggg"],
        "smr_mask_mask": ["0x0", "0xfffff"], "bypass_quirk": [0, None],
        "bypass_cbndx": [0, 44, False],
    }
    for key, values in replacements.items():
        for val in values:
            add(f"invalid-{key}-{val}", BASE | {key: val})
    for cb in (None, 45, -1, 128, "0", False):
        add(f"true-invalid-cb-{cb}", BASE | {"bypass_quirk": True, "bypass_cbndx": cb})
    add("unknown", BASE | {"other": False})
    add("instance-u64-max", BASE | {"instance": 2**64-1}, True)
    add("capacity-max", BASE | {"num_mapping_groups": 128, "num_context_banks": 128, "num_s2_context_banks": 128, "bypass_quirk": True, "bypass_cbndx": 127}, True)
    good = json.dumps(BASE, separators=(",", ":"))
    for i, bad in enumerate(("", "{}", "[]", good + "x", good + good, good[:-1], good[:-1] + ",}",
                            good.replace('"schema_version":1', '"schema_version":01'),
                            good.replace('"schema_version":1', '"schema_version":+1'),
                            good.replace('"schema_version":1', '"schema_version":1e0'),
                            good.replace('"producer"', '"prod\\ucer"'),
                            good.replace("arm-smmu", "arm\nsmmu"), '{"' + "x"*100 + '":1}',
                            good.replace('"MMU-500"', '"' + 'x'*100 + '"'))):
        tests.append((f"syntax-{i}", bad, False))
    # Every truncated prefix of the actual good snapshot must fail.
    for i in range(len(good)):
        tests.append((f"truncation-{i}", good[:i], False))
    args: list[tuple[str, str, bool]] = [("valid", CMDLINE, True),
        ("reordered", " ".join(reversed(CMDLINE.split())), True),
        ("reject-bootloader", CMDLINE + " androidboot.serialno=REDACTED_TOKEN", False)]
    for part in CMDLINE.split():
        args.append(("missing-"+part, " ".join(x for x in CMDLINE.split() if x != part), False))
        args.append(("dup-"+part, CMDLINE + " " + part, False))
        args.append(("bad-"+part, CMDLINE.replace(part, part.split("=")[0]+"=wrong"), False))
    for tail in ("root=UUID=deadbeef", "init=/bin/sh", "rw", "rootwait", "rootfstype=ext4", "--", "rdinit=/evil", "modules=x", "panic=5", "androidboot.serialno=", "androidboot.serialno=a;id", "androidboot.serialno=" + "x"*97, "androidboot.serialno=a androidboot.serialno=b", "console=ttyGS0", "loglevel=8", "quiet", "x=1", "androidboot.serialno=a\tb"):
        args.append(("reject-"+tail[:30], CMDLINE + " " + tail, False))
    def table(name: str, data: list[tuple[str, str, bool]]) -> str:
        rows = ",\n".join("{" + cstr(n) + "," + cstr(t) + "," + str(int(ok)) + "}" for n, t, ok in data)
        return f"static const struct test_case {name}[] = {{\n{rows}\n}};\n"
    source = f"#define GOOD_INFO {cstr(good)}\n#define GOOD_CMDLINE {cstr(CMDLINE)}\n"
    source += "struct test_case { const char *name, *text; int ok; };\n"
    source += table("json_tests", tests) + table("arg_tests", args)
    return source, len(tests), len(args)


def scenarios() -> list[list[str]]:
    good = "COLLECTED_WINDOW_COMPLETE"
    cases = [["parser"], ["non-pid1", "NON_PID1"]]
    for name in ("success", "poweroff-zero", "mkdir-exists", "short-write", "short-read", "usb-delayed", "thermal-permutation", "thermal-sparse"):
        cases.append([name, good])
    for name, status in {
        "usb-absent": "COLLECTED_OUTPUT_INCOMPLETE", "console-absent": "MOUNT_OR_CONSOLE_ERROR",
        "output-blocked": "COLLECTED_OUTPUT_INCOMPLETE", "output-eintr": "COLLECTED_OUTPUT_INCOMPLETE",
        "output-zero": "COLLECTED_OUTPUT_INCOMPLETE", "output-error": "COLLECTED_OUTPUT_INCOMPLETE",
        "result-open": "RAM_RESULT_ERROR", "result-write": "RAM_RESULT_ERROR",
        "result-zero": "RAM_RESULT_ERROR", "result-close": "RAM_RESULT_ERROR",
        "boot-change": "BOOT_ID_CHANGED", "boot-change-late": "BOOT_ID_CHANGED",
        "low-late": "SOC_LOW", "hot-late": "THERMAL_HOT", "health-io-late": "THERMAL_DATA_ERROR",
        "info-missing": "INFO_IO_ERROR", "block-file": "BOARD_ERROR", "output-regular": "MOUNT_OR_CONSOLE_ERROR",
        "thermal-missing": "THERMAL_SET_ERROR", "thermal-duplicate": "THERMAL_TYPE_ERROR",
        "read-timeout": "BOARD_ERROR", "read-eagain": "BOARD_ERROR", "read-eintr": "BOARD_ERROR", "read-endless": "BOARD_ERROR",
        "startup-timeout": "STARTUP_TIMEOUT", "clock-backwards": "CLOCK_OR_SLEEP_ERROR",
        "clock-frozen": "CLOCK_OR_SLEEP_ERROR", "sleep-error": "CLOCK_OR_SLEEP_ERROR",
    }.items():
        cases.append([name, status])
    paths = [
        ("/sys/firmware/devicetree/base/model", "BOARD_ERROR", ["wrong", "", "OnePlus 6T\nwrong"]),
        ("/proc/sys/kernel/osrelease", "RELEASE_ERROR", ["6.14.0-rc5-sdm845", "", RELEASE + "-wrong"]),
        ("/proc/cmdline", "CMDLINE_ERROR", ["", CMDLINE + " root=bad", CMDLINE + " panic=0"]),
        ("/proc/sys/kernel/random/boot_id", "BOOT_ID_ERROR", ["", "bad", "0"*36]),
        ("/sys/class/power_supply/bq27411-0/type", "BATTERY_TYPE_ERROR", ["USB", "", "Battery\nunknown"]),
        ("/sys/class/power_supply/bq27411-0/present", "BATTERY_PRESENT_ERROR", ["0", "", "x", "2"]),
        ("/sys/class/power_supply/bq27411-0/capacity", "SOC_DATA_ERROR", ["-1", "101", "", "20x", "9999999", "+20", "20\n21"]),
        ("/sys/class/power_supply/bq27411-0/capacity", "SOC_LOW", ["19", "0"]),
        ("/sys/class/power_supply/bq27411-0/temp", "BATTERY_TEMP_DATA_ERROR", ["-401", "2001", "", "abc"]),
        ("/sys/class/power_supply/bq27411-0/temp", "BATTERY_HOT", ["950", "951"]),
        ("/sys/kernel/debug/arm_smmu_sw/apps/info", "INFO_SCHEMA_ERROR", ["{}", json.dumps(BASE | {"write_authorized": True})]),
        ("/sys/class/thermal/thermal_zone23/type", "THERMAL_TYPE_ERROR", ["unexpected"]),
        ("/sys/class/thermal/thermal_zone64/type", "THERMAL_SET_ERROR", ["overflow"]),
    ]
    for zone in range(23):
        paths.append((f"/sys/class/thermal/thermal_zone{zone}/type", "THERMAL_TYPE_ERROR", ["wrong", ""]))
        paths.append((f"/sys/class/thermal/thermal_zone{zone}/temp", "THERMAL_DATA_ERROR", ["", "-40001", "200001", "unknown", "94000oops"]))
        paths.append((f"/sys/class/thermal/thermal_zone{zone}/temp", "THERMAL_HOT", ["95000"]))
    for path, status, values in paths:
        cases += [["override", status, path, val] for val in values]
    # Inject every syscall position through first health + A acquisition + second
    # health + result save; read/close/stat errors must release their fake FDs.
    for op, count, status in (("mount", 5, "MOUNT_OR_CONSOLE_ERROR"), ("mkdir", 4, "MOUNT_OR_CONSOLE_ERROR"), ("raw", 1, "MOUNT_OR_CONSOLE_ERROR"), ("signals", 1, "SIGNAL_SETUP_ERROR"), ("clock", 1, "CLOCK_ERROR")):
        cases += [["op-error", status, op, str(i)] for i in range(1, count+1)]
    # Construct the complete fake startup syscall sequence, including bounded
    # thermal enumeration holes. Inject failure at EVERY startup open/read/
    # fstat/close, not just one generic representative error.
    health_seq = [(s, True) for s in ("BATTERY_TYPE_ERROR", "BATTERY_PRESENT_ERROR", "SOC_DATA_ERROR", "BATTERY_TEMP_DATA_ERROR")]
    for z in range(64):
        health_seq.append(("THERMAL_TYPE_ERROR", z < 23))
        if z < 23:
            health_seq.append(("THERMAL_DATA_ERROR", True))
    health_seq.append(("THERMAL_SET_ERROR", False))
    seq = [(s, True) for s in ("MOUNT_OR_CONSOLE_ERROR", "BOARD_ERROR", "RELEASE_ERROR", "CMDLINE_ERROR", "BOOT_ID_ERROR")]
    seq += health_seq + [("INFO_IO_ERROR", True), ("BOOT_ID_CHANGED", True)] + health_seq + [("RAM_RESULT_ERROR", True)]
    stat_idx = close_idx = 0
    for open_idx, (status, exists) in enumerate(seq, 1):
        cases.append(["op-error", status, "open", str(open_idx)])
        if not exists:
            continue
        stat_idx += 1
        cases.append(["op-error", status, "stat", str(stat_idx)])
        if 1 < open_idx < len(seq):
            close_idx += 1
            cases.append(["op-error", status, "close", str(close_idx)])
            cases.append(["op-error", status, "read", str(2*close_idx-1)])
            cases.append(["op-error", status, "read", str(2*close_idx)])
    return cases


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cc", default="cc")
    ns = ap.parse_args()
    if sys.platform != "linux":
        ap.error("Use existing WSL/Linux compiler; this harness never invokes a real init")
    out = ns.out.resolve()
    if out.exists() and any(out.iterdir()):
        ap.error("--out must be a new/empty evidence directory; never overwrite old failures")
    out.mkdir(parents=True, exist_ok=True)
    src = Path(__file__).with_name("smmu-ram-init.c")
    shutil.copy2(src, out / src.name)
    shutil.copy2(__file__, out / Path(__file__).name)
    fixture, njson, nargs = make_fixtures()
    (out / "harness.c").write_text(fixture + HARNESS, encoding="utf-8")
    records = []
    def run(label: str, cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(ASAN_OPTIONS="detect_leaks=1:halt_on_error=1", UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1")
        proc = subprocess.run(cmd, cwd=out, env=env, capture_output=True, text=True, timeout=timeout)
        (out / f"{label}.stdout.log").write_text(proc.stdout, encoding="utf-8")
        (out / f"{label}.stderr.log").write_text(proc.stderr, encoding="utf-8")
        records.append({"label": label, "command": cmd, "exit_code": proc.returncode})
        (out / "commands.json").write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
        return proc
    cc = shutil.which(ns.cc)
    if not cc:
        ap.error("Existing compiler not found; dependencies are not installed by this tool")
    common = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", "-Wshadow", "-O1", "-g", f'-DSMMU_EXPECT_RELEASE="{RELEASE}"']
    cmd = common + ["-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-fno-pie", "-no-pie", "harness.c", "-o", "host-test"]
    built = run("compile-host", cmd)
    if built.returncode:
        print(built.stderr)
        return 1
    # Static production link only. NEVER execute this ELF; even testing non-PID1
    # protection is done through the fake io_pid in the actual C harness.
    prod = run("compile-production-host-NOT-RUN", common + ["-static", "smmu-ram-init.c", "-o", "production-NOT-RUN"])
    if prod.returncode:
        print(prod.stderr)
        return 1
    # Audit an unsanitized harness: sanitizer runtime itself imports OS IO
    # (e.g. __sanitizer::CreateDir), which is not the PID1 syscall boundary.
    boundary = run("compile-boundary-audit", common + ["harness.c", "-o", "boundary-audit-NOT-RUN"])
    if boundary.returncode:
        print(boundary.stderr)
        return 1
    nm = run("host-symbols", ["nm", "-u", "boundary-audit-NOT-RUN"])
    forbidden = {"mount", "reboot", "open", "open64", "read", "write", "close", "getpid", "clock_gettime", "nanosleep", "pause", "sigaction", "fstat", "mkdir", "tcgetattr", "tcsetattr"}
    leaked = [line for line in nm.stdout.splitlines() if line.split() and line.split()[-1].split("@")[0] in forbidden]
    if nm.returncode or leaked:
        print("FAIL mock boundary leaked OS symbols", leaked)
        return 1
    failures = []
    cases = scenarios()
    for i, case in enumerate(cases):
        label = f"case-{i:04d}"
        p = run(label, [str(out / "host-test"), *case])
        if p.returncode:
            failures.append({"index": i, "case": case, "stderr": p.stderr})
            print(f"FAIL {i} {case}: {p.stderr.strip()}")
        elif case[0] in ("success", "short-write", "poweroff-zero"):
            # Independent Python/zlib framing oracle; do not trust the C CRC
            # implementation to validate itself. Channels are concatenated in
            # the fake-OS trace in their actual write order, never normalized.
            raw = p.stdout.encode("ascii")
            frames = list(re.finditer(rb"\nSMMU_RAM_BEGIN (A_INFO|STATUS) ([0-9]+) ([0-9a-f]{8})\n", raw))
            checked = []
            for match in frames:
                tag, length, checksum = match.groups()
                start = match.end()
                payload = raw[start:start+int(length)]
                footer = b"\nSMMU_RAM_END " + tag + b"\n"
                ok = len(payload) == int(length) and zlib.crc32(payload) == int(checksum, 16)
                ok = ok and raw[start+int(length):].startswith(footer)
                if tag == b"A_INFO":
                    ok = ok and json.loads(payload) == BASE
                checked.append({"tag": tag.decode(), "length": int(length), "crc32": checksum.decode(), "ok": ok})
            valid = len(checked) == 4 and all(f["ok"] for f in checked)
            (out / f"{label}.frames.json").write_text(json.dumps(checked, indent=2)+"\n", encoding="utf-8")
            if not valid:
                failures.append({"index": i, "case": case, "stderr": "independent frame/CRC oracle failed"})
    result = {"layer": "actual C host syscall mocks + ASan/UBSan; static host production compile/link NOT executed", "json_cases": njson, "cmdline_cases": nargs,
              "process_cases": len(cases), "failures": failures, "exit_code": int(bool(failures)),
              "hardware_tested": False, "real_mount_or_reboot": False,
              "limits": ["No target/USB/sysfs/kernel callback timing proof", "No WDT, poweroff, early-hang or unattended recovery validation", "Thermal mapping must match isolated DT or fail closed"]}
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in out.iterdir() if p.is_file()}
    (out / "sha256.json").write_text(json.dumps(hashes, indent=2) + "\n", encoding="utf-8")
    print(f"JSON={njson} CMDLINE={nargs} integration={len(cases)} failed={len(failures)}; evidence={out}")
    return int(bool(failures))

if __name__ == "__main__":
    raise SystemExit(main())
