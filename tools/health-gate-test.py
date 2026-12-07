#!/usr/bin/env python3
"""Actual health core unit/concurrency tests; no device or kernel execution."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
ROOT=Path(__file__).resolve().parents[1]
CLOCK='''#include <stdint.h>
uint64_t mach_absolute_time(void);
void absolutetime_to_nanoseconds(uint64_t,uint64_t *);
'''
SYSCTL='''#include <stddef.h>
struct sysctl_oid { int unused; };
struct sysctl_req { int value, error; };
#define SYSCTL_HANDLER_ARGS (struct sysctl_oid *oidp, void *arg1, int arg2, struct sysctl_req *req)
#define SYSCTL_DECL(x)
#define SYSCTL_PROC(...)
static int host_sysctl_out(struct sysctl_req *r,const void *p,size_t n) {
    if(r->error)return r->error;
    if(n!=sizeof(r->value))return 77;
    memcpy(&r->value,p,n);return 0;
}
#define SYSCTL_OUT(r,p,n) host_sysctl_out(r,p,n)
'''
TEST=r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <stdio.h>
#include <pthread.h>
#include <time.h>
static void checkpoint(unsigned i,unsigned stride) {
    if(i%stride==0){struct timespec t={0,50000};nanosleep(&t,NULL);}
}
static uint64_t clock_ns=1000000000;
uint64_t mach_absolute_time(void) {return __atomic_load_n(&clock_ns,__ATOMIC_RELAXED);}
void absolutetime_to_nanoseconds(uint64_t t,uint64_t *n){*n=t;}
#include "health.c"
static enum hakios_health_status test_ready(struct hakios_health_snapshot *s){
    return hakios_health_check(HAKIOS_HEALTH_SOURCE_BQ274XX,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,HAKIOS_HEALTH_SDM845_MASK,s);
}
static void publish_battery(uint64_t n,int soc,int temp){hakios_health_battery_publish(n,soc,temp,0);}
static unsigned cases;
static void reset(void){
    health_state=(struct hakios_health_snapshot){0};
    battery_epoch=thermal_epoch=0;health_lock=generation_fault=0;clock_ns=1000000000;
}
static void seed(void){
    uint64_t n=hakios_health_now_ns();
    publish_battery(n,80,30000);
    hakios_health_thermal_publish(n,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,
        HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,40000);
}
static void expect(enum hakios_health_status wanted){
    struct hakios_health_snapshot s;
    assert(test_ready(&s)==wanted && s.status==wanted);++cases;
}
static void *battery_writer(void *arg){
    (void)arg;
    for(unsigned i=0;i<20000;i++){
        int soc=40+(int)(i%40);
        publish_battery(hakios_health_now_ns(),soc,20000+soc*100);
        checkpoint(i,32);
    }
    return NULL;
}
static void *thermal_writer(void *arg){
    (void)arg;
    for(unsigned i=0;i<20000;i++){
        hakios_health_thermal_invalidate();
        hakios_health_thermal_publish(hakios_health_now_ns(),HAKIOS_HEALTH_SOURCE_TSENS_SDM845,
            HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,40000+(int)(i%1000));
        checkpoint(i,17);
    }
    return NULL;
}
int main(void){
    reset();expect(HAKIOS_HEALTH_BATTERY_UNAVAILABLE);
    publish_battery(clock_ns,80,30000);expect(HAKIOS_HEALTH_THERMAL_UNAVAILABLE);
    seed();expect(HAKIOS_HEALTH_READY);
    assert(hakios_health_read(NULL)==HAKIOS_HEALTH_READY);++cases;
    assert(hakios_health_check(HAKIOS_HEALTH_SOURCE_NONE,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,HAKIOS_HEALTH_SDM845_MASK,NULL)==HAKIOS_HEALTH_SOURCE_MISMATCH);++cases;
    assert(hakios_health_check(HAKIOS_HEALTH_SOURCE_BQ274XX,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,0,NULL)==HAKIOS_HEALTH_SOURCE_MISMATCH);++cases;
    hakios_health_battery_invalidate();expect(HAKIOS_HEALTH_BATTERY_UNAVAILABLE);
    seed();hakios_health_thermal_invalidate();expect(HAKIOS_HEALTH_THERMAL_UNAVAILABLE);
    seed();expect(HAKIOS_HEALTH_READY);
    for(unsigned source=0;source<HAKIOS_HEALTH_SOURCE_TSENS_SDM845;source++){
        seed();hakios_health_thermal_publish(clock_ns,source,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,40000);
        expect(HAKIOS_HEALTH_SOURCE_MISMATCH);
    }
    for(unsigned bit=0;bit<21;bit++){
        seed();hakios_health_thermal_publish(clock_ns,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,
            HAKIOS_HEALTH_SDM845_MASK & ~(UINT64_C(1)<<bit),HAKIOS_HEALTH_SDM845_MASK,40000);
        expect(HAKIOS_HEALTH_THERMAL_UNAVAILABLE);
    }
    seed();hakios_health_thermal_publish(clock_ns,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,1,1,40000);expect(HAKIOS_HEALTH_SOURCE_MISMATCH);
    seed();publish_battery(clock_ns,20,30000);expect(HAKIOS_HEALTH_LOW_BATTERY);
    publish_battery(clock_ns,21,59999);expect(HAKIOS_HEALTH_READY);
    publish_battery(clock_ns,21,60000);expect(HAKIOS_HEALTH_BATTERY_HOT);
    hakios_health_battery_publish(clock_ns,80,30000,HAKIOS_HEALTH_BATTERY_OVERTEMP);expect(HAKIOS_HEALTH_BATTERY_HOT);
    hakios_health_battery_publish(clock_ns,80,30000,2);expect(HAKIOS_HEALTH_BAD_SAMPLE);
    for(int soc=-1;soc<=101;soc+=102){publish_battery(clock_ns,soc,30000);expect(HAKIOS_HEALTH_BAD_SAMPLE);}
    for(int t=-40001;t<=85001;t+=125002){publish_battery(clock_ns,80,t);expect(HAKIOS_HEALTH_BAD_SAMPLE);}
    seed();hakios_health_thermal_publish(clock_ns,3,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,94999);expect(HAKIOS_HEALTH_READY);
    hakios_health_thermal_publish(clock_ns,3,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,95000);expect(HAKIOS_HEALTH_SOC_HOT);
    for(int t=-40001;t<=160001;t+=200002){hakios_health_thermal_publish(clock_ns,3,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,t);expect(HAKIOS_HEALTH_BAD_SAMPLE);}
    reset();seed();clock_ns+=HAKIOS_HEALTH_THERMAL_MAX_NS-1;expect(HAKIOS_HEALTH_READY);
    ++clock_ns;expect(HAKIOS_HEALTH_STALE);
    hakios_health_thermal_publish(clock_ns,3,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,40000);expect(HAKIOS_HEALTH_READY);
    clock_ns=1000000000+HAKIOS_HEALTH_BATTERY_MAX_NS;
    hakios_health_thermal_publish(clock_ns,3,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,40000);expect(HAKIOS_HEALTH_STALE);
    reset();seed();publish_battery(0,80,30000);expect(HAKIOS_HEALTH_BAD_TIME);
    seed();publish_battery(clock_ns+1,80,30000);expect(HAKIOS_HEALTH_BAD_TIME);
    seed();--clock_ns;expect(HAKIOS_HEALTH_BAD_TIME);
    reset();seed();health_lock=1;expect(HAKIOS_HEALTH_BUSY);
    publish_battery(clock_ns,0,30000);health_lock=0;expect(HAKIOS_HEALTH_CHANGED);
    hakios_health_thermal_publish(clock_ns,3,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,40000);expect(HAKIOS_HEALTH_CHANGED);
    publish_battery(clock_ns,80,30000);expect(HAKIOS_HEALTH_READY);
    health_lock=1;hakios_health_thermal_invalidate();health_lock=0;expect(HAKIOS_HEALTH_CHANGED);
    publish_battery(clock_ns,80,30000);expect(HAKIOS_HEALTH_CHANGED);
    seed();expect(HAKIOS_HEALTH_READY);
    battery_epoch=UINT64_MAX;publish_battery(clock_ns,80,30000);expect(HAKIOS_HEALTH_GENERATION_FAULT);
    seed();expect(HAKIOS_HEALTH_GENERATION_FAULT);
    reset();seed();struct sysctl_req req={0};
    assert(!health_status_sysctl(NULL,NULL,0,&req) && req.value==HAKIOS_HEALTH_READY);++cases;
    clock_ns+=HAKIOS_HEALTH_THERMAL_MAX_NS;
    assert(!health_status_sysctl(NULL,NULL,0,&req) && req.value==HAKIOS_HEALTH_STALE);++cases;
    req.error=37;assert(health_status_sysctl(NULL,NULL,0,&req)==37);++cases;
    reset();pthread_t b,t;
    assert(!pthread_create(&b,NULL,battery_writer,NULL));
    assert(!pthread_create(&t,NULL,thermal_writer,NULL));
    unsigned ready=0;
    for(unsigned i=0;i<40000;i++){
        checkpoint(i,64);
        struct hakios_health_snapshot s;
        if(test_ready(&s)==HAKIOS_HEALTH_READY){
            assert(s.battery.soc>=40 && s.battery.soc<80);
            assert(s.battery.temperature_mc==20000+s.battery.soc*100);
            assert(s.thermal.maximum_mc>=40000 && s.thermal.maximum_mc<41000);++ready;
        }
    }
    assert(!pthread_join(b,NULL));assert(!pthread_join(t,NULL));assert(ready>0);seed();expect(HAKIOS_HEALTH_READY);
    printf("Health core: %u deterministic assertions, 40000 concurrent reads (%u ready); failures deny admission\n",cases,ready);
}
'''

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--tsan',action='store_true')
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=False)
    for name,text in [('kern/clock.h',CLOCK),('sys/sysctl.h',SYSCTL),('test.c',TEST)]:
        path=args.out/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text)
    shutil.copyfile(ROOT/'drivers/core/hakios.health.c',args.out/'health.c')
    shutil.copyfile(ROOT/'xnu/files/bsd/sys/hakios.health.h',args.out/'sys/hakios.health.h')
    commands=[]
    sanitizer='thread' if args.tsan else 'address,undefined'
    argv=['clang-21','-std=gnu11','-g','-O1','-Wall','-Wextra','-Werror','-pthread',f'-fsanitize={sanitizer}',
          '-fno-sanitize-recover=all','-I',str(args.out),str(args.out/'test.c'),'-o',str(args.out/'test')]
    for label,command in [('compile',argv),('run',[str(args.out/'test')])]:
        r=subprocess.run(command,capture_output=True,timeout=60)
        (args.out/(label+'.log')).write_bytes(r.stdout+r.stderr)
        commands.append(dict(argv=command,exit=r.returncode))
        (args.out/'commands.json').write_text(json.dumps(commands,indent=2))
        if r.returncode: raise SystemExit(f'{label} failed, see {args.out}')
        print(r.stdout.decode())
    (args.out/'result.json').write_text(json.dumps(dict(exit=0,sanitizer=sanitizer,phone_operations=0,
        source_sha256=hashlib.sha256((args.out/'health.c').read_bytes()).hexdigest(),
        header_sha256=hashlib.sha256((args.out/'sys/hakios.health.h').read_bytes()).hexdigest()),indent=2))

if __name__=='__main__':main()
