#!/usr/bin/env python3
"""Isolated host tests of actual independent LPASS GLINK and APR C sources.
No phone, firmware execution, hardware MMIO, kernel build or audio output.
"""
import os
from pathlib import Path
import subprocess
import tempfile
ROOT = Path(__file__).resolve().parents[1]
AUDIO = ROOT / 'devices/fajita/drivers/audio'
BASE = r'''
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "hakios.lpass_protocol.h"
static unsigned tests;
#define T(x) do{++tests;if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);abort();}}while(0)
static uint32_t u32(const uint8_t*p){return p[0]|(uint32_t)p[1]<<8|(uint32_t)p[2]<<16|(uint32_t)p[3]<<24;}
static uint16_t u16(const uint8_t*p){return (uint16_t)(p[0]|p[1]<<8);}
static void w32(uint8_t*p,uint32_t v){for(unsigned i=0;i<4;i++)p[i]=(uint8_t)(v>>(8*i));}
static void w16(uint8_t*p,unsigned v){p[0]=(uint8_t)v;p[1]=(uint8_t)(v>>8);}
static void gh(uint8_t*p,unsigned op,unsigned cid,uint32_t arg){w16(p,op);w16(p+2,cid);w32(p+4,arg);}
#define FIFO 512u
struct peer_channel {
    uint16_t local,remote;char name[32];
    bool intents_sent,credit[LP_LOCAL_INTENTS];uint32_t credit_size[LP_LOCAL_INTENTS];
    uint8_t got[LP_PACKET];unsigned fill,left,packets,open_acks,close_acks;
};
struct sim {
    uint8_t d[32],tx[FIFO],rx[FIFO];
    unsigned writes,kicks,reads,waits,now,health_calls;
    bool dead,automatic;
    struct peer_channel ch[LP_CHANNELS];
    void(*apr_reply)(struct sim*,unsigned,const uint8_t*,size_t);
    struct lp_glink *g;
    void *custom;
};
static struct sim s;
static struct lp_glink g;
static struct lp_apr a;
static void tick(struct sim*);
static int io_read(void*p,enum lp_region r,uint32_t off,void*out,size_t n){
    struct sim*s=p;size_t cap=r==LP_DESCRIPTOR?32:FIFO;assert(off<=cap&&n<=cap-off);s->reads++;
    memcpy(out,(r==LP_DESCRIPTOR?s->d:r==LP_TX?s->tx:s->rx)+off,n);return 0;
}
static int io_write(void*p,enum lp_region r,uint32_t off,uint32_t value){
    struct sim*s=p;assert(!(off&3));s->writes++;
    if(r==LP_DESCRIPTOR){assert(off==4||off==8);w32(s->d+off,value);}else{assert(r==LP_TX&&off<FIFO);w32(s->tx+off,value);}return 0;
}
static int io_kick(void*p,uint32_t mask){struct sim*s=p;assert(mask==(1u<<8));s->kicks++;return 0;}
static int health(void*p){struct sim*s=p;s->health_calls++;return s->dead?LP_CLOSED:0;}
static void wait_ms(void*p,uint32_t n){struct sim*s=p;assert(n==1);s->waits++;s->now++;assert(s->now<40000);if(s->automatic)tick(s);}
static void push(struct sim*s,const uint8_t*p,unsigned n){
    unsigned h=u32(s->d+12),t=u32(s->d+8),pad=(n+7)&~7u,free=(t+FIFO-h)%FIFO;if(!free)free=FIFO;
    assert(pad<=free-8);for(unsigned i=0;i<pad;i++)s->rx[(h+i)%FIFO]=i<n?p[i]:0;w32(s->d+12,(h+pad)%FIFO);
}
static void small(struct sim*s,unsigned cmd,unsigned cid,uint32_t arg){uint8_t p[8];gh(p,cmd,cid,arg);push(s,p,8);}
static void incoming(struct sim*s,unsigned ch,const uint8_t*packet,unsigned n){
    struct peer_channel*c=&s->ch[ch];unsigned iid=LP_LOCAL_INTENTS;
    for(unsigned i=0;i<LP_LOCAL_INTENTS;i++)if(c->credit[i]&&c->credit_size[i]>=n){iid=i;break;}
    assert(iid<LP_LOCAL_INTENTS);c->credit[iid]=false;
    uint8_t p[LP_PACKET+16];gh(p,9,c->remote,iid+1);w32(p+8,n);w32(p+12,0);memcpy(p+16,packet,n);push(s,p,n+16);
}
static void response(struct sim*s,unsigned ch,const uint8_t*request,unsigned opcode,unsigned type,const void*payload,unsigned n){
    uint8_t p[LP_PACKET];assert(n<=LP_PACKET-20);memset(p,0,20);w16(p,0x50|(type<<8));w16(p+2,n+20);
    p[4]=request[8];p[5]=4;w16(p+6,u16(request+10));p[8]=request[4];p[9]=5;w16(p+10,u16(request+6));
    w32(p+12,u32(request+12));w32(p+16,opcode);if(n)memcpy(p+20,payload,n);incoming(s,ch,p,n+20);
}
static void basic(struct sim*s,unsigned ch,const uint8_t*req,uint32_t status){uint8_t b[8];w32(b,u32(req+16));w32(b+4,status);response(s,ch,req,0x110e8,1,b,8);}
static void tick(struct sim*s){
    for(unsigned budget=0;budget<64;budget++){
        unsigned h=u32(s->d+4),t=u32(s->d),avail=(h+FIFO-t)%FIFO;if(avail<8)return;
        uint8_t p[LP_PACKET+16];for(unsigned i=0;i<8;i++)p[i]=s->tx[(t+i)%FIFO];
        unsigned op=u16(p),cid=u16(p+2),arg=u32(p+4),n=8;
        if(op==2)n+=arg;else if(op==5)n+=8*arg;else if(op==9||op==12){assert(avail>=16);for(unsigned i=8;i<16;i++)p[i]=s->tx[(t+i)%FIFO];n=16+u32(p+8);}
        unsigned pad=(n+7)&~7u;assert(pad<=avail&&n<=sizeof(p));for(unsigned i=8;i<n;i++)p[i]=s->tx[(t+i)%FIFO];w32(s->d,(t+pad)%FIFO);
        if(op==0){small(s,0,1,0);small(s,1,1,0);continue;}
        if(op==1)continue;
        if(op==13)continue;
        if(op==4||op==11){assert(cid>=101&&cid<101+LP_CHANNELS);struct peer_channel*c=&s->ch[cid-101];if(op==4)c->open_acks++;else c->close_acks++;continue;}
        assert(cid>=1&&cid<=LP_CHANNELS);unsigned ch=cid-1;struct peer_channel*c=&s->ch[ch];
        if(op==2){assert(arg&&arg<=32);c->local=cid;c->remote=(uint16_t)(100+cid);memcpy(c->name,p+8,arg);uint8_t o[40];gh(o,2,c->remote,arg);memcpy(o+8,p+8,arg);push(s,o,8+arg);small(s,4,cid,0);}
        else if(op==5){assert(arg<=LP_LOCAL_INTENTS);for(unsigned i=0;i<arg;i++){unsigned id=u32(p+12+8*i);assert(id&&id<=LP_LOCAL_INTENTS);c->credit[id-1]=true;c->credit_size[id-1]=u32(p+8+8*i);}if(!c->intents_sent){uint8_t q[24];gh(q,5,c->remote,2);w32(q+8,4096);w32(q+12,77);w32(q+16,4096);w32(q+20,78);push(s,q,24);c->intents_sent=true;}}
        else if(op==14){assert(arg&&arg<=LP_LOCAL_INTENTS);c->credit[arg-1]=true;}
        else if(op==9||op==12){unsigned chunk=u32(p+8),left=u32(p+12);assert(arg==77||arg==78);if(op==9){assert(!c->fill);c->left=chunk+left;}assert(c->left==chunk+left&&c->fill+chunk<=LP_PACKET);memcpy(c->got+c->fill,p+16,chunk);c->fill+=chunk;c->left=left;if(!left){c->packets++;small(s,14,c->remote,arg);if(s->apr_reply&&!strcmp(c->name,"apr_audio_svc"))s->apr_reply(s,ch,c->got,c->fill);c->fill=0;}}
        else if(op==3){small(s,11,cid,0);small(s,3,c->remote,0);}
        else if(op==7)small(s,8,c->remote,0);
        else if(op==8)assert(arg==0);
        else abort();
    }
}
static void reset(void){memset(&s,0,sizeof(s));s.g=&g;s.automatic=true;struct lp_io io={&s,FIFO,FIFO,io_read,io_write,io_kick,health,wait_ms};T(!lp_glink_init(&g,&io,1));T(!s.writes&&!s.reads);unsigned ch;T(!lp_glink_register(&g,"apr_audio_svc",&ch)&&ch==0);T(!lp_glink_register(&g,"IPCRTR",&ch)&&ch==1);}
static void pump(unsigned n){for(unsigned i=0;i<n;i++){tick(&s);int e=lp_glink_poll(&g);T(!e);}}
static void connected(void){reset();T(!lp_glink_start(&g));pump(5);T(lp_glink_channel_ready(&g,0)&&lp_glink_channel_ready(&g,1));T(g.channel[0].rcid==101&&g.channel[1].rcid==102);T(!lp_apr_init(&a,&g,0,100));}
'''
TRANSPORT_TEST = r'''
static void transport_tests(void){
    connected();uint8_t msg[LP_PACKET];for(unsigned i=0;i<sizeof(msg);i++)msg[i]=(uint8_t)i;
    T(!lp_glink_send(&g,0,msg,LP_PACKET));T(!lp_glink_send(&g,1,"other",6));pump(16);
    T(s.ch[0].packets==1&&!memcmp(s.ch[0].got,msg,LP_PACKET));T(s.ch[1].packets==1&&!memcmp(s.ch[1].got,"other",6));
    T(g.channel[0].remote[0].id==77&&g.channel[1].remote[0].id==77&&!g.channel[0].remote[0].busy&&!g.channel[1].remote[0].busy);
    incoming(&s,1,(const uint8_t*)"IPCRTR payload",15);incoming(&s,0,(const uint8_t*)"APR payload",12);pump(1);
    uint8_t out[LP_PACKET];size_t n=0;T(!lp_glink_receive(&g,0,out,sizeof(out),&n)&&n==12&&!memcmp(out,"APR payload",12));T(!lp_glink_receive(&g,1,out,sizeof(out),&n)&&n==15&&!memcmp(out,"IPCRTR payload",15));pump(2);
    /* Reassembly contract and ownership of advertised local intent. */
    uint8_t p[80];gh(p,9,101,1);w32(p+8,3);w32(p+12,4);memcpy(p+16,"abc",3);push(&s,p,19);pump(1);T(lp_glink_receive(&g,0,out,sizeof(out),&n)==LP_AGAIN);
    gh(p,12,101,1);w32(p+8,4);w32(p+12,0);memcpy(p+16,"defg",4);push(&s,p,20);pump(1);T(lp_glink_receive(&g,0,out,6,&n)==LP_BOUNDS&&n==7);T(!lp_glink_receive(&g,0,out,sizeof(out),&n)&&!memcmp(out,"abcdefg",7));T(!g.channel[0].local[0].advertised);pump(1);T(g.channel[0].local[0].advertised);
    /* Empty rings wrapping at last 8-byte position. */
    pump(2);w32(s.d,FIFO-8);w32(s.d+4,FIFO-8);w32(s.d+8,FIFO-8);w32(s.d+12,FIFO-8);
    T(!lp_glink_send(&g,0,msg,200));pump(3);T(!memcmp(s.ch[0].got,msg,200));incoming(&s,0,msg,200);pump(1);T(!lp_glink_receive(&g,0,out,sizeof(out),&n)&&n==200&&!memcmp(out,msg,n));pump(2);
    T(!lp_glink_close(&g,0));T(lp_glink_close_status(&g,0)==LP_AGAIN);pump(4);T(!lp_glink_close_status(&g,0)&&s.ch[0].close_acks==1);T(lp_glink_channel_ready(&g,1));
    connected();T(!lp_glink_close(&g,0));incoming(&s,0,(const uint8_t*)"late",5);pump(3);T(lp_glink_close_status(&g,0)==LP_AGAIN);T(!lp_glink_receive(&g,0,out,sizeof(out),&n)&&n==5&&!memcmp(out,"late",5));T(!g.c_count&&!lp_glink_close_status(&g,0));T(lp_glink_send(&g,0,"x",1)==LP_CLOSED);
    connected();g.lock=1;unsigned writes=s.writes;T(lp_glink_poll(&g)==LP_BUSY&&s.writes==writes&&!s.waits);g.lock=0;lp_glink_cancel(&g);T(lp_glink_poll(&g)==LP_CANCELLED);T(lp_glink_send(&g,0,"x",1)==LP_CANCELLED);
    for(unsigned bad=0;bad<9;bad++){
        connected();memset(p,0,sizeof(p));unsigned len=8;
        if(bad==0){gh(p,2,200,8);memcpy(p+8,"unknown",8);len=16;}
        if(bad==1){gh(p,5,101,65);}
        if(bad==2){gh(p,9,101,1);w32(p+8,UINT32_MAX);w32(p+12,1);len=16;}
        if(bad==3){gh(p,12,101,1);w32(p+8,1);len=17;}
        if(bad==4){gh(p,9,999,1);w32(p+8,1);len=17;}
        if(bad==5){gh(p,5,101,1);w32(p+8,128);w32(p+12,77);len=16;}
        if(bad==6){gh(p,14,101,77);}
        if(bad==7){gh(p,2,200,3);p[8]='a';p[9]=0;p[10]='b';len=11;}
        if(bad==8){gh(p,2,200,UINT32_MAX);}
        push(&s,p,len);int e=lp_glink_poll(&g);T(e&&g.broken);if(!bad)T(e==LP_UNSUPPORTED);
    }
    connected();gh(p,9,101,1);w32(p+8,1);w32(p+12,4);p[16]=0;push(&s,p,17);pump(1);gh(p,12,101,1);w32(p+8,1);w32(p+12,2);push(&s,p,17);T(lp_glink_poll(&g)==LP_PROTOCOL);
    connected();unsigned tail=u32(s.d+8);gh(p,9,101,1);w32(p+8,5);w32(p+12,0);memcpy(p+16,"hello",5);
    for(unsigned i=0;i<24;i++)s.rx[(tail+i)%FIFO]=i<21?p[i]:0;w32(s.d+12,(tail+8)%FIFO);T(!lp_glink_poll(&g)&&u32(s.d+8)==tail);w32(s.d+12,(tail+24)%FIFO);T(!lp_glink_poll(&g));T(!lp_glink_receive(&g,0,out,sizeof(out),&n)&&n==5);
    connected();w32(s.d+12,FIFO);T(lp_glink_poll(&g)==LP_PROTOCOL);
    reset();w32(s.d+4,8);T(lp_glink_start(&g)==LP_PROTOCOL&&!s.writes);
    connected();w32(s.d,0);w32(s.d+4,FIFO-16);T(!lp_glink_send(&g,0,msg,32));T(!lp_glink_poll(&g)&&g.notified&&u32(s.d+4)==FIFO-8);T(!s.waits);
}
static void make_req(uint8_t*p,unsigned service,uint32_t token,uint32_t cmd){memset(p,0,20);w16(p,0x250);w16(p+2,20);p[4]=p[8]=(uint8_t)service;p[5]=5;p[9]=4;w32(p+12,token);w32(p+16,cmd);}
static void apr_tests(void){
    struct lp_apr_spec spec={3,0,0,0x1290c,0x1290d,4,4,false};uint32_t t1,t2,status;uint8_t req[20],reply[256],b[8];size_t n;
    connected();T(!lp_apr_begin(&a,&spec,NULL,0,false,&t1));T(!lp_apr_poll(&a));tick(&s);T(!lp_apr_poll(&a));T(!lp_apr_begin(&a,&spec,NULL,0,false,&t2));pump(2);T(t1!=t2);
    make_req(req,3,t2,spec.command);w32(b,1);response(&s,0,req,spec.response,1,b,4);T(!lp_apr_poll(&a));T(lp_apr_take(&a,t1,reply,sizeof(reply),&n,&status)==LP_AGAIN);T(!lp_apr_take(&a,t2,reply,sizeof(reply),&n,&status)&&n==4&&u32(reply)==1);
    make_req(req,3,t1,spec.command);basic(&s,0,req,0);T(!lp_apr_poll(&a));T(lp_apr_take(&a,t1,reply,sizeof(reply),&n,&status)==LP_AGAIN);pump(1);w32(b,spec.command);response(&s,0,req,0x100be,1,b,4);T(!lp_apr_poll(&a));T(lp_apr_take(&a,t1,reply,sizeof(reply),&n,&status)==LP_AGAIN);pump(1);w32(b,1);response(&s,0,req,spec.response,1,b,4);T(!lp_apr_poll(&a));T(!lp_apr_take(&a,t1,reply,sizeof(reply),&n,&status));pump(1);response(&s,0,req,spec.response,1,b,4);T(!lp_apr_poll(&a)&&a.stale_packets==1);
    connected();T(!lp_apr_begin(&a,&spec,NULL,0,false,&t1));pump(2);make_req(req,3,t1,spec.command);basic(&s,0,req,9);T(!lp_apr_poll(&a));T(lp_apr_take(&a,t1,reply,sizeof(reply),&n,&status)==LP_REMOTE_ERROR&&status==9);
    connected();T(!lp_apr_begin(&a,&spec,NULL,0,false,&t1));T(lp_apr_wait(&a,t1,10,false,reply,sizeof(reply),&n,&status)==LP_TIMEOUT);T(s.waits==10);
    connected();T(!lp_apr_begin(&a,&spec,NULL,0,false,&t1));lp_apr_cancel(&a);T(lp_apr_wait(&a,t1,10,false,reply,sizeof(reply),&n,&status)==LP_CANCELLED&&!s.waits);T(lp_apr_begin(&a,&spec,NULL,0,false,&t1)==LP_CANCELLED);
    for(unsigned bad=0;bad<6;bad++){
        connected();T(!lp_apr_begin(&a,&spec,NULL,0,false,&t1));pump(2);make_req(req,3,t1,spec.command);uint8_t p[24]={0};w16(p,0x150);w16(p+2,24);p[4]=p[8]=3;p[5]=4;p[9]=5;w32(p+12,t1);w32(p+16,spec.response);w32(p+20,1);
        if(bad==0)p[5]=5;if(bad==1)p[9]=4;if(bad==2)w16(p+2,23);if(bad==3)w16(p,0x140);if(bad==4)w32(p+16,0xdead);if(bad==5)w16(p+6,1);
        incoming(&s,0,p,sizeof(p));T(lp_apr_poll(&a)==LP_PROTOCOL&&a.poisoned);
    }
    connected();T(lp_apr_init(&a,&g,0,100)==LP_BUSY&&a.next_token==100);a.next_token=UINT32_MAX;T(lp_apr_begin(&a,&spec,NULL,0,false,&t1)==LP_BOUNDS);
    connected();for(unsigned i=0;i<LP_APR_PENDING;i++){T(!lp_apr_begin(&a,&spec,NULL,0,false,&t1));pump(2);}T(lp_apr_begin(&a,&spec,NULL,0,false,&t1)==LP_BUSY);
}
int main(void){transport_tests();apr_tests();printf("LPASS per-channel GLINK/APR: %u assertions passed (plus wire-emulator assertions)\n",tests);}
'''


