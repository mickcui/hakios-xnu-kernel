/* One-shot, attended-review-only RAM PID1. No hardware recovery guarantee.
 * Build: static Linux libc, -DSMMU_EXPECT_RELEASE='"<isolated release>"'.
 * Linux thermal ABI: millidegrees C; power_supply TEMP: tenths C.
 * Fajita paths/types: work/smmu-nura-readonly-20261112/identity-01/stdout.log.
 * A schema/bounds: tools/linux-smmu-sw-state-a.patch (SW_STATE_MAX_SMR/MAX_CBS).
 * No shell, child process, module loading, block devices, or serial input.
 * O_NONBLOCK/deadlines cannot interrupt a stuck kernel/sysfs callback or an
 * early boot hang. Hardware WDT and actual poweroff have NOT been accepted.
 */
#define _GNU_SOURCE
#include <sys/types.h>
#include <sys/stat.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <fcntl.h>
#include <unistd.h>
#include <signal.h>
#include <time.h>
#include <errno.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <limits.h>
#include <termios.h>
#ifndef SMMU_EXPECT_RELEASE
#error SMMU_EXPECT_RELEASE must name the independently built diagnostic kernel
#endif
#define WINDOW_MS 90000
#define STARTUP_MS 10000
#define USB_WAIT_MS 5000
#define IO_MS 200
#define INFO_MAX 2048
#define TEXT_MAX 4096
#define SAFE_MOUNT (MS_NOSUID | MS_NODEV | MS_NOEXEC)

/* This is the entire syscall boundary. Test builds supply ALL implementations;
 * production builds cannot select the host harness at runtime. */
