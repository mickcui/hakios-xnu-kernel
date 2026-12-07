#!/usr/bin/env python3
"""Host tests: production backing registry + lease state, with async GPU/CPU stress.
Only IOMemoryDescriptor and scheduler/GPU are mocked. No device operations.
"""
from pathlib import Path
import os
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
source = (ROOT/'drivers/gpu/hakios.gpu.cpp').read_text()
registry = 'struct source_backing {' + source.split('struct source_backing {',1)[1].split('static void\nleaseTrace(',1)[0]
submit = source.split('HakiosGPUUserClient::submit(',1)[1].split('/* Pixels of the caller',1)[0]
assert submit.index('IOLockSleepDeadline') < submit.index('The GPU reads memory') < submit.index('hakios_gpu_submit(')
assert 'b->serial != serials[i]' in submit
wait = source.split('MiniSurfaceLeaseWait(',1)[1].split('bool\nMiniSurfaceLeaseValidate',1)[0]
assert 'gpuWait(lease->ticket.fence' in wait and 'hakios_gpu_last' not in wait
assert wait.index('IOLockUnlock(gGPULock)') < wait.index('IOSleep(gLeaseHoldMS)')
code = r'''
#include <algorithm>
#include <atomic>
#include <cassert>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <mutex>
#include <new>
#include <random>
#include <thread>
#include <vector>
#include "hakios.surface_lease.h"
using IOByteCount = uint64_t;
constexpr int kIOMemoryMapperNone = 0;
constexpr uint64_t GPU_BUFFER_MAX = 256ull << 20;
static uint32_t gSourceLease = 1;
static int allocations;
template<class T> static T *alloc(size_t n, bool zero) {
    T *p = zero ? new(std::nothrow) T[n]() : new(std::nothrow) T[n];
    if (p) allocations++;
    return p;
}
#define IOLog(...) ((void)0)
#define IONew(T,n) alloc<T>(n,false)
#define IONewZero(T,n) alloc<T>(n,true)
#define IODelete(p,T,n) do { if (p) { delete[] (p); allocations--; } } while(0)
[[noreturn]] static void panic(const char *) { abort(); }
struct IOMemoryDescriptor {
    std::vector<uint64_t> pages;
    unsigned refs = 1;
    uint64_t getLength() const { return pages.size()*4096; }
    uint64_t getPhysicalSegment(uint64_t offset, IOByteCount *length, int) {
        if (offset >= getLength()) { *length=0; return 0; }
        *length=4096-offset%4096; return pages[offset/4096]+offset%4096;
    }
    void retain() { assert(refs); refs++; }
    void release() { assert(refs); refs--; }
};
'''
code += registry
code += r'''
static bool ref0(hksl_state *s, uint32_t fence, bool write) { return hksl_reference(s,fence,write,0); }
static void backing_tests() {
    IOMemoryDescriptor a{{0x1000,0x5000,0x9000}}, alias{{0x9000,0x5000}}, partial{{0x9000}}, external{{0x5000,0x9000}};
    auto *b=sourceBackingGet(&a,4096,8192,false);
    assert(b && a.refs==2 && b->references==1);
    auto *c=sourceBackingGet(&alias,0,8192,false);
    assert(c==b && b->references==2); // order-independent exact physical identity
    assert(!sourceBackingGet(&partial,0,4096,false));
    assert(!sourceBackingGet(&external,0,8192,true));
    assert(ref0(&b->state,7,true));
    hksl_ticket t{}; assert(hksl_acquire(&b->state,0,&t)); b->references++; // lease's backing pin
    sourceBackingDrop(c); sourceBackingDrop(b); // both producer aliases close
    assert(gSourceBackings==b && b->references==1 && a.refs==2 && b->state.readers==1);
    assert(!ref0(&b->state,8,true));
    assert(hksl_release(&b->state,&t)); sourceBackingDrop(b);
    assert(!gSourceBackings && !gSourceBackingCount && a.refs==1 && allocations==0);
    // Reusing the same descriptor/pages after retirement gets a NEW identity.
    b=sourceBackingGet(&a,4096,8192,false); assert(b && b->state.identity!=t.identity);
    sourceBackingDrop(b);
    auto *e=sourceBackingGet(&external,0,8192,true);
    assert(e && !sourceBackingGet(&a,4096,8192,false)); // reverse import order also refused
    c=sourceBackingGet(&partial,0,4096,true); assert(c && c!=e); // unleaseable external aliases preserved
    sourceBackingDrop(c); sourceBackingDrop(e);
    IOMemoryDescriptor duplicate{{0x5000,0x5000}}, bad{{0}};
    assert(!sourceBackingGet(&duplicate,0,8192,false));
    assert(!sourceBackingGet(&bad,0,4096,false));
    assert(!sourceBackingGet(&a,1,4096,false));
    assert(!sourceBackingGet(&a,0,16384,false));
    assert(!gSourceBackings && !gSourceBackingCount && allocations==0 && !gLeaseStats.invalid);
    a.release(); alias.release(); partial.release(); external.release(); duplicate.release(); bad.release();
}
static void state_tests() {
    std::mt19937 random(42);
    for (unsigned n=0;n<500;n++) {
        std::vector<uint64_t> a(n); for (auto &v:a) v=random();
        auto expected=a; std::sort(expected.begin(),expected.end()); hksl_sort(a.data(),n); assert(a==expected);
    }
    hksl_state s{}; s.identity=1; hksl_ticket t{};
    assert(!hksl_acquire(&s,0,&t)); // no published fence is NOT success
    assert(ref0(&s,7,true)); assert(s.generation==1);
    assert(ref0(&s,7,true)); assert(s.generation==1); // aliases deduplicated
    assert(ref0(&s,8,false)); assert(s.fence==7 && s.last_reference==8);
    assert(!hksl_acquire(&s,1,&t)); // a reset may fake completion, but cannot validate an old write generation
    assert(hksl_acquire(&s,0,&t)); assert(t.fence==7); // not a global last-fence wait
    assert(hksl_valid(&s,&t,0)); assert(!hksl_valid(&s,&t,1));
    assert(!ref0(&s,9,false) && !ref0(&s,9,true));
    assert(!hksl_complete(6,t.fence) && hksl_complete(7,t.fence));
    assert(hksl_release(&s,&t) && !hksl_release(&s,&t));
    assert(hksl_complete(1,0xfffffffeu) && !hksl_complete(0xfffffffeu,1));
    assert(hksl_acquire(&s,0,&t));
    s.generation++; assert(!hksl_valid(&s,&t,0)); assert(hksl_release(&s,&t)); // invalidation cleanup
    s.poisoned=true; assert(!hksl_acquire(&s,0,&t));
}
struct Job { uint32_t fence; uint64_t generation; bool source; };
static void pressure_test() {
    using namespace std::chrono_literals;
    std::mutex mutex; std::condition_variable cv;
    hksl_state state{}; state.identity=77;
    std::deque<Job> jobs;
    std::atomic<uint32_t> completed{0};
    uint32_t submitted=0;
    std::vector<uint64_t> pixels(256);
    bool stop=false;
    unsigned acquired=0,released=0,blocked=0,unrelated=0,violations=0;
    std::thread gpu([&] {
        for (;;) {
            Job j;
            { std::unique_lock<std::mutex> l(mutex); cv.wait(l,[&]{return stop||!jobs.empty();});
              if(jobs.empty()) return; j=jobs.front(); jobs.pop_front(); cv.notify_all(); }
            if(j.source) { for(auto &pixel:pixels) pixel=j.generation; std::this_thread::sleep_for(10us); }
            { std::lock_guard<std::mutex> l(mutex); completed.store(j.fence,std::memory_order_release); cv.notify_all(); }
        }
    });
    std::thread producer([&] {
        for(unsigned i=0;i<5000;i++) {
            std::unique_lock<std::mutex> l(mutex);
            if(state.readers) blocked++;
            if(!cv.wait_for(l,5s,[&]{return !state.readers && jobs.size()<4;})) abort();
            uint32_t f=++submitted; assert(ref0(&state,f,true));
            jobs.push_back({f,state.generation,true}); cv.notify_all();
            l.unlock(); std::this_thread::yield();
        }
    });
    std::thread other([&] {
        for(unsigned i=0;i<2000;i++) {
            std::unique_lock<std::mutex> l(mutex);
            if(!cv.wait_for(l,5s,[&]{return jobs.size()<8;})) abort();
            if(state.readers) unrelated++;
            jobs.push_back({++submitted,0,false}); cv.notify_all();
            l.unlock(); std::this_thread::sleep_for(20us);
        }
    });
    for(unsigned i=0;i<5000;i++) {
        hksl_ticket t{};
        { std::unique_lock<std::mutex> l(mutex);
          cv.wait(l,[&]{return state.fence!=0;}); assert(hksl_acquire(&state,0,&t)); acquired++;
          // Fence worker must progress while this wait RELEASES the common state lock.
          if(!cv.wait_for(l,5s,[&]{return hksl_complete(completed.load(std::memory_order_acquire),t.fence);})) abort();
          assert(hksl_valid(&state,&t,0)); }
        std::this_thread::sleep_for(std::chrono::microseconds(50+i%250)); // delay CPU copy while lease stays held
        for(auto pixel:pixels) if(pixel!=t.generation) violations++;
        { std::lock_guard<std::mutex> l(mutex); assert(hksl_valid(&state,&t,0)); assert(hksl_release(&state,&t)); released++; cv.notify_all(); }
        std::this_thread::yield();
    }
    producer.join(); other.join();
    { std::unique_lock<std::mutex> l(mutex); if(!cv.wait_for(l,5s,[&]{return completed.load()==submitted;})) abort(); stop=true; cv.notify_all(); }
    gpu.join();
    assert(!violations && acquired==released && !state.readers && blocked && unrelated);
    printf("PASS: stress reads=%u releases=%u producer-blocked=%u unrelated-submits-during-lease=%u generation/pixel-errors=%u\n",acquired,released,blocked,unrelated,violations);
    // An interrupted/timed-out wait still releases its own reader and admits reuse.
    hksl_ticket ticket{}; assert(hksl_acquire(&state,0,&ticket));
    assert(hksl_release(&state,&ticket)); assert(ref0(&state,submitted+1,true));
}
int main() {
    (void)gLeaseSerial;
    backing_tests(); state_tests(); pressure_test();
    assert(!gSourceBackings && !gSourceBackingCount && !allocations);
    puts("PASS: production alias registry/retains, generation state, wrap, invalidation, delayed-copy pressure; no GPU/device access");
}
'''
with tempfile.TemporaryDirectory(prefix='source-lease-test-') as tmp:
    cpp=Path(tmp)/'test.cpp'; exe=Path(tmp)/'test'
    cpp.write_text(code)
    flags=[]
    if os.environ.get('SAN'): flags=['-fsanitize='+os.environ['SAN'],'-fno-omit-frame-pointer']
    subprocess.run(['clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror','-pthread',*flags,
                    '-I',str(ROOT/'xnu/files/bsd/sys'),str(cpp),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True,timeout=60)