def compile_run(code, sources, prefix='audio-apr-host-'):
    with tempfile.TemporaryDirectory(prefix=prefix) as temp:
        tmp = Path(temp)
        src, exe = tmp / 'test.c', tmp / 'test'
        src.write_text(code, encoding='utf-8')
        subprocess.run([os.environ.get('CC', 'clang'), '-std=gnu11', '-g', '-O1', '-Wall', '-Wextra',
                        '-Werror', '-Wno-unused-function', '-Wno-unused-variable',
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-fno-omit-frame-pointer',
                        '-I', str(AUDIO), str(src), *[str(AUDIO / p) for p in sources], '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True, env=dict(os.environ, ASAN_OPTIONS='detect_leaks=1:halt_on_error=1',
                       UBSAN_OPTIONS='halt_on_error=1:print_stacktrace=1'))
        for name in sources:
            subprocess.run([os.environ.get('CC', 'clang'), '-target', 'aarch64-none-elf', '-ffreestanding',
                            '-std=gnu11', '-O1', '-Wall', '-Wextra', '-Werror', '-I', str(AUDIO), '-c',
                            str(AUDIO / name), '-o', str(tmp / (name + '.o'))], check=True)
        print('AArch64 freestanding protocol object compilation passed; NOT a full XNU build')


if __name__ == '__main__':
    compile_run(BASE + TRANSPORT_TEST, ['hakios.lpass_glink.c', 'hakios.lpass_apr.c'])
