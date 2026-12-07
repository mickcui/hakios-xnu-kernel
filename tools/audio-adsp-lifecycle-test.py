#!/usr/bin/env python3
"""Isolated Linux/WSL host tests for the actual device-local ADSP C sources.
No phone, kernel build, SMC, MMIO or firmware execution. Optional --firmware
only parses/stages the local MBN into guarded host RAM with a MOCK secure world.
A successful test is NOT evidence of PAS authentication or physical playback.
"""
import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AUDIO = ROOT / 'devices/fajita/drivers/audio'

HARNESS = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/hakios.adsp_image.h>
#include "hakios.adsp_lifecycle.h"
static unsigned tests;
#define T(x) do { ++tests; if (!(x)) { fprintf(stderr,"line %d: %s\n",__LINE__,#x); abort(); } } while (0)
static uint8_t fw[1024];
static void p32(uint8_t *p, uint32_t x) { for(unsigned i=0;i<4;i++) p[i]=(uint8_t)(x>>(8*i)); }
static void ph(unsigned i,unsigned f,uint32_t x) { p32(fw+52+i*32+f,x); }
static void fixture(void) {
    memset(fw,0,sizeof(fw)); memcpy(fw,"\177ELF\1\1\1",7);
    fw[16]=2; fw[18]=164; fw[20]=1; p32(fw+28,52);
    fw[40]=52; fw[42]=32; fw[44]=4; ph(0,16,180);
    ph(1,4,256); ph(1,12,0xdead0000); ph(1,16,32); ph(1,24,0x02000000);
    ph(2,0,1); ph(2,4,512); ph(2,12,HAKIOS_ADSP_BASE); ph(2,16,16); ph(2,20,33);
    ph(3,0,1); ph(3,4,768); ph(3,12,HAKIOS_ADSP_BASE+HAKIOS_ADSP_SIZE-4096);
    ph(3,16,8); ph(3,20,4096);
    memset(fw+256,0xa1,32); memset(fw+512,0xb2,16); memset(fw+768,0xc3,8);
}
enum fault { NONE, CLAIM, MEM_ALLOC, CREATE, KICK, QMP_ON, XO_ON, SYNC1, SYNC2,
    INIT_TRANSPORT, INIT_SECURE, MEM_TRANSPORT, AUTH_TRANSPORT, AUTH_SECURE,
    SHUT_TRANSPORT, SHUT_SECURE, QMP_OFF, XO_OFF, STOP_WRITE, STOP_CLEAR,
    READ_ERROR, WRITE_VERSION, WRITE_FLAGS, WATCH_READ, META_UNALIGNED, META_OVERLAP, MEM_RELEASE, LEASE_RELEASE };
