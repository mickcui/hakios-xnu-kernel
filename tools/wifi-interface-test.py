#!/usr/bin/env python3
"""Compile the production Apple80211 bridge and SMMU observer with host-only mocks."""
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MOCK = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <stdarg.h>
#define KERNEL 1
#include "sta.h"
typedef uintptr_t user_addr_t;
typedef uintptr_t vm_offset_t;
typedef int errno_t;
#define USER_ADDR_NULL 0
#define EAUTH 80
#define Z_WAITOK 0
#define Z_ZERO 1
#define LCK_GRP_DECLARE(n,s) int n
#define LCK_MTX_DECLARE(n,g) int n
#define lck_mtx_lock(p) ((void)(p))
#define lck_mtx_unlock(p) ((void)(p))
#define __DECONST(t,p) ((t)(uintptr_t)(p))
#define KEV_VENDOR_APPLE 1
#define KEV_IEEE80211_CLASS 6
static unsigned allocations, fail_alloc;
static void *kalloc_data(size_t n, int flags) {
    if (fail_alloc) return NULL;
    void *p = flags & Z_ZERO ? calloc(1,n) : malloc(n);
    if (p) allocations++;
    return p;
}
static void kfree_data(void *p, size_t n) { (void)n; if(p) { allocations--; free(p); } }
static int copyin(uintptr_t p, void *out, size_t n) { if(!p) return EFAULT; memcpy(out,(void *)p,n); return 0; }
static int copyout(const void *in, uintptr_t p, size_t n) { if(!p) return EFAULT; memcpy((void *)p,in,n); return 0; }
static int memset_s(void *p,size_t n,int c,size_t k) { assert(k<=n); memset(p,c,k); return 0; }
static void proc_selfname(char *p,size_t n) { snprintf(p,n,"host-test"); }
struct kev_msg { unsigned vendor_code,kev_class,kev_subclass,event_code; struct {unsigned data_length; void *data_ptr;} dv[3]; };
static unsigned events[32], event_count;
static void kev_post_msg(struct kev_msg *m) {
    assert(m->kev_class==6 && m->kev_subclass==1);
    assert(m->dv[0].data_length==16 && !strcmp(m->dv[0].data_ptr,"en0"));
    events[event_count++]=m->event_code;
}
static struct hakios_sta_state mock_state;
static struct hakios_sta_scan last_scan;
static struct hakios_sta_join last_join;
static bool present=true, powered=true;
static unsigned scans, joins;
bool hakios_sta_present(void) { return present; }
bool hakios_sta_powered(void) { return powered; }
unsigned hakios_sta_channels(struct hakios_sta_channel *c,unsigned n) {
    if (!present || !n) return 0;
    c[0]=(struct hakios_sta_channel){5180,0}; return 1;
}
void hakios_sta_state(struct hakios_sta_state *s) { *s=mock_state; }
bool hakios_sta_heard(unsigned i,struct hakios_sta_bss *b) { if(i) return false; *b=mock_state.bss; return true; }
int hakios_sta_ask_scan(const struct hakios_sta_scan *s) { scans++; last_scan=*s; return 0; }
int hakios_sta_ask_join(const struct hakios_sta_join *j) { joins++; last_join=*j; return 0; }
int hakios_sta_ask_leave(void) { return 0; }
int hakios_sta_ask_power(bool on) { powered=on; return 0; }
static unsigned checks;
#define CHECK(x) do { checks++; assert(x); } while(0)
'''
TEST = r'''
static int query(int type,void *out,unsigned size) {
    struct apple80211req r={.req_type=type,.req_len=size,.req_data=(uintptr_t)out};
    return get(&r);
}
int main(void) {
    uint32_t words[32]={0};
    uint8_t caps[13]; char name[256];
    CHECK(query(43,name,sizeof(name))==0 && strstr(name,"WCN6750")==NULL);
    CHECK(query(44,name,sizeof(name))==0 && strstr(name,"station")!=NULL);
    CHECK(query(12,caps,sizeof(caps))==0 && !(caps[0] & (1u<<6)) && (caps[1] & (1u<<6)));
    CHECK(query(5,words,8)==0 && words[0]==1 && words[1]==0);
    CHECK(query(5,words,7)==EINVAL);
    CHECK(query(5,NULL,8)==EINVAL);
    CHECK(query(383,words,sizeof(words))==EOPNOTSUPP);
    struct apple80211req r={.req_type=383}; char said[200];
    CHECK(set(&r,said,sizeof(said))==EOPNOTSUPP);
    mock_state.phase=HAKIOS_STA_IDLE;
    CHECK(query(1,name,sizeof(name))==ENXIO);
    CHECK(query(103,words,sizeof(words))==ENXIO);
    r.req_type=13; CHECK(get(&r)==0 && r.req_val==0);
    mock_state.phase=HAKIOS_STA_JOINED;
    mock_state.bss.ssid_length=4; memcpy(mock_state.bss.ssid,"test",4);
    mock_state.bss.frequency=5180; mock_state.bss.rssi=-62;
    r=(struct apple80211req){.req_type=1,.req_len=sizeof(name),.req_data=(uintptr_t)name};
    CHECK(get(&r)==0 && r.req_len==4 && !memcmp(name,"test",4));
    r.req_type=13; CHECK(get(&r)==0 && r.req_val==4);
    mock_state.bss.capability=0x10;
    CHECK(query(2,words,sizeof(words))==0 && words[1]==1 && words[2]==8);
    CHECK(query(16,words,sizeof(words))==0 && (int32_t)words[3]==-62);
    struct apple80211_scan_result result={.elements_length=1024};
    CHECK(query(103,&result,sizeof(result))==0 && result.channel.channel==36 && result.rssi==-62);
    mock_state.bss.ssid_length=33;
    CHECK(query(103,&result,sizeof(result))==EINVAL);
    mock_state.bss.ssid_length=4; mock_state.bss.elements_length=1025;
    CHECK(query(103,&result,sizeof(result))==EINVAL);
    mock_state.bss.elements_length=0;
    fail_alloc=1; CHECK(query(103,&result,sizeof(result))==ENOMEM); fail_alloc=0;
    struct apple80211_scan_request scan={.version=1,.scan_type=1,.channel_count=1};
    scan.channels[0]=(struct apple80211_channel){1,36,CHANNEL_5GHZ};
    r=(struct apple80211req){.req_type=10,.req_len=sizeof(scan),.req_data=(uintptr_t)&scan};
    CHECK(set(&r,said,sizeof(said))==0 && scans==1 && last_scan.frequencies[0]==5180);
    scan.ssid_length=33; CHECK(set(&r,said,sizeof(said))==EINVAL && scans==1);
    scan.ssid_length=0; scan.channel_count=401; CHECK(set(&r,said,sizeof(said))==EINVAL && scans==1);
    scan.channel_count=1; scan.name_count=11; CHECK(set(&r,said,sizeof(said))==EINVAL && scans==1);
    scan.name_count=0; scan.channels[0].channel=0;
    CHECK(set(&r,said,sizeof(said))==EINVAL && scans==1);
    r.req_len--; CHECK(set(&r,said,sizeof(said))==EINVAL);
    r.req_len++; present=false; CHECK(set(&r,said,sizeof(said))==EBUSY); present=true;
    r.req_data=0; CHECK(set(&r,said,sizeof(said))==EFAULT);
    struct apple80211_assoc assoc={.version=1,.ssid_length=4,.key_cipher=CIPHER_PASSPHRASE,.key_length=8};
    memcpy(assoc.ssid,"test",4); memcpy(assoc.key,"fake-key",8);
    r=(struct apple80211req){.req_type=20,.req_len=sizeof(assoc),.req_data=(uintptr_t)&assoc};
    CHECK(set(&r,said,sizeof(said))==0 && joins==1 && last_join.passphrase_length==8);
    assoc.key_length=65; CHECK(set(&r,said,sizeof(said))==EINVAL && joins==1);
    hakios_apple80211_event(HAKIOS_STA_JOIN_DONE,EAUTH);
    r.req_type=21; CHECK(get(&r)==0 && r.req_val==21 && events[0]==9);
    hakios_apple80211_event(HAKIOS_STA_JOIN_DONE,0);
    CHECK(get(&r)==0 && r.req_val==1);
    hakios_apple80211_event(HAKIOS_STA_LINK,1);
    CHECK(event_count==5 && events[2]==2 && events[3]==3 && events[4]==4);
    CHECK(allocations==0);
    printf("Apple80211: %u checks PASS (production source, mocked kernel/station)\n",checks);
}
'''
SMMU_TEST = r'''
static uint32_t fsr;
static unsigned far_reads, fault_logs;
static uint32_t rd(uintptr_t p) {
    if(p==0x2000+WSMMU_CB_FSR) return fsr;
    if(p==0x2000+WSMMU_CB_FAR || p==0x2000+WSMMU_CB_FAR+4) far_reads++;
    return 0;
}
static void say(const char *fmt,...) { if(strstr(fmt," FAULT:")) fault_logs++; }
'''
SMMU_MAIN = r'''
int main(void) {
    wsmmu=0x1000; wsmmu_cb=0x2000; wsmmu_context=44;
    fsr=0x400; wsmmu_watch(); CHECK(fault_logs==0 && far_reads==0);
    fsr=0x402; wsmmu_watch(); CHECK(fault_logs==1 && far_reads==2);
    wsmmu_watch(); CHECK(fault_logs==1);
    const uint32_t bits[]={2,4,8,16,32,64,128,256,0x40000000,0x80000000};
    for(unsigned i=0;i<sizeof(bits)/sizeof(bits[0]);i++) {
        unsigned before=fault_logs; fsr=bits[i]; wsmmu_watch(); CHECK(fault_logs==before+1);
    }
    fsr=0; wsmmu_watch(); CHECK(fault_logs==11);
    printf("SMMU observer: %u checks PASS (production source, read-only MMIO mock)\n",checks);
}
'''

def main():
    bridge = (ROOT / "drivers/wifi/hakios.apple80211.c").read_text()
    bridge = re.sub(r'^#include[^\n]*$', '', bridge, flags=re.M)
    smmu = (ROOT / "devices/fajita/drivers/wifi/hakios.wcn3990.c").read_text()
    names = ['WSMMU_SGFSR', 'WSMMU_SGFSYNR0', 'WSMMU_SGFSYNR1', 'WSMMU_SGFAR',
             'WSMMU_CB_FSR', 'WSMMU_CB_FAR', 'WSMMU_CB_FSYNR0', 'WSMMU_FSR_FAULT']
    definitions = '\n'.join(re.search(r'^#define '+name+r'\s+[^\n]+', smmu, re.M)[0] for name in names)
    watcher = smmu[smmu.index('static uint32_t wsmmu_level'):smmu.index('static uint64_t *\nwsmmu_table')]
    with tempfile.TemporaryDirectory(prefix='hakios-wifi-test-') as tmp:
        temp = Path(tmp)
        (temp / 'sta.h').write_text((ROOT / 'xnu/files/bsd/sys/hakios.sta.h').read_text())
        for name, source in [('apple80211', MOCK + bridge + TEST),
                             ('smmu', MOCK + definitions + SMMU_TEST + watcher + SMMU_MAIN)]:
            path = temp / (name + '.c')
            path.write_text(source)
            exe = temp / name
            subprocess.run([os.environ.get('CC', 'clang'), '-std=gnu11', '-g', '-O1',
                            '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                            str(path), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

if __name__ == '__main__':
    main()
