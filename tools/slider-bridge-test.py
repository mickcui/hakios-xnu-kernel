#!/usr/bin/env python3
"""Compile the actual slider notification publisher; no Darwin runtime needed."""
from pathlib import Path
import os
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / 'userland/src/inject.c').read_text()
start = source.index('static void\npublish_slider(')
end = source.index('\n/*', start)
body = source[start:end]
headers = [ROOT / 'userland/src/hakios.input.h', ROOT / 'xnu/files/bsd/sys/hakios.input.h']
for name in ('HAKIOS_SLIDER_STATE', 'HAKIOS_SLIDER_SILENT', 'HAKIOS_SLIDER_VIBRATE', 'HAKIOS_SLIDER_RING'):
    values = [re.search(r'#define\s+' + name + r'\s+(\d+)', p.read_text()).group(1) for p in headers]
    assert values[0] == values[1], (name, values)
assert 't.type == HAKIOS_BUTTON_DOWN || t.type == HAKIOS_BUTTON_UP' in source
assert 't.time >= slider_snapshot_at' in source
preamble = r'''
#include <stdint.h>
#include <stdio.h>
#include <assert.h>
#include <stdarg.h>
#include "hakios.input.h"
#define NOTIFY_TOKEN_INVALID -1
#define NOTIFY_STATUS_OK 0
static int registrations, sets, posts, logs, bad_register, bad_set, bad_post;
static uint64_t published;
static int notify_register_check(const char *name, int *token) {
    (void)name; registrations++; *token = 3; return bad_register;
}
static int notify_set_state(int token, uint64_t state) {
    assert(token == 3); sets++; published = state; return bad_set;
}
static int notify_post(const char *name) { (void)name; posts++; return bad_post; }
static void say(const char *fmt, ...) { (void)fmt; logs++; }
'''
main = r'''
int main(void) {
    struct hakios_touch t = { .type = HAKIOS_SLIDER_STATE, .finger = HAKIOS_SLIDER_SILENT };
    bad_register = 1; publish_slider(&t);
    assert(registrations == 1 && sets == 0 && posts == 0);
    bad_register = 0; bad_set = 1; publish_slider(&t);
    assert(registrations == 2 && sets == 1 && posts == 0);
    bad_set = 0; bad_post = 1; publish_slider(&t);
    assert(sets == 2 && posts == 1 && logs == 0);
    bad_post = 0; publish_slider(&t);
    assert(sets == 3 && posts == 2 && published == 0 && logs == 1);
    publish_slider(&t); assert(sets == 3);
    t.finger = HAKIOS_SLIDER_VIBRATE; publish_slider(&t);
    assert(published == 1 && logs == 2);
    t.finger = HAKIOS_SLIDER_RING; publish_slider(&t);
    assert(published == 2 && logs == 3);
    t.finger = 3; publish_slider(&t); assert(logs == 3);
    t.finger = UINT32_MAX; publish_slider(&t); assert(logs == 3);
    t.finger = 0; t.x = 1; publish_slider(&t); assert(logs == 3);
    t.x = 0; t.y = 1; publish_slider(&t); assert(logs == 3);
    t.y = 0; t.type = HAKIOS_BUTTON_DOWN; publish_slider(&t); assert(logs == 3);
    t.type = HAKIOS_SLIDER_STATE; publish_slider(&t);
    assert(published == 0 && logs == 4 && registrations == 2);
    puts("PASS: slider publisher bounds, three states, deduplication, failure retry; no mute key synthesis");
}
'''
with tempfile.TemporaryDirectory(prefix='hakios-slider-bridge-') as tmp:
    c = Path(tmp) / 'test.c'
    exe = Path(tmp) / 'test'
    c.write_text(preamble + body + main)
    subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', str(headers[0].parent), str(c), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
print('PASS: kernel/userspace wire constants, explicit routing and startup snapshot ordering')