struct mock {
    enum fault fault;
    unsigned calls, now, syncs, qmp_on, qmp_off, xo_on, xo_off, releases, frees;
    unsigned init, mem, auth, shutdown, kicks, stopwrites;
    bool lease, acquired, outgoing, boot, booted, stop, stale_in, stale_out, no_ack;
    bool stale_ack, fatal_ack, fatal_ready, no_handover, restart, malformed, no_slave;
    unsigned ready_at, fatal_at, watchdog_at;
    uint8_t out[FA_SMP_SIZE];
    uint8_t *dsp, *meta;
    void *dsp_map, *meta_map;
    const uint8_t *image;
    size_t image_size;
    char order[128]; unsigned order_n;
};
static void mark(struct mock *m,char c) { assert(m->order_n<127); m->order[m->order_n++]=c; }
static int claim(void *p) { struct mock*m=p; ++m->calls; mark(m,'C'); if(m->fault==CLAIM)return FA_COLD; m->lease=true; return 0; }
static int release(void*p) { struct mock*m=p; assert(m->lease); if(m->fault==LEASE_RELEASE)return FA_IO; m->lease=false; ++m->releases; mark(m,'R'); return 0; }
static int rd(void*p,uint32_t pid,uint32_t item,void*b,size_t cap,size_t*n) {
    struct mock*m=p; assert(pid==2); ++m->calls;
    if(item==FA_CRASH) { const char msg[]="injected crash\n"; *n=sizeof(msg); memcpy(b,msg,cap<sizeof(msg)?cap:sizeof(msg)); return 0; }
    if(m->fault==READ_ERROR) return FA_IO;
    *n=FA_SMP_SIZE;
    if(item==FA_SMP_OUT) { if(!m->outgoing&&!m->stale_out)return FA_ABSENT; memcpy(b,m->out,cap<*n?cap:*n); return 0; }
    assert(item==FA_SMP_IN);
    if(!m->booted&&!m->stale_in) return FA_ABSENT;
    assert(cap>=FA_SMP_SIZE); memset(b,0,FA_SMP_SIZE); uint8_t*v=b;
    p32(v,0x504d5324); p32(v+4,0x101); p32(v+8,2); p32(v+12,16|(1<<16));
    memcpy(v+20,"slave-kernel",13);
    uint32_t state=0;
    if(m->now>=m->ready_at) state=FA_READY | (m->no_handover?0:FA_HANDOVER);
    if(m->fatal_ready && (state&FA_READY))state|=FA_FATAL;
    if(m->now>=m->fatal_at)state|=FA_FATAL;
    if(m->stale_ack)state|=FA_STOP_ACK;
    if(m->stop&&!m->no_ack)state|=FA_STOP_ACK;
    if(m->stop&&m->fatal_ack)state|=FA_FATAL;
    if(m->restart&&m->now>=m->ready_at+2)p32(v+16,1);
    if(m->malformed)p32(v+8,1);
    if(m->no_slave)memset(v+20,0,16);
    p32(v+36,state); return 0;
}
static int create(void*p,uint32_t pid,uint32_t item,const void*b,size_t n) {
    struct mock*m=p; assert(pid==2&&item==429&&n==340&&m->lease); ++m->calls;
    mark(m,'S'); if(m->fault==CREATE)return FA_IO;
    assert(!m->outgoing); memcpy(m->out,b,n); m->outgoing=true;
    assert(hakios_adsp_le32(m->out+8)==(2u<<16));
    assert(!strcmp((char*)m->out+20,"master-kernel")); return 0;
}
static int wr(void*p,uint32_t pid,uint32_t item,uint32_t off,uint32_t value) {
    struct mock*m=p; assert(pid==2&&item==429&&m->lease); ++m->calls;
    if(!m->outgoing)return FA_ABSENT;
    assert(off==4||off==16||off==36);
    if((off==4&&m->fault==WRITE_VERSION)||(off==16&&m->fault==WRITE_FLAGS))return FA_IO;
    if(off==36) {
        if(value) { ++m->stopwrites; if(m->fault==STOP_WRITE)return FA_IO; m->stop=true; mark(m,'T'); }
        else { if(m->fault==STOP_CLEAR)return FA_IO; m->stop=false; mark(m,'t'); }
    }
    p32(m->out+off,value); return 0;
}
static int kick(void*p,uint32_t mask) { struct mock*m=p; ++m->kicks; assert(mask==FA_APCS_SMP); return m->fault==KICK?FA_IO:0; }
static int memory(void*p,struct fa_memory*b) {
    struct mock*m=p; ++m->calls; mark(m,'B'); if(m->fault==MEM_ALLOC)return FA_IO;
    m->acquired=true; b->dsp=m->dsp; b->metadata=m->meta; b->metadata_pa=0x90000000;
    if(m->fault==META_UNALIGNED)b->metadata_pa++;
    if(m->fault==META_OVERLAP)b->metadata_pa=HAKIOS_ADSP_BASE;
    return 0;
}
static int memfree(void*p,struct fa_memory*b) { struct mock*m=p; assert(b->dsp==m->dsp&&m->acquired); if(m->fault==MEM_RELEASE)return FA_IO; m->acquired=false; ++m->frees; mark(m,'F'); return 0; }
static int syncmem(void*p,const struct fa_memory*b) { struct mock*m=p; assert(b->metadata==m->meta); ++m->syncs; mark(m,'D'); return (m->syncs==1&&m->fault==SYNC1)||(m->syncs==2&&m->fault==SYNC2)?FA_IO:0; }
static int qmp(void*p,bool on) {
    struct mock*m=p; assert(m->lease); mark(m,on?'Q':'q');
    if(on)++m->qmp_on;else ++m->qmp_off;
    return (on&&m->fault==QMP_ON)||(!on&&m->fault==QMP_OFF)?FA_IO:0;
}
static int xo(void*p,bool on) {
    struct mock*m=p; assert(m->lease); mark(m,on?'X':'x');
    if(on)++m->xo_on;else ++m->xo_off;
    return (on&&m->fault==XO_ON)||(!on&&m->fault==XO_OFF)?FA_IO:0;
}
static struct fa_pas_result pas(void*p,enum fa_pas_command cmd,uint32_t id,uint64_t addr,uint32_t size) {
    struct mock*m=p; assert(id==1&&m->lease); struct fa_pas_result r={0};
    if(cmd==FA_INIT) {
        mark(m,'I'); ++m->init; assert(addr==0x90000000&&m->syncs==1);
        struct hakios_adsp_image im; assert(!hakios_adsp_image_parse(m->image,m->image_size,&im));
        assert(size==im.header_bytes+im.hash_bytes);
        assert(!memcmp(m->meta,m->image,im.header_bytes));
        assert(!memcmp(m->meta+im.header_bytes,m->image+im.hash_offset,im.hash_bytes));
        for(unsigned i=size;i<FA_META_SIZE;i++)assert(!m->meta[i]);
        if(m->fault==INIT_TRANSPORT)r.transport=-12;
        if(m->fault==INIT_SECURE)r.secure=5;
    } else if(cmd==FA_MEM) {
        mark(m,'M'); ++m->mem; assert(addr==HAKIOS_ADSP_BASE&&size<=HAKIOS_ADSP_SIZE);
        if(m->fault==MEM_TRANSPORT)r.transport=-13;
    } else if(cmd==FA_AUTH) {
        mark(m,'A'); ++m->auth; assert(!addr&&!size&&m->syncs==2); m->boot=m->booted=true;
        if(m->fault==AUTH_TRANSPORT)r.transport=-14;
        if(m->fault==AUTH_SECURE)r.secure=6;
    } else {
        assert(cmd==FA_SHUTDOWN&&!addr&&!size); mark(m,'H'); ++m->shutdown;
        if(m->fault==SHUT_TRANSPORT)r.transport=-15;
        if(m->fault==SHUT_SECURE)r.secure=7;
        if(!r.transport&&!r.secure)m->boot=false;
    }
    return r;
}
static int watchdog(void*p) { struct mock*m=p; if(m->fault==WATCH_READ)return FA_IO; return m->boot&&m->now>=m->watchdog_at; }
static void waitms(void*p,uint32_t ms) { struct mock*m=p; assert(ms==1); m->now+=ms; assert(m->now<=11000); }
static struct fa_ops ops(struct mock*m) {
    return (struct fa_ops){.ctx=m,.claim_cold=claim,.release_claim=release,.smem_read=rd,
        .smem_create=create,.smem_write32=wr,.kick=kick,.memory_acquire=memory,.memory_release=memfree,
        .memory_sync=syncmem,.qmp_load=qmp,.xo_vote=xo,.pas=pas,.watchdog=watchdog,.wait_ms=waitms};
}
static void setup(struct mock*m) {
    memset(m,0,sizeof(*m)); fixture(); m->image=fw; m->image_size=sizeof(fw);
    m->ready_at=2; m->fatal_at=m->watchdog_at=UINT32_MAX;
    m->dsp_map=mmap(NULL,HAKIOS_ADSP_SIZE+8192,PROT_NONE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    assert(m->dsp_map!=MAP_FAILED); m->dsp=(uint8_t*)m->dsp_map+4096;
    assert(!mprotect(m->dsp,HAKIOS_ADSP_SIZE,PROT_READ|PROT_WRITE)); memset(m->dsp,0xcc,HAKIOS_ADSP_SIZE);
    m->meta_map=mmap(NULL,FA_META_SIZE+8192,PROT_NONE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    assert(m->meta_map!=MAP_FAILED);m->meta=(uint8_t*)m->meta_map+4096;
    assert(!mprotect(m->meta,FA_META_SIZE,PROT_READ|PROT_WRITE)); memset(m->meta,0xdd,FA_META_SIZE);
}
static void destroy(struct mock*m) {
    assert(!munmap(m->dsp_map,HAKIOS_ADSP_SIZE+8192)); assert(!munmap(m->meta_map,FA_META_SIZE+8192));
}
static int run(struct mock*m,struct fa_session*s,unsigned stage) {
    struct fa_ops o=ops(m); return fa_adsp_run(s,&o,m->image,m->image_size,stage,8);
}
static void lifecycle_tests(void) {
    struct mock m; struct fa_session s;
    for(unsigned stage=1;stage<=2;stage++)for(unsigned reloc=0;reloc<2;reloc++) {
        setup(&m);s=(struct fa_session){0};if(reloc)ph(2,24,0x08000000);
        T(!run(&m,&s,stage)); T(s.report.events&FA_E_CLEAN); T(s.report.phase==FA_DONE);
        T(m.mem==reloc);T(m.auth==(stage==2));T(m.shutdown==1);T(!m.lease&&!m.acquired);
        T((s.report.events&(FA_E_MEM|FA_E_MEM_FIXED))==(reloc?FA_E_MEM:FA_E_MEM_FIXED));
        T(m.dsp[0]==0xb2&&m.dsp[15]==0xb2&&m.dsp[16]==0&&m.dsp[32]==0&&m.dsp[33]==0xcc);
        T(m.dsp[HAKIOS_ADSP_SIZE-4096]==0xc3&&m.dsp[HAKIOS_ADSP_SIZE-1]==0);
        T(m.dsp[4096]==0xcc);T(m.meta[180]==0xa1);T(m.xo_off==1&&m.qmp_off==1);
        if(stage==2) { T(s.report.events&FA_E_READY);T(s.report.events&FA_E_STOP_ACK);T(strchr(m.order,'x')<strchr(m.order,'T')); }
        unsigned calls=m.calls;T(run(&m,&s,stage)==FA_BUSY);T(m.calls==calls);destroy(&m);
    }
    for(unsigned f=CLAIM;f<=LEASE_RELEASE;f++) {
        setup(&m);s=(struct fa_session){0};m.fault=(enum fault)f;ph(2,24,0x08000000);
        T(run(&m,&s,2)!=0);T(!(s.report.events&FA_E_CLEAN));
        if(f==SHUT_TRANSPORT||f==SHUT_SECURE) {
            T(s.report.phase==FA_QUARANTINED);T(m.lease&&m.acquired&&!m.frees);
            T(!m.qmp_off);T(s.report.shutdown_error); /* no QMP off on unknown PAS shutdown */
        }
        if(f==QMP_OFF||f==XO_OFF||f==STOP_CLEAR||f==CREATE||f==KICK)T(s.report.phase==FA_QUARANTINED);
        if(f==INIT_TRANSPORT||f==INIT_SECURE||f==MEM_TRANSPORT)T(m.shutdown==1&&!m.auth);
        if(f==QMP_ON||f==XO_ON)T(m.qmp_off==1&&!m.init);
        if(f==STOP_WRITE)T(m.shutdown==1&&!(s.report.events&FA_E_STOP_ACK));
        if(f==MEM_RELEASE||f==LEASE_RELEASE)T(s.report.phase==FA_QUARANTINED&&m.lease);
        if(f==MEM_RELEASE)T(m.acquired&&!m.frees&&s.report.memory_error);
        if(f==LEASE_RELEASE)T(s.report.lease_error&&!(s.report.events&FA_E_LEASE_RELEASE));
        destroy(&m);
    }
    for(unsigned scenario=0;scenario<14;scenario++) {
        setup(&m);s=(struct fa_session){0};
        switch(scenario) {
        case 0:m.stale_in=true;break;case 1:m.stale_out=true;break;
        case 2:m.ready_at=6000;break;case 3:m.fatal_ready=true;break;
        case 4:m.fatal_at=5;break;case 5:m.no_ack=true;break;
        case 6:m.stale_ack=true;break;case 7:m.fatal_ack=true;break;
        case 8:m.restart=true;break;case 9:m.malformed=true;break;
        case 10:m.no_slave=true;break;case 11:m.watchdog_at=5;break;
        case 12:fw[0]=0;break;case 13:ph(3,20,4097);break;
        }
        T(run(&m,&s,2)!=0);T(!(s.report.events&FA_E_CLEAN));
        if(scenario<2)T(!m.qmp_on&&!m.init&&!m.outgoing&&!m.acquired&&m.dsp[0]==0xcc);
        if(scenario==3)T(!(s.report.events&FA_E_READY));
        if(scenario==4||scenario==8||scenario==11)T((s.report.events&(FA_E_READY|FA_E_FATAL))==(FA_E_READY|FA_E_FATAL));
        if(scenario==5)T(!(s.report.events&FA_E_STOP_ACK)&&m.shutdown==1&&m.qmp_off==1);
        if(scenario==6)T(!m.stopwrites&&!(s.report.events&FA_E_STOP_ACK));
        if(scenario==7)T(s.report.events&FA_E_FATAL);
        if(scenario>=12)T(!m.calls&&!s.used);
        destroy(&m);
    }
    setup(&m);s=(struct fa_session){0};m.no_handover=true;T(!run(&m,&s,2));
    T(!(s.report.events&FA_E_HANDOVER));T(strchr(m.order,'H')<strchr(m.order,'x'));destroy(&m);
    /* filesz0 permits an arbitrary file offset; must not even form fw+offset. */
    setup(&m);s=(struct fa_session){0};ph(3,16,0);ph(3,4,UINT32_MAX);ph(3,20,4095);
    T(!run(&m,&s,1));T(m.dsp[HAKIOS_ADSP_SIZE-2]==0&&m.dsp[HAKIOS_ADSP_SIZE-1]==0xcc);destroy(&m);
    setup(&m);s=(struct fa_session){0};struct fa_ops o=ops(&m);o.xo_vote=NULL;
    T(fa_adsp_run(&s,&o,fw,sizeof(fw),2,8)==FA_INVALID);T(!m.calls);
    o=ops(&m);T(fa_adsp_run(&s,&o,fw,sizeof(fw),0,8)==FA_INVALID);
    T(fa_adsp_run(&s,&o,fw,sizeof(fw),2,0)==FA_INVALID);
    T(fa_adsp_run(&s,&o,fw,sizeof(fw),2,3001)==FA_INVALID);T(!m.calls);destroy(&m);
}
struct qmock { uint32_t reg[FA_QMP_SIZE/4]; unsigned writes, kicks, ticks; bool handshake, consume; };
static uint32_t qr(void*p,uint32_t off) { assert(!(off&3)&&off<FA_QMP_SIZE);return ((struct qmock*)p)->reg[off/4]; }
static void qw(void*p,uint32_t off,uint32_t v) { struct qmock*q=p;assert(!(off&3)&&off<FA_QMP_SIZE);q->writes++;q->reg[off/4]=v; }
static int qk(void*p,uint32_t mask) {
    struct qmock*q=p;assert(mask==FA_APCS_QMP);q->kicks++;
    if(q->handshake) { q->reg[0x28/4]=0xffff;q->reg[0x14/4]=0xffff;q->reg[0x30/4]=0xffff; }
    if(q->consume&&q->reg[0x38/4]<FA_QMP_SIZE)q->reg[q->reg[0x38/4]/4]=0;
    return 0;
}
static void qt(void*p,uint32_t ms) { struct qmock*q=p;assert(ms==1);q->ticks++;assert(q->ticks<=4000); }
static void qsetup(struct qmock*q) { memset(q,0,sizeof(*q));q->reg[0]=0x4d41494c;q->reg[1]=1;q->reg[0x0c/4]=0xffff;q->reg[0x34/4]=68;q->reg[0x38/4]=0x100;q->handshake=q->consume=true; }
static void qmp_tests(void) {
    struct qmock q;struct fa_qmp_io io={&q,qr,qw,qk,qt};
    qsetup(&q);T(!fa_qmp_load(&io,true));T(!strcmp((char*)&q.reg[0x104/4],"{class: image, res: load_state, name: adsp, val: on}"));
    T(!fa_qmp_load(&io,false));T(!strcmp((char*)&q.reg[0x104/4],"{class: image, res: load_state, name: adsp, val: off}"));
    const uint32_t bad[][2]={{0xfffffffcu,0x100},{0x100,0xffffffffu},{0x3c,67},{0x3b,68},{0x3fd,68},{0x400,68},{0x3c,0}};
    for(unsigned i=0;i<sizeof(bad)/sizeof(bad[0]);i++) { qsetup(&q);q.reg[0x38/4]=bad[i][0];q.reg[0x34/4]=bad[i][1];T(fa_qmp_load(&io,true)==FA_PROTOCOL);T(!q.writes&&!q.kicks); }
    qsetup(&q);q.reg[0]=0;T(fa_qmp_load(&io,true)==FA_PROTOCOL);T(!q.writes);
    qsetup(&q);q.reg[0x100/4]=64;T(fa_qmp_load(&io,true)==FA_BUSY);T(!q.writes);
    qsetup(&q);q.consume=false;T(fa_qmp_load(&io,true)==FA_TIMEOUT);T(q.reg[0x100/4]==64);
    unsigned n=q.writes;T(fa_qmp_load(&io,false)==FA_BUSY);T(q.writes==n);
    qsetup(&q);q.handshake=false;T(fa_qmp_load(&io,true)==FA_TIMEOUT);T(q.ticks==1000);
    /* Exact last byte permitted, never writes outside descriptor's box. */
    qsetup(&q);q.reg[0x38/4]=FA_QMP_SIZE-68;T(!fa_qmp_load(&io,true));
}
static void local_firmware(const char *path) {
    FILE*f=fopen(path,"rb");assert(f);assert(!fseek(f,0,SEEK_END));long size=ftell(f);assert(size>0&&size<=HAKIOS_ADSP_SIZE);rewind(f);
    uint8_t*b=malloc((size_t)size);assert(b);assert(fread(b,1,(size_t)size,f)==(size_t)size);fclose(f);
    struct mock m;setup(&m);m.image=b;m.image_size=(size_t)size;struct fa_session s={0};
    T(!run(&m,&s,1));T(m.init==1&&!m.auth&&m.shutdown==1);
    struct hakios_adsp_image im;T(!hakios_adsp_image_parse(b,(size_t)size,&im));
    for(unsigned i=0;i<im.segments;i++) { const struct hakios_adsp_segment*p=&im.segment[i];unsigned off=p->address-HAKIOS_ADSP_BASE;
        T(!memcmp(m.dsp+off,b+p->offset,p->filesz));
        for(unsigned j=p->filesz;j<p->memsz;j++)assert(!m.dsp[off+j]);
    }
    printf("Local MBN staged only in host RAM: %u segments, metadata %u+%u, span %#x; MOCK PAS, NO authentication\n",im.segments,im.header_bytes,im.hash_bytes,im.image_bytes);
    destroy(&m);free(b);
}
int main(int argc,char**argv) { lifecycle_tests();qmp_tests();if(argc>1)local_firmware(argv[1]);printf("ADSP lifecycle/QMP: %u assertions passed (plus callback/order/guard assertions)\n",tests); }
'''

BACKEND_TEST = r'''
/* The default binding is absent in THIS entry-only harness. The separate
 * audio-adsp-provider-test executes the actual native binding end-to-end. */
const struct fa_ops *hakios_adsp_sdm845_provider(void) { return NULL; }
static uint32_t fake_resources;
static unsigned cancel_calls, interleave_at, interleave_seen;
static int interleave_result;
static void admission_interleave(unsigned point) {
    if (point != interleave_at) return;
    interleave_at=0; ++interleave_seen;
    /* point1: early stop check passed, admission CAS not yet attempted.
     * point2: admission CAS won, kernel_thread_start has not created worker.
     * Synchronous reentry forces stop's full bounded wait at that exact point. */
    interleave_result=hakios_audio_adsp_stop();
}
uint32_t hakios_adsp_sdm845_resources(void) { return fake_resources; }
const char *hakios_adsp_sdm845_refusal(uint64_t *detail) { *detail=0; return NULL; }
void hakios_adsp_sdm845_cancel(void) { ++cancel_calls; }
static int unreachable_claim(void *p) { (void)p; abort(); }
static int unreachable_release(void *p) { (void)p; abort(); }
static int unreachable_read(void*p,uint32_t pid,uint32_t item,void*b,size_t cap,size_t*n) { (void)p;(void)pid;(void)item;(void)b;(void)cap;(void)n;abort(); }
static int unreachable_create(void*p,uint32_t pid,uint32_t item,const void*b,size_t n) { (void)p;(void)pid;(void)item;(void)b;(void)n;abort(); }
static int unreachable_write(void*p,uint32_t pid,uint32_t item,uint32_t off,uint32_t v) { (void)p;(void)pid;(void)item;(void)off;(void)v;abort(); }
static int unreachable_kick(void*p,uint32_t mask) { (void)p;(void)mask;abort(); }
static int unreachable_memory(void*p,struct fa_memory*m) { (void)p;(void)m;abort(); }
static int unreachable_free(void*p,struct fa_memory*m) { (void)p;(void)m;abort(); }
static int unreachable_sync(void*p,const struct fa_memory*m) { (void)p;(void)m;abort(); }
static int unreachable_vote(void*p,bool on) { (void)p;(void)on;abort(); }
static struct fa_pas_result unreachable_pas(void*p,enum fa_pas_command cmd,uint32_t id,uint64_t addr,uint32_t n) { (void)p;(void)cmd;(void)id;(void)addr;(void)n;abort(); }
static void unreachable_wait(void*p,uint32_t n) { (void)p;(void)n;abort(); }
/* Only install validation and lazy entry are exercised with these pointers;
 * hardware callback behaviour is exercised by the separate full core harness. */
static void binding_tests(void) {
    reset(); begin("absent lifecycle argument"); hakios_audio_adsp_init(); CHECK(!starts&&!lookups&&!maps&&!loglen);
    reset(); begin("zero lifecycle argument");arg("audio_adsp",0);hakios_audio_adsp_init();CHECK(!starts&&!loglen);
    reset();begin("preflight alone never activates");arg("audio_probe",2);hakios_audio_adsp_init();CHECK(!starts&&!lookups&&!maps&&!loglen);
    reset();begin("missing shared provider");arg("audio_adsp",2);hakios_audio_adsp_init();CHECK(!starts&&!lookups&&!maps&&strstr(logbuf,"NOT installed"));
    reset();begin("invalid stage");arg("audio_adsp",3);hakios_audio_adsp_init();CHECK(!starts&&strstr(logbuf,"must be 1"));
    reset();begin("cannot mix readonly and activation");arg("audio_adsp",2);arg("audio_probe",1);hakios_audio_adsp_init();CHECK(!starts&&strstr(logbuf,"do not combine"));
    reset();begin("wrong CPU");arg("audio_adsp",2);midr=0x410fd410;hakios_audio_adsp_init();CHECK(!starts&&strstr(logbuf,"identity mismatch"));
    reset();begin("wrong framebuffer");arg("audio_adsp",2);PE_state.video.v_baseAddr=0xe1000000;hakios_audio_adsp_init();CHECK(!starts&&strstr(logbuf,"identity mismatch"));
    reset();begin("bad delay");arg("audio_adsp",2);arg("audio_after",121);hakios_audio_adsp_init();CHECK(!starts&&strstr(logbuf,"0..120"));
    begin("invalid provider refused");struct fa_ops o={.claim_cold=unreachable_claim};CHECK(hakios_audio_adsp_install(&o)==FA_INVALID);CHECK(hakios_audio_adsp_install(NULL)==FA_INVALID);
    reset();begin("read RAM primary");size_t n=0;uint8_t*b=adsp_read_firmware(&n);CHECK(b&&n==file_size&&lookups==1&&vputs==1);kfree_data(b,n);
    reset();begin("lookup-only fallback");ram_missing=true;b=adsp_read_firmware(&n);CHECK(b&&lookups==2);kfree_data(b,n);
    reset();begin("read failure no fallback");read_error=1;b=adsp_read_firmware(&n);CHECK(!b&&lookups==1&&frees==1);
    reset();begin("partial read no fallback");residual=1;b=adsp_read_firmware(&n);CHECK(!b&&lookups==1&&frees==1);
    reset();begin("invalid size no fallback");file_size=HAKIOS_ADSP_SIZE+1;b=adsp_read_firmware(&n);CHECK(!b&&lookups==1&&!allocs);
    reset();begin("nonregular no fallback");not_regular=true;b=adsp_read_firmware(&n);CHECK(!b&&lookups==1&&!allocs);
    reset();begin("both paths absent");ram_missing=system_missing=true;b=adsp_read_firmware(&n);CHECK(!b&&lookups==2&&!allocs);
    reset();begin("no RAM root");rootvnode=NULL;b=adsp_read_firmware(&n);CHECK(!b&&!lookups);
    o=(struct fa_ops){.claim_cold=unreachable_claim,.release_claim=unreachable_release,
        .smem_read=unreachable_read,.smem_create=unreachable_create,.smem_write32=unreachable_write,
        .kick=unreachable_kick,.memory_acquire=unreachable_memory,.memory_release=unreachable_free,
        .memory_sync=unreachable_sync,.qmp_load=unreachable_vote,.xo_vote=unreachable_vote,
        .pas=unreachable_pas,.watchdog=unreachable_claim,.wait_ms=unreachable_wait};
    reset();begin("binding alone has no effects");CHECK(!hakios_audio_adsp_install(&o));CHECK(!starts&&!maps&&!lookups&&!loglen);
    begin("provider replacement refused");CHECK(hakios_audio_adsp_install(&o)==FA_BUSY);
    reset();begin("bound provider still opt-in");hakios_audio_adsp_init();CHECK(!starts&&!maps&&!lookups);
    reset();begin("stage1 schedules owning worker only");execute_thread=false;arg("audio_adsp",1);arg("audio_after",0);hakios_audio_adsp_init();CHECK(starts==1&&deallocs==1&&stage==1&&after==0&&!maps&&!lookups);
    begin("second request refused");hakios_audio_adsp_init();CHECK(starts==1&&strstr(logbuf,"already requested"));
    reset();admission=0;begin("stage2 default delay");execute_thread=false;arg("audio_adsp",2);hakios_audio_adsp_init();CHECK(starts==1&&stage==2&&after==20);
    reset();admission=0;begin("worker failure performs no hardware");arg("audio_adsp",2);fail_thread=true;hakios_audio_adsp_init();CHECK(starts==1&&!deallocs&&!lookups&&!maps&&strstr(logbuf,"creation failed"));
    reset();admission=0;begin("worker missing RAM file aborts before claim");arg("audio_adsp",2);rootvnode=NULL;hakios_audio_adsp_init();CHECK(starts==1&&terminations==1&&deallocs==1&&!lookups&&!maps&&strstr(logbuf,"RAM adsp.mbn read failed"));
    reset();begin("normal stop accepts retained kernel AO only");fake_resources=1;admission=ADSP_DONE;CHECK(!hakios_audio_adsp_stop()&&cancel_calls==1&&!maps&&!lookups);
    begin("stop prohibits future activation");arg("audio_adsp",2);hakios_audio_adsp_init();CHECK(!starts&&strstr(logbuf,"stop already requested"));
    reset();begin("cancelled delayed worker cannot claim later");admission=ADSP_ADMITTED|ADSP_STOP;after=120;adsp_thread(NULL,0);CHECK(!entry_pending()&&terminations==1&&!lookups&&!maps&&delayed==UINT32_MAX);
    reset();begin("panic only flags pending worker");admission=ADSP_ADMITTED;fake_resources=1;CHECK(hakios_audio_adsp_panic()==0x80000001u&&!maps&&!lookups&&delayed==UINT32_MAX);
    begin("normal stop never self-waits");owner_thread=current_thread();CHECK(hakios_audio_adsp_stop()==FA_BUSY);
    begin("normal stop bounds stuck worker");owner_thread=2;CHECK(hakios_audio_adsp_stop()==FA_TIMEOUT);
    admission=ADSP_DONE|ADSP_STOP;
    for(unsigned bit=1;bit<=5;bit++){begin("uncertain resources prohibit safe return");fake_resources=1u<<bit;CHECK(hakios_audio_adsp_stop()==FA_UNCLEAN);}
    reset();begin("stop wins after early check before admission CAS");admission=0;owner_thread=0;fake_resources=0;arg("audio_adsp",2);interleave_at=1;interleave_seen=0;hakios_audio_adsp_init();CHECK(interleave_seen==1&&interleave_result==0&&admission==ADSP_STOP&&!starts&&!lookups&&!maps);
    reset();begin("admission wins stop before worker creation cannot return success");admission=0;owner_thread=0;arg("audio_adsp",2);interleave_at=2;interleave_seen=0;hakios_audio_adsp_init();CHECK(interleave_seen==1&&interleave_result==FA_TIMEOUT&&starts==1&&terminations==1&&admission==(ADSP_DONE|ADSP_STOP)&&!lookups&&!maps);CHECK(!hakios_audio_adsp_stop());
    reset();begin("admitted creation failure publishes terminal stop state");admission=0;owner_thread=0;arg("audio_adsp",2);fail_thread=true;interleave_at=2;interleave_seen=0;hakios_audio_adsp_init();CHECK(interleave_seen==1&&interleave_result==FA_TIMEOUT&&starts==1&&!terminations&&admission==(ADSP_DONE|ADSP_STOP));CHECK(!hakios_audio_adsp_stop());
    for(unsigned i=0;i<2;i++)if(regions[i])CHECK(!munmap(regions[i],0x100000));
    fprintf(stdout,"ADSP lazy kernel entry/RAM reader/stop: %u cases passed\n",cases);
}
int main(void) { binding_tests(); }
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--firmware', type=Path)
    args = parser.parse_args()
    if args.firmware and not args.firmware.is_file():
        parser.error('--firmware must be an existing local file')
    # Reuse the existing trusted host kernel/vnode fixtures, not downloaded code.
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('preflight_test', ROOT / 'tools/audio-sdm845-test.py')
    existing = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(existing)
    with tempfile.TemporaryDirectory(prefix='audio-adsp-host-') as temp:
        tmp = Path(temp)
        (tmp / 'sys').mkdir()
        (tmp / 'sys/hakios.adsp_image.h').write_text((ROOT / 'xnu/files/bsd/sys/hakios.adsp_image.h').read_text(), encoding='utf-8')
        for name in ('kern/clock.h', 'kern/kalloc.h', 'kern/thread.h', 'libkern/libkern.h',
                     'mach/mach_types.h', 'machine/machine_routines.h', 'pexpert/pexpert.h',
                     'sys/systm.h', 'sys/vnode.h', 'sys/vnode_internal.h'):
            p = tmp / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('', encoding='utf-8')
        entry_base = existing.BASE.replace('CHECK(scale == NSEC_PER_SEC); delayed = n;',
                                           'CHECK(scale == NSEC_PER_SEC || scale == NSEC_PER_MSEC); delayed = n;')
        entry_base = entry_base.replace('CHECK(size == sizeof(uint32_t));',
                                        'CHECK(size == sizeof(uint32_t)); if (!strcmp(name, "audio_after")) admission_interleave(1);')
        entry_base = entry_base.replace('++starts;\n    if (fail_thread)',
                                        'admission_interleave(2); ++starts;\n    if (fail_thread)')
        backend = ('#define NSEC_PER_MSEC 1000000u\nstatic void admission_interleave(unsigned);\n' + entry_base + existing.FIXTURE + 'void hakios_audio_sdm845_init(void);\n' + existing.PREFLIGHT_STUB
                   + (AUDIO / 'hakios.audio_adsp.c').read_text(encoding='utf-8') + BACKEND_TEST)
        env = dict(os.environ, ASAN_OPTIONS='detect_leaks=1:halt_on_error=1',
                   UBSAN_OPTIONS='halt_on_error=1:print_stacktrace=1')
        for name, code in [('lifecycle', HARNESS), ('backend', backend)]:
            src, exe = tmp / (name + '.c'), tmp / name
            src.write_text(code, encoding='utf-8')
            subprocess.run([os.environ.get('CC', 'clang'), '-std=gnu11', '-Wall', '-Wextra', '-Werror',
                            '-Wno-unused-function', '-Wno-unused-variable', '-O1', '-g',
                            '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                            '-fno-omit-frame-pointer', '-I', str(tmp), '-I', str(AUDIO),
                            str(src), str(AUDIO / 'hakios.adsp_lifecycle.c'), '-o', str(exe)], check=True)
            argv = [str(args.firmware.resolve())] if name == 'lifecycle' and args.firmware else []
            subprocess.run([str(exe), *argv], check=True, env=env)


if __name__ == '__main__':
    main()