static int io_open(const char *, int, mode_t);
static ssize_t io_read(int, void *, size_t);
static ssize_t io_write(int, const void *, size_t);
static int io_close(int);
static int io_stat(int, struct stat *);
static int io_output_raw(int);
static int io_mount(const char *, const char *, const char *, unsigned long, const char *);
static int io_mkdir(const char *, mode_t);
static int64_t io_clock(void);
static int io_sleep(unsigned);
static int io_pid(void);
static int io_signals(void);
static int io_poweroff(void);
static void io_isolate(void);
#ifndef SMMU_RAM_TEST
static int io_open(const char *p, int f, mode_t m) { return open(p, f, m); }
static ssize_t io_read(int f, void *p, size_t n) { return read(f, p, n); }
static ssize_t io_write(int f, const void *p, size_t n) { return write(f, p, n); }
static int io_close(int f) { return close(f); }
static int io_stat(int f, struct stat *s) { return fstat(f, s); }
static int io_output_raw(int f) {
    struct termios t;
    if (tcgetattr(f, &t)) return -1;
    /* Preserve baud/c_cflag. Disable newline rewriting (CRC is byte-exact),
     * software flow control and echo. Never read or interpret serial input. */
    t.c_iflag = 0; t.c_oflag = 0; t.c_lflag = 0;
    return tcsetattr(f, TCSANOW, &t);
}
static int io_mount(const char *s, const char *p, const char *t, unsigned long f, const char *d)
{ return mount(s, p, t, f, d); }
static int io_mkdir(const char *p, mode_t m) { return mkdir(p, m); }
static int64_t io_clock(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return -1;
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
static int io_sleep(unsigned ms) {
    struct timespec t = { ms / 1000, (long)(ms % 1000) * 1000000 };
    return nanosleep(&t, NULL); /* no unbounded EINTR restart */
}
static int io_pid(void) { return (int)getpid(); }
static int io_signals(void) {
    struct sigaction a;
    memset(&a, 0, sizeof(a)); a.sa_handler = SIG_IGN;
    if (sigemptyset(&a.sa_mask)) return -1;
    return sigaction(SIGPIPE, &a, NULL);
}
static int io_poweroff(void) { return reboot(RB_POWER_OFF); }
static void io_isolate(void) {
    /* No restart, second shutdown request, teardown writes, or return to loader. */
    for (;;) pause();
}
#endif

static int console_fd = -1, usb_fd = -1;
static int64_t start_ms, last_ms, deadline_ms;
static int clock_bad;
static unsigned info_opens;
static char info[INFO_MAX], boot_id[40];
static size_t info_size;
static const char *status_text;
static int64_t now(void) {
    int64_t t = io_clock();
    if (t < 0 || t < last_ms) { clock_bad = 1; return -1; }
    last_ms = t; return t;
}
static int within(int64_t end) {
    int64_t t = now();
    return !clock_bad && t < end && t < deadline_ms;
}
static int delay(unsigned ms) {
    int64_t before = now();
    if (clock_bad || io_sleep(ms)) return -1;
    if (now() <= before) { clock_bad = 1; return -1; }
    return 0;
}

/* Only these kernel-created, fixed read paths may be opened. Never /dev/block,
 * /dev/mem, disk paths, arbitrary argv paths, or firmware paths. */
static const char *const thermal_types[] = {
    "aoss0-thermal", "cpu0-thermal", "cpu1-thermal", "cpu2-thermal",
    "cpu3-thermal", "cluster0-thermal", "cluster1-thermal", "cpu4-thermal",
    "cpu5-thermal", "cpu6-thermal", "cpu7-thermal", "gpu-top-thermal",
    "gpu-bottom-thermal", "aoss1-thermal", "q6-modem-thermal", "mem-thermal",
    "wlan-thermal", "q6-hvx-thermal", "camera-thermal", "video-thermal",
    "modem-thermal", "pm8998-thermal", "bq27411-0"
};
#define NZONES (sizeof(thermal_types) / sizeof(thermal_types[0]))
#define THERMAL_SCAN_MAX 64 /* bounded enumeration policy, not a hardware value */
static const char *const read_paths[] = {
    "/sys/firmware/devicetree/base/model", "/proc/sys/kernel/osrelease",
    "/proc/cmdline", "/proc/sys/kernel/random/boot_id",
    "/sys/class/power_supply/bq27411-0/type",
    "/sys/class/power_supply/bq27411-0/present",
    "/sys/class/power_supply/bq27411-0/capacity",
    "/sys/class/power_supply/bq27411-0/temp",
    "/sys/kernel/debug/arm_smmu_sw/apps/info"
};
static int read_allowed(const char *p) {
    char path[128]; size_t i;
    for (i = 0; i < sizeof(read_paths)/sizeof(read_paths[0]); ++i)
        if (!strcmp(p, read_paths[i])) return 1;
    for (i = 0; i <= THERMAL_SCAN_MAX; ++i) {
        snprintf(path, sizeof(path), "/sys/class/thermal/thermal_zone%zu/type", i);
        if (!strcmp(p, path)) return 1;
        if (i == THERMAL_SCAN_MAX) break; /* sentinel type must NOT exist */
        snprintf(path, sizeof(path), "/sys/class/thermal/thermal_zone%zu/temp", i);
        if (!strcmp(p, path)) return 1;
    }
    return 0;
}
/* One open / one snapshot, read to EOF with byte, syscall-count and time caps.
 * Return -2 exclusively for absent files, -1 for ALL other errors. */
static int read_text(const char *path, char *buf, size_t cap, size_t *length) {
    int f, rc = -1, saved; struct stat st; size_t n = 0; unsigned calls;
    int64_t end = now() + IO_MS;
    if (!read_allowed(path) || cap < 2 || !within(end)) return -1;
    if (!strcmp(path, read_paths[8]) && ++info_opens != 1) return -1;
    f = io_open(path, O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOFOLLOW, 0);
    if (f < 0) return errno == ENOENT ? -2 : -1;
    if (io_stat(f, &st) || !S_ISREG(st.st_mode)) goto done;
    for (calls = 0; calls < 128 && within(end); ++calls) {
        ssize_t got = io_read(f, buf + n, cap - 1 - n);
        if (got < 0 || (size_t)got > cap - 1 - n) goto done;
        if (!got) { if (n) rc = 0; break; }
        n += (size_t)got;
        if (n == cap - 1) goto done; /* reject possible truncation */
    }
    if (!within(end)) rc = -1;
    if (!rc) { buf[n] = 0; *length = n; }
done:
    saved = errno;
    if (io_close(f)) rc = -1;
    errno = saved;
    return rc;
}
static int text(const char *p, char *b, size_t cap) {
    size_t n;
    if (read_text(p, b, cap, &n)) return -1;
    /* DT model may have one terminal NUL; embedded NUL always rejected. */
    if (n && !b[n-1] && !strcmp(p, read_paths[0])) --n;
    if (memchr(b, 0, n)) return -1;
    if (n && b[n-1] == '\n') --n;
    b[n] = 0;
    return n ? 0 : -1;
}
static int decimal(const char *s, int *v) {
    unsigned n = 0, digits = 0; int negative = 0;
    if (*s == '-') { negative = 1; ++s; }
    while (*s >= '0' && *s <= '9') {
        if (++digits > 6) return -1;
        n = n * 10 + (unsigned)(*s++ - '0');
    }
    if (*s || !digits) return -1;
    *v = negative ? -(int)n : (int)n; return 0;
}
static int number_file(const char *p, int *v) {
    char b[32]; return text(p, b, sizeof(b)) || decimal(b, v);
}
static const char *health(void) {
    char b[128], p[128]; int v, r; size_t i, k, n;
    uint32_t seen = 0;
    if (text(read_paths[4], b, sizeof(b)) || strcmp(b, "Battery")) return "BATTERY_TYPE_ERROR";
    if (number_file(read_paths[5], &v) || v != 1) return "BATTERY_PRESENT_ERROR";
    if (number_file(read_paths[6], &v) || v < 0 || v > 100) return "SOC_DATA_ERROR";
    if (v < 20) return "SOC_LOW";
    if (number_file(read_paths[7], &v) || v < -400 || v > 2000) return "BATTERY_TEMP_DATA_ERROR";
    if (v >= 950) return "BATTERY_HOT";
    /* Linux registration order is not identity. Every observed type is looked
     * up in the mandatory set; holes are permitted, duplicates/unknown types
     * and absent mandatory providers are not. Never reuse an old value. */
    for (i = 0; i < THERMAL_SCAN_MAX; ++i) {
        snprintf(p, sizeof(p), "/sys/class/thermal/thermal_zone%zu/type", i);
        r = read_text(p, b, sizeof(b), &n);
        if (r == -2) continue;
        if (r || memchr(b, 0, n)) return "THERMAL_TYPE_ERROR";
        if (n && b[n-1] == '\n') b[--n] = 0;
        for (k = 0; k < NZONES && strcmp(b, thermal_types[k]); ++k) {}
        if (k == NZONES || (seen & (UINT32_C(1) << k))) return "THERMAL_TYPE_ERROR";
        seen |= UINT32_C(1) << k;
        snprintf(p, sizeof(p), "/sys/class/thermal/thermal_zone%zu/temp", i);
        if (number_file(p, &v) || v < -40000 || v > 200000) return "THERMAL_DATA_ERROR";
        if (v >= 95000) return "THERMAL_HOT";
    }
    snprintf(p, sizeof(p), "/sys/class/thermal/thermal_zone%u/type", THERMAL_SCAN_MAX);
    if (read_text(p, b, sizeof(b), &n) != -2 || seen != ((UINT32_C(1) << NZONES) - 1)) return "THERMAL_SET_ERROR";
    return NULL;
}

/* Minimal strict flat JSON parser for the EXACT A/1 schema. No substring
 * validation; duplicate/unknown/missing fields, escapes, nesting, floats,
 * overflow, leading zeroes, trailing bytes and oversize input are rejected. */
enum kind { STRING, UINT, TRUE_VALUE, FALSE_VALUE, NULL_VALUE };
struct value { enum kind kind; char s[96]; uint64_t u; };
struct parser { const char *p, *end; };
static void ws(struct parser *p) {
    while (p->p < p->end && (*p->p == ' ' || *p->p == '\n' || *p->p == '\r' || *p->p == '\t')) ++p->p;
}
static int quoted(struct parser *p, char *out, size_t cap) {
    size_t n = 0;
    if (p->p == p->end || *p->p++ != '"') return -1;
    while (p->p < p->end && *p->p != '"') {
        unsigned char c = (unsigned char)*p->p++;
        if (c < 32 || c > 126 || c == '\\' || n + 1 >= cap) return -1;
        out[n++] = (char)c;
    }
    if (p->p == p->end) return -1;
    ++p->p; out[n] = 0; return 0;
}
static int literal(struct parser *p, const char *s) {
    size_t n = strlen(s);
    if ((size_t)(p->end - p->p) < n || memcmp(p->p, s, n)) return -1;
    p->p += n; return 0;
}
static int value(struct parser *p, struct value *v) {
    ws(p); memset(v, 0, sizeof(*v));
    if (p->p == p->end) return -1;
    if (*p->p == '"') { v->kind = STRING; return quoted(p, v->s, sizeof(v->s)); }
    if (*p->p == 't') { v->kind = TRUE_VALUE; return literal(p, "true"); }
    if (*p->p == 'f') { v->kind = FALSE_VALUE; return literal(p, "false"); }
    if (*p->p == 'n') { v->kind = NULL_VALUE; return literal(p, "null"); }
    v->kind = UINT;
    if (*p->p < '0' || *p->p > '9') return -1;
    if (*p->p == '0' && p->p + 1 < p->end && p->p[1] >= '0' && p->p[1] <= '9') return -1;
    do {
        unsigned d = (unsigned)(*p->p++ - '0');
        if (v->u > (UINT64_MAX - d) / 10) return -1;
        v->u = v->u * 10 + d;
    } while (p->p < p->end && *p->p >= '0' && *p->p <= '9');
    return 0;
}
static const char *const keys[] = {
    "schema_version", "producer", "reference_commit", "instance", "source",
    "coverage_scope", "coverage_complete", "dynamic_tables",
    "hardware_readback_collected", "firmware_ownership_proven", "write_authorized",
    "board", "compatible", "linux_version", "linux_model", "linux_features",
    "num_mapping_groups", "num_context_banks", "num_s2_context_banks",
    "streamid_mask", "smr_mask_mask", "bypass_quirk", "bypass_cbndx"
};
#define NKEYS (sizeof(keys)/sizeof(keys[0]))
static int eq(const struct value *v, const char *s) { return v->kind == STRING && !strcmp(v->s, s); }
static int hexstr(const struct value *v, size_t digits) {
    size_t i;
    if (v->kind != STRING || strlen(v->s) != digits + 2 || v->s[0] != '0' || v->s[1] != 'x') return 0;
    for (i = 2; i < digits + 2; ++i)
        if (!((v->s[i] >= '0' && v->s[i] <= '9') || (v->s[i] >= 'a' && v->s[i] <= 'f'))) return 0;
    return 1;
}
static int valid_info(const char *b, size_t n) {
    struct parser p = { b, b + n }; struct value v[NKEYS];
    uint32_t seen = 0; char key[64]; size_t k;
    if (!n || n >= INFO_MAX || memchr(b, 0, n)) return -1;
    memset(v, 0, sizeof(v)); ws(&p);
    if (p.p == p.end || *p.p++ != '{') return -1;
    for (;;) {
        ws(&p); if (quoted(&p, key, sizeof(key))) return -1;
        for (k = 0; k < NKEYS && strcmp(keys[k], key); ++k) {}
        if (k == NKEYS || (seen & (UINT32_C(1) << k))) return -1;
        seen |= UINT32_C(1) << k; ws(&p);
        if (p.p == p.end || *p.p++ != ':' || value(&p, &v[k])) return -1;
        ws(&p); if (p.p == p.end) return -1;
        if (*p.p == '}') { ++p.p; break; }
        if (*p.p++ != ',') return -1;
    }
    ws(&p);
    if (p.p != p.end || seen != ((UINT32_C(1) << NKEYS) - 1)) return -1;
    if (v[0].kind != UINT || v[0].u != 1 ||
        !eq(&v[1], "arm-smmu-sw-state-a/1") ||
        !eq(&v[2], "a4a685e21b3a97d5b2ee39ac612929c1a868fd20") ||
        v[3].kind != UINT || !v[3].u || !eq(&v[4], "linux_software_state") ||
        !eq(&v[5], "probe_metadata") || v[6].kind != TRUE_VALUE ||
        !eq(&v[7], "not_exported") || v[8].kind != FALSE_VALUE ||
        v[9].kind != FALSE_VALUE || v[10].kind != FALSE_VALUE ||
        !eq(&v[11], "oneplus,fajita") || !eq(&v[12], "qcom,sdm845-smmu-500") ||
        !eq(&v[13], "SMMUv2") || !eq(&v[14], "MMU-500") || !hexstr(&v[15], 8) ||
        v[16].kind != UINT || !v[16].u || v[16].u > 128 ||
        v[17].kind != UINT || !v[17].u || v[17].u > 128 ||
        v[18].kind != UINT || v[18].u > v[17].u ||
        !hexstr(&v[19], 4) || !hexstr(&v[20], 4)) return -1;
    if (v[21].kind == FALSE_VALUE) return v[22].kind == NULL_VALUE ? 0 : -1;
    if (v[21].kind != TRUE_VALUE || v[22].kind != UINT || v[22].u >= v[17].u) return -1;
    return 0;
}

/* CONFIG_CMDLINE_FORCE supplies exactly this set. No bootloader identifiers,
 * inherited root/UUID, shell flags, optional tokens or duplicate keys accepted. */
static const char *const arg_rules[] = {
    "console=ttyMSM0,115200", "rdinit=/init", "arm_smmu.sw_state=1",
    "smmu_ram_diag=1", "panic=0", "clk_ignore_unused",
    "regulator_ignore_unused", "pd_ignore_unused"
};
static int valid_cmdline(char *s) {
    uint32_t seen = 0; char *p = s; size_t i;
    while (*p) {
        char *token;
        while (*p == ' ') ++p;
        if (!*p) break;
        token = p;
        while (*p && *p != ' ') ++p;
        if (*p) *p++ = 0;
        for (i = 0; i < sizeof(arg_rules)/sizeof(arg_rules[0]); ++i)
            if (!strcmp(token, arg_rules[i])) break;
        if (i == sizeof(arg_rules)/sizeof(arg_rules[0]) || (seen & (1u << i))) return -1;
        seen |= 1u << i;
    }
    return seen == ((1u << (sizeof(arg_rules)/sizeof(arg_rules[0]))) - 1) ? 0 : -1;
}
static int uuid_ok(const char *b) {
    size_t i;
    if (strlen(b) != 36) return 0;
    for (i = 0; i < 36; ++i) {
        if (i == 8 || i == 13 || i == 18 || i == 23) { if (b[i] != '-') return 0; }
        else if (!((b[i] >= '0' && b[i] <= '9') || (b[i] >= 'a' && b[i] <= 'f'))) return 0;
    }
    return 1;
}
static int boot_same(void) {
    char b[40]; return text(read_paths[3], b, sizeof(b)) || strcmp(b, boot_id);
}
static uint32_t crc32(const void *ptr, size_t n) {
    const unsigned char *p = ptr; uint32_t c = UINT32_MAX; unsigned i;
    while (n--) { c ^= *p++; for (i = 0; i < 8; ++i) c = (c >> 1) ^ (UINT32_C(0xedb88320) & (0u - (c & 1))); }
    return ~c;
}
static int output_open(const char *p) {
    struct stat st;
    int f = io_open(p, O_WRONLY | O_NONBLOCK | O_CLOEXEC | O_NOCTTY | O_NOFOLLOW, 0);
    if (f >= 0 && (io_stat(f, &st) || !S_ISCHR(st.st_mode) || io_output_raw(f))) { io_close(f); return -1; }
    return f;
}
static int write_bounded(int f, const char *b, size_t n, int64_t end) {
    unsigned calls = 0;
    if (f < 0) return -1;
    while (n && ++calls <= 256 && within(end)) {
        size_t chunk = n > 256 ? 256 : n;
        ssize_t r = io_write(f, b, chunk);
        if (r > 0 && (size_t)r <= chunk) { n -= (size_t)r; b += r; }
        else if (r < 0 && (errno == EAGAIN || errno == EINTR)) { if (delay(10)) return -1; }
        else return -1;
    }
    return n ? -1 : 0;
}
static int emit(const char *b, size_t n) {
    int a = write_bounded(console_fd, b, n, now() + IO_MS);
    int u = write_bounded(usb_fd, b, n, now() + IO_MS);
    return a || u ? -1 : 0;
}
static int record(const char *tag, const char *b, size_t n) {
    char frame[TEXT_MAX + 192]; int h, t;
    h = snprintf(frame, sizeof(frame), "\nSMMU_RAM_BEGIN %s %zu %08x\n", tag, n, crc32(b, n));
    if (h < 0 || (size_t)h + n + 64 >= sizeof(frame)) return -1;
    memcpy(frame + h, b, n);
    t = snprintf(frame + h + n, sizeof(frame) - (size_t)h - n, "\nSMMU_RAM_END %s\n", tag);
    if (t < 0) return -1;
    return emit(frame, (size_t)h + n + (size_t)t);
}
static int save_result(const char *b, size_t n) {
    struct stat st; int rc, f;
    f = io_open("/run/smmu-result.json", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK, 0400);
    if (f < 0) return -1;
    rc = io_stat(f, &st) || !S_ISREG(st.st_mode) ? -1 : write_bounded(f, b, n, now() + IO_MS);
    if (io_close(f)) rc = -1;
    return rc;
}
static int mounts(void) {
    if (io_mkdir("/dev", 0755) && errno != EEXIST) return -1;
    if (io_mount("devtmpfs", "/dev", "devtmpfs", MS_NOSUID | MS_NOEXEC, "mode=0755")) return -1;
    console_fd = output_open("/dev/console");
    if (console_fd < 0) return -1;
    if (io_mkdir("/proc", 0555) && errno != EEXIST) return -1;
    if (io_mount("proc", "/proc", "proc", SAFE_MOUNT | MS_RDONLY, NULL)) return -1;
    if (io_mkdir("/sys", 0555) && errno != EEXIST) return -1;
    if (io_mount("sysfs", "/sys", "sysfs", SAFE_MOUNT | MS_RDONLY, NULL)) return -1;
    if (io_mount("debugfs", "/sys/kernel/debug", "debugfs", SAFE_MOUNT | MS_RDONLY, NULL)) return -1;
    if (io_mkdir("/run", 0700) && errno != EEXIST) return -1;
    if (io_mount("tmpfs", "/run", "tmpfs", SAFE_MOUNT, "size=64k,mode=0700")) return -1;
    return 0;
}
static int smmu_main(void) {
    char b[TEXT_MAX]; const char *h; int64_t startup, usb_end, next_health;
    int rc = 1, delivered = 0; unsigned loops = 0;
    /* This precedes ALL file IO/mount/reboot in production. */
    if (io_pid() != 1) return 126;
    start_ms = io_clock(); last_ms = start_ms;
    if (start_ms < 0) clock_bad = 1;
    deadline_ms = start_ms + WINDOW_MS; startup = start_ms + STARTUP_MS;
    status_text = "CLOCK_ERROR";
    if (clock_bad) goto stop;
    status_text = "SIGNAL_SETUP_ERROR";
    if (io_signals()) goto stop;
    status_text = "MOUNT_OR_CONSOLE_ERROR";
    if (mounts()) goto stop;
    status_text = "STARTUP_TIMEOUT";
    if (!within(startup)) goto stop;
    status_text = "BOARD_ERROR";
    if (text(read_paths[0], b, sizeof(b)) || strcmp(b, "OnePlus 6T")) goto stop;
    status_text = "RELEASE_ERROR";
    if (text(read_paths[1], b, sizeof(b)) || strcmp(b, SMMU_EXPECT_RELEASE)) goto stop;
    status_text = "CMDLINE_ERROR";
    if (text(read_paths[2], b, sizeof(b)) || valid_cmdline(b)) goto stop;
    memset(b, 0, sizeof(b)); /* bootloader token values are never emitted */
    status_text = "BOOT_ID_ERROR";
    if (text(read_paths[3], boot_id, sizeof(boot_id)) || !uuid_ok(boot_id)) goto stop;
    h = health(); if (h) { status_text = h; goto stop; }
    status_text = "STARTUP_TIMEOUT";
    if (!within(startup)) goto stop;
    status_text = "INFO_IO_ERROR";
    if (read_text(read_paths[8], info, sizeof(info), &info_size)) goto stop;
    status_text = "INFO_SCHEMA_ERROR";
    if (valid_info(info, info_size)) goto stop;
    status_text = "BOOT_ID_CHANGED";
    if (boot_same()) goto stop;
    h = health(); if (h) { status_text = h; goto stop; }
    status_text = "STARTUP_TIMEOUT";
    if (!within(startup)) goto stop;
    status_text = "RAM_RESULT_ERROR";
    if (save_result(info, info_size)) goto stop;
    usb_end = now() + USB_WAIT_MS; next_health = now();
    status_text = "OUTPUT_UNAVAILABLE";
    while (++loops <= 1000 && within(usb_end)) {
        if (now() >= next_health) {
            h = health(); if (h) { status_text = h; goto stop; }
            if (boot_same()) { status_text = "BOOT_ID_CHANGED"; goto stop; }
            next_health = now() + 1000;
        }
        usb_fd = output_open("/dev/ttyGS0");
        if (usb_fd >= 0) break;
        if (delay(20)) { status_text = "CLOCK_OR_SLEEP_ERROR"; goto stop; }
    }
    /* A partial frame is never retried, hence never misreported as complete. */
    delivered = !record("A_INFO", info, info_size);
    next_health = now(); loops = 0;
    while (++loops <= WINDOW_MS / 20 && within(deadline_ms - 1000)) {
        if (now() >= next_health) {
            h = health(); if (h) { status_text = h; goto stop; }
            if (boot_same()) { status_text = "BOOT_ID_CHANGED"; goto stop; }
            next_health = now() + 1000;
        }
        if (delay(20)) { status_text = "CLOCK_OR_SLEEP_ERROR"; goto stop; }
    }
    h = health(); if (h) { status_text = h; goto stop; }
    if (boot_same()) { status_text = "BOOT_ID_CHANGED"; goto stop; }
    if (clock_bad) { status_text = "CLOCK_ERROR"; goto stop; }
    status_text = delivered ? "COLLECTED_WINDOW_COMPLETE" : "COLLECTED_OUTPUT_INCOMPLETE";
    rc = delivered ? 0 : 1;
stop:
    /* Status precedes exactly ONE kernel poweroff request. At most 400ms per
     * two-channel record. If time/clock has failed, still try one nonblocking
     * write below: no claim that the transport actually delivered it. */
    if (console_fd < 0) console_fd = output_open("/dev/console");
    if (usb_fd < 0) usb_fd = output_open("/dev/ttyGS0");
    {
        int n = snprintf(b, sizeof(b), "STATUS=%s; POWER_OFF_REQUEST_ONCE; WDT_UNVERIFIED; PHYSICAL_COLD_START_REQUIRED\n", status_text);
        if (record("STATUS", b, (size_t)n)) {
            if (console_fd >= 0) (void)io_write(console_fd, b, (size_t)n);
            if (usb_fd >= 0) (void)io_write(usb_fd, b, (size_t)n);
        }
    }
    (void)io_poweroff();
    /* Even a zero return is NOT evidence that power was removed. */
    {
        static const char unconfirmed[] = "POWER_OFF_UNCONFIRMED; ISOLATED; PHYSICAL_COLD_START_REQUIRED; NO_RETRY\n";
        if (console_fd >= 0) (void)io_write(console_fd, unconfirmed, sizeof(unconfirmed)-1);
        if (usb_fd >= 0) (void)io_write(usb_fd, unconfirmed, sizeof(unconfirmed)-1);
    }
    if (usb_fd >= 0) { (void)io_close(usb_fd); usb_fd = -1; }
    if (console_fd >= 0) { (void)io_close(console_fd); console_fd = -1; }
    io_isolate();
    return rc; /* reachable ONLY in host harness; real io_isolate never returns */
}
#ifndef SMMU_RAM_TEST
int main(void) { return smmu_main(); }
#endif
