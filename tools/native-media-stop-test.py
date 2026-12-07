#!/usr/bin/env python3
"""Test real loader return gating with fake native media lifecycle hooks."""
from pathlib import Path
import os
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / 'xnu/files/osfmk/arm64/loader_return.c').read_text()

def function(name):
    match = re.search(r'^(?:static )?(?:void|bool)\s*\n' + name + r'\([^;]*?\)\s*\{', source, re.M)
    if not match: raise ValueError(name)
    depth=1
    for token in re.finditer(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|[{}]', source[match.end():], re.S):
        if token.group()=='{': depth+=1
        elif token.group()=='}':
            depth-=1
            if not depth: return source[match.start():match.end()+token.end()]+'\n'
    raise ValueError('unbalanced '+name)

body='\n'.join(function(n) for n in ('loader_stop_native_media','loader_native_media_unsafe','loader_return'))
code=r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <setjmp.h>
#define GENERIC_PSCI_SMP 1
static jmp_buf done;
static bool parked, loader_return_entered;
static char *debug_buf_base, *debug_buf_ptr;
static uint32_t initial_audio, final_audio, initial_camera, final_camera;
static unsigned audio_queries, camera_queries, audio_stops, camera_stops, quiesces, cases;
static unsigned slider_stops, slider_inhibits, slider_restores;
static uint32_t final_slider;
static void hakios_slider_stop(void) { assert(!parked); ++slider_stops; }
static void hakios_slider_quiesce(void) { assert(!parked); ++slider_inhibits; }
static uint32_t hakios_slider_restore_after_stop(void) { assert(parked&&quiesces==11); ++slider_restores; return final_slider; }
static int audio_result, camera_result;
static char logbuf[4096];
static int hakios_audio_adsp_stop(void) { assert(!parked);++audio_stops;return audio_result; }
static int hakios_camera_imx371_stop(void) { assert(!parked&&audio_stops);++camera_stops;return camera_result; }
static uint32_t hakios_audio_adsp_panic(void) { ++audio_queries;return parked?final_audio:initial_audio; }
static uint32_t hakios_camera_imx371_panic(void) { ++camera_queries;return parked?final_camera:initial_camera; }
static void psci_smp_stop_others(void) { assert(audio_queries&&camera_queries&&slider_inhibits==1&&!parked);parked=true; }
#define QUIESCE(name) static void name(void) { assert(parked);++quiesces; }
QUIESCE(hakios_battery_quiesce)
QUIESCE(hakios_ufs_quiesce)
QUIESCE(hakios_adreno_quiesce)
QUIESCE(hakios_wifi_quiesce)
QUIESCE(hakios_adsp_quiesce)
QUIESCE(hakios_mpss_quiesce)
QUIESCE(hakios_ddr_quiesce)
QUIESCE(hakios_haptic_quiesce)
QUIESCE(hakios_torch_quiesce)
QUIESCE(hakios_camera_quiesce)
QUIESCE(hakios_mic_quiesce)
static void loader_log_puts(const char *s) { assert(strlen(logbuf)+strlen(s)<sizeof(logbuf));strcat(logbuf,s); }
static void loader_log_putc(char c) { (void)c; }
static void loader_log_linearize(void) {}
static void loader_log_append_msgbuf(void) {}
static void loader_jump(int a,int b) { assert(!a&&!b&&parked&&quiesces==11);longjmp(done,1); }
static void loader_native_media_quarantine(uint32_t a,uint32_t c,uint32_t s) {
    assert(parked&&quiesces==11&&a==final_audio&&c==final_camera&&s==final_slider);longjmp(done,2);
}
BODY
static void reset(void) {
    parked=loader_return_entered=false;initial_audio=final_audio=initial_camera=final_camera=0;
    audio_queries=camera_queries=audio_stops=camera_stops=quiesces=0;
    audio_result=camera_result=0;logbuf[0]=0;
    final_slider=slider_stops=slider_inhibits=slider_restores=0;
}
static void run(unsigned expected) {
    int result=setjmp(done);
    if(!result)loader_return();
    else { assert((unsigned)result==expected&&audio_queries==2&&camera_queries==2&&slider_restores==1);++cases; }
}
int main(void) {
    reset();loader_stop_native_media();assert(audio_stops==1&&camera_stops==1&&!logbuf[0]);++cases;
    reset();audio_result=-7;loader_stop_native_media();assert(camera_stops==1&&strstr(logbuf,"audio=-7 camera=0"));++cases;
    reset();camera_result=-9;loader_stop_native_media();assert(audio_stops==1&&strstr(logbuf,"audio=0 camera=-9"));++cases;
    for(unsigned a=0;a<2;++a)for(unsigned c=0;c<4;++c) { reset();final_audio=a;final_camera=c;run(1); }
    for(unsigned bit=1;bit<32;++bit) { reset();final_audio=1u<<bit;run(2); }
    for(unsigned bit=2;bit<32;++bit) { reset();final_camera=1u<<bit;run(2); }
    reset();initial_audio=initial_camera=0x80000000u;final_audio=1;final_camera=3;run(1);
    reset();initial_audio=initial_camera=0;final_camera=4;run(2);
    for(unsigned bit=0;bit<32;++bit) { reset();final_slider=1u<<bit;run(2); }
    reset(); final_slider=3; final_audio=4; final_camera=8; run(2);
    reset(); loader_stop_native_media(); assert(slider_stops==1&&!slider_restores); run(1);
    printf("native-media-stop: %u cases passed; sleepable stop, slider restore and post-CPU-park resource gate verified\n",cases);
}
'''.replace('BODY',body)
for path in ('drivers/power/hakios.battguard.c','drivers/power/hakios.thermal.c',
             'devices/fajita/drivers/power/hakios.bq27441.c'):
    text=(ROOT/path).read_text()
    assert re.search(r'loader_stop_native_media\(\);\s*hakios_var_save_on_return\(\);',text),path
for name in ('loader_return_timer','loader_stop_poll'):
    text=function(name)
    assert text.index('loader_stop_native_media();')<text.index('hakios_var_save_on_return();'),name
halt=source[source.index('loader_native_media_quarantine(uint32_t'):source.index('void\nloader_return(void)')]
assert 'wfi' in halt and 'loader_jump' not in halt and 'physical cold power-off required' in halt
assert 'loader_log_linearize();' not in halt and 'loader_log_append_msgbuf();' not in halt
assert 'loader_log_line(line);' in halt and 'dc cvac' in halt
with tempfile.TemporaryDirectory(prefix='native-stop-test-') as tmp:
    c,exe=Path(tmp)/'test.c',Path(tmp)/'test'
    c.write_text(code)
    subprocess.run(['clang','-std=gnu11','-Wall','-Wextra','-Werror','-g','-O1','-fsanitize=address,undefined',
                    '-fno-sanitize-recover=all',str(c),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True,env={**os.environ,'ASAN_OPTIONS':'detect_leaks=1:halt_on_error=1'})
ring_code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define LOADER_LOG_SIZE (1536*1024)
#define LOADER_LOG_HEAD (256*1024)
#define LOADER_LOG_RING (1024*1024)
static char loader_log[LOADER_LOG_SIZE],loader_log_scratch[LOADER_LOG_RING],view[LOADER_LOG_SIZE+1];
static uint32_t loader_log_len,loader_log_ring_at;
static bool loader_log_wrapped,loader_log_linear;
FUNCTIONS
static void reset(void){memset(loader_log,0,sizeof(loader_log));loader_log_len=loader_log_ring_at=0;loader_log_wrapped=loader_log_linear=false;}
static void message(void){const char *p="MEDIA QUIESCENCE UNCONFIRMED";while(*p)loader_log_put_locked(*p++);}
static void render(void){
 if(!loader_log_wrapped){memcpy(view,loader_log,loader_log_len);view[loader_log_len]=0;return;}
 unsigned older=LOADER_LOG_RING-loader_log_ring_at;
 memcpy(view,loader_log,LOADER_LOG_HEAD);
 memcpy(view+LOADER_LOG_HEAD,loader_log+LOADER_LOG_HEAD+loader_log_ring_at,older);
 memcpy(view+LOADER_LOG_HEAD+older,loader_log+LOADER_LOG_HEAD,loader_log_ring_at);
 view[LOADER_LOG_HEAD+LOADER_LOG_RING]=0;
}
int main(void){
 reset();message();render();assert(strstr(view,"MEDIA QUIESCENCE UNCONFIRMED"));
 reset();for(unsigned i=0;i<LOADER_LOG_HEAD+LOADER_LOG_RING+200;++i)loader_log_put_locked('x');
 message();render();assert(strstr(view,"MEDIA QUIESCENCE UNCONFIRMED"));
 reset();for(unsigned i=0;i<LOADER_LOG_HEAD+LOADER_LOG_RING+200;++i)loader_log_put_locked('x');
 loader_log_linearize();message();render();assert(!strstr(view,"MEDIA QUIESCENCE UNCONFIRMED"));
 puts("native-media-stop: live-ring visibility passed; old linearized quarantine diagnostic loss reproduced");
}
'''.replace('FUNCTIONS',function('loader_log_put_locked')+function('loader_log_linearize'))
with tempfile.TemporaryDirectory(prefix='quarantine-ring-') as tmp:
    c,exe=Path(tmp)/'test.c',Path(tmp)/'test'
    c.write_text(ring_code)
    subprocess.run(['clang','-std=gnu11','-Wall','-Wextra','-Werror','-g','-O1','-fsanitize=address,undefined',
                    '-fno-sanitize-recover=all',str(c),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True)
print('native-media-stop: all five normal exit paths and quarantine no-jump check passed')
