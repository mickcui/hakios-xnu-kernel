#!/usr/bin/env python3
"""Host tests for the actual RAM-only loader functions and preprocessed write audit.
Run on Linux: python3 -I tools/ramonly-loader-test.py --ram-pp FILE --normal-pp FILE
No device access. The host harness replaces only cache/barrier/counter operations.
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def test_xl_guard():
    with tempfile.TemporaryDirectory(prefix='hakios-xl-ramonly-test-') as tmp:
        folder = Path(tmp)
        calls = folder / 'calls'
        fastboot = folder / 'fastboot'
        fastboot.write_text('''#!/bin/bash
printf '%s\\n' "$*" >> "$FAKE_CALLS"
case "$1 ${2:-}" in
"devices ") [ "$FAKE_DEVICE" = 1 ] && printf 'mock\\tfastboot\\n' ;;
"getvar product") printf 'product: %s\\n' "$FAKE_PRODUCT" ;;
"getvar ram-only") printf '(bootloader) ram-only: %s\\n' "$FAKE_RAM" ;;
"getvar ram-only-profile") printf '(bootloader) ram-only-profile: %s\\n' "$FAKE_PROFILE" ;;
*) printf 'UNEXPECTED COMMAND\\n' >&2; exit 90 ;;
esac
''')
        fastboot.chmod(0o755)
        adb = folder / 'adb'
        adb.write_text('#!/bin/bash\nexit 1\n')
        adb.chmod(0o755)
        base = dict(os.environ, PATH=str(folder) + ':' + os.environ['PATH'], XDG_RUNTIME_DIR=tmp,
                    XL_RAM_ONLY='1', XL_KERNEL=str(ROOT / 'hakios-kernel'), XL_REBOOT_AFTER='',
                    FAKE_CALLS=str(calls), FAKE_DEVICE='1', FAKE_PRODUCT='xnuloader', FAKE_RAM='1',
                    XL_RAM_PROFILE='', FAKE_PROFILE='display-only-v1')
        cases = [({'FAKE_DEVICE': '0'}, 'enter', False), ({'FAKE_PRODUCT': 'stock'}, 'enter', False),
                 ({'FAKE_RAM': ''}, 'enter', False), ({'FAKE_RAM': '0'}, 'enter', False),
                 ({'FAKE_RAM': '10'}, 'enter', False), ({}, 'enter', True),
                 ({'XL_KERNEL': str(folder / 'missing')}, 'enter', False),
                 ({'XL_REBOOT_AFTER': '1'}, 'enter', False), ({}, 'reboot', False),
                 ({}, 'reload', False), ({}, 'hang', False),
                 ({'XL_RAM_PROFILE': 'wifi-read-only-v1'}, 'enter', False),
                 ({'XL_RAM_PROFILE': 'wifi-read-only-v1', 'FAKE_PROFILE': ''}, 'enter', False),
                 ({'XL_RAM_PROFILE': 'wifi-read-only-v1', 'FAKE_PROFILE': 'wifi-read-only-v10'}, 'enter', False),
                 ({'XL_RAM_PROFILE': 'wifi-read-only-v1', 'FAKE_PROFILE': 'wifi-read-only-v1'}, 'enter', True),
                 ({'XL_RAM_PROFILE': 'wifi-read-only-v1', 'XL_RAM_ONLY': '0'}, 'enter', False)]
        for changes, command, success in cases:
            calls.write_text('')
            result = subprocess.run(['bash', str(ROOT / 'xl'), command], env=dict(base, **changes),
                                    capture_output=True, text=True, timeout=10)
            assert (result.returncode == 0) == success, (changes, command, result.stdout, result.stderr)
            assert all(line in ('devices', 'getvar product', 'getvar ram-only', 'getvar ram-only-profile')
                       for line in calls.read_text().splitlines()), calls.read_text()
    print(f'PASS: {len(cases)} xl mock-device cases; no boot/stage/reboot/flash/erase commands issued')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ram-pp', required=True, type=Path)
    parser.add_argument('--normal-pp', required=True, type=Path)
    profile_options = parser.add_mutually_exclusive_group()
    profile_options.add_argument('--wifi', action='store_true', help='exercise the separate Wi-Fi read-only build')
    profile_options.add_argument('--ufs', action='store_true', help='exercise the separate native UFS read-only build')
    profile_options.add_argument('--ufs-block', action='store_true', help='exercise the N2 native block read-only build')
    profile_options.add_argument('--ufs-root', action='store_true', help='exercise the N4 native root read-only build')
    profile_options.add_argument('--ufs-root-display', action='store_true',
                                 help='exercise the N4 native root read-only build with r16 graphics')
    profile_options.add_argument('--ram-root-control-bytes', type=int,
                                 help='exercise the N4 RAM root control with the specified resident image length')
    parser.add_argument('--ufs-root-epoch', default='1796560000', help='epoch used to preprocess the N4 loader')
    args = parser.parse_args()
    root_mode = args.ufs_root or args.ufs_root_display
    if (root_mode or args.ram_root_control_bytes is not None) and not re.fullmatch(r'[1-9][0-9]{9}', args.ufs_root_epoch):
        parser.error('--ufs-root-epoch must be a 10-digit Unix timestamp')
    if args.ram_root_control_bytes is not None and not 0 < args.ram_root_control_bytes <= 0xffffffff:
        parser.error('--ram-root-control-bytes must be a positive 32-bit length')
    # Declarations may name these fields; CALLS must not survive preprocessing.
    write_call = re.compile(r'->\s*(?:write_blocks(?:_ex)?|flush_blocks(?:_ex)?|set_variable)\s*\(')
    ram = args.ram_pp.read_text()
    normal = args.normal_pp.read_text()
    assert not write_call.search(ram), 'RAM-only preprocessing still contains a firmware write/flush call'
    assert write_call.search(normal), 'Negative control failed: normal loader should retain write calls'
    assert 'RAM-ONLY: USB logs only' in ram
    assert 'RAM-ONLY: USB logs only' not in normal
    source = (ROOT / 'xnuloader/loader.c').read_text()
    log_fn = source.split('static void\nwrite_logs(', 1)[1].split('\nstatic void\nflush_log(', 1)[0]
    log_fn = 'static void\nwrite_logs(' + log_fn
    poll_fn = source.split('static void\nblock_poll(', 1)[1].split('\nstatic void\ncharger_start(', 1)[0]
    poll_fn = 'static void\nblock_poll(' + poll_fn
    assert poll_fn.count('__asm__ volatile ("dmb sy");') == 1
    poll_fn = poll_fn.replace('__asm__ volatile ("dmb sy");', '(void)0; /* mocked barrier */')
    harness = r'''
#include <assert.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include "efi.h"
#include "ramonly.h"
#define BLOCK_BUFFER_SIZE 4096
#define BLOCK_OP_READ 0u
#define BLOCK_OP_WRITE 1u
#define BLOCK_OP_WRITE_FAST 2u
#define BLOCK_OP_FLUSH 3u
static unsigned writes, flushes, reads, composed, clock_ticks;
static int controller_owned = 1;
static const char *last_log;
static uint64_t last_length, hc_refused_reads, block_writes_refused;
static unsigned char block_buffer[BLOCK_BUFFER_SIZE];
static struct {
    struct { uint32_t request, part, op; uint64_t lba, count; } ask;
    struct { int64_t status; uint64_t ticks, failed, served, bytes; uint32_t answered; } answer;
    unsigned parts;
    struct { unsigned block_size; uint64_t blocks; } part[1];
} block_shared;
static efi_block_io *block_bios[1];
#define READ_SYSREG(reg) (++clock_ticks)
static void flush_dcache(uint64_t a, uint64_t b) { (void)a; (void)b; }
static void clean_dcache(uint64_t a, uint64_t b) { (void)a; (void)b; }
static int hc_list_is_uefis(void) { return controller_owned; }
#define print(...) ((void)0)
static void compose_logs(const char *log, uint64_t n) { composed++; last_log = log; last_length = n; }
static efi_status fake_read(efi_block_io *bio, uint32_t media, uint64_t lba, uint64_t n, void *out)
{ (void)bio; (void)media; (void)lba; (void)n; (void)out; reads++; return 0; }
static efi_status fake_write(efi_block_io *bio, uint32_t media, uint64_t lba, uint64_t n, void *in)
{ (void)bio; (void)media; (void)lba; (void)n; (void)in; writes++; return 0; }
static efi_status fake_flush(efi_block_io *bio) { (void)bio; flushes++; return 0; }
'''
    harness += log_fn + '\n' + poll_fn
    harness += r'''
static void request(unsigned op, unsigned part, uint64_t count)
{
    block_shared.ask.request++;
    block_shared.ask.op = op;
    block_shared.ask.part = part;
    block_shared.ask.count = count;
    block_poll();
    assert(block_shared.answer.answered == block_shared.ask.request);
}
int main(void)
{
    const char *safe[] = {"", " ", "ufs=0", "rd=md0 ufs=0", "gpu=1 metal=1 fb_pp_diag=1 battery_stop=20 thermal_stop=95"};
    const char *bad[] = {"ufs=1", "ufs=2", "ufs=0 ufs=2", "ufs=2 ufs=0", "ufs_write=0", "ufs_write=1",
        "ufs_native=1", "ufs_shared_pa=123", "var_store=1", "var_forget=1", "varstore=1", "root_apfs=ufs_darwin",
        "rd=disk0", "apfs_write_path=/x", "mi8rp_hold=1", "wifi=1", "modem=1", "rmtfs=1", "gpu=1\tufs=2", "gpu=1\nufs=2"};
    for (unsigned i = 0; i < sizeof(safe)/sizeof(safe[0]); i++) assert(ramonly_cmdline_safe(safe[i]));
    for (unsigned i = 0; i < sizeof(bad)/sizeof(bad[0]); i++) assert(!ramonly_cmdline_safe(bad[i]));
    efi_block_media media = {0};
    efi_block_io bio = {0};
    bio.media = &media;
    bio.read_blocks = fake_read; bio.write_blocks = fake_write; bio.flush_blocks = fake_flush;
    block_bios[0] = &bio;
    block_shared.parts = 1;
    block_shared.part[0].block_size = 512;
    block_shared.part[0].blocks = 100;
    request(0, 0, 1);
    assert(reads == 1 && block_shared.answer.status == 0 && block_shared.answer.bytes == 512);
    block_poll(); /* repeated request: no second read */
    assert(reads == 1);
    unsigned ops[] = {1, 2, 3, 4, UINT_MAX};
    for (unsigned i = 0; i < sizeof(ops)/sizeof(ops[0]); i++) {
        request(ops[i], 0, 1);
        assert((uint64_t)block_shared.answer.status == 0x800000000000000FULL);
        request(ops[i], 999, 0); /* malformed writes still fail before touching a bio */
        assert((uint64_t)block_shared.answer.status == 0x800000000000000FULL);
    }
    request(0, 999, 1);
    assert(EFI_ERROR(block_shared.answer.status) && reads == 1);
    controller_owned = 0;
    request(0, 0, 1);
    assert(EFI_ERROR(block_shared.answer.status) && reads == 1);
    write_logs("kernel log", 10);
    assert(composed == 1 && last_length == 10 && strcmp(last_log, "kernel log") == 0);
    write_logs(NULL, 0);
    assert(composed == 2 && last_log == NULL && last_length == 0);
    assert(writes == 0 && flushes == 0);
    assert(block_shared.answer.bytes == 512);
    puts("PASS: 25 cmdline cases; read/duplicate/error paths; 10 write/flush/unknown refusals; USB log composition; zero firmware writes/flushes");
    return 0;
}
'''
    if args.wifi:
        import json
        profile = ('loader_return_after=240 epoch=1794136008 sb_delay=8 bootcpu=7 cpus=8 cpufreq=1 '
                   'touchscreen=1 gpu=1 gpu_recover=0 thermal=1 thermal_stop=95 battery=1 battery_bq=1 '
                   'battery_stop=20 ufs=2 ufs_write=0 ufs_native=0 mi8rp_mss=6 mi8rp_hold=240 mi8rp_svc=1 '
                   'mi8rp_servreg=1 mi8rp_wlfw=1 mi8rp_bdf=1 mi8rp_wsmmu=3 mi8rp_lx=1 mi8rp_lxirq=1 '
                   'wifi_lx=2 wifi_station=1 wifi=1 wifi_mac=02:00:00:00:00:01')
        harness = re.sub(r'const char \*safe\[\] = \{[^;]+;', 'const char *safe[] = {' + json.dumps(profile) + '};', harness)
        harness = harness.replace('    puts("PASS: 25 cmdline cases;',
            '    assert(wifi_readonly_partition("modemst1") && !wifi_readonly_partition("userdata"));\n'
            '    assert(wifi_readonly_version("test-1.0") && !wifi_readonly_version("bad\\\\tufs_write=1"));\n'
            '    puts("PASS: Wi-Fi cmdline cases;')
    if args.ufs or args.ufs_block or root_mode:
        current, profile, ufs_mode = next(
            (macro, name, mode) for enabled, macro, name, mode in (
                (args.ufs, 'UFS_N1_CMDLINE', 'native-ufs-read-only-v1', 1),
                (args.ufs_block, 'UFS_N2_CMDLINE', 'native-ufs-block-read-only-v1', 2),
                (args.ufs_root, 'UFS_N4_CMDLINE', 'native-ufs-root-read-only-v1', 3),
                (args.ufs_root_display, 'UFS_N4_DISPLAY_CMDLINE', 'native-ufs-root-display-read-only-v1', 4),
            ) if enabled
        )
        other = 'UFS_N2_CMDLINE' if not args.ufs_block else 'UFS_N1_CMDLINE'
        harness = re.sub(r'const char \*safe\[\] = \{[^;]+;', f'const char *safe[] = {{{current}}};', harness)
        harness = harness.replace('    puts("PASS: 25 cmdline cases;',
            f'    assert(!ramonly_cmdline_safe({current} " ufs_write=1"));\n'
            f'    assert(!ramonly_cmdline_safe({current} " ufs_native_check=1"));\n'
            f'    assert(!ramonly_cmdline_safe({current} " rd=md1"));\n'
            f'    assert(!ramonly_cmdline_safe("rd=md0 " {current}));\n'
            f'    assert(!ramonly_cmdline_safe({other}));\n'
            '    assert(ramonly_storage_version("test-ufs-n1") && !ramonly_storage_version("bad ufs_write=1"));\n'
            '    assert(ramonly_storage_resident_size(0) && !ramonly_storage_resident_size(1));\n'
            '    puts("PASS: native UFS cmdline cases;')
        if root_mode:
            other_root = 'UFS_N4_CMDLINE' if args.ufs_root_display else 'UFS_N4_DISPLAY_CMDLINE'
            harness = harness.replace('    puts("PASS: native UFS cmdline cases;',
                f'    assert(!ramonly_cmdline_safe({other_root}));\n'
                f'    assert(!ramonly_cmdline_safe({current} " var_hfs=ufs_darwin_data"));\n'
                f'    assert(!ramonly_cmdline_safe({current} " var_store=1"));\n'
                f'    assert(!ramonly_cmdline_safe({current} " root_apfs=ufs_darwin_sys"));\n'
                f'    char root_args[] = {current};\n'
                '    strstr(root_args, "ufs_write=0")[10] = \'1\';\n'
                '    assert(!ramonly_cmdline_safe(root_args));\n'
                f'    strcpy(root_args, {current});\n'
                '    strstr(root_args, "epoch=")[6] = \'0\';\n'
                '    assert(!ramonly_cmdline_safe(root_args));\n'
                '    puts("PASS: native UFS root cmdline cases;')
        if args.ufs_root_display:
            harness = harness.replace('    puts("PASS: native UFS root cmdline cases;',
                '    assert(!ramonly_cmdline_safe(UFS_N4_DISPLAY_CMDLINE " gpu=0"));\n'
                '    assert(!ramonly_cmdline_safe(UFS_N4_DISPLAY_CMDLINE " metal=2"));\n'
                '    assert(!ramonly_cmdline_safe(UFS_N4_DISPLAY_CMDLINE " loader_return_after=240"));\n'
                '    assert(!ramonly_cmdline_safe(UFS_N4_DISPLAY_CMDLINE " ca_metallib=/tmp/other.metallib"));\n'
                '    assert(!ramonly_cmdline_safe(UFS_N4_DISPLAY_CMDLINE " -v"));\n'
                '    assert(!ramonly_cmdline_safe(RAM_ROOT_CONTROL_CMDLINE));\n'
                '    puts("PASS: native UFS root display cmdline cases;')
        assert profile in ram and 'ufs-session-used' in ram
    else:
        ufs_mode = 0
    if args.ram_root_control_bytes:
        harness = re.sub(r'const char \*safe\[\] = \{[^;]+;',
                         'const char *safe[] = {RAM_ROOT_CONTROL_CMDLINE};', harness)
        harness = harness.replace('    puts("PASS: 25 cmdline cases;',
            '    assert(!ramonly_cmdline_safe(UFS_N4_DISPLAY_CMDLINE));\n'
            '    assert(!ramonly_cmdline_safe(RAM_ROOT_CONTROL_CMDLINE " ufs=2"));\n'
            '    assert(!ramonly_cmdline_safe(RAM_ROOT_CONTROL_CMDLINE " wifi=1"));\n'
            '    assert(!ramonly_cmdline_safe(RAM_ROOT_CONTROL_CMDLINE " ufs_write=1"));\n'
            '    assert(!ramonly_cmdline_safe(RAM_ROOT_CONTROL_CMDLINE " var_hfs=ufs_darwin_data"));\n'
            '    assert(!ramonly_cmdline_safe(RAM_ROOT_CONTROL_CMDLINE " loader_return_after=121"));\n'
            '    assert(ramonly_storage_version("test-ram-root") && !ramonly_storage_version(""));\n'
            '    assert(!ramonly_storage_resident_size(0));\n'
            '    assert(!ramonly_storage_resident_size(LOADER_RAM_ROOT_BYTES - 1ULL));\n'
            '    assert(!ramonly_storage_resident_size(LOADER_RAM_ROOT_BYTES + 1ULL));\n'
            '    assert(ramonly_storage_resident_size(LOADER_RAM_ROOT_BYTES));\n'
            '    puts("PASS: RAM root control command line and complete resident download checks;')
        assert 'ram-root-display-control-v1' in ram and 'ram-root-session-used' in ram
        assert 'hc_requested = 0;' in ram and 'ufs_requested = 0;' in ram and 'ufs_requested = 2;' not in ram
    with tempfile.TemporaryDirectory(prefix='hakios-ramonly-test-') as tmp:
        c = Path(tmp) / 'test.c'
        exe = Path(tmp) / 'test'
        c.write_text(harness)
        subprocess.run(['clang', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-DLOADER_RAM_ONLY=1',
                        f'-DLOADER_WIFI_READ_ONLY={int(args.wifi)}',
                        f'-DLOADER_UFS_READ_ONLY={ufs_mode}',
                        f'-DLOADER_RAM_ROOT_BYTES={args.ram_root_control_bytes or 0}',
                        f'-DLOADER_UFS_ROOT_EPOCH="{args.ufs_root_epoch}"',
                        '-I', str(ROOT / 'xnuloader'), str(c), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
    print('PASS: RAM-only firmware write/flush callsites absent; normal-build negative control present')
    test_xl_guard()


if __name__ == '__main__':
    main()
