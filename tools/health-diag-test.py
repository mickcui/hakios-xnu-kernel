#!/usr/bin/env python3
"""Actual passive diagnostic C under host mocks, never a phone test."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
ROOT=Path(__file__).resolve().parents[1]
HARNESS=r'''
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <sys/hakios.health.h>
#define __unused __attribute__((unused))
#define __printflike(a,b) __attribute__((format(printf,a,b)))
#define __startup_func
#define STARTUP(...)
#define NSEC_PER_SEC 1000000000u
typedef void *thread_call_t;
typedef void *thread_call_param_t;
static uint64_t now=1000000000;
static unsigned mode,ret_s=60,have_mode=1,have_ret=1,have_epoch=1,alloc_fail,allocs,schedules,checks,clock_reads;
static uint64_t epoch=1794614400;
static unsigned status=HAKIOS_HEALTH_BATTERY_UNAVAILABLE;
static char logbuf[131072];static size_t loglen;
static int PE_parse_boot_argn(const char *key,void *out,int n){
    if(!strcmp(key,"epoch")){assert(n==8);if(!have_epoch)return 0;memcpy(out,&epoch,8);return 1;}
    assert(n==4);unsigned value;
    if(!strcmp(key,"health_diag")){if(!have_mode)return 0;value=mode;}
    else {assert(!strcmp(key,"loader_return_after"));if(!have_ret)return 0;value=ret_s;}
    memcpy(out,&value,4);return 1;
}
void loader_log_putc(char c){assert(loglen+1<sizeof(logbuf));logbuf[loglen++]=c;logbuf[loglen]=0;}
uint64_t hakios_health_now_ns(void){++clock_reads;return now;}
enum hakios_health_status hakios_health_check(unsigned b,unsigned t,uint64_t mask,struct hakios_health_snapshot *out){
    assert(b==HAKIOS_HEALTH_SOURCE_BQ274XX && t==HAKIOS_HEALTH_SOURCE_TSENS_SDM845 && mask==HAKIOS_HEALTH_SDM845_MASK);
    ++checks;*out=(struct hakios_health_snapshot){.checked_ns=now,.status=status};
    if(status==HAKIOS_HEALTH_READY){
        out->battery=(struct hakios_health_battery){.source=b,.sample_valid=1,.soc=77,.temperature_mc=30000,.generation=now/5000000000+1,.started_ns=now-1000000,.completed_ns=now};
        out->thermal=(struct hakios_health_thermal){.source=t,.sample_valid=1,.maximum_mc=40000,.generation=now/2000000000+1,.started_ns=now-1000000,.completed_ns=now,.valid_mask=mask,.required_mask=mask};
    }
    return status;
}
static thread_call_t thread_call_allocate(void (*fn)(void *,void *),void *arg){assert(fn&&!arg);++allocs;return alloc_fail?NULL:(void *)1;}
static void clock_interval_to_deadline(unsigned s,unsigned scale,uint64_t *out){assert(s==1&&scale==NSEC_PER_SEC);*out=now+1000000000;}
static void thread_call_enter_delayed(thread_call_t call,uint64_t deadline){assert(call && deadline>now);++schedules;}
#include "diag.c"
int main(int argc,char **argv){
    assert(argc==2);const char *test=argv[1];mode=1;
    if(!strcmp(test,"off"))have_mode=0;
    if(!strcmp(test,"zero"))mode=0;
    if(!strcmp(test,"bad-mode"))mode=2;
    if(!strcmp(test,"no-return"))have_ret=0;
    if(!strcmp(test,"bad-return"))ret_s=61;
    if(!strcmp(test,"no-epoch"))have_epoch=0;
    if(!strcmp(test,"zero-epoch"))epoch=0;
    if(!strcmp(test,"clock-zero"))now=0;
    if(!strcmp(test,"allocation"))alloc_fail=1;
    if(!strcmp(test,"initial-ready"))status=HAKIOS_HEALTH_READY;
    health_diag_init();
    if(!strcmp(test,"off")||!strcmp(test,"zero")||!strcmp(test,"bad-mode")){
        assert(!clock_reads&&!allocs&&!checks&&!schedules&&!loglen);return 0;
    }
    if(!strcmp(test,"no-return")||!strcmp(test,"bad-return")){
        assert(!clock_reads&&!allocs&&!checks&&!schedules&&strstr(logbuf,"reason=return_argument"));return 0;
    }
    if(!strcmp(test,"no-epoch")||!strcmp(test,"zero-epoch")){assert(!clock_reads&&!allocs&&!checks&&!schedules&&strstr(logbuf,"reason=epoch_missing"));return 0;}
    if(!strcmp(test,"clock-zero")){assert(!allocs&&!checks&&!schedules&&strstr(logbuf,"reason=clock_unavailable"));return 0;}
    if(alloc_fail){assert(allocs==1&&!checks&&!schedules&&strstr(logbuf,"reason=allocation"));return 0;}
    assert(allocs==1&&checks==1&&schedules==1&&diag_samples==1);
    assert(strstr(logbuf,"health-diag: begin schema=1"));
    if(!strcmp(test,"initial-ready")){assert(diag_ready==1&&!diag_not_ready);return 0;}
    assert(diag_not_ready==1&&!diag_ready&&strstr(logbuf,"soc=-1 battery_mc=-273000"));
    if(!strcmp(test,"clock-backward"))--now;
    if(!strcmp(test,"clock-backward")||!strcmp(test,"clock-stalled")){
        diag_tick(NULL,NULL);assert(diag_done&&checks==1&&schedules==1&&strstr(logbuf,"reason=clock_error"));return 0;
    }
    if(!strcmp(test,"count-limit")){
        for(unsigned i=1;i<HEALTH_DIAG_MAX_SAMPLES+2;i++){++now;diag_tick(NULL,NULL);}
        assert(diag_done&&checks==HEALTH_DIAG_MAX_SAMPLES&&strstr(logbuf,"reason=sample_limit"));return 0;
    }
    if(!strcmp(test,"statuses")){
        for(unsigned i=0;i<=HAKIOS_HEALTH_GENERATION_FAULT;i++){
            now+=1000000000;status=i;diag_tick(NULL,NULL);
        }
        assert(diag_ready==1&&checks==14);return 0;
    }
    assert(!strcmp(test,"window"));
    for(unsigned i=1;i<=50;i++){now+=1000000000;status=i<3?HAKIOS_HEALTH_BATTERY_UNAVAILABLE:HAKIOS_HEALTH_READY;diag_tick(NULL,NULL);}
    assert(diag_done&&diag_samples==50&&diag_ready==47&&diag_not_ready==3&&diag_changes==1);
    assert(strstr(logbuf,"reason=window_complete"));
    unsigned before=schedules;diag_tick(NULL,NULL);assert(schedules==before&&checks==50);
    fputs(logbuf,stdout);
}
'''

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=False)
    source=ROOT/'devices/fajita/drivers/power/hakios.health_diag.c'
    shutil.copyfile(source,args.out/'diag.c')
    for name in ('kern/clock.h','kern/startup.h','kern/thread_call.h','libkern/libkern.h','pexpert/pexpert.h'):
        p=args.out/'include'/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('/* host interface */\n')
    p=args.out/'include/sys/hakios.health.h';p.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(ROOT/'xnu/files/bsd/sys/hakios.health.h',p)
    (args.out/'test.c').write_text(HARNESS)
    commands=[]
    def run(label,argv):
        r=subprocess.run(list(map(str,argv)),capture_output=True,timeout=30)
        (args.out/(label+'.log')).write_bytes(r.stdout+r.stderr)
        commands.append(dict(argv=list(map(str,argv)),exit=r.returncode));(args.out/'commands.json').write_text(json.dumps(commands,indent=2))
        if r.returncode:raise SystemExit(label+' failed')
    exe=args.out/'test'
    run('compile',['clang-21','-std=gnu11','-O1','-g','-Wall','-Wextra','-Werror','-fsanitize=address,undefined','-fno-sanitize-recover=all','-I',args.out/'include',args.out/'test.c','-o',exe])
    cases=('off','zero','bad-mode','no-return','bad-return','no-epoch','zero-epoch','clock-zero','allocation','initial-ready','clock-backward','clock-stalled','count-limit','statuses','window')
    for name in cases:run(name,[exe,name])
    (args.out/'result.json').write_text(json.dumps(dict(exit=0,cases=len(cases),source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),phone_operations=0),indent=2))
    print(f'health-diag: {len(cases)} actual-C cases passed, no device IO')

if __name__=='__main__':main()
