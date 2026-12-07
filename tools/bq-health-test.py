#!/usr/bin/env python3
"""Actual BQ monitor/init + decoder and health core integration, IO mocked."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
ROOT=Path(__file__).resolve().parents[1]


def function(text, marker):
    start=text.index(marker); brace=text.index('{',start); depth=0
    for end in range(brace,len(text)):
        if text[end]=='{':depth+=1
        elif text[end]=='}':
            depth-=1
            if not depth:return text[start:end+1]+'\n'
    raise ValueError(marker)

CODE=r'''
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <setjmp.h>
#include <sys/hakios.health.h>
static enum hakios_health_status test_ready(struct hakios_health_snapshot *s){
    return hakios_health_check(HAKIOS_HEALTH_SOURCE_BQ274XX,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,HAKIOS_HEALTH_SDM845_MASK,s);
}
#define __unused __attribute__((unused))
#define NSEC_PER_MSEC 1000000u
#define KERN_SUCCESS 0
#define SAMPLE_MS 5000
#define GPIO55_PA 0x03937000UL
@BATTERY_STRUCT@
typedef uintptr_t vm_offset_t;
typedef unsigned thread_t;
typedef int wait_result_t;
static struct {struct {uintptr_t v_baseAddr;}video;} PE_state;
static vm_offset_t pins;
static unsigned scenario,samples,reports,unavailable,maps,probes,starts,deallocated,returned,delays,cases;
static int battery_valid,battery_soc_percent,battery_voltage_mv,battery_temperature_c,battery_current_ma,battery_charging,battery_charger_present;
static uint64_t battery_failures,clock_ns;
static void (*worker)(void *,int);
static jmp_buf stop_host_loop;
uint64_t mach_absolute_time(void){return clock_ns;}
void absolutetime_to_nanoseconds(uint64_t t,uint64_t *out){*out=t;}
static void thermal_seed(void){hakios_health_thermal_publish(clock_ns,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,40000);}
static void say(const char *fmt,...){(void)fmt;}
static void HakiosBatteryUnavailable(void){++unavailable;}
@UNAVAILABLE@
static void loader_stop_native_media(void){}
static void hakios_var_save_on_return(void){}
static void hakios_adreno_stop(void){}
static void hakios_wifi_stop(void){}
static void hakios_adsp_stop(void){}
static void loader_return(void){++returned;}
static bool usb_probe(void){++probes;return scenario!=6;}
static vm_offset_t ml_io_map(vm_offset_t pa,size_t n){assert(pa==GPIO55_PA && n==0x2000);++maps;return scenario==7?0:1;}
static int PE_parse_boot_argn(const char *name,void *value,int n){
    assert(n==4);unsigned on=1;
    if(!strcmp(name,"battery"))on=scenario!=10;
    else {assert(!strcmp(name,"battery_bq"));on=scenario!=11;}
    memcpy(value,&on,4);return 1;
}
static int kernel_thread_start(void (*fn)(void *,int),void *arg,thread_t *t){
    (void)arg;++starts;if(scenario==8)return 1;worker=fn;*t=1;return 0;
}
static void thread_deallocate(thread_t t){assert(t==1);++deallocated;}
@DECODER@
static bool sample(struct bq_raw *r,struct hakios_battery_state *b){
    assert(test_ready(NULL)!=HAKIOS_HEALTH_READY);
    ++samples;clock_ns+=scenario==15?UINT64_C(11000000000):1000000;
    thermal_seed();
    if(scenario==2 || (scenario==1 && samples>1))return false;
    *r=(struct bq_raw){.temp=3031,.voltage=4000,.flags=0x200,.remaining=3200,.full=4000,.current=0xff9c,.soc=80,.design=4000};
    if(scenario==3)r->soc=20;
    if(scenario==4)r->temp=3331;
    if(scenario==5)r->flags|=1u<<15;
    if(scenario==13)r->temp=3631;
    if(scenario==14)r->soc=101;
    return bq_decode(r,true,b);
}
static void hakios_battery_report_gauge(const struct hakios_battery_state *b){
    ++reports;battery_valid=1;battery_soc_percent=b->percent_hundredths/100;
    struct hakios_health_snapshot s;
    enum hakios_health_status status=test_ready(&s);
    if(scenario==3)assert(status==HAKIOS_HEALTH_LOW_BATTERY);
    else if(scenario==4 || scenario==5)assert(status==HAKIOS_HEALTH_BATTERY_HOT);
    else if(scenario==15)assert(status==HAKIOS_HEALTH_STALE);
    else assert(status==HAKIOS_HEALTH_READY);
    if(scenario==5)assert(s.battery.temperature_mc==30000 && s.battery.safety_flags==HAKIOS_HEALTH_BATTERY_OVERTEMP);
}
static void delay_for_interval(unsigned ms,unsigned scale){
    assert(ms==SAMPLE_MS && scale==NSEC_PER_MSEC);++delays;
    if(scenario==0 || scenario==12 || scenario==15)longjmp(stop_host_loop,1);
    assert(delays<5);clock_ns+=UINT64_C(5000000000);
}
@FINISH@
@MONITOR@
@INIT@
int main(void){
    for(scenario=0;scenario<16;scenario++){
        samples=reports=unavailable=maps=probes=starts=deallocated=returned=delays=0;
        worker=NULL;pins=0;battery_valid=0;clock_ns=1000000000;
        PE_state.video.v_baseAddr=scenario==9?0:0x9d400000;
        thermal_seed();hakios_health_battery_publish(clock_ns,80,30000,0);
        assert(test_ready(NULL)==HAKIOS_HEALTH_READY);
        hakios_bq27441_init();
        assert(test_ready(NULL)!=HAKIOS_HEALTH_READY);
        if(scenario==8 || scenario==9 || scenario==10 || scenario==11){
            assert(!worker && !maps && !probes && !samples && !reports && !returned);
            if(scenario==8)assert(starts==1 && !deallocated);
            else assert(!starts);
            ++cases;continue;
        }
        assert(worker && starts==1 && deallocated==1 && !samples);
        if(!setjmp(stop_host_loop))worker(NULL,0);
        if(scenario==0 || scenario==12 || scenario==15)assert(samples==1 && reports==1 && !returned);
        else {
            assert(returned==1 && test_ready(NULL)!=HAKIOS_HEALTH_READY);
            if(scenario==1)assert(samples==4 && reports==1 && !battery_valid);
            if(scenario==2 || scenario==13 || scenario==14)assert(samples==3 && !reports && !battery_valid);
            if(scenario>=3 && scenario<=5)assert(samples==1 && reports==1);
            if(scenario==6 || scenario==7)assert(!samples && !reports);
        }
        ++cases;
    }
    printf("BQ health integration: %u actual-C monitor/init cases; register transactions mocked, no phone\n",cases);
}
'''


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',type=Path,required=True)
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=False)
    source=(ROOT/'devices/fajita/drivers/power/hakios.bq27441.c').read_text()
    battery=(ROOT/'drivers/power/hakios.battery.c').read_text()
    header=(ROOT/'xnu/files/bsd/sys/hakios.input.h').read_text()
    struct=re.search(r'struct hakios_battery_state \{.*?\n\};',header,re.S).group()
    decoder=source[source.index('struct bq_raw {'):source.index('/* END BQ decoder */')]
    code=CODE.replace('@BATTERY_STRUCT@',struct).replace('@DECODER@',decoder)
    for marker,text in [('@UNAVAILABLE@',function(battery,'void\nhakios_battery_gauge_unavailable(void)')),
                        ('@FINISH@',function(source,'static void finish(')),
                        ('@MONITOR@',function(source,'static void monitor(')),
                        ('@INIT@',function(source,'void hakios_bq27441_init(void) {'))]:
        code=code.replace(marker,text)
    (args.out/'test.c').write_text(code)
    for name,text in [('kern/clock.h','#include <stdint.h>\nuint64_t mach_absolute_time(void);\nvoid absolutetime_to_nanoseconds(uint64_t,uint64_t *);\n'),('sys/sysctl.h','')]:
        path=args.out/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text)
    shutil.copyfile(ROOT/'xnu/files/bsd/sys/hakios.health.h',args.out/'sys/hakios.health.h')
    shutil.copyfile(ROOT/'drivers/core/hakios.health.c',args.out/'health.c')
    for name,text in [('bq-source.c',source),('battery-source.c',battery)]: (args.out/name).write_text(text)
    commands=[]
    compiler=['clang-21','-std=gnu11','-g','-O1','-Wall','-Wextra','-Werror','-fsanitize=address,undefined','-fno-sanitize-recover=all',
              '-DHAKIOS_HEALTH_HOST_TEST','-I',str(args.out),str(args.out/'test.c'),str(args.out/'health.c'),'-o',str(args.out/'test')]
    for label,argv in [('compile',compiler),('run',[str(args.out/'test')])]:
        r=subprocess.run(argv,capture_output=True,timeout=60)
        (args.out/(label+'.log')).write_bytes(r.stdout+r.stderr)
        commands.append(dict(argv=argv,exit=r.returncode));(args.out/'commands.json').write_text(json.dumps(commands,indent=2))
        if r.returncode: raise SystemExit(f'{label} failed: {args.out}')
        print(r.stdout.decode())
    (args.out/'result.json').write_text(json.dumps(dict(exit=0,cases=16,phone_operations=0,
        source_sha256=hashlib.sha256(source.encode()).hexdigest(),core_sha256=hashlib.sha256((args.out/'health.c').read_bytes()).hexdigest()),indent=2))

if __name__=='__main__':main()
