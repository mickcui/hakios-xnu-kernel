#!/usr/bin/env python3
"""ASan/UBSan tests of production target-copy helpers and actual drawRows.
No phone/MMIO access. Independent scalar channel reference for clipped/scaled images.
"""
import os
from pathlib import Path
import subprocess
import tempfile
ROOT = Path(__file__).resolve().parent.parent
text = (ROOT/'xnu/files/iokit/Kernel/MiniIOMobileFramebuffer.cpp').read_text()
blend = 'static inline uint32_t\nblend(' + text.split('static inline uint32_t\nblend(',1)[1].split('/*\n * The rows of one layer',1)[0]
job = 'struct RowJob {' + text.split('struct RowJob {',1)[1].split('\n};',1)[0] + '\n};\n'
draw = 'void\nIOMobileFramebuffer::drawRows(' + text.split('void\nIOMobileFramebuffer::drawRows(',1)[1].split('/* A helper of the scaling',1)[0]
code = r'''
#include <algorithm>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <random>
#include <vector>
#include "hakios.target_copy.h"
#include "hakios.display_trace.h"
struct MiniIOSurface {};
struct minisurf_lease {};
static bool MiniDisplayTraceActive() { return false; }
static void MiniIOSurfaceTrace(MiniIOSurface *, hkdt_record *, const minisurf_lease *) {}
static uint64_t mach_absolute_time() { return 1; }
static uint64_t micros(uint64_t v) { return v; }
static uint32_t gTraceCopySerial;
'''
code += blend + job
code += r'''
struct IOMobileFramebuffer {
    uint32_t fPanelHeight, fRowBytes;
    uint32_t *fColumn;
    uint16_t *fColumnWeight;
    bool fDiff=false;
    uint64_t fDiffPixels=0;
    uint32_t fDiffLeft=0,fDiffRight=0,fDiffTop=0,fDiffBottom=0;
    void drawRows(const RowJob *, int32_t, int32_t, uint32_t *);
};
'''
code += draw
code += r'''
static uint32_t mix(uint32_t a,uint32_t b,uint32_t w) {
    uint32_t out=0;
    for(unsigned c=0;c<4;c++) out |= (((((a>>(8*c))&255)*(256-w)+((b>>(8*c))&255)*w)/256)&255)<<(8*c);
    return out;
}
static int64_t pos(int64_t i,int64_t in,int64_t out) {
    int64_t p=(2*i+1)*in*128/out-128;
    return std::max<int64_t>(0,std::min<int64_t>((in-1)*256,p));
}
static void geometry_tests() {
    std::mt19937 rng(33);
    unsigned visible=0, offscreen=0;
    for(unsigned test=0;test<3000;test++) {
        unsigned pw=1+rng()%48, ph=1+rng()%48, swidth=1+rng()%40, sheight=1+rng()%40;
        unsigned stride=(pw+5)*4, srcstride=(swidth+3)*4;
        std::vector<uint32_t> src((srcstride/4)*sheight);
        for(auto &v:src) v=rng();
        RowJob j{};
        j.sx=rng()%swidth; j.sy=rng()%sheight;
        j.sw=1+rng()%(swidth-j.sx); j.sh=1+rng()%(sheight-j.sy);
        j.px0=(int)(rng()%(2*pw+1))-(int)pw;
        j.py0=(int)(rng()%(2*ph+1))-(int)ph;
        j.px1=j.px0+1+rng()%64; j.py1=j.py0+1+rng()%64;
        j.cx0=std::max(0,j.px0); j.cx1=std::min((int)pw,j.px1);
        j.ry0=std::max(0,j.py0); j.ry1=std::min((int)ph,j.py1);
        if(j.cx1<=j.cx0||j.ry1<=j.ry0) { offscreen++; continue; }
        visible++;
        j.pixels=(const uint8_t *)src.data(); j.stride=srcstride;
        j.filter=test%2;
        j.unscaled=j.px1-j.px0==j.sw && j.py1-j.py0==j.sh && j.px0>=0 && j.px1<=(int)pw;
        const uint32_t sentinel=0xdeadbabe;
        std::vector<uint32_t> got((stride/4)*ph+16,sentinel), expected=got;
        std::vector<uint32_t> columns(pw), blendrow(swidth,0x12345678);
        std::vector<uint16_t> weights(pw);
        for(int x=j.cx0;x<j.cx1;x++) {
            if(j.filter) { auto p=sample_at(x-j.px0,j.sw,j.px1-j.px0); columns[x]=(uint32_t)(p>>8);
                weights[x]=columns[x]+1<(uint32_t)j.sw ? p&255 : 0; }
            else columns[x]=j.sx+(int64_t)(x-j.px0)*j.sw/(j.px1-j.px0);
        }
        for(int y=j.ry0;y<j.ry1;y++) for(int x=j.cx0;x<j.cx1;x++) {
            uint32_t value;
            if(!j.filter) {
                unsigned sy=j.sy+(int64_t)(y-j.py0)*j.sh/(j.py1-j.py0);
                unsigned sx=j.sx+(int64_t)(x-j.px0)*j.sw/(j.px1-j.px0);
                value=src[sy*(srcstride/4)+sx];
            } else {
                auto xp=pos(x-j.px0,j.sw,j.px1-j.px0), yp=pos(y-j.py0,j.sh,j.py1-j.py0);
                unsigned x0=xp/256,y0=yp/256,x1=std::min<unsigned>(x0+1,j.sw-1),y1=std::min<unsigned>(y0+1,j.sh-1);
                auto a=src[(j.sy+y0)*(srcstride/4)+j.sx+x0], b=src[(j.sy+y1)*(srcstride/4)+j.sx+x0];
                auto c=src[(j.sy+y0)*(srcstride/4)+j.sx+x1], d=src[(j.sy+y1)*(srcstride/4)+j.sx+x1];
                value=mix(mix(a,b,yp%256),mix(c,d,yp%256),xp%256);
            }
            expected[y*(stride/4)+x]=value;
        }
        IOMobileFramebuffer fb{}; fb.fPanelHeight=ph; fb.fRowBytes=stride;
        fb.fColumn=columns.data(); fb.fColumnWeight=weights.data(); j.output=(uint8_t *)got.data();
        // Same thirds as production, deliberately rendered out of order.
        for(unsigned part:{2u,0u,1u}) {
            int y0=j.ry0+(int64_t)(j.ry1-j.ry0)*part/3;
            int y1=j.ry0+(int64_t)(j.ry1-j.ry0)*(part+1)/3;
            fb.drawRows(&j,y0,y1,blendrow.data());
        }
        assert(got==expected); // includes padding and guard words
        // Exact target-space damage remains correct after this clipped/scaled render.
        std::vector<uint32_t> previous((stride/4)*ph,sentinel), full=previous, local=previous;
        hktc_rect damage{}; int changed=hktc_damage(got.data(),previous.data(),pw,ph,stride,(uint64_t)stride*ph,&damage);
        assert(changed>=0);
        assert(hktc_copy(full.data(),got.data(),pw,ph,stride,(uint64_t)stride*ph,{0,0,pw,ph}));
        assert(hktc_copy(local.data(),got.data(),pw,ph,stride,(uint64_t)stride*ph,damage));
        assert(full==local);
    }
    printf("Geometry samples: %u visible actual-drawRows reference checks, %u entirely clipped/offscreen\n",visible,offscreen);
}
static void damage_tests() {
    std::mt19937 rng(7);
    for(unsigned test=0;test<5000;test++) {
        unsigned w=1+rng()%83,h=1+rng()%71,stride=(w+rng()%8)*4;
        size_t bytes=(size_t)stride*h;
        std::vector<uint32_t> old(bytes/4+16,0xcafebabe), cur=old, a=old,b=old;
        for(unsigned i=0,n=rng()%200;i<n;i++) cur[(rng()%h)*(stride/4)+rng()%w]=rng();
        hktc_rect r{}; int changed=hktc_damage(cur.data(),old.data(),w,h,stride,bytes,&r);
        assert(changed>=0 && hktc_rect_valid(r,w,h));
        assert(hktc_copy(a.data(),cur.data(),w,h,stride,bytes,{0,0,w,h}));
        assert(hktc_copy(b.data(),cur.data(),w,h,stride,bytes,r));
        assert(a==b && a==cur);
        if(changed) assert(hktc_offset(r,stride)+hktc_span(r,stride)<=bytes);
        auto guard=b;
        assert(!hktc_copy(b.data(),cur.data(),w,h,stride,bytes,{0,0,w+1,h})); assert(b==guard);
        assert(!hktc_copy(b.data(),cur.data(),w,h,stride,bytes,{w,0,0,h})); assert(b==guard);
        assert(!hktc_layout(w,h,w*4-1,bytes));
    }
    assert(hktc_source_fits(1,2,3,4,8,8));
    assert(!hktc_source_fits(-1,0,3,4,8,8));
    assert(!hktc_source_fits(INT32_MAX,0,INT32_MAX,1,1024,1024));
    assert(!hktc_source_fits(0,INT32_MAX,1,INT32_MAX,1024,1024));
    assert(!hktc_source_fits(0,0,0,1,8,8));
    assert(!hktc_layout(UINT32_MAX,2,UINT32_MAX,UINT64_MAX));
    assert(!hktc_layout(1,UINT32_MAX,4,UINT64_MAX));
    uint32_t a[8]={},b[8]={}; hktc_rect r{};
    assert(hktc_damage(a,b,1,1,4,4,&r)==0 && hktc_empty(r));
    b[0]=1; assert(hktc_damage(a,b,1,1,4,4,&r)==1 && r.x1==1 && r.y1==1);
    assert(!hktc_copy(a+1,a,2,1,8,8,{0,0,2,1})); // overlapping scratch buffers rejected
}
int main() { damage_tests(); geometry_tests(); puts("PASS: 5000 full/damage equivalence and boundary cases; visible drawRows clipping/scaling/stride/partition checks; guards intact"); }
'''
with tempfile.TemporaryDirectory(prefix='target-copy-test-') as tmp:
    cpp=Path(tmp)/'test.cpp'; exe=Path(tmp)/'test'; cpp.write_text(code)
    subprocess.run(['clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror','-fsanitize=address,undefined',
                    '-fno-omit-frame-pointer','-I',str(ROOT/'xnu/files/bsd/sys'),str(cpp),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True,timeout=60)
