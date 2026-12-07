/*
 * MiniIOMobileFramebuffer: a stand-in for Apple's display driver family, as seen by
 * IOMobileFramebuffer.framework (and through it by CoreAnimation's window server).
 *
 * The display is the framebuffer the boot loader left us (the one the kernel's text console
 * draws on). There is no hardware behind it that we drive: a "swap" copies the pixels of the
 * surfaces of its layers into that memory, and "vsync" is a timer.
 *
 * The protocol (selectors and the layout of the swap request) was worked out from the
 * user-space side of Darwin userland 16.5. Everything not implemented is logged once.
 */

#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOKitKeys.h>
#include <IOKit/IOService.h>
#include <IOKit/IOUserClient.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSArray.h>
#include <libkern/c++/OSBoolean.h>
#include <kern/thread_call.h>
#include <sys/sysctl.h>
#include <kern/thread.h>
#include <kern/clock.h>
#include <pexpert/pexpert.h>
#include <sys/systm.h>
#include <sys/proc.h>

extern "C" {
#include <console/video_console.h>
extern struct vc_info vinfo;            /* the boot framebuffer, as the text console knows it */
}

#include <IOKit/IOBufferMemoryDescriptor.h>

#include "MiniIOSurface.h"
#include "../../bsd/sys/hakios.target_copy.h"
#include "../../bsd/sys/hakios.display_flip.h"
#include "../../bsd/sys/hakios.display_dcs.h"
#include "../../bsd/sys/hakios.display_rows.h"

extern "C" void hakios_tl(const char * format, ...) __printflike(1, 2);
extern "C" void loader_log_line(const char * line);

/* IOConnectCallMethod selectors of the framebuffer user client (Darwin userland 16.5) */
enum {
	kFBMethodGetLayerDefaultSurface = 3,
	kFBMethodSwapBegin              = 4,
	kFBMethodSwapEnd                = 5,
	kFBMethodSwapWait               = 6,
	kFBMethodGetID                  = 7,
	kFBMethodGetDisplaySize         = 8,
	kFBMethodRequestPowerChange     = 12,
	kFBMethodSwapSignal             = 20,
	kFBMethodGetDigitalOutState     = 25,
	kFBMethodGetDotPitch            = 28,
	kFBMethodGetDisplayArea         = 29,
	kFBMethodSwapCancel             = 52,
	kFBMethodGetColorRemapMode      = 57,
	kFBMethodNotifications          = 72,
	kFBMethodChangeFrameInfo        = 73,
	kFBMethodSupportedFrameInfo     = 74,
	kFBMethodGetCurrentAbsoluteTime = 77,
	kFBMethodGetBlock               = 79,
	kFBMethodSwapCancelAll          = 81,
	kFBMethodGetProtectionOptions   = 82,
};

/* The swap request (IOMobileFramebufferSwapEnd): 0x46c bytes, of which we read these. */
#define SWAP_SIZE               0x46c
#define SWAP_ID                 0x50
#define SWAP_SURFACE(layer)     (0x54 + 4 * (layer))    /* surface number, 0 = none */
#define SWAP_SOURCE(layer)      (0x64 + 16 * (layer))   /* x, y, width, height in the surface */
#define SWAP_ENABLED(layer)     (0xa4 + 4 * (layer))
#define SWAP_DEST(layer)        (0xc4 + 16 * (layer))   /* x, y, width, height on the display */
#define SWAP_LAYERS_SET         0x104                   /* bit per layer given in this swap */
#define SWAP_LAYERS_CLEARED     0x108
#define SWAP_LAYERS             4

#define kFBNotifyVSync          5
#define kFBNotifyTypes          8
#define kFBRefreshHz            60                      /* unless boot-arg fb_hz says otherwise */

#define FRAME_TIMES             64                      /* milliseconds told apart between two frames */
#define FRAME_PAUSE             90                      /* from so many on, nothing was moving: not a slow frame */
#define SWAP_GPU_MS             500                     /* a frame the GPU has not drawn by then is shown as it is */
#define SWAP_HELD_MS            700                     /* a swap that cannot be taken by then is not shown at all */

#define FOURCC(a, b, c, d) ((uint32_t)(a) << 24 | (uint32_t)(b) << 16 | (uint32_t)(c) << 8 | (uint32_t)(d))

static uint64_t gFBLogged[2];           /* selectors already reported */
static uint8_t  gFBCalls[128];          /* how many calls of each selector were traced */

/*
 * The display user space is told about. The system carries the identity of the iPhone X
 * (see the loader), and Darwin knows what screen that phone has: with any other size
 * MobileGestalt reports an unknown screen class and the user interface has no layout for it.
 * So the display is always the iPhone's, and a swap scales the picture to the panel that is
 * really there (in QEMU the loader makes the panel exactly this size and nothing is scaled).
 * Boot-args fbwidth= and fbheight= change the size reported.
 */
#define kFBDefaultWidth         1125
#define kFBDefaultHeight        2436
#define kFBDotsPerInch          458

static TUNABLE(uint32_t, gFBWidth, "fbwidth", kFBDefaultWidth);
static TUNABLE(uint32_t, gFBHeight, "fbheight", kFBDefaultHeight);
/*
 * Boot-arg fbscale=2: the same 375 x 812 points drawn at two pixels a point instead of three.
 * Everything that is drawn is drawn by the processor, and this is 2.25 times fewer pixels to
 * draw; the picture is then enlarged to the panel and is that much less sharp.
 */
#define kFBPointsWide           375
#define kFBPointsHigh           812
#define kFBDefaultScale         3
static TUNABLE(uint32_t, gFBScale, "fbscale", 0);
/*
 * Boot-arg fbsubtype=N with fbscale and fbwidth/fbheight: a screen of another iPhone's class -- its pixels (fbwidth x
 * fbheight, as given, not 375 x 812 points at fbscale), its scale and its artwork-device-subtype (the device tree's
 * /product, what MobileGestalt's screen class, corner radius and artwork come from). UIKit picks the status bar's look
 * by width, scale and corner radius together and has none for the iPhone X's 375 points at 2 ("No status bar visual
 * provider ... rdar://45025538", a red bar), and PosterBoard drew no wallpaper there (2 November). fbwidth=828
 * fbheight=1792 fbscale=2 fbsubtype=1792 is the iPhone XR's: 1.85 times fewer pixels than this one's to draw.
 */
static TUNABLE(uint32_t, gFBSubtype, "fbsubtype", 0);
/* Boot-arg fbtrace=N: log the first N calls of every selector (default 3). */
static TUNABLE(uint32_t, gFBTrace, "fbtrace", 3);

/*
 * A recording of the screen, for a machine one cannot look at while it runs (the phone is
 * reached only through the boot loader, before and after the kernel).
 * Boot-args rec_secs=N [rec_start=S] [rec_mb=M]: from S seconds after the first frame, for N
 * seconds, every frame that is shown is also kept -- one pixel of every REC_STEP in each
 * direction, three bytes a pixel -- in a piece of memory of M megabytes (default 480, which
 * is 520 frames) that is left in place when the kernel returns to the loader. The loader
 * hands it to the host ("xl recording"), where tools/recording.py makes a video of it.
 *
 *   struct rec_header, then per frame: struct rec_frame, width * height pixels (R, G, B)
 *
 * Boot-arg rec_ring=1: when the memory is full the recording does not stop but goes on over its
 * oldest frames, so that what it holds at the end is the last of the run: for something that
 * happens once in a long session, the run is ended right after it (five fingers) and the frames
 * before it are there. The header ("RWREC003") says where the oldest frame is (frames are all
 * the same size, one after the other) and when the recording began, in the kernel's time, for the
 * frames to be matched with what the window server's per-frame lines (glframes=1,
 * userland/src/eagl.c) say. rec_step=N (2 to 8, default 3) keeps one pixel of every N instead of 3:
 * N = 4 holds 1.8 times as many frames, 6 four times. The memory is taken from the system's for the
 * whole run: 640 MB of it under a long session of applications had Darwin killing processes for
 * memory, SpringBoard and the window server among them (two respring in one run); 256 did not.
 */
static TUNABLE(uint32_t, gRecSeconds, "rec_secs", 0);
static TUNABLE(uint32_t, gRecStart, "rec_start", 0);
static TUNABLE(uint32_t, gRecMegabytes, "rec_mb", 480);
static TUNABLE(uint32_t, gRecRing, "rec_ring", 0);
static TUNABLE(uint32_t, gRecStep, "rec_step", 3);
static TUNABLE(uint32_t, gDiff, "fb_diff", 0);
/*
 * Boot-arg fb_filter=0: the picture is scaled to the panel nearest neighbour, as it once was. The
 * iPhone's 1125 x 2436 on this panel's 1080 x 2400 is 45 columns and 36 rows fewer: nearest
 * neighbour leaves out every 25th column and every 67th row, and where one of them goes through a
 * letter or a slanting line, that is a step in it or a stroke a pixel thinner -- text and lines a
 * little crooked, here and there and never in the same places twice. By default every pixel of the
 * panel is worked out from the four of the picture around where it falls (bilinear).
 */
static TUNABLE(uint32_t, gFilter, "fb_filter", 2);
/*
 * fb_filter=2 (the default): nearest neighbour while frames come, bilinear once they stop. Bilinear costs: a frame
 * took 3.6 ms to scale onto the panel as a rule and 11 ms for one in ten, at any priority (fb_pri), against 1.7 and
 * 4.3 by nearest neighbour (touch_lat=1, 30 October) -- and at 120 Hz a refresh is 8.3 ms. What nearest neighbour
 * gets wrong (a column in 25 and a row in 67 left out) does not show while the picture moves; so a frame drawn so is
 * drawn again, filtered, when no other has come for SETTLE_MS: what stands still on the screen is the bilinear one.
 *
 * Frames that come slowly are filtered at once. The home screen's clock asks for 10 frames a second, and each was drawn
 * by nearest neighbour and 40 ms later by bilinear: 51 frames and 51 drawn again in 5 seconds, every edge of a still screen
 * moving back and forth (4 November, "the screen jerks all the time"). Nearest neighbour is for FAST_FRAMES in a row and on.
 */
#define SETTLE_MS       40
#define FAST_FRAMES     2
static TUNABLE(uint32_t, gRefreshHz, "fb_hz", kFBRefreshHz);
/*
 * Boot-arg fb_ca_hz=N: the refresh rate told to CoreAnimation (IOMFBDisplayRefresh) when it is not to be fb_hz's. On
 * this system CoreAnimation draws at half the rate it is told unless something asks it for more: told 120 it gave 60
 * (tools/frames.py: frames every 16.7 ms, with or without CADisableMinimumFrameDurationOnPhone, CA_FORCE_120HZ and
 * CA_ENABLE_HIGH_FRAME_RATE_RESTRICTION=0, 30 October). The refreshes themselves still come at fb_hz.
 */
static TUNABLE(uint32_t, gCARefreshHz, "fb_ca_hz", 0);
static TUNABLE(uint32_t, gOnTheBeat, "fb_beat", 1);
/*
 * Boot-arg fb_threads=N (1 to 8): so many processors scale a frame onto the panel together (see
 * drawRows()). Three by default: a frame is in the panel's memory 3 ms after its turn instead of 9
 * to 10 (the phone, 15 October; fb_threads=1 is how it was).
 */
static TUNABLE(uint32_t, gThreads, "fb_threads", 3);
/*
 * Boot-arg fb_pri=N: the scheduling priority of the threads that put frames on the panel (the presenter and its
 * helpers); 0 is the kernel's default for its threads. By default 92 (BASEPRI_PREEMPT): at the kernel's they lost the
 * processors to the window server's own real-time threads under load, and a frame took 3.6 ms to put on the panel
 * as a rule but 10.9 for one in ten (touch_lat=1, 30 October), more than the whole of a refresh at 120 Hz.
 */
static TUNABLE(uint32_t, gThreadPriority, "fb_pri", 92);
extern "C" kern_return_t kernel_thread_start_priority(thread_continue_t continuation, void * parameter, integer_t priority,
    thread_t * new_thread);
/* a thread of the panel's, at fb_pri */
static kern_return_t
panel_thread_start(thread_continue_t continuation, void * parameter, thread_t * thread)
{
	if (gThreadPriority >= 1 && gThreadPriority <= 95) {
		return kernel_thread_start_priority(continuation, parameter, (integer_t) gThreadPriority, thread);
	}
	return kernel_thread_start(continuation, parameter, thread);
}
/* kern.hakios.fb_surface: the IOSurface on the panel, for a picture of what is there (SpringBoard's wallpaper_freeze=1) */
SYSCTL_DECL(_kern_hakios);
static uint32_t gShownSurface;
SYSCTL_UINT(_kern_hakios, OID_AUTO, fb_surface, CTLFLAG_RD | CTLFLAG_LOCKED, &gShownSurface, 0, "the IOSurface last put on the panel");

#define SWAP_QUEUE              2                       /* frames that may wait for the panel at most (fb_queue) */
static TUNABLE(uint32_t, gQueue, "fb_queue", 2);
static inline unsigned
swapQueue(void)
{
	return gQueue >= 1 && gQueue <= SWAP_QUEUE ? gQueue : 1;
}
/*
 * Boot-arg touch_lat=1: a line for every swap handed over ("tl: s ID at US") and for every frame
 * put on the panel ("tl: v ID ready US shown US done US": the GPU done with it, its beat come, the
 * pixels in the panel's memory), in microseconds of mach_absolute_time, for measuring how long a
 * touch takes to show (tools/latency.py; the touch's own lines: drivers/input/hakios.input.c).
 */
static TUNABLE(uint32_t, gTouchLat, "touch_lat", 0);

static inline uint64_t
micros(uint64_t absolute)
{
	uint64_t ns;

	absolutetime_to_nanoseconds(absolute, &ns);
	return ns / 1000;
}

/*
 * Boot-arg fb_measure=1: how often the panel is really refreshed. The boot loader leaves the display controller running
 * and this driver only writes into the memory it scans, so fb_hz says how often frames are made, not how often the
 * panel shows one. The frame counter of the controller's DSI interface (SM7325's DPU: INTF_1 at 0x0ae36000,
 * INTF_FRAME_COUNT at 0xac, as Linux's catalogue for sc7280 has them) is read twice, a second apart, and the
 * difference printed. Reads only, once, a minute after the driver starts (what the kernel says in its first minute
 * does not come back with the phone's log), in a thread of its own; off by default.
 */
static TUNABLE(uint32_t, gMeasure, "fb_measure", 0);
#define DPU_SC7280_INTF1        0x0ae36000UL            /* SM7325 (sc7280): INTF_1, what the panel of redwood is on */
#define INTF_TIMING_ENGINE_EN   0x000
#define INTF_FRAME_COUNT        0x0ac
#define INTF_LINE_COUNT         0x0b0                   /* the line the interface is scanning (Linux's dpu_hw_intf.c) */
/*
 * Boot-arg fb_beam=0: frames written to the panel's memory whenever their beat comes, as before. The panel reads the
 * very memory this driver writes (one buffer, and it takes the scan 8.3 ms to read it, this driver 3 to write it): a
 * frame written across the line being read came out torn, a piece of the last frame and a piece of this one, moving
 * bands with doubled icons and text wherever something moved (3 November, seen on the phone and in screenshots).
 * Now each thread's share of the rows waits for the scan to have passed it and is written behind the line being read,
 * in time for the next scan to read all of the new frame: that scan shows the whole frame, nothing is ever read half
 * written. The line comes from the interface's own counter; reads only. It is looked at a minute after the driver
 * starts, with fb_measure's reads, and if it does not count as a line counter should, frames stay on their beat.
 */
static TUNABLE(uint32_t, gBeam, "fb_beam", 1);
extern "C" vm_offset_t ml_io_map(vm_offset_t phys_addr, vm_size_t size);
static inline uint32_t refreshHz(void);

/*
 * Boot-arg fb_intf=PHYSICAL: the registers of the display interface the panel is on, for a port. Without it the SoC the kernel
 * was configured for says (hakios_kver, CONFIG_SOC): SM7325's address read on another SoC is somebody else's registers, or an
 * abort a minute after boot, so on a SoC not known here nothing is read and frames stay on their beat.
 */
static TUNABLE(uint64_t, gIntfPhysical, "fb_intf", 0);

/* Opt-in SDM845 diagnostics, independent of fb_beam: never used to schedule a frame.
 * No TE/CTL/IRQ writes, no new waits, no change to the GPU timeout's existing policy.
 * Sample every copy; print the first eight, every Nth, and a bounded number of anomalies.
 * start/secs are diagnostic window seconds after this driver's start, not display delays. */
/* Boot-arg fb_pp_diag=1: opt-in read-only SDM845 PINGPONG and surface-fence diagnostics. */
static TUNABLE(uint32_t, gPPDiag, "fb_pp_diag", 0);
/* Boot-arg fb_pp_start=N: diagnostic window start in seconds after driver startup. */
static TUNABLE(uint32_t, gPPStart, "fb_pp_start", 60);
/* Boot-arg fb_pp_secs=N: diagnostic window length in seconds (1 to 600). */
static TUNABLE(uint32_t, gPPSeconds, "fb_pp_secs", 300);
/* Boot-arg fb_pp_every=N: print every Nth sampled frame (1 to 600), plus bounded anomalies. */
static TUNABLE(uint32_t, gPPEvery, "fb_pp_every", 60);

/* Boot-arg fb_timeline=1: bounded binary RAM timeline, exported after return with oem displaytrace. */
static TUNABLE(uint32_t, gTimeline, "fb_timeline", 0);
/* Boot-arg fb_trace_mb=N: timeline capacity in MiB (8 to 128), never overwrites old records. */
static TUNABLE(uint32_t, gTraceMB, "fb_trace_mb", 64);
/* Boot-arg fb_trace_us=N: read-only hardware sampling interval in microseconds (1000 to 100000). */
static TUNABLE(uint32_t, gTraceUS, "fb_trace_us", 1000);
static struct hkdt_header * gDisplayTrace;
static uint32_t gTraceCopySerial;
/* Boot-arg fb_target_copy=1: select CPU-only staging and target copy policy (0 legacy, 1 full, 2 pixel damage). */
static TUNABLE(uint32_t, gTargetCopy, "fb_target_copy", 0);
/* Boot-arg fb_flip=2: SDM845 DPU 4.0 splash double-buffer flip (0 off; 2 splash slot0/slot1, mutually exclusive with fb_target_copy). */
static TUNABLE(uint32_t, gFlip, "fb_flip", 0);
static vm_offset_t gFlipMdss;
static struct hkdf_state gFlipState;
static struct hkdf_first_latch gFirstFlipLatch;
/* Boot-arg fb_dcs=N: SDM845 DSI0 brightness control (0 off, 1 read-only DSI0 survey, 2 DCS 0x51 write + 0x52 readback + kern.hakios_brightness). */
static TUNABLE(uint32_t, gDcs, "fb_dcs", 0);
/* Boot-arg fb_rows=1: four-way scalar FNV row hashing & dual-buffer dirty band updates (0 off). */
static TUNABLE(uint32_t, gRows, "fb_rows", 0);
static struct hkdr_state gRowsState;
static vm_offset_t gDcsDsi;
static uint8_t *gDcsCmdVa;
static IOLock *gDcsLock;
static struct hkdcs_state gDcsState;
static uint64_t gTargetPresentSerial;
static uint32_t gTargetExternalEpoch, gTargetExternalWriters;
extern "C" uint64_t loader_display_trace[3];

bool
MiniDisplayTraceEnabled(void)
{
	return gTimeline == 1 && gPPDiag == 1;
}

bool
MiniDisplayTraceActive(void)
{
	struct hkdt_header * h = __atomic_load_n(&gDisplayTrace, __ATOMIC_ACQUIRE);
	return h != NULL && __atomic_load_n(&h->state, __ATOMIC_ACQUIRE) == 1;
}

void
MiniDisplayTraceAppend(struct hkdt_record * r)
{
	struct hkdt_header * h = __atomic_load_n(&gDisplayTrace, __ATOMIC_ACQUIRE);
	if (h == NULL || __atomic_load_n(&h->state, __ATOMIC_ACQUIRE) != 1) {
		return;
	}
	uint64_t slot = __atomic_fetch_add(&h->reserved_records, 1, __ATOMIC_RELAXED);
	if (slot >= h->capacity) {
		__atomic_fetch_add(&h->dropped_records, 1, __ATOMIC_RELAXED);
		__atomic_fetch_or(&h->flags, HKDT_FULL, __ATOMIC_RELAXED);
		return;
	}
	if (r->begin_us == 0) {
		r->begin_us = micros(mach_absolute_time());
	}
	if (r->end_us == 0) {
		r->end_us = micros(mach_absolute_time());
	}
	struct hkdt_record * out = (struct hkdt_record *) ((uint8_t *) h + HKDT_HEADER_BYTES) + slot;
	/* A preempted producer leaves sequence=0; the decoder reports the hole, never fabricates an event.
	 * No spinlock: a panic/return cannot deadlock on a producer halted on another core. */
	memcpy((uint8_t *) out + sizeof(out->sequence), (uint8_t *) r + sizeof(r->sequence),
	    sizeof(*r) - sizeof(r->sequence));
	__atomic_store_n(&out->sequence, slot + 1, __ATOMIC_RELEASE);
	__atomic_fetch_add(&h->committed_records, 1, __ATOMIC_RELAXED);
}

static void
displayTraceFreeze(uint32_t flags)
{
	struct hkdt_header * h = __atomic_load_n(&gDisplayTrace, __ATOMIC_ACQUIRE);
	if (h != NULL && __atomic_exchange_n(&h->state, 2, __ATOMIC_ACQ_REL) != 2) {
		h->end_us = micros(mach_absolute_time());
		__atomic_fetch_or(&h->flags, flags, __ATOMIC_RELAXED);
	}
}

extern "C" void
hakios_display_trace_quiesce(void)
{
	displayTraceFreeze(HKDT_EARLY_RETURN); /* no-op if the diagnostic window froze it already */
}

static void
quiesceFlip(const char * phase)
{
	vm_offset_t mdss = __atomic_load_n(&gFlipMdss, __ATOMIC_ACQUIRE);
	uint32_t restorePa = 0;

	if (mdss == 0 || !hkdf_mark_quiesce(&gFlipState, &restorePa)) {
		return;
	}
	volatile uint32_t *vig = (volatile uint32_t *)(mdss + HKDF_VIG0_OFF);
	volatile uint32_t *ctl = (volatile uint32_t *)(mdss + HKDF_CTL0_OFF);
	uint32_t before = vig[HKDF_VIG_SRC0_ADDR_OFF / 4];

	__asm__ volatile ("dsb sy" ::: "memory");
	vig[HKDF_VIG_SRC0_ADDR_OFF / 4] = restorePa;
	__asm__ volatile ("dsb sy" ::: "memory");
	ctl[HKDF_CTL_FLUSH_OFF / 4] = HKDF_CTL_FLUSH_VIG0;
	__asm__ volatile ("dsb sy" ::: "memory");
	uint64_t deadline;
	nanoseconds_to_absolutetime((uint64_t)HKDF_FLUSH_TIMEOUT_US * NSEC_PER_USEC, &deadline);
	deadline += mach_absolute_time();
	uint32_t flush = ctl[HKDF_CTL_FLUSH_OFF / 4];
	while ((flush & HKDF_CTL_FLUSH_VIG0) != 0 && mach_absolute_time() < deadline) {
		__asm__ volatile ("yield" ::: "memory");
		flush = ctl[HKDF_CTL_FLUSH_OFF / 4];
	}
	uint32_t readback = vig[HKDF_VIG_SRC0_ADDR_OFF / 4];
	bool restored = hkdf_verify_restore(&gFlipState, readback, flush);
	char line[176];
	snprintf(line, sizeof(line),
	    "\nfbflip: restore %s phase=%s before=%#x expected=%#x src0=%#x ctl_flush=%#x\n",
	    restored ? "PASS" : "FAIL", phase, before, restorePa, readback, flush);
	loader_log_line(line);
}

static void
logFirstFlipLatch(const struct hkdf_latch_sample * sample)
{
	char line[192];
	snprintf(line, sizeof(line), "\nfbflip: first latch %s observed_uptime_us=%lld counter_us=%llu src0=%#x expected=%#x\n",
	    sample->readback_pa == sample->expected_pa ? "PASS" : "FAIL", (long long)sample->uptime_us,
	    (unsigned long long)sample->counter_us, sample->readback_pa, sample->expected_pa);
	loader_log_line(line);
}

extern "C" void
hakios_display_flip_quiesce(void)
{
	/* The first latch can fall out of the circular console log before return. */
	const struct hkdf_latch_sample *sample = hkdf_read_first_latch(&gFirstFlipLatch);
	if (sample != NULL) {
		logFirstFlipLatch(sample);
	}
	quiesceFlip("loader-return");
}

static bool
dcsSendPacket(const uint8_t *packet, uint32_t len, uint32_t *usOut, uint32_t *statusOut, uint32_t *intrOut, uint32_t *ackOut)
{
	vm_offset_t dsi = __atomic_load_n(&gDcsDsi, __ATOMIC_ACQUIRE);
	if (dsi == 0 || gDcsCmdVa == NULL || gDcsState.cmd_pa == 0 || len == 0 || len > 64) {
		return false;
	}
	volatile uint32_t *reg = (volatile uint32_t *)dsi;
	memcpy(gDcsCmdVa, packet, len);
	__asm__ volatile ("dsb sy" ::: "memory");

	uint32_t intr = reg[HKDCS_REG_INTR_CTRL / 4];
	reg[HKDCS_REG_INTR_CTRL / 4] = (intr & HKDCS_INTR_MASK_KEEP) | HKDCS_INTR_CMD_DMA_DONE;
	reg[HKDCS_REG_DMA_BASE / 4] = gDcsState.cmd_pa;
	reg[HKDCS_REG_DMA_LEN / 4] = len;
	__asm__ volatile ("dsb sy" ::: "memory");

	uint64_t t0 = mach_absolute_time(), ns = 0;
	reg[HKDCS_REG_TRIG_DMA / 4] = 1u;
	__asm__ volatile ("dsb sy" ::: "memory");
	do {
		intr = reg[HKDCS_REG_INTR_CTRL / 4];
		absolutetime_to_nanoseconds(mach_absolute_time() - t0, &ns);
	} while ((intr & HKDCS_INTR_CMD_DMA_DONE) == 0 && ns < (uint64_t)HKDCS_DMA_TIMEOUT_US * NSEC_PER_USEC);

	if (usOut) *usOut = (uint32_t)(ns / NSEC_PER_USEC);
	if (statusOut) *statusOut = reg[HKDCS_REG_STATUS0 / 4];
	if (intrOut) *intrOut = intr;
	if (ackOut) *ackOut = reg[HKDCS_REG_ACK_ERR / 4];
	return (intr & HKDCS_INTR_CMD_DMA_DONE) != 0;
}

static bool
dcsWriteBrightnessLocked(uint32_t level, bool verbose)
{
	uint8_t pk[8];
	if (hkdcs_encode_brightness_51(level, pk) != HKDCS_OK) {
		return false;
	}
	uint32_t us = 0, st = 0, intr = 0, ack = 0;
	bool ok = dcsSendPacket(pk, 8, &us, &st, &intr, &ack);
	if (ok) {
		gDcsState.written = true;
		gDcsState.current_level = level;
		gDcsState.writes++;
	} else {
		gDcsState.errors++;
	}
	if (verbose || !ok) {
		IOLog("fbdcs: write 0x51 level=%u (%02x %02x): dma=%s %u us status=%#x intr=%#x ack=%#x\n",
		    level, pk[5], pk[6], ok ? "ok" : "TIMEOUT", us, st, intr, ack);
	}
	return ok;
}

static void
dcsReadBrightness52Locked(const char *tag)
{
	vm_offset_t dsi = __atomic_load_n(&gDcsDsi, __ATOMIC_ACQUIRE);
	if (dsi == 0) return;
	uint8_t maxPk[4], rdPk[4];
	hkdcs_encode_read_52(maxPk, rdPk);
	uint32_t us1 = 0, us2 = 0, st = 0, intr = 0, ack = 0;
	bool ok1 = dcsSendPacket(maxPk, 4, &us1, &st, &intr, &ack);
	bool ok2 = ok1 && dcsSendPacket(rdPk, 4, &us2, &st, &intr, &ack);
	uint64_t deadline;
	nanoseconds_to_absolutetime(2000ULL * NSEC_PER_USEC, &deadline);
	deadline += mach_absolute_time();
	while (mach_absolute_time() < deadline) {
		__asm__ volatile ("yield" ::: "memory");
	}
	volatile uint32_t *reg = (volatile uint32_t *)dsi;
	uint32_t r0 = reg[HKDCS_REG_RDBK0 / 4];
	uint32_t r1 = reg[HKDCS_REG_RDBK1 / 4];
	IOLog("fbdcs: read 0x52 (%s): ok=%u/%u rdbk0=%#010x rdbk1=%#010x ack=%#x status=%#x\n",
	    tag, ok1 ? 1u : 0u, ok2 ? 1u : 0u, r0, r1, reg[HKDCS_REG_ACK_ERR / 4], reg[HKDCS_REG_STATUS0 / 4]);
}

extern "C" void
hakios_display_dcs_quiesce(void)
{
	if (!gDcsState.enabled || !gDcsState.written) {
		return;
	}
	gDcsState.enabled = false;
	uint32_t restore = gDcsState.initial_level >= HKDCS_LEVEL_MIN && gDcsState.initial_level <= HKDCS_LEVEL_MAX
	    ? gDcsState.initial_level : HKDCS_LEVEL_DEFAULT;
	(void)dcsWriteBrightnessLocked(restore, false);
}

static int
hakios_brightness_sysctl(__unused struct sysctl_oid *oidp, __unused void *arg1, __unused int arg2, struct sysctl_req *req)
{
	int level = (int)gDcsState.current_level;
	int error = sysctl_handle_int(oidp, &level, 0, req);
	if (error != 0 || req->newptr == USER_ADDR_NULL) {
		return error;
	}
	if (!gDcsState.enabled || gDcsLock == NULL) {
		return ENXIO;
	}
	if (level < (int)HKDCS_LEVEL_MIN || level > (int)HKDCS_LEVEL_MAX) {
		return EINVAL;
	}
	IOLockLock(gDcsLock);
	bool ok = gDcsState.enabled && dcsWriteBrightnessLocked((uint32_t)level, gDcsState.writes < 8);
	IOLockUnlock(gDcsLock);
	return ok ? 0 : EIO;
}
SYSCTL_PROC(_kern, OID_AUTO, hakios_fb_brightness, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_ANYBODY | CTLFLAG_LOCKED, NULL, 0,
    hakios_brightness_sysctl, "I", "SDM845 OLED panel brightness 2..1023 (DCS 0x51, gated by fb_dcs=2)");

struct fb_pp_sample {
	uint64_t begin, end;
	uint32_t irq, irq2, enable, enable2, ctlStart[5];
	uint32_t count[4], line[4];
};

static vm_offset_t
panelInterface(void)
{
	char version[128] = "";
	uint64_t physical = gIntfPhysical;

	if (physical == 0 && PE_parse_boot_argn("hakios_kver", version, sizeof(version)) && strnstr(version, "-sc7280-", sizeof(version)) != NULL) {
		physical = DPU_SC7280_INTF1;
	}
	return physical != 0 ? ml_io_map((vm_offset_t) (physical & ~0x3fffULL), 0x4000) + (vm_offset_t) (physical & 0x3fffULL) : 0;
}

static void
measurePanel(__unused void * arg, __unused wait_result_t wr)
{
	vm_offset_t intf;
	uint32_t on, first, second;

	IOSleep(60000);
	intf = panelInterface();
	if (intf == 0) {
		IOLog("MiniIOMobileFramebuffer: fb_measure: no display interface known for this SoC (fb_intf=)\n");
		return;
	}
	on = *(volatile uint32_t *)(intf + INTF_TIMING_ENGINE_EN);
	first = *(volatile uint32_t *)(intf + INTF_FRAME_COUNT);
	IOSleep(1000);
	second = *(volatile uint32_t *)(intf + INTF_FRAME_COUNT);
	IOLog("MiniIOMobileFramebuffer: the panel: DSI interface's timing engine %s, %u refreshes in one second "
	    "(frames are made at %u a second: fb_hz)\n", (on & 1) ? "on" : "OFF", second - first, refreshHz());
}

static inline uint32_t
refreshHz(void)
{
	return gRefreshHz >= 1 && gRefreshHz <= 240 ? gRefreshHz : kFBRefreshHz;
}
static inline uint32_t
recStep(void)
{
	return gRecStep >= 2 && gRecStep <= 8 ? gRecStep : 3;
}
#define REC_STEP        recStep()

struct rec_header {
	char     magic[8];              /* "RWREC003" */
	uint32_t width, height;
	uint32_t frames;
	uint32_t oldest;                /* the place of the oldest frame (rec_ring; 0 until the memory has once been full) */
	uint64_t began;                 /* when the first frame was recorded, in nanoseconds of the kernel's time */
};
struct rec_frame {
	uint64_t nanoseconds;           /* since the first frame of the recording */
};

extern "C" uint64_t loader_recording[3];        /* { physical address, bytes, kernel address }: osfmk/arm64/loader_return.c */

static uint32_t
swapWord(const uint8_t * swap, unsigned offset)
{
	uint32_t value;

	memcpy(&value, swap + offset, sizeof(value));
	return value;
}

/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */

struct RowJob;

class IOMobileFramebuffer : public IOService
{
	OSDeclareDefaultStructors(IOMobileFramebuffer);

public:
	IOLock *        fLock;
	uint8_t *       fBase;                  /* the boot framebuffer: the panel */
	uint32_t        fPanelWidth, fPanelHeight, fRowBytes;
	uint32_t        fWidth, fHeight;        /* the display as user space sees it */
	MiniIOSurface * fDefaultSurface;
	uint32_t        fSwapID;
	uint32_t        fSwapsShown;
	uint32_t        fLayersShown;           /* which layers the last swap had a surface in */
	bool            fGraphics;              /* the text console has been told to stop */
	/*
	 * A frame goes to the panel when the GPU is done with it: a thread of ours waits for that
	 * and copies it there, and whoever made the frame is back at the next one meanwhile. One
	 * frame waits at a time: the swap after it is held, in SwapEnd, until this one is being
	 * copied to the panel. Whoever draws is so at most two frames ahead of the panel, and
	 * needs a third surface to be that: CoreAnimation makes itself a new one for every frame.
	 * By default two frames may wait (boot-arg fb_queue=1: one, as before): CoreAnimation draws on a
	 * clock of its own, and a SwapEnd held past its next tick makes that tick late, the clock going
	 * on from there (rc.jobs.fps: 28% of the frames over 16.7 ms with two, 33% with one).
	 */
	IOLock *        fSwapLock;              /* around the next five */
	uint8_t         fSwap[SWAP_QUEUE][SWAP_SIZE];   /* the swaps on their way to the panel (fb_queue), from fSwapFirst on */
	MiniIOSurface * fSwapSurfaces[SWAP_QUEUE][SWAP_LAYERS]; /* ... their surfaces, held from SwapEnd on: their maker may let go of them */
	uint32_t        fSwapDrawn[SWAP_QUEUE][SWAP_LAYERS]; /* diagnostic enqueue fence, not a new synchronization primitive */
	struct minisurf_lease fSwapLease[SWAP_QUEUE][SWAP_LAYERS];
	bool fSourceFrameShown;
	const struct minisurf_lease *fActiveSourceLease;
	uint8_t *fTargetStage, *fTargetPrevious; /* CPU-only; NEVER programmed into SSPP */
	uint64_t fTargetBytes, fTargetPresentID, fTargetWriteGeneration;
	uint32_t fTargetPolicy, fTargetReason, fTargetEpoch, fTargetHistoryEpoch;
	bool fTargetActive, fTargetHistoryValid;
	void targetInit(void);
	void targetBegin(void);
	void targetCommit(bool validSource);
	void targetEvent(uint32_t type, struct hktc_rect rect, uint32_t reason);
	void targetGeometry(MiniIOSurface *s, const struct RowJob *job, int32_t dx, int32_t dy, int32_t dw, int32_t dh,
	    uint32_t phase = HKDT_GEOM_APPLIED);
	IOMemoryDescriptor * fFlipSlot1Desc;
	IOMemoryMap *        fFlipSlot1Map;
	uint8_t *            fFlipSlotBase[2];
	uint64_t             fFlipReportAt;
	void flipInit(void);
	void flipBegin(void);
	void flipCommit(bool validFrame);
	uint8_t *flipOutputBase(void);
	IOMemoryDescriptor * fDcsCmdDesc;
	IOMemoryMap *        fDcsCmdMap;
	void dcsInit(void);
	uint64_t             fRowsReportAt;
	bool                 fRowsSingleLayer;
	bool                 fRowsFrameSkipped;
	uint64_t        fPPDiagEpoch;
	vm_offset_t     fPPDiagMap;
	bool            fPPDiagTried, fPPDiagStopped;
	uint32_t        fPPDiagFrames, fPPDiagTimeouts, fPPDiagChanged, fPPDiagPending, fPPDiagAnomalyLogs;
	bool ppDiagActive(void);
	void ppDiagConfig(void);
	void ppDiagSample(struct fb_pp_sample * sample);
	void ppDiagPrint(uint32_t swapID, const char * phase, const struct fb_pp_sample * sample);
	vm_offset_t fTraceDSI;
	uint32_t fTraceDSIMajor, fTraceDSIMinor, fTraceSwap, fTraceLayer;
	bool fTraceDSIValid;
	void traceInit(void);
	void traceStart(void);
	void traceHardware(uint32_t type);
	static void traceSamplerMain(void * self, wait_result_t result);
	unsigned        fSwapFirst, fSwapsWaiting;
	/*
	 * ... and not whenever the GPU happens to be done, but on a beat of the refresh rate
	 * (boot-arg fb_beat=0: at once): frames then follow each other at an even pace whatever
	 * each took to draw, as long as there is one for every beat. The beat is this driver's own.
	 * (CoreAnimation does not go by the refresh notifications of this driver -- it never asks
	 * for them -- but by a clock of its own at the rate it reads here; and where the panel's
	 * scan is nobody can read: the display block's register clock is off.) It starts with a
	 * frame that comes later than a beat and a half after the one before -- the first after a
	 * pause, or every one of a renderer that does not keep up, the software one: such a frame
	 * is shown at once, a beat would only make it later still -- and gives way by an eighth of
	 * what a frame is early or late, so that frames are ready some six milliseconds before
	 * their beat: neither a slow one nor a quick one then lands on the wrong side of it.
	 */
	uint64_t        fBeat;                  /* the beat the last frame was shown on */
	vm_offset_t     fBeamIntf;              /* fb_beam: the DSI interface's registers, once they were seen to count */
	uint32_t        fBeamLines;             /* ... lines of a scan, blanking included */
	uint64_t        fBeamPeriod;            /* ... how long a scan takes */
	uint64_t        fBeamScan;              /* ... when the scan that shows the frame being written begins */
	uint64_t        fBeamShare;             /* ... how long a thread's share of the rows takes to write */
	uint32_t        fStatScans, fStatScansMissed;   /* ... frames in time for the next scan, and those that were not */
	/* ... for each thread's share of the rows: how many, their time, begun after the scan reached them or not done before it left them, and done after it reached them */
	uint64_t        fStatShareTime[8];
	uint32_t        fStatShares[8], fStatShareTorn[8], fStatShareClose[8];
	uint32_t        fStatSettleReused;      /* ... frames not drawn again filtered: the GPU had their surface for the next frame */
	uint64_t        fReady;                 /* when the last frame was ready to be shown */
	uint32_t        fStatOnBeat;            /* frames that waited for a refresh, and for how long together */
	uint32_t        fStatSettled;           /* frames drawn again, filtered, once they stood still (fb_filter=2) */
	uint64_t        fStatBeatWait;
	uint32_t        fStatSurfaces[8];       /* the first different surfaces the bottom layer was given */
	uint32_t        fStatHeld, fStatLost;   /* swaps that waited for the one before; that gave up waiting */
	uint64_t        fSwapTime;              /* when the last swap was handed over */
	uint32_t        fStatSwapsLate;         /* swaps that came more than a refresh and a quarter after the one before (and no pause) */
	uint64_t        fStatWaiting;           /* how long frames waited for the GPU here */
	/* how the display is doing: frames and time spent drawing them here since fStatSince */
	uint32_t        fStatFrames;
	uint64_t        fStatSince, fStatDrawing;
	/* ... and how evenly: the time from each frame to the next, counted by the millisecond (the last count: longer) */
	uint64_t        fLastFrame;
	uint32_t        fFrameTimes[FRAME_TIMES + 1], fFramePauses, fFrameLongest;
	/* boot-arg fb_diff=1: which pixels of the panel each frame changed (it costs: the panel's memory is slow to read) */
	bool            fDiff;
	uint64_t        fDiffPixels;
	uint32_t        fDiffLeft, fDiffTop, fDiffRight, fDiffBottom;
	/* the screen recording, if one was asked for */
	uint32_t *      fColumn;                /* drawLayer(): source column for every panel column */
	uint16_t *      fColumnWeight;          /* ... with fb_filter: how much of the column after it, of 256 */
	uint32_t *      fBlendRow;              /* ... and a row of the picture blended from two (fBlendRowSize pixels) */
	uint32_t        fBlendRowSize;
	uint8_t *       fRecBase;
	uint64_t        fRecSize, fRecUsed;
	uint64_t        fFirstFrame, fRecFirst; /* when the first frame was shown, and the first recorded */
	bool            fRecDone;
	bool            fRecWrapped;            /* (rec_ring) the memory has been full once: frames go over the oldest */
	uint64_t        fRecCost, fRecCostMax;  /* what copying the recorded frames took (mach_absolute_time), and the worst */
	uint32_t        fRecCosted;             /* ... of how many frames: a line every 120 */

	virtual bool start(IOService * provider) APPLE_KEXT_OVERRIDE;
	void publishModes(void);
	void publishRefresh(void);
	MiniIOSurface * defaultSurface(void);
	void present(const uint8_t * swap);
	void show(const uint8_t * swap, MiniIOSurface ** surfaces, const uint32_t * queuedDrawn, struct minisurf_lease *leases);
	void settle(const uint8_t * swap, MiniIOSurface ** surfaces, const uint32_t *expectedDrawn);
	bool fSettling;                 /* drawing the last frame again, filtered (fb_filter=2) */
	bool fFilterFrame;              /* this frame came slowly: filtered as it is (fb_filter=2) */
	void presenter(void);
	static void presenterMain(void * self, wait_result_t result);
	void reportFrameTimes(void);
	void drawLayer(MiniIOSurface * s, const int32_t * src, const int32_t * dst);
	void drawRows(const struct RowJob * job, int32_t y0, int32_t y1, uint32_t * blendRow);
	static void helperMain(void * self, wait_result_t result);
	static void beamProbeMain(void * self, wait_result_t result);
	void beamProbe(void);
	uint64_t beamNextScan(uint64_t now);
	void beamWait(const struct RowJob * job, int32_t lastRow);
	void beamShareDone(const struct RowJob * job, unsigned share, int32_t firstRow, int32_t lastRow, uint64_t began);
	/* the scaling shared out (fb_threads): fThreads drawers, the presenter and fThreads - 1 helpers */
	unsigned        fThreads;
	IOLock *        fHelperLock;
	const struct RowJob * fHelperJob;
	uint64_t        fHelperGeneration;
	unsigned        fHelpersBusy, fHelpersStarted;
	uint32_t *      fHelperBlend[7];
	void record(MiniIOSurface * s);
	virtual IOReturn setProperties(OSObject * properties) APPLE_KEXT_OVERRIDE;
};

OSDefineMetaClassAndStructors(IOMobileFramebuffer, IOService);

static void
dcsApplyNormalizedLevel(uint32_t dbv, const char *src)
{
	if (dbv < HKDCS_LEVEL_MIN) dbv = HKDCS_LEVEL_MIN;
	if (dbv > HKDCS_LEVEL_MAX) dbv = HKDCS_LEVEL_MAX;
	if (gDcsLock == NULL || !gDcsState.enabled) {
		return;
	}
	IOLockLock(gDcsLock);
	if (dbv != gDcsState.current_level) {
		static uint32_t blLogged;
		bool verbose = blLogged < 8;
		if (verbose) blLogged++;
		bool ok = dcsWriteBrightnessLocked(dbv, verbose);
		if (verbose) {
			IOLog("fbdcs: %s -> dbv=%u ok=%u\n", src, dbv, ok ? 1u : 0u);
		}
	}
	IOLockUnlock(gDcsLock);
}

static uint32_t
dcsNits16ToDbv(uint64_t nits16)
{
	/* 16.16 fixed-point nits (0..500 << 16) -> DBV 2..1023 */
	uint64_t millinits = (nits16 * 1000ULL) >> 16;
	if (millinits < 2000ULL) millinits = 2000ULL;
	if (millinits > 500000ULL) millinits = 500000ULL;
	return (uint32_t)(HKDCS_LEVEL_MIN + ((millinits - 2000ULL) * (HKDCS_LEVEL_MAX - HKDCS_LEVEL_MIN)) / (500000ULL - 2000ULL));
}

class AppleARMBacklight : public IOService
{
	OSDeclareDefaultStructors(AppleARMBacklight);
public:
	void publishBrightness(uint32_t dbv);
	virtual IOReturn setProperties(OSObject * properties) APPLE_KEXT_OVERRIDE;
};

static AppleARMBacklight *gDcsBacklight;
static IOService *gDcsBacklightParent;
static uint32_t gDcsBacklightPublished;

OSDefineMetaClassAndStructors(AppleARMBacklight, IOService);

void
AppleARMBacklight::publishBrightness(uint32_t dbv)
{
	OSDictionary *params = OSDictionary::withCapacity(1);
	OSDictionary *bright = OSDictionary::withCapacity(3);
	OSNumber *nMin = OSNumber::withNumber(0ULL, 32);
	OSNumber *nMax = OSNumber::withNumber(65536ULL, 32);
	uint64_t frac = ((uint64_t)(dbv > HKDCS_LEVEL_MIN ? dbv - HKDCS_LEVEL_MIN : 0) * 65536ULL) /
	    (HKDCS_LEVEL_MAX - HKDCS_LEVEL_MIN);
	if (frac > 65536ULL) frac = 65536ULL;
	OSNumber *nVal = OSNumber::withNumber(frac, 32);
	if (params != NULL && bright != NULL && nMin != NULL && nMax != NULL && nVal != NULL) {
		bright->setObject("min", nMin);
		bright->setObject("max", nMax);
		bright->setObject("value", nVal);
		params->setObject("brightness", bright);
		setProperty("IODisplayParameters", params);
	}
	OSSafeReleaseNULL(params);
	OSSafeReleaseNULL(bright);
	OSSafeReleaseNULL(nMin);
	OSSafeReleaseNULL(nMax);
	OSSafeReleaseNULL(nVal);
}

IOReturn
AppleARMBacklight::setProperties(OSObject * properties)
{
	OSDictionary *dict = OSDynamicCast(OSDictionary, properties);
	if (dict == NULL) {
		return kIOReturnSuccess;
	}
	OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("brightness"));
	if (n == NULL) {
		if (OSDictionary *params = OSDynamicCast(OSDictionary, dict->getObject("IODisplayParameters"))) {
			if (OSDictionary *b = OSDynamicCast(OSDictionary, params->getObject("brightness"))) {
				n = OSDynamicCast(OSNumber, b->getObject("value"));
			}
		}
	}
	if (n != NULL) {
		uint64_t v = n->unsigned64BitValue();
		if (v > 65536ULL) v = 65536ULL;
		/* Perceptual gamma (~2.0) mapping 0..65536 -> DBV 2..1023 */
		uint64_t dbv = HKDCS_LEVEL_MIN + ((v * v) * (HKDCS_LEVEL_MAX - HKDCS_LEVEL_MIN)) / (65536ULL * 65536ULL);
		dcsApplyNormalizedLevel((uint32_t)dbv, "AppleARMBacklight:brightness");
		publishBrightness((uint32_t)dbv);
		return kIOReturnSuccess;
	}
	/* Ignore 0 nits: iOS 16 backboardd sends 0 for nits keys alongside real "brightness" when no nits table exists. */
	if ((n = OSDynamicCast(OSNumber, dict->getObject("brightness-nits"))) != NULL && n->unsigned64BitValue() != 0) {
		uint32_t dbv = dcsNits16ToDbv(n->unsigned64BitValue());
		dcsApplyNormalizedLevel(dbv, "AppleARMBacklight:brightness-nits");
		publishBrightness(dbv);
	}
	return kIOReturnSuccess;
}

IOReturn
IOMobileFramebuffer::setProperties(OSObject * properties)
{
	OSDictionary *dict = OSDynamicCast(OSDictionary, properties);
	if (dict != NULL) {
		if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("IOMFBBrightnessLevel"))) {
			if (n->unsigned64BitValue() != 0) {
				dcsApplyNormalizedLevel(dcsNits16ToDbv(n->unsigned64BitValue()), "IOMFB:IOMFBBrightnessLevel");
			}
			return kIOReturnSuccess;
		}
	}
	return IOService::setProperties(properties);
}

static void
setNumber(OSDictionary * dict, const char * key, uint64_t value)
{
	OSNumber * n = OSNumber::withNumber(value, 32);

	if (n != NULL) {
		dict->setObject(key, n);
		n->release();
	}
}

/*
 * The modes of the display, the way CoreAnimation reads them (the properties TimingElements
 * and ColorElements; without a mode it draws nothing). One timing, the panel's size at
 * 60 Hz (boot-arg fb_hz=N: at N), with one colour mode, 8-bit RGB. The identifiers are what "the current mode"
 * (block 0x40) answers with.
 */
#define kFBTimingID     1
#define kFBColorID      1

/*
 * The refresh the window server clocks its frames by: the property IOMFBDisplayRefresh, a dictionary of the shortest
 * interval between refreshes, the longest, and the step between them (QuartzCore, windowserver-apple-display.cpp:
 * displayMinRefreshInterval, displayRefreshStepMachTime; CoreMedia's FPSupport: displayMaxRefreshInterval,
 * displayRefreshStep). Without it CoreAnimation takes a built-in panel for a 60 Hz one whatever its timing says: the
 * mode it makes is "internal_panel (fixed)" at 60, UIScreen's maximumFramesPerSecond is 60, and frames came at 60 on
 * the 120 Hz panel (userland/src/fps_info.m, 30 October).
 * The intervals are in units of 2^-32 of a second (32.32 fixed point), not in mach_absolute_time's: given 1/120 s in
 * the phone's ticks (160000 of 19.2 MHz) CoreAnimation answered a refresh rate of 26844 a second, which is
 * 2^32 / 160000. Only the step whose name says MachTime is in ticks. This panel does not vary its rate, so all of
 * them are the one interval, fb_hz's.
 */
void
IOMobileFramebuffer::publishRefresh(void)
{
	OSDictionary * refresh = OSDictionary::withCapacity(4);
	uint32_t told = gCARefreshHz >= 1 && gCARefreshHz <= 480 ? gCARefreshHz : refreshHz();
	uint64_t interval = (1ULL << 32) / told, ticks;

	if (refresh == NULL) {
		return;
	}
	nanoseconds_to_absolutetime(NSEC_PER_SEC / told, &ticks);
	setNumber(refresh, "displayMinRefreshInterval", interval);
	setNumber(refresh, "displayMaxRefreshInterval", interval);
	setNumber(refresh, "displayRefreshStep", interval);
	setNumber(refresh, "displayRefreshStepMachTime", ticks);
	setProperty("IOMFBDisplayRefresh", refresh);
	refresh->release();
	IOLog("MiniIOMobileFramebuffer: IOMFBDisplayRefresh: %u Hz (the panel: %u), an interval of %llu (2^-32 s), %llu ticks\n",
	    told, refreshHz(), interval, ticks);
}

void
IOMobileFramebuffer::publishModes(void)
{
	OSDictionary * timing = OSDictionary::withCapacity(8);
	OSDictionary * horizontal = OSDictionary::withCapacity(4);
	OSDictionary * vertical = OSDictionary::withCapacity(4);
	OSDictionary * color = OSDictionary::withCapacity(8);
	OSArray * timings = OSArray::withCapacity(1);
	OSArray * colors = OSArray::withCapacity(1);
	const uint32_t rate = refreshHz() << 16;                /* 16.16 fixed point */

	if (timing == NULL || horizontal == NULL || vertical == NULL || color == NULL || timings == NULL || colors == NULL) {
		return;
	}
	setNumber(color, "ID", kFBColorID);
	setNumber(color, "PixelEncoding", 0);                   /* RGB 4:4:4 */
	setNumber(color, "Depth", 8);
	setNumber(color, "Colorimetry", 1);
	setNumber(color, "EOTF", 1);
	setNumber(color, "DynamicRange", 0);
	setNumber(color, "Score", 1);
	color->setObject("IsVirtual", kOSBooleanFalse);
	colors->setObject(color);

	setNumber(horizontal, "Active", fWidth);
	setNumber(horizontal, "Total", fWidth);
	setNumber(horizontal, "SyncRate", rate);
	setNumber(horizontal, "PreciseSyncRate", rate);
	setNumber(vertical, "Active", fHeight);
	setNumber(vertical, "Total", fHeight);
	setNumber(vertical, "SyncRate", rate);
	setNumber(vertical, "PreciseSyncRate", rate);
	setNumber(timing, "ID", kFBTimingID);
	setNumber(timing, "Score", 1);
	timing->setObject("IsVirtual", kOSBooleanFalse);
	timing->setObject("IsOverscanned", kOSBooleanFalse);
	timing->setObject("HorizontalAttributes", horizontal);
	timing->setObject("VerticalAttributes", vertical);
	timing->setObject("ColorModes", colors);
	timings->setObject(timing);

	setProperty("TimingElements", timings);
	setProperty("ColorElements", colors);
	publishRefresh();
	OSSafeReleaseNULL(timings);
	OSSafeReleaseNULL(colors);
	OSSafeReleaseNULL(timing);
	OSSafeReleaseNULL(horizontal);
	OSSafeReleaseNULL(vertical);
	OSSafeReleaseNULL(color);
}

bool
IOMobileFramebuffer::start(IOService * provider)
{
	thread_t thread;

	if (!IOService::start(provider)) {
		return false;
	}
	if (vinfo.v_baseaddr == 0 || vinfo.v_width == 0 || vinfo.v_height == 0 || vinfo.v_depth != 32) {
		IOLog("MiniIOMobileFramebuffer: no usable boot framebuffer (%ux%u, depth %u)\n", vinfo.v_width, vinfo.v_height,
		    vinfo.v_depth);
		return false;
	}
	if (gBeam != 0 && kernel_thread_start(beamProbeMain, this, &thread) == KERN_SUCCESS) {
		thread_set_thread_name(thread, "the panel's scan: looked at");
		thread_deallocate(thread);
	}
	if (gMeasure && kernel_thread_start(measurePanel, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	}
	fPPDiagEpoch = mach_absolute_time();
	fLock = IOLockAlloc();
	fSwapLock = IOLockAlloc();
	if (panel_thread_start(&IOMobileFramebuffer::presenterMain, this, &thread) != KERN_SUCCESS) {
		IOLog("MiniIOMobileFramebuffer: no thread to put frames on the panel with\n");
		return false;
	}
	thread_set_thread_name(thread, "frames to the panel");
	thread_deallocate(thread);
	fThreads = gThreads >= 1 && gThreads <= 8 ? gThreads : 1;
	fHelperLock = IOLockAlloc();
	for (unsigned i = 0; i + 1 < fThreads; i++) {
		if (panel_thread_start(&IOMobileFramebuffer::helperMain, this, &thread) != KERN_SUCCESS) {
			fThreads = i + 1;
			break;
		}
		thread_set_thread_name(thread, "frames to the panel: a helper");
		thread_deallocate(thread);
	}
	fBase = (uint8_t *) vinfo.v_baseaddr;
	fPanelWidth = vinfo.v_width;
	fPanelHeight = vinfo.v_height;
	fRowBytes = vinfo.v_rowbytes;
	fWidth = gFBWidth ? gFBWidth : fPanelWidth;
	fHeight = gFBHeight ? gFBHeight : fPanelHeight;
	if (gFBScale != 0 && gFBScale != kFBDefaultScale) {
		static const char * const places[][2] = { { "/chosen", "display-scale" }, { "/product", "artwork-scale-factor" } };
		uint32_t scale = gFBScale;

		if (gFBSubtype == 0) {
			fWidth = kFBPointsWide * scale;
			fHeight = kFBPointsHigh * scale;
		} else {
			IORegistryEntry * product = IORegistryEntry::fromPath("/product", gIODTPlane);
			uint32_t subtype = gFBSubtype;

			if (product != NULL) {
				product->setProperty("artwork-device-subtype", &subtype, sizeof(subtype));
				product->release();
			}
		}
		/* what the loader's device tree says about the scale is where MobileGestalt has it from */
		for (unsigned i = 0; i < sizeof(places) / sizeof(places[0]); i++) {
			IORegistryEntry * node = IORegistryEntry::fromPath(places[i][0], gIODTPlane);

			if (node != NULL) {
				node->setProperty(places[i][1], &scale, sizeof(scale));
				node->release();
			}
		}
	}
	fColumn = IONewZero(uint32_t, fPanelWidth);
	fColumnWeight = IONewZero(uint16_t, fPanelWidth);
	fDiff = gDiff != 0;
	fDiffLeft = fDiffTop = ~0u;
	IOLog("MiniIOMobileFramebuffer: display %ux%u on a panel of %ux%u (%u bytes per row)\n", fWidth, fHeight,
	    fPanelWidth, fPanelHeight, fRowBytes);

	if (gRecSeconds != 0) {
		/* one piece of physical memory: the loader will send it over USB as it lies */
		IOBufferMemoryDescriptor * memory = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task,
		    kIODirectionInOut | kIOMemoryPhysicallyContiguous, (mach_vm_size_t) gRecMegabytes << 20, ~0ULL);

		if (memory != NULL) {
			struct rec_header * header = (struct rec_header *) memory->getBytesNoCopy();

			fRecBase = (uint8_t *) header;
			fRecSize = (uint64_t) gRecMegabytes << 20;
			fRecUsed = sizeof(*header);
			bzero(header, sizeof(*header));
			memcpy(header->magic, "RWREC003", 8);
			header->width = fWidth / REC_STEP;
			header->height = fHeight / REC_STEP;
			loader_recording[0] = memory->getPhysicalSegment(0, NULL);
			loader_recording[1] = fRecUsed;
			loader_recording[2] = (uint64_t) (uintptr_t) fRecBase;
			IOLog("MiniIOMobileFramebuffer: recording %u s of the screen at %ux%u from second %u, into %u MB at %#llx%s\n",
			    gRecSeconds, header->width, header->height, gRecStart, gRecMegabytes, loader_recording[0],
			    gRecRing ? ", the last of it kept (rec_ring)" : "");
		} else {
			IOLog("MiniIOMobileFramebuffer: no memory for a recording of %u MB\n", gRecMegabytes);
		}
	}

	traceInit();
	targetInit();
	flipInit();
	dcsInit();
	setProperty(kIOUserClientClassKey, "IOMobileFramebufferUserClient");
	/* for who draws with the GPU (userland/src/eagl.c): a frame need not be waited for before it is handed over */
	setProperty("HakiosWaitsForGPU", kOSBooleanTrue);
	publishModes();
	setName("disp0");
	registerService();
	return true;
}

/*
 * Are the first `rows` rows of a surface, `columns` 32-bit pixels of each, inside the memory it
 * has? Its stride, element height and size come from whoever made it, so they are checked here,
 * before anything reads the rows: in 64 bits, so that nothing wraps.
 */
static bool
surfaceHolds(const MiniIOSurface * s, uint64_t rows, uint64_t columns)
{
	if (rows == 0 || columns == 0) {
		return true;
	}
	return (uint64_t) s->info.offset + (rows - 1) * s->info.bytesPerRow + columns * 4 <= s->info.allocSize;
}

/* Keep a small copy of the frame that is about to be shown (the surface is the whole screen). */
void
IOMobileFramebuffer::record(MiniIOSurface * s)
{
	struct rec_header * header = (struct rec_header *) fRecBase;
	uint64_t now = mach_absolute_time(), since_first, since_start = 0, frame_size;
	struct rec_frame * frame;
	uint8_t * to;

	if (fFirstFrame == 0) {
		fFirstFrame = now;
	}
	if (fRecBase == NULL || fRecDone || s->info.width < fWidth || s->info.height < fHeight) {
		return;
	}
	/* a surface whose rows do not fit in its memory is not read */
	if (!surfaceHolds(s, fHeight, fWidth)) {
		return;
	}
	absolutetime_to_nanoseconds(now - fFirstFrame, &since_first);
	if (since_first < (uint64_t) gRecStart * NSEC_PER_SEC) {
		return;
	}
	if (fRecFirst == 0) {
		uint64_t began;

		fRecFirst = now;
		absolutetime_to_nanoseconds(now, &began);
		header->began = began;
		IOLog("MiniIOMobileFramebuffer: the recording begins at %llu.%03llu s of the kernel's time (mach_absolute_time)\n",
		    began / NSEC_PER_SEC, began / NSEC_PER_MSEC % 1000);
	}
	absolutetime_to_nanoseconds(now - fRecFirst, &since_start);
	frame_size = sizeof(*frame) + (uint64_t) header->width * header->height * 3;
	if (since_start > (uint64_t) gRecSeconds * NSEC_PER_SEC || (fRecUsed + frame_size > fRecSize && !gRecRing)) {
		fRecDone = true;
		IOLog("MiniIOMobileFramebuffer: recording finished: %u frames, %llu MB\n", header->frames, fRecUsed >> 20);
		return;
	}
	if (fRecUsed + frame_size > fRecSize) {
		/* (rec_ring) round again: over the oldest, which is the next one */
		fRecUsed = sizeof(*header);
		fRecWrapped = true;
	}
	frame = (struct rec_frame *) (fRecBase + fRecUsed);
	frame->nanoseconds = since_start;
	to = (uint8_t *) (frame + 1);
	for (uint32_t y = 0; y < header->height; y++) {
		const uint32_t * from = (const uint32_t *) (s->pixels() + (size_t) (y * REC_STEP + 1) * s->info.bytesPerRow);

		for (uint32_t x = 0; x < header->width; x++) {
			uint32_t pixel = from[x * REC_STEP + 1];        /* B G R A in memory */

			*to++ = (uint8_t) (pixel >> 16);
			*to++ = (uint8_t) (pixel >> 8);
			*to++ = (uint8_t) pixel;
		}
	}
	fRecUsed += frame_size;
	/* what the copy cost: it runs in the display's thread, between one frame and the next */
	now = mach_absolute_time() - now;
	fRecCost += now;
	fRecCostMax = now > fRecCostMax ? now : fRecCostMax;
	if (++fRecCosted == 120) {
		IOLog("MiniIOMobileFramebuffer: recording a frame took %llu us on average, %llu at worst (the last 120)\n",
		    micros(fRecCost) / 120, micros(fRecCostMax));
		fRecCost = fRecCostMax = 0;
		fRecCosted = 0;
	}
	if (!fRecWrapped) {
		header->frames++;
		loader_recording[1] = fRecUsed;
	} else {
		/* the memory full of frames: all of them are handed over, from the one after this */
		header->oldest = (uint32_t) ((fRecUsed - sizeof(*header)) / frame_size);
		if (header->oldest >= header->frames) {
			header->oldest = 0;
		}
		loader_recording[1] = sizeof(*header) + (uint64_t) header->frames * frame_size;
	}
}

MiniIOSurface *
IOMobileFramebuffer::defaultSurface(void)
{
	IOLockLock(fLock);
	if (fDefaultSurface == NULL) {
		fDefaultSurface = MiniIOSurfaceCreateSimple(fWidth, fHeight, FOURCC('B', 'G', 'R', 'A'));
	}
	IOLockUnlock(fLock);
	return fDefaultSurface;
}

/*
 * Two pixels mixed: `w` of 256 of the second. Two of the four channels at a time, in one word.
 */
static inline uint32_t
blend(uint32_t a, uint32_t b, uint32_t w)
{
	uint32_t rb = ((a & 0xff00ff) * (256 - w) + (b & 0xff00ff) * w) >> 8 & 0xff00ff;
	uint32_t ga = ((a >> 8 & 0xff00ff) * (256 - w) + (b >> 8 & 0xff00ff) * w) & 0xff00ff00;

	return rb | ga;
}

/*
 * Where the middle of the `i`th of `out` pixels falls among `in` of them, in 256ths of a pixel,
 * kept within the first and the last.
 */
static inline int64_t
sample_at(int64_t i, int64_t in, int64_t out)
{
	int64_t at = ((2 * i + 1) * in - out) * 128 / out;

	return at < 0 ? 0 : at > (in - 1) * 256 ? (in - 1) * 256 : at;
}

/*
 * The rows of one layer, from `y0` to `y1` (panel rows), as drawLayer() has worked them out:
 * scaling a whole frame takes one processor some 9 ms, so with boot-arg fb_threads=N it is shared
 * out between N of them, each with rows of its own and a row of blending of its own.
 */
/* A layer's rectangle on the panel, in pixels, further out than this is not drawn (the panel is a few thousand wide). */
#define DST_LIMIT       (1 << 24)

struct RowJob {
	uint8_t *output;
	bool staging;
	MiniIOSurface * traceSurface;
	const struct minisurf_lease *traceLease;
	uint32_t traceSwap, traceLayer;
	bool traceSettling;
	const uint8_t * pixels;
	uint32_t        stride;
	int32_t         sx, sy, sw, sh, px0, py0, px1, py1, cx0, cx1;
	int32_t         ry0, ry1;       /* the rows of the rectangle that are on the panel: all that is looked at, whatever its size */
	bool            filter, unscaled;
	uint64_t        scan;           /* fb_beam: when the scan that is to show the frame begins (0: write at once) */
};

void
IOMobileFramebuffer::targetInit(void)
{
	if (gTargetCopy == 0) return;
	fTargetBytes = (uint64_t)fRowBytes * fPanelHeight;
	if ((gTargetCopy != 1 && gTargetCopy != 2) || !MiniSurfaceLeaseEnabled() || !vinfo.v_physaddr ||
	    !hktc_layout(fPanelWidth, fPanelHeight, fRowBytes, fTargetBytes)) {
		IOLog("targetcopy: requested mode refused (requires valid layout/PA and Source Lease); legacy path only\n");
		return;
	}
	fTargetStage = (uint8_t *)IOMallocData(fTargetBytes);
	fTargetPrevious = (uint8_t *)IOMallocData(fTargetBytes);
	if (!fTargetStage || !fTargetPrevious) {
		if (fTargetStage) IOFreeData(fTargetStage, fTargetBytes);
		if (fTargetPrevious) IOFreeData(fTargetPrevious, fTargetBytes);
		fTargetStage = fTargetPrevious = NULL;
		IOLog("targetcopy: CPU staging allocation failed; experiment NOT active\n");
		return;
	}
	fTargetPolicy = gTargetCopy;
	struct hkdt_header *traceHeader = __atomic_load_n(&gDisplayTrace, __ATOMIC_ACQUIRE);
	if (traceHeader != NULL) {
		uint32_t meta[5] = {HKDT_TARGET_META_MAGIC, fTargetPolicy, fWidth, fHeight, gTargetCopy};
		memcpy(traceHeader->reserved, meta, sizeof(meta));
	}
	IOLog("targetcopy: policy=%u CPU-only staging/history=%llu bytes each, target PA=%#llx stride=%u; SSPP unchanged\n",
	    fTargetPolicy, fTargetBytes, vinfo.v_physaddr, fRowBytes);
}

void
IOMobileFramebuffer::targetBegin(void)
{
	if (!fTargetPolicy || fTargetActive) return;
	fTargetPresentID = __atomic_add_fetch(&gTargetPresentSerial, 1, __ATOMIC_RELAXED);
	fTargetReason = fSettling ? HKDT_TGT_SETTLE : 0;
	fTargetEpoch = __atomic_load_n(&gTargetExternalEpoch, __ATOMIC_ACQUIRE);
	if (!fTargetHistoryValid || fTargetEpoch != fTargetHistoryEpoch ||
	    __atomic_load_n(&gTargetExternalWriters, __ATOMIC_ACQUIRE)) {
		fTargetReason |= !fTargetHistoryValid ? HKDT_TGT_INITIAL : HKDT_TGT_EXTERNAL;
		if (fTargetEpoch != fTargetHistoryEpoch || __atomic_load_n(&gTargetExternalWriters, __ATOMIC_ACQUIRE))
			fTargetReason |= HKDT_TGT_EXTERNAL;
		/* First frame / observed out-of-band writer: seed only from the current target,
		 * never guess untouched pixels. This is a CPU snapshot, not a scanout buffer. */
		memcpy(fTargetStage, fBase, fTargetBytes);
		memcpy(fTargetPrevious, fTargetStage, fTargetBytes);
	}
	fTargetActive = true;
}

void
IOMobileFramebuffer::targetEvent(uint32_t type, struct hktc_rect rect, uint32_t reason)
{
	struct hkdt_record r = {};
	r.type = type;
	r.begin_us = r.end_us = micros(mach_absolute_time());
	struct hkdt_target_data *d = &r.data.target_copy;
	d->present_id = fTargetPresentID;
	d->write_generation = fTargetWriteGeneration;
	d->buffer_pa = vinfo.v_physaddr;
	d->swap = fTraceSwap; d->policy = fTargetPolicy;
	d->x0 = rect.x0; d->y0 = rect.y0; d->x1 = rect.x1; d->y1 = rect.y1;
	d->stride = fRowBytes; d->reason = reason;
	d->external_epoch = __atomic_load_n(&gTargetExternalEpoch, __ATOMIC_ACQUIRE);
	if (hktc_rect_valid(rect, fPanelWidth, fPanelHeight) && !hktc_empty(rect)) {
		d->offset = hktc_offset(rect, fRowBytes);
		d->span_bytes = hktc_span(rect, fRowBytes);
		d->copied_bytes = hktc_bytes(rect);
		d->row_bytes = (rect.x1-rect.x0)*4; d->rows = rect.y1-rect.y0;
	}
	MiniDisplayTraceAppend(&r);
}

void
IOMobileFramebuffer::targetCommit(bool validSource)
{
	if (!fTargetActive) return;
	struct hktc_rect rect = {0,0,0,0};
	struct hktc_rect full = {0,0,fPanelWidth,fPanelHeight};
	if (!validSource) {
		targetEvent(HKDT_TARGET_INVALID, rect, fTargetReason | HKDT_TGT_ERROR);
		fTargetHistoryValid = fTargetActive = false;
		return;
	}
	/* BOTH A and B run the same exact comparison and full history update.
	 * Only the final target-write rectangle differs. No source ROI/scaling changes. */
	int changed = hktc_damage(fTargetStage, fTargetPrevious, fPanelWidth, fPanelHeight,
	    fRowBytes, fTargetBytes, &rect);
	if (changed < 0) {
		targetEvent(HKDT_TARGET_INVALID, full, fTargetReason | HKDT_TGT_ERROR);
		fTargetHistoryValid = fTargetActive = false;
		return;
	}
	if (fTargetPolicy == 1 || (fTargetReason & (HKDT_TGT_INITIAL | HKDT_TGT_EXTERNAL))) rect = full;
	if (hktc_empty(rect)) {
		targetEvent(HKDT_TARGET_SKIP, rect, fTargetReason);
	} else {
		fTargetWriteGeneration++;
		targetEvent(HKDT_TARGET_BEGIN, rect, fTargetReason);
		bool copied = hktc_copy(fBase, fTargetStage, fPanelWidth, fPanelHeight, fRowBytes, fTargetBytes, rect);
		/* CPU stores issued, NOT device-visible completion and NOT PP FRAME_DONE. */
		targetEvent(copied ? HKDT_TARGET_END : HKDT_TARGET_INVALID, rect,
		    fTargetReason | (copied ? 0 : HKDT_TGT_ERROR));
		if (!copied) { fTargetHistoryValid = fTargetActive = false; return; }
	}
	memcpy(fTargetPrevious, fTargetStage, fTargetBytes);
	fTargetHistoryEpoch = __atomic_load_n(&gTargetExternalEpoch, __ATOMIC_ACQUIRE);
	fTargetHistoryValid = fTargetHistoryEpoch == fTargetEpoch &&
	    __atomic_load_n(&gTargetExternalWriters, __ATOMIC_ACQUIRE) == 0;
	if (!fTargetHistoryValid) targetEvent(HKDT_TARGET_INVALID, full, HKDT_TGT_EXTERNAL);
	fTargetActive = false;
}

void
IOMobileFramebuffer::flipInit(void)
{
	fFlipSlotBase[0] = fBase;
	fFlipSlotBase[1] = NULL;
	if (gFlip == 0) {
		return;
	}
	if (gFlip != 2 || gTargetCopy != 0) {
		IOLog("fbflip: refused (fb_flip=%u fb_target_copy=%u); single-buffer path kept\n", gFlip, gTargetCopy);
		return;
	}
	char kver[96] = {};
	if (!PE_parse_boot_argn("hakios_kver", kver, sizeof(kver)) || strnstr(kver, "-sdm845-", sizeof(kver)) == NULL) {
		IOLog("fbflip: refused (non-sdm845 kernel version '%s'); single-buffer path kept\n", kver);
		return;
	}
	uint64_t slot1Pa = 0, fbBytes = 0;
	int lerr = hkdf_compute_slot1_pa(vinfo.v_physaddr, fPanelWidth, fPanelHeight, fRowBytes,
	    HKDF_SPLASH_SIZE, &slot1Pa, &fbBytes);
	if (lerr != HKDF_OK) {
		IOLog("fbflip: refused layout err=%d (boot_pa=%#llx %ux%u stride=%u)\n",
		    lerr, vinfo.v_physaddr, fPanelWidth, fPanelHeight, fRowBytes);
		return;
	}
	vm_offset_t mdss = ml_io_map(HKDF_MDSS_BASE, HKDF_MDSS_MAP_SIZE);
	if (mdss == 0) {
		IOLog("fbflip: refused (MDSS map failed)\n");
		return;
	}
	volatile uint32_t *top = (volatile uint32_t *)mdss;
	volatile uint32_t *ctl = (volatile uint32_t *)(mdss + HKDF_CTL0_OFF);
	volatile uint32_t *vig = (volatile uint32_t *)(mdss + HKDF_VIG0_OFF);
	uint32_t hwVer = top[0];
	uint32_t ctlTop = ctl[HKDF_CTL_TOP_OFF / 4];
	uint32_t ctlLm0 = ctl[HKDF_CTL_LM0_OFF / 4];
	uint32_t ctlFlush = ctl[HKDF_CTL_FLUSH_OFF / 4];
	uint32_t vigSize = vig[HKDF_VIG_SRC_SIZE_OFF / 4];
	uint32_t vigStride = vig[HKDF_VIG_SRC_YSTRIDE_OFF / 4];
	uint32_t vigAddr = vig[HKDF_VIG_SRC0_ADDR_OFF / 4];
	int hwErr = hkdf_validate_hw(hwVer, ctlTop, ctlLm0, ctlFlush, vigSize, vigStride, vigAddr,
	    fPanelWidth, fPanelHeight, fRowBytes, (uint32_t)vinfo.v_physaddr);
	if (hwErr != HKDF_OK) {
		IOLog("fbflip: refused hw err=%d (ver=%#x top=%#x lm0=%#x flush=%#x vig=%#x/%u@%#x expected=%#llx)\n",
		    hwErr, hwVer, ctlTop, ctlLm0, ctlFlush, vigSize, vigStride, vigAddr, vinfo.v_physaddr);
		return;
	}
	vm_size_t mapBytes = round_page((vm_size_t)fbBytes);
	IOMemoryDescriptor *desc = IOMemoryDescriptor::withPhysicalAddress((IOPhysicalAddress)slot1Pa,
	    mapBytes, kIODirectionInOut);
	IOMemoryMap *map = desc != NULL ? desc->map(kIOMapAnywhere | kIOMapWriteCombineCache) : NULL;
	if (desc == NULL || map == NULL || map->getVirtualAddress() == 0) {
		if (map != NULL) map->release();
		if (desc != NULL) desc->release();
		IOLog("fbflip: refused (slot1 map failed at %#llx, %llu bytes)\n", slot1Pa, (uint64_t)mapBytes);
		return;
	}
	fFlipSlot1Desc = desc;
	fFlipSlot1Map = map;
	fFlipSlotBase[0] = fBase;
	fFlipSlotBase[1] = (uint8_t *)map->getVirtualAddress();
	memcpy(fFlipSlotBase[1], fBase, fbBytes);
	hkdf_init_state(&gFlipState, (uint32_t)vinfo.v_physaddr, (uint32_t)slot1Pa, fbBytes);
	__atomic_store_n(&gFlipMdss, mdss, __ATOMIC_RELEASE);
	fFlipReportAt = mach_absolute_time();
	IOLog("fbflip: enabled SDM845 splash double-buffer slot0=%#x slot1=%#x bytes=%llu (DPU %#x)\n",
	    gFlipState.slot_pa[0], gFlipState.slot_pa[1], fbBytes, hwVer);
}

uint8_t *
IOMobileFramebuffer::flipOutputBase(void)
{
	if (gFlipState.drawing_back && fFlipSlotBase[gFlipState.pending_slot & 1u] != NULL) {
		return fFlipSlotBase[gFlipState.pending_slot & 1u];
	}
	return fBase;
}

void
IOMobileFramebuffer::flipBegin(void)
{
	vm_offset_t mdss = __atomic_load_n(&gFlipMdss, __ATOMIC_ACQUIRE);
	if (mdss == 0 || !gFlipState.enabled || gFlipState.faulted) {
		return;
	}
	volatile uint32_t *ctl = (volatile uint32_t *)(mdss + HKDF_CTL0_OFF);
	uint64_t waitStart = mach_absolute_time();
	uint64_t deadline;
	nanoseconds_to_absolutetime((uint64_t)HKDF_FLUSH_TIMEOUT_US * NSEC_PER_USEC, &deadline);
	deadline += waitStart;
	bool cleared = (ctl[HKDF_CTL_FLUSH_OFF / 4] & HKDF_CTL_FLUSH_VIG0) == 0;
	while (!cleared && mach_absolute_time() < deadline) {
		__asm__ volatile ("yield" ::: "memory");
		cleared = (ctl[HKDF_CTL_FLUSH_OFF / 4] & HKDF_CTL_FLUSH_VIG0) == 0;
	}
	uint32_t waitedUs = 0;
	if (!cleared || mach_absolute_time() > waitStart) {
		uint64_t ns = 0;
		absolutetime_to_nanoseconds(mach_absolute_time() - waitStart, &ns);
		waitedUs = (uint32_t)(ns / NSEC_PER_USEC);
	}
	if (!hkdf_begin_frame(&gFlipState, cleared, waitedUs)) {
		IOLog("fbflip: flush wait timed out (%u us, timeouts=%u); disabling flip and restoring boot_pa=%#x\n",
		    waitedUs, gFlipState.timeouts, gFlipState.boot_pa);
		quiesceFlip("frame-timeout");
		return;
	}
	if (gFlipState.flips != 0 && hkdf_read_first_latch(&gFirstFlipLatch) == NULL) {
		volatile uint32_t *vig = (volatile uint32_t *)(mdss + HKDF_VIG0_OFF);
		uint32_t addr = vig[HKDF_VIG_SRC0_ADDR_OFF / 4];
		uint32_t expected = gFlipState.slot_pa[gFlipState.active_slot];
		uint64_t observed = mach_absolute_time();
		clock_sec_t bootSec, nowSec;
		clock_usec_t bootUsec, nowUsec;
		clock_get_boottime_microtime(&bootSec, &bootUsec);
		clock_get_calendar_microtime(&nowSec, &nowUsec);
		int64_t uptimeUs = ((int64_t)nowSec - (int64_t)bootSec) * USEC_PER_SEC +
		    (int64_t)nowUsec - (int64_t)bootUsec;
		struct hkdf_latch_sample sample = { micros(observed), uptimeUs, addr, expected };
		hkdf_record_first_latch(&gFirstFlipLatch, &sample);
		if (addr != expected) {
			logFirstFlipLatch(&sample);
		}
	}
}

void
IOMobileFramebuffer::flipCommit(bool validFrame)
{
	vm_offset_t mdss = __atomic_load_n(&gFlipMdss, __ATOMIC_ACQUIRE);
	uint32_t nextPa = 0;
	if (mdss == 0 || !hkdf_commit_frame(&gFlipState, validFrame, &nextPa)) {
		return;
	}
	volatile uint32_t *vig = (volatile uint32_t *)(mdss + HKDF_VIG0_OFF);
	volatile uint32_t *ctl = (volatile uint32_t *)(mdss + HKDF_CTL0_OFF);
	__asm__ volatile ("dsb sy" ::: "memory");
	vig[HKDF_VIG_SRC0_ADDR_OFF / 4] = nextPa;
	__asm__ volatile ("dsb sy" ::: "memory");
	ctl[HKDF_CTL_FLUSH_OFF / 4] = HKDF_CTL_FLUSH_VIG0;
	__asm__ volatile ("dsb sy" ::: "memory");

	uint64_t now = mach_absolute_time(), elapsedNs = 0;
	absolutetime_to_nanoseconds(now - fFlipReportAt, &elapsedNs);
	if (elapsedNs >= 5ULL * NSEC_PER_SEC) {
		IOLog("fbflip: flips=%llu waits=%llu wait_max_us=%u timeouts=%u active_slot=%u pa=%#x\n",
		    gFlipState.flips, gFlipState.waits, gFlipState.wait_max_us, gFlipState.timeouts,
		    gFlipState.active_slot, nextPa);
		fFlipReportAt = now;
	}
}

void
IOMobileFramebuffer::dcsInit(void)
{
	if (gDcs == 0) {
		return;
	}
	char kver[96] = {};
	if (!PE_parse_boot_argn("hakios_kver", kver, sizeof(kver)) || strnstr(kver, "-sdm845-", sizeof(kver)) == NULL) {
		IOLog("fbdcs: refused (non-sdm845 kernel '%s')\n", kver);
		return;
	}
	vm_offset_t dsi = ml_io_map(HKDCS_DSI0_BASE, HKDCS_DSI0_MAP_SIZE);
	if (dsi == 0) {
		IOLog("fbdcs: refused (DSI0 map failed)\n");
		return;
	}
	volatile uint32_t *reg = (volatile uint32_t *)dsi;
	uint32_t major = reg[HKDCS_REG_VERSION / 4] >> 24;
	uint32_t minor = reg[HKDCS_REG_MINOR / 4];
	uint32_t ctrl = reg[HKDCS_REG_CTRL / 4];
	uint32_t status0 = reg[HKDCS_REG_STATUS0 / 4];
	uint32_t cmdDma = reg[HKDCS_REG_CMD_DMA_CTRL / 4];
	uint32_t dmaBase = reg[HKDCS_REG_DMA_BASE / 4];
	uint32_t dmaLen = reg[HKDCS_REG_DMA_LEN / 4];
	uint32_t trig = reg[HKDCS_REG_TRIG_CTRL / 4];
	uint32_t intr = reg[HKDCS_REG_INTR_CTRL / 4];
	uint32_t ack = reg[HKDCS_REG_ACK_ERR / 4];
	IOLog("fbdcs: DSI0 survey major=%u minor=%#x ctrl=%#x status0=%#x cmd_dma=%#x dma_base=%#x dma_len=%#x trig=%#x intr=%#x ack=%#x\n",
	    major, minor, ctrl, status0, cmdDma, dmaBase, dmaLen, trig, intr, ack);
	if (gDcs == 1) {
		return; /* read-only survey mode */
	}
	if (gDcs != 2 && gDcs != 3) {
		IOLog("fbdcs: unsupported fb_dcs=%u; staying off\n", gDcs);
		return;
	}
	int verr = hkdcs_validate_dsi0(major, minor, ctrl, trig);
	if (verr != HKDCS_OK) {
		IOLog("fbdcs: refused DSI0 precheck err=%d\n", verr);
		return;
	}
	uint64_t cmdPa = 0;
	if (hkdcs_compute_cmd_pa(vinfo.v_physaddr, HKDCS_SPLASH_SIZE, &cmdPa) != HKDCS_OK) {
		IOLog("fbdcs: refused command buffer address (boot_pa=%#llx)\n", vinfo.v_physaddr);
		return;
	}
	IOMemoryDescriptor *desc = IOMemoryDescriptor::withPhysicalAddress((IOPhysicalAddress)cmdPa,
	    (IOByteCount)HKDCS_CMD_PAGE_SIZE, kIODirectionInOut);
	IOMemoryMap *map = desc != NULL ? desc->map(kIOMapAnywhere | kIOMapWriteCombineCache) : NULL;
	if (desc == NULL || map == NULL || map->getVirtualAddress() == 0) {
		if (map != NULL) map->release();
		if (desc != NULL) desc->release();
		IOLog("fbdcs: refused (cmd page map failed at %#llx)\n", cmdPa);
		return;
	}
	gDcsLock = IOLockAlloc();
	if (gDcsLock == NULL) {
		map->release();
		desc->release();
		return;
	}
	fDcsCmdDesc = desc;
	fDcsCmdMap = map;
	gDcsCmdVa = (uint8_t *)map->getVirtualAddress();
	gDcsState.cmd_pa = (uint32_t)cmdPa;
	gDcsState.initial_level = HKDCS_LEVEL_DEFAULT;
	gDcsState.current_level = HKDCS_LEVEL_DEFAULT;
	__atomic_store_n(&gDcsDsi, dsi, __ATOMIC_RELEASE);

	IOLockLock(gDcsLock);
	dcsReadBrightness52Locked("before");
	bool ok = dcsWriteBrightnessLocked(HKDCS_LEVEL_DEFAULT, true);
	dcsReadBrightness52Locked("after-512");
	if (ok) {
		gDcsState.enabled = true;
	}
	IOLockUnlock(gDcsLock);
	IOLog("fbdcs: enabled=%u mode=%u cmd_pa=%#x sysctl=kern.hakios_brightness (2..1023)\n",
	    gDcsState.enabled ? 1u : 0u, gDcs, gDcsState.cmd_pa);
	if (gDcs == 3 && gDcsState.enabled) {
		gDcsBacklightParent = this;
		this->retain();
		IOLog("fbdcs: deferred native AppleARMBacklight registration until 60th vsync (fb_dcs=3)\n");
	}
}

static void
dcsMaybePublishBacklight(uint64_t vsync_count)
{
	if (gDcs != 3 || !gDcsState.enabled || vsync_count < 60) {
		return;
	}
	if (!__sync_bool_compare_and_swap(&gDcsBacklightPublished, 0, 1)) {
		return;
	}
	IOService *fb = gDcsBacklightParent;
	gDcsBacklightParent = NULL;
	if (fb == NULL) {
		return;
	}
	AppleARMBacklight *bl = OSTypeAlloc(AppleARMBacklight);
	if (bl != NULL && bl->init() && bl->attach(fb)) {
		bl->setName("backlight");
		bl->setProperty("backlight-control", kOSBooleanTrue);
		gDcsBacklight = bl;
		bl->publishBrightness(gDcsState.current_level);
		bl->registerService();
		IOLog("fbdcs: registered native AppleARMBacklight at vsync %llu (backlight-control=true, brightness 0..65536)\n",
		    vsync_count);
	} else {
		IOLog("fbdcs: failed to register native AppleARMBacklight\n");
		OSSafeReleaseNULL(bl);
	}
	fb->release();
}

void
IOMobileFramebuffer::targetGeometry(MiniIOSurface *s, const RowJob *job, int32_t dx, int32_t dy, int32_t dw, int32_t dh, uint32_t phase)
{
	if (!fTargetActive) return;
	struct hkdt_record r = {};
	r.type = HKDT_TARGET_LAYER;
	r.flags = phase | (job->filter ? HKDT_GEOM_FILTER : 0) | (job->unscaled ? HKDT_GEOM_UNSCALED : 0);
	struct hkdt_geometry_data *d = &r.data.geometry;
	d->present_id = fTargetPresentID; d->object_id = s->diagObjectID;
	d->src[0]=job->sx; d->src[1]=job->sy; d->src[2]=job->sw; d->src[3]=job->sh;
	d->dst[0]=dx; d->dst[1]=dy; d->dst[2]=dw; d->dst[3]=dh;
	d->clip[0]=job->cx0; d->clip[1]=job->ry0; d->clip[2]=job->cx1; d->clip[3]=job->ry1;
	d->swap=fTraceSwap; d->layer=fTraceLayer; d->sid=s->sid;
	d->source_stride=job->stride; d->target_stride=fRowBytes;
	d->surface_width=s->info.width; d->surface_height=s->info.height;
	MiniDisplayTraceAppend(&r);
}

void
IOMobileFramebuffer::drawRows(const RowJob * job, int32_t y0, int32_t y1, uint32_t * blendRow)
{
	const uint8_t * pixels = job->pixels;
	uint32_t stride = job->stride;
	int32_t sx = job->sx, sy = job->sy, sw = job->sw, sh = job->sh;
	int32_t px0 = job->px0, py0 = job->py0, py1 = job->py1, cx0 = job->cx0, cx1 = job->cx1;
	bool filter = job->filter;
	bool tracing = MiniDisplayTraceActive();
	struct hkdt_record trace = {};
	if (tracing) {
		trace.type = HKDT_COPY_BEGIN;
		trace.flags = (job->traceSettling ? HKDT_SETTLE : 0) | (job->staging ? HKDT_STAGING_COPY : 0);
		trace.data.gpu.swap = job->traceSwap;
		trace.data.gpu.layer = job->traceLayer;
		trace.data.gpu.target = __atomic_add_fetch(&gTraceCopySerial, 1, __ATOMIC_RELAXED); /* copy operation ID */
		trace.data.gpu.source_va = (uint64_t) (uintptr_t) pixels;
		trace.data.gpu.destination_va = (uint64_t) (uintptr_t) job->output;
		trace.data.gpu.aux[0] = (uint32_t) y0;
		trace.data.gpu.aux[1] = (uint32_t) y1;
		trace.data.gpu.aux[2] = stride;
		trace.data.gpu.aux[3] = fRowBytes;
		MiniIOSurfaceTrace(job->traceSurface, &trace, job->traceLease);
	}

	for (int32_t y = y0; y < y1; y++) {
		const uint32_t * from;
		uint32_t * to;

		if (y < 0 || (uint32_t) y >= fPanelHeight) {
			continue;
		}
		to = (uint32_t *) (job->output + (size_t) y * fRowBytes);
		if (job->unscaled) {
			/* not scaled at all */
			memcpy(to + px0, pixels + (size_t) (sy + y - py0) * stride + (size_t) sx * 4, (size_t) sw * 4);
			continue;
		}
		if (filter) {
			int64_t at = sample_at(y - py0, sh, py1 - py0);
			uint32_t row = (uint32_t) (at >> 8), weight = (uint32_t) (at & 255);
			const uint32_t * upper = (const uint32_t *) (pixels + (size_t) (sy + row) * stride) + sx;

			if (weight == 0 || row + 1 >= (uint32_t) sh) {
				from = upper;
			} else {
				const uint32_t * lower = (const uint32_t *) (pixels + (size_t) (sy + row + 1) * stride) + sx;
				uint32_t first = fColumn[cx0], last = fColumn[cx1 - 1] + 1 < (uint32_t) sw ? fColumn[cx1 - 1] + 1 : fColumn[cx1 - 1];

				uint32_t * __restrict mixed = blendRow;

				for (uint32_t c = first; c <= last; c++) {
					uint32_t a = upper[c], b = lower[c];

					mixed[c] = a == b ? a : blend(a, b, weight);           /* (most of a screen is the same as next to it) */
				}
				from = blendRow;
			}
		} else {
			from = (const uint32_t *) (pixels + (size_t) (sy + (int64_t) (y - py0) * sh / (py1 - py0)) * stride);
		}
		if (fDiff) {
			for (int32_t x = cx0; x < cx1; x++) {
				uint32_t value = filter ? blend(from[fColumn[x]], from[fColumn[x] + (fColumnWeight[x] != 0)], fColumnWeight[x]) :
				    from[fColumn[x]];

				if (to[x] != value) {
					fDiffPixels++;
					fDiffLeft = (uint32_t) x < fDiffLeft ? (uint32_t) x : fDiffLeft;
					fDiffRight = (uint32_t) x > fDiffRight ? (uint32_t) x : fDiffRight;
					fDiffTop = (uint32_t) y < fDiffTop ? (uint32_t) y : fDiffTop;
					fDiffBottom = (uint32_t) y > fDiffBottom ? (uint32_t) y : fDiffBottom;
				}
			}
		}
		if (filter) {
			const uint32_t * __restrict column = fColumn + cx0;
			const uint16_t * __restrict weights = fColumnWeight + cx0;
			uint32_t * __restrict out = to + cx0;

			for (uint32_t i = 0, n = (uint32_t) (cx1 - cx0); i < n; i++) {
				uint32_t c = column[i], w = weights[i], a = from[c];

				out[i] = w == 0 || a == from[c + 1] ? a : blend(a, from[c + 1], w);
			}
		} else {
			for (int32_t x = cx0; x < cx1; x++) {
				to[x] = from[fColumn[x]];
			}
		}
	}
	if (tracing) {
		trace.type = HKDT_COPY_END;
		trace.begin_us = micros(mach_absolute_time()); /* CPU rows finished BEFORE the following GPU snapshot */
		trace.end_us = 0;
		MiniIOSurfaceTrace(job->traceSurface, &trace, job->traceLease);
	}
}

/* A helper of the scaling (fb_threads): waits for rows to do, does them, says so. */
void
IOMobileFramebuffer::helperMain(void * self, wait_result_t result __unused)
{
	IOMobileFramebuffer * fb = (IOMobileFramebuffer *) self;
	unsigned index;
	uint64_t done = 0;

	IOLockLock(fb->fHelperLock);
	index = fb->fHelpersStarted++;
	IOLockUnlock(fb->fHelperLock);
	for (;;) {
		const RowJob * job;
		int32_t rows, y0, y1;
		uint32_t * blend;

		IOLockLock(fb->fHelperLock);
		while (fb->fHelperGeneration == done) {
			IOLockSleep(fb->fHelperLock, &fb->fHelperGeneration, THREAD_UNINT);
		}
		done = fb->fHelperGeneration;
		job = fb->fHelperJob;
		IOLockUnlock(fb->fHelperLock);
		/* share index + 1 of fThreads (the presenter takes share 0) */
		rows = job->ry1 - job->ry0;
		y0 = job->ry0 + (int32_t) ((int64_t) rows * (index + 1) / fb->fThreads);
		y1 = job->ry0 + (int32_t) ((int64_t) rows * (index + 2) / fb->fThreads);
		blend = fb->fHelperBlend[index];
		fb->beamWait(job, y1);
		{
			uint64_t began = mach_absolute_time();

			fb->drawRows(job, y0, y1, blend);
			fb->beamShareDone(job, index + 1, y0, y1, began);
		}
		IOLockLock(fb->fHelperLock);
		fb->fHelpersBusy--;
		if (fb->fHelpersBusy == 0) {
			IOLockWakeup(fb->fHelperLock, &fb->fHelpersBusy, true);
		}
		IOLockUnlock(fb->fHelperLock);
	}
}

/* fb_beam: whether the interface's counters count as they should, and how many lines and how long a scan is. */
void
IOMobileFramebuffer::beamProbeMain(void * self, wait_result_t result __unused)
{
	((IOMobileFramebuffer *) self)->beamProbe();
}

void
IOMobileFramebuffer::beamProbe(void)
{
	vm_offset_t intf;
	uint32_t first, frames, line, lines = 0, smallest = ~0u;
	uint64_t began, ended, until;

	IOSleep(60000);
	intf = panelInterface();
	if (intf == 0) {
		IOLog("MiniIOMobileFramebuffer: fb_beam: no display interface known for this SoC (fb_intf=): frames stay on their beat\n");
		return;
	}
	if (!(*(volatile uint32_t *)(intf + INTF_TIMING_ENGINE_EN) & 1)) {
		IOLog("MiniIOMobileFramebuffer: fb_beam: the interface's timing engine is off: frames stay on their beat\n");
		return;
	}
	/* a whole number of scans, from one frame's start to another's */
	first = *(volatile uint32_t *)(intf + INTF_FRAME_COUNT);
	nanoseconds_to_absolutetime(100 * NSEC_PER_MSEC, &until);
	until += mach_absolute_time();
	while (*(volatile uint32_t *)(intf + INTF_FRAME_COUNT) == first && mach_absolute_time() < until) {
	}
	began = mach_absolute_time();
	first = *(volatile uint32_t *)(intf + INTF_FRAME_COUNT);
	nanoseconds_to_absolutetime(50 * NSEC_PER_MSEC, &until);
	until += began;
	while (mach_absolute_time() < until) {
		line = *(volatile uint32_t *)(intf + INTF_LINE_COUNT);
		lines = line > lines ? line : lines;
		smallest = line < smallest ? line : smallest;
	}
	IOSleep(450);
	frames = *(volatile uint32_t *)(intf + INTF_FRAME_COUNT);
	nanoseconds_to_absolutetime(100 * NSEC_PER_MSEC, &until);
	until += mach_absolute_time();
	while (*(volatile uint32_t *)(intf + INTF_FRAME_COUNT) == frames && mach_absolute_time() < until) {
	}
	ended = mach_absolute_time();
	frames = *(volatile uint32_t *)(intf + INTF_FRAME_COUNT) - first;
	if (frames == 0 || lines < fPanelHeight || lines > fPanelHeight * 2 || smallest > fPanelHeight / 4) {
		IOLog("MiniIOMobileFramebuffer: fb_beam: the interface's counters do not count as they should (%u frames, lines %u to %u): "
		    "frames stay on their beat\n", frames, smallest, lines);
		return;
	}
	fBeamLines = lines + 1;
	fBeamPeriod = (ended - began) / frames;
	absolutetime_to_nanoseconds(fBeamPeriod, &began);
	IOLog("MiniIOMobileFramebuffer: fb_beam: the panel's scan is %u lines, %llu us: frames are written behind it from now on\n",
	    fBeamLines, began / NSEC_PER_USEC);
	__atomic_thread_fence(__ATOMIC_RELEASE);
	fBeamIntf = intf;
}

/* When the next scan the frame can be whole for begins: the first share has to be written before that scan reaches it. */
uint64_t
IOMobileFramebuffer::beamNextScan(uint64_t now)
{
	uint32_t line = *(volatile uint32_t *)(fBeamIntf + INTF_LINE_COUNT);
	uint64_t scan = now - fBeamPeriod * (line < fBeamLines ? line : fBeamLines - 1) / fBeamLines + fBeamPeriod;
	/*
	 * The first share is written from its top down about as fast as the scan reads it, so it may begin just before the
	 * scan does: by what it takes longer than the scan takes over the same rows, and a little. (Its whole time as a
	 * margin lost a frame in eight: each too late for one scan waits for the next, and all behind it with it.)
	 */
	uint64_t over = fThreads != 0 ? fBeamPeriod / fThreads : 0;
	uint64_t margin = (fBeamShare > over ? fBeamShare - over : 0) + fBeamPeriod / 16;
	bool missed = false;

	if (now + margin > scan) {
		scan += fBeamPeriod;
		missed = true;
	}
	/* (one frame a scan: the last frame's scan has its own) */
	while (fBeamScan != 0 && scan < fBeamScan + fBeamPeriod / 2) {
		scan += fBeamPeriod;
	}
	fStatScans++;
	fStatScansMissed += missed;
	return scan;
}

/* fb_beam: a share of the rows that ends at lastRow waits for the scan before the frame's to have passed it. */
void
IOMobileFramebuffer::beamWait(const struct RowJob * job, int32_t lastRow)
{
	if (job->scan != 0) {
		/* (the lines of the blanking are counted before the first row, as far as one can tell: taken as a margin either way) */
		uint64_t lines = (uint64_t) lastRow + (fBeamLines - fPanelHeight);
		uint64_t passed = job->scan - fBeamPeriod + fBeamPeriod * lines / fBeamLines;

		if (mach_absolute_time() < passed) {
			clock_delay_until(passed);
		}
	}
}

/* fb_beam: what a share of the rows did against the scan it is for (a frame torn at the share's edge is seen here, not in a screenshot). */
void
IOMobileFramebuffer::beamShareDone(const struct RowJob * job, unsigned share, int32_t firstRow, int32_t lastRow, uint64_t began)
{
	uint64_t now = mach_absolute_time();

	__atomic_fetch_add(&fStatShareTime[share], now - began, __ATOMIC_RELAXED);
	__atomic_fetch_add(&fStatShares[share], 1, __ATOMIC_RELAXED);
	if (job->scan != 0) {
		uint64_t blank = fBeamLines - fPanelHeight;
		uint64_t top = job->scan + fBeamPeriod * ((uint64_t) firstRow + blank) / fBeamLines;
		uint64_t bottom = job->scan + fBeamPeriod * ((uint64_t) lastRow + blank) / fBeamLines;

		if (began > top || now > bottom) {
			__atomic_fetch_add(&fStatShareTorn[share], 1, __ATOMIC_RELAXED);
		} else if (now > top) {
			__atomic_fetch_add(&fStatShareClose[share], 1, __ATOMIC_RELAXED);
		}
	}
}

/*
 * Put a rectangle of a 32-bit surface on the screen. `dst` is in display coordinates; the
 * panel may be of another size, and the layer itself may be scaled: both are done in one
 * step, bilinear (or nearest neighbour: fb_filter=0).
 */
void
IOMobileFramebuffer::drawLayer(MiniIOSurface * s, const int32_t * src, const int32_t * dst)
{
	int32_t sx = src[0], sy = src[1], sw = src[2], sh = src[3];
	int32_t dx = dst[0], dy = dst[1], dw = dst[2], dh = dst[3];
	int32_t px0, py0, px1, py1, cx0, cx1;
	bool filter = gFilter == 1 || (gFilter == 2 && (fSettling || fFilterFrame));
	RowJob job;
	if (fTargetActive) {
		RowJob input = {};
		input.sx=sx; input.sy=sy; input.sw=sw; input.sh=sh;
		input.stride=s->info.bytesPerRow; input.filter=filter;
		targetGeometry(s, &input, dx, dy, dw, dh, HKDT_GEOM_INPUT);
	}

	if (sw <= 0 || sh <= 0) {
		sx = sy = 0;
		sw = (int32_t) s->info.width;
		sh = (int32_t) s->info.height;
	}
	if (dw <= 0 || dh <= 0) {
		dx = dy = 0;
		dw = (int32_t) fWidth;
		dh = (int32_t) fHeight;
	}
	if (!hktc_source_fits(sx, sy, sw, sh, s->info.width, s->info.height)) {
		return;
	}
	/* the rows and columns named must be in the surface's memory, whatever stride and size it was made with */
	if (!surfaceHolds(s, (uint64_t) sy + (uint32_t) sh, (uint64_t) sx + (uint32_t) sw)) {
		return;
	}
	/*
	 * the rectangle on the panel, worked out in 64 bits: the request's numbers are the caller's, and a
	 * rectangle of billions of rows is not drawn (nor looked at row by row)
	 */
	int64_t qx0 = (int64_t) dx * fPanelWidth / fWidth;
	int64_t qy0 = (int64_t) dy * fPanelHeight / fHeight;
	int64_t qx1 = ((int64_t) dx + dw) * fPanelWidth / fWidth;
	int64_t qy1 = ((int64_t) dy + dh) * fPanelHeight / fHeight;

	if (qx0 < -DST_LIMIT || qy0 < -DST_LIMIT || qx1 > DST_LIMIT || qy1 > DST_LIMIT) {
		return;
	}
	px0 = (int32_t) qx0;
	py0 = (int32_t) qy0;
	px1 = (int32_t) qx1;
	py1 = (int32_t) qy1;
	if (px1 <= px0 || py1 <= py0) {
		return;
	}
	/* nothing of it on the panel: nothing to draw (and the columns below are only worked out for ones that are) */
	if (px1 <= 0 || px0 >= (int32_t) fPanelWidth || py1 <= 0 || py0 >= (int32_t) fPanelHeight) {
		return;
	}
	/* (blending, a row of the picture mixed from two: room for it, for every one who draws rows) */
	if (filter && fBlendRowSize < (uint32_t) sw) {
		if (fBlendRow != NULL) {
			IODelete(fBlendRow, uint32_t, fBlendRowSize);
		}
		for (unsigned i = 0; i + 1 < fThreads; i++) {
			if (fHelperBlend[i] != NULL) {
				IODelete(fHelperBlend[i], uint32_t, fBlendRowSize);
			}
		}
		fBlendRowSize = (uint32_t) sw;
		fBlendRow = IONew(uint32_t, fBlendRowSize);
		bool allocated = fBlendRow != NULL;

		for (unsigned i = 0; i + 1 < fThreads; i++) {
			fHelperBlend[i] = IONew(uint32_t, fBlendRowSize);
			allocated = allocated && fHelperBlend[i] != NULL;
		}
		if (!allocated) {
			/* every array that did get made is given back at the size it was made with, so that no later growth frees one with the wrong size */
			if (fBlendRow != NULL) {
				IODelete(fBlendRow, uint32_t, fBlendRowSize);
				fBlendRow = NULL;
			}
			for (unsigned i = 0; i + 1 < fThreads; i++) {
				if (fHelperBlend[i] != NULL) {
					IODelete(fHelperBlend[i], uint32_t, fBlendRowSize);
					fHelperBlend[i] = NULL;
				}
			}
			fBlendRowSize = 0;
		}
	}
	filter = filter && fBlendRow != NULL;
	/* which pixel of a source row each pixel of a panel row takes: worked out once, not 2.6 million times */
	cx0 = px0 < 0 ? 0 : px0;
	cx1 = (uint32_t) px1 > fPanelWidth ? (int32_t) fPanelWidth : px1;
	for (int32_t x = cx0; x < cx1; x++) {
		if (filter) {
			int64_t at = sample_at(x - px0, sw, px1 - px0);

			fColumn[x] = (uint32_t) (at >> 8);              /* (in the blended row: from sx on) */
			fColumnWeight[x] = (uint16_t) (fColumn[x] + 1 < (uint32_t) sw ? at & 255 : 0);
		} else {
			fColumn[x] = (uint32_t) (sx + (int64_t) (x - px0) * sw / (px1 - px0));
		}
	}
	job.output = fTargetActive ? fTargetStage : flipOutputBase();
	job.staging = fTargetActive;
	job.traceSurface = s;
	job.traceLease = fActiveSourceLease;
	job.traceSwap = fTraceSwap;
	job.traceLayer = fTraceLayer;
	job.traceSettling = fSettling;
	job.pixels = s->pixels();
	job.stride = s->info.bytesPerRow;
	job.sx = sx;
	job.sy = sy;
	job.sw = sw;
	job.sh = sh;
	job.px0 = px0;
	job.py0 = py0;
	job.px1 = px1;
	job.py1 = py1;
	job.cx0 = cx0;
	job.cx1 = cx1;
	job.ry0 = py0 < 0 ? 0 : py0;
	job.ry1 = py1 > (int32_t) fPanelHeight ? (int32_t) fPanelHeight : py1;
	job.filter = filter;
	job.unscaled = px1 - px0 == sw && py1 - py0 == sh && px0 >= 0 && (uint32_t) px1 <= fPanelWidth;
	job.scan = fSettling ? 0 : fBeamScan;
	if (fRowsSingleLayer) {
		struct hkdr_geom_key key = {};
		key.pixel_format = s->info.pixelFormat;
		key.stride = job.stride;
		key.sx = sx; key.sy = sy; key.sw = sw; key.sh = sh;
		key.px0 = px0; key.py0 = py0; key.px1 = px1; key.py1 = py1;
		key.ry0 = job.ry0; key.ry1 = job.ry1;
		key.filter = filter ? 1 : 0;
		key.unscaled = job.unscaled ? 1 : 0;
		bool dual = gFlipState.drawing_back;
		uint32_t slot = dual ? gFlipState.pending_slot : 0;
		int32_t evalY0 = job.ry0, evalY1 = job.ry1;
		enum hkdr_action act = hkdr_evaluate(&gRowsState, job.pixels, &key, slot, dual,
		    micros(mach_absolute_time()), &evalY0, &evalY1);
		uint64_t now = mach_absolute_time(), elapsedNs = 0;
		if (fRowsReportAt == 0) fRowsReportAt = now;
		absolutetime_to_nanoseconds(now - fRowsReportAt, &elapsedNs);
		if (elapsedNs >= 5ULL * NSEC_PER_SEC) {
			uint64_t avg = gRowsState.frames ? (gRowsState.rows_drawn / gRowsState.frames) : 0;
			IOLog("fbrows: frames=%llu skipped=%llu partial=%llu full=%llu hash_skipped=%llu avg_rows=%llu key_chg=%llu catchup=%llu span=%llu\n",
			    gRowsState.frames, gRowsState.skipped, gRowsState.partial, gRowsState.full,
			    gRowsState.hash_skipped, avg, gRowsState.key_changes, gRowsState.slot_catchups, gRowsState.full_span);
			fRowsReportAt = now;
		}
		if (act == HKDR_SKIP) {
			fRowsFrameSkipped = true;
			return;
		}
		job.ry0 = evalY0;
		job.ry1 = evalY1;
	}
	targetGeometry(s, &job, dx, dy, dw, dh);
	if (fThreads <= 1 || fDiff || fHelpersStarted + 1 < fThreads) {
		drawRows(&job, job.ry0, job.ry1, fBlendRow);
		return;
	}
	/* shared out: the helpers take their rows, this thread the first share, then waits for them */
	IOLockLock(fHelperLock);
	fHelperJob = &job;
	fHelpersBusy = fThreads - 1;
	fHelperGeneration++;
	IOLockWakeup(fHelperLock, &fHelperGeneration, false);
	IOLockUnlock(fHelperLock);
	{
		int32_t last = job.ry0 + (int32_t) ((int64_t) (job.ry1 - job.ry0) / fThreads);
		uint64_t wrote;

		beamWait(&job, last);
		wrote = mach_absolute_time();
		drawRows(&job, job.ry0, last, fBlendRow);
		beamShareDone(&job, 0, job.ry0, last, wrote);
		wrote = mach_absolute_time() - wrote;
		/* (on the average, lately: one preempted now and then is no reason to give up a scan every time) */
		fBeamShare += (int64_t) (wrote - fBeamShare) / 8;
	}
	IOLockLock(fHelperLock);
	while (fHelpersBusy != 0) {
		IOLockSleep(fHelperLock, &fHelpersBusy, THREAD_UNINT);
	}
	IOLockUnlock(fHelperLock);
}

/*
 * How evenly the frames of the last seconds came: how many followed the one before within the
 * time of one refresh at 120, 60, 40 and 30 a second, and the times half and 95 in 100 of them
 * stayed under. With the lock held.
 */
void
IOMobileFramebuffer::reportFrameTimes(void)
{
	static const uint32_t limits[] = { 10, 18, 26, 35, FRAME_TIMES + 1 };
	uint32_t within[sizeof(limits) / sizeof(limits[0])] = { 0 }, total = 0, sum = 0, half = 0, most = 0;

	for (uint32_t ms = 0; ms <= FRAME_TIMES; ms++) {
		for (uint32_t i = 0; i < sizeof(limits) / sizeof(limits[0]); i++) {
			if (ms < limits[i]) {
				within[i] += fFrameTimes[ms];
				break;
			}
		}
		total += fFrameTimes[ms];
	}
	for (uint32_t ms = 0; ms <= FRAME_TIMES && total != 0; ms++) {
		sum += fFrameTimes[ms];
		if (half == 0 && 2 * sum >= total) {
			half = ms + 1;
		}
		if (most == 0 && 100 * sum >= 95 * total) {
			most = ms + 1;
		}
	}
	if (total != 0) {
		IOLog("MiniIOMobileFramebuffer: from one frame to the next: %u times under 10 ms, %u under 18, %u under 26, %u under 35, "
		    "%u longer (the longest %u ms); half under %u ms, 95 in 100 under %u ms; %u pauses\n", within[0], within[1],
		    within[2], within[3], within[4], fFrameLongest, half, most, fFramePauses);
	}
	bzero(fFrameTimes, sizeof(fFrameTimes));
	fFramePauses = fFrameLongest = 0;
}

/* SwapEnd: the swap is handed to the thread that puts frames on the panel, as soon as that has no other waiting. */
void
IOMobileFramebuffer::present(const uint8_t * swap)
{
	AbsoluteTime deadline;

	uint64_t now = mach_absolute_time(), period, pause;

	/* (a frame that is late on the panel was late here already, or it was not: for telling whose it is) */
	nanoseconds_to_absolutetime(NSEC_PER_SEC / refreshHz() * 5 / 4, &period);
	nanoseconds_to_absolutetime(FRAME_PAUSE * NSEC_PER_MSEC, &pause);
	clock_interval_to_deadline(SWAP_HELD_MS, kMillisecondScale, &deadline);
	if (gTouchLat) {
		hakios_tl("tl: s %u at %llu\n", swapWord(swap, SWAP_ID), micros(now));
	}
	IOLockLock(fSwapLock);
	fStatSwapsLate += fSwapTime != 0 && now - fSwapTime > period && now - fSwapTime < pause;
	fSwapTime = now;
	fStatHeld += fSwapsWaiting >= swapQueue();
	while (fSwapsWaiting >= swapQueue()) {
		if (IOLockSleepDeadline(fSwapLock, &fSwapsWaiting, deadline, THREAD_UNINT) == THREAD_TIMED_OUT &&
		    fSwapsWaiting >= swapQueue()) {
			fStatLost++;                    /* (the GPU has stopped answering: the frame before is waiting for it) */
			IOLockUnlock(fSwapLock);
			return;
		}
	}
	unsigned slot = (fSwapFirst + fSwapsWaiting) % SWAP_QUEUE;

	memcpy(fSwap[slot], swap, SWAP_SIZE);
	for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
		uint32_t sid = swapWord(swap, SWAP_SURFACE(layer));

		fSwapSurfaces[slot][layer] = sid != 0 ? MiniIOSurfaceCopy(sid) : NULL;
		if (gPPDiag) {
			struct minisurf_gpu_snapshot state;
			MiniIOSurfaceGPUSnapshot(fSwapSurfaces[slot][layer], &state);
			fSwapDrawn[slot][layer] = state.drawn;
		}
		if (fSwapSurfaces[slot][layer] != NULL && MiniDisplayTraceActive()) {
			struct hkdt_record trace = {};
			trace.type = HKDT_ENQUEUE;
			trace.data.gpu.swap = swapWord(swap, SWAP_ID);
			trace.data.gpu.layer = layer;
			MiniIOSurfaceTrace(fSwapSurfaces[slot][layer], &trace);
		}
	}
	if (MiniSurfaceLeaseEnabled()) {
		bool ok = true;
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			MiniIOSurface *s = fSwapSurfaces[slot][layer];
			if (swapWord(swap, SWAP_SURFACE(layer)) != 0 && (!s ||
			    !MiniSurfaceLeaseAcquire(s, swapWord(swap, SWAP_ID), layer, &fSwapLease[slot][layer]))) ok = false;
		}
		if (!ok) {
			for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
				MiniSurfaceLeaseRelease(&fSwapLease[slot][layer]);
				if (fSwapSurfaces[slot][layer]) MiniIOSurfaceDrop(fSwapSurfaces[slot][layer]);
				fSwapSurfaces[slot][layer] = NULL;
			}
			fStatLost++;
			IOLockUnlock(fSwapLock);
			static uint32_t refused;
			if (refused++ < 8) IOLog("sourcelease: swap %u refused: no exact GPU-owned backing/fence lease\n", swapWord(swap, SWAP_ID));
			return;
		}
	}
	fSwapsWaiting++;
	IOLockWakeup(fSwapLock, fSwap, true);
	IOLockUnlock(fSwapLock);
}

void
IOMobileFramebuffer::presenterMain(void * self, wait_result_t result __unused)
{
	((IOMobileFramebuffer *) self)->presenter();
}

void
IOMobileFramebuffer::presenter(void)
{
	static uint8_t swap[SWAP_SIZE];         /* (one thread) */
	MiniIOSurface * surfaces[SWAP_LAYERS] = { NULL };
	bool unsettled = false;                 /* the frame on the panel was drawn unfiltered, and its surfaces are held */
	uint64_t lastFrame = 0, settleTime;
	unsigned fastFrames = 0;
	uint32_t shownDrawn[SWAP_LAYERS] = { 0 };       /* what the GPU had last been asked to draw into the surfaces on the panel */
	uint32_t queuedDrawn[SWAP_LAYERS] = { 0 };
	struct minisurf_lease leases[SWAP_LAYERS] = {};

	nanoseconds_to_absolutetime(SETTLE_MS * NSEC_PER_MSEC, &settleTime);

	for (;;) {
		IOLockLock(fSwapLock);
		while (fSwapsWaiting == 0) {
			uint64_t deadline;

			if (!unsettled) {
				IOLockSleep(fSwapLock, fSwap, THREAD_UNINT);
				continue;
			}
			clock_interval_to_deadline(SETTLE_MS, NSEC_PER_MSEC, &deadline);
			if (IOLockSleepDeadline(fSwapLock, fSwap, deadline, THREAD_UNINT) == THREAD_TIMED_OUT && fSwapsWaiting == 0) {
				IOLockUnlock(fSwapLock);
				/* the frame's surfaces again, by their IDs: they were let go of as soon as the frame was on the panel */
				for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
					uint32_t sid = swapWord(swap, SWAP_SURFACE(layer));

					surfaces[layer] = sid != 0 ? MiniIOSurfaceCopy(sid) : NULL;
				}
				/*
				 * Not from a surface the GPU has been asked to draw into since: CoreAnimation has it back, and the
				 * next frame in it half drawn, tile by tile, is what the panel would get (bands of the picture with
				 * pieces missing, at the start of a gesture; the next frame comes in a moment anyway).
				 */
				{
					bool reused = false;

					for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
						reused = reused || (surfaces[layer] != NULL && surfaces[layer]->drawn != shownDrawn[layer]);
					}
					if (reused) {
						fStatSettleReused++;
						for (unsigned layer = 0; MiniDisplayTraceActive() && layer < SWAP_LAYERS; layer++) {
							if (surfaces[layer] != NULL) {
								struct hkdt_record trace = {};
								trace.type = HKDT_SETTLE_SKIP;
								trace.data.gpu.swap = swapWord(swap, SWAP_ID);
								trace.data.gpu.layer = layer;
								trace.data.gpu.target = shownDrawn[layer];
								MiniIOSurfaceTrace(surfaces[layer], &trace);
							}
						}
					} else {
						settle(swap, surfaces, shownDrawn);
					}
				}
				for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
					if (surfaces[layer] != NULL) {
						MiniIOSurfaceDrop(surfaces[layer]);
						surfaces[layer] = NULL;
					}
				}
				unsettled = false;
				IOLockLock(fSwapLock);
			}
		}
		IOLockUnlock(fSwapLock);
		/* the frame before is done with now, settled or not */
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			if (surfaces[layer] != NULL) {
				MiniIOSurfaceDrop(surfaces[layer]);
				surfaces[layer] = NULL;
			}
		}
		IOLockLock(fSwapLock);
		memcpy(swap, fSwap[fSwapFirst], SWAP_SIZE);
		memcpy(surfaces, fSwapSurfaces[fSwapFirst], sizeof(surfaces));
		if (MiniSurfaceLeaseEnabled()) {
			memcpy(leases, fSwapLease[fSwapFirst], sizeof(leases));
			bzero(fSwapLease[fSwapFirst], sizeof(leases)); /* move ownership to this presenter */
		}
		if (gPPDiag) {
			memcpy(queuedDrawn, fSwapDrawn[fSwapFirst], sizeof(queuedDrawn));
		}
		IOLockUnlock(fSwapLock);
		{
			uint64_t now = mach_absolute_time();

			fastFrames = lastFrame != 0 && now - lastFrame <= settleTime ? fastFrames + 1 : 0;
			fFilterFrame = fastFrames < FAST_FRAMES;
			for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
				shownDrawn[layer] = surfaces[layer] != NULL ? surfaces[layer]->drawn : 0;
			}
			show(swap, surfaces, queuedDrawn, leases);
			for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) MiniSurfaceLeaseRelease(&leases[layer]);
			lastFrame = mach_absolute_time();
		}
		unsettled = gFilter == 2 && !fFilterFrame && (!MiniSurfaceLeaseEnabled() || fSourceFrameShown);
		/*
		 * The surfaces are let go of as soon as their pixels are in the panel's memory, not when the next frame comes:
		 * held, they were in use to CoreAnimation, which had no surface to draw the next frame into while that one
		 * waited for its beat (up to a refresh) -- its swaps came 9.6 ms apart at the median, not 8.3 (3 November,
		 * touch_lat=1). The filtered frame once they stop (fb_filter=2) takes them again by their IDs.
		 */
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			if (surfaces[layer] != NULL) {
				MiniIOSurfaceDrop(surfaces[layer]);
				surfaces[layer] = NULL;
			}
		}
		MiniIOSurfaceClearKept();               /* (the next frame is some milliseconds away) */
	}
}

/*
 * The frame on the panel once more, filtered (fb_filter=2): the same layers from the same surfaces where show() put
 * them, nothing else (no turn to wait for, no swap to hand on, nothing counted). Its surfaces were held since.
 */
void
IOMobileFramebuffer::settle(const uint8_t * swap, MiniIOSurface ** surfaces, const uint32_t *expectedDrawn)
{
	int32_t src[4], dst[4];
	struct minisurf_lease leases[SWAP_LAYERS] = {};

	if (!fGraphics) {
		return;
	}
	if (MiniSurfaceLeaseEnabled()) {
		bool ok = true;
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			if (surfaces[layer] && (!MiniSurfaceLeaseAcquire(surfaces[layer], swapWord(swap, SWAP_ID), layer, &leases[layer]) ||
			    surfaces[layer]->drawn != expectedDrawn[layer] || !MiniSurfaceLeaseWait(&leases[layer], SWAP_GPU_MS))) ok = false;
		}
		if (!ok) {
			for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) MiniSurfaceLeaseRelease(&leases[layer]);
			fStatSettleReused++;
			return;
		}
	}
	fSettling = true;
	fTraceSwap = swapWord(swap, SWAP_ID);
	fRowsFrameSkipped = false;
	fRowsSingleLayer = false;
	if (gRows == 1) {
		hkdr_invalidate_all(&gRowsState);
	}
	flipBegin();
	for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
		fTraceLayer = layer;
		MiniIOSurface * s = surfaces[layer];

		if (s == NULL || s->info.bytesPerElement != 4 || s->info.planeCount != 0) {
			continue;
		}
		memcpy(src, swap + SWAP_SOURCE(layer), sizeof(src));
		memcpy(dst, swap + SWAP_DEST(layer), sizeof(dst));
		targetBegin();
		fActiveSourceLease = MiniSurfaceLeaseEnabled() ? &leases[layer] : NULL;
		drawLayer(s, src, dst);
		fActiveSourceLease = NULL;
	}
	fSettling = false;
	bool validTargetSource = true;
	if (MiniSurfaceLeaseEnabled()) {
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			if (leases[layer].surface && !MiniSurfaceLeaseValidate(&leases[layer])) validTargetSource = false;
			MiniSurfaceLeaseRelease(&leases[layer]);
		}
	}
	targetCommit(validTargetSource); /* staging is CPU-private; source reads already finished under their leases */
	flipCommit(validTargetSource);
	fStatSettled++;
}

/* Linux v6.6 dpu_4_0_sdm845.h, dpu_hw_pingpong.c, dpu_hw_ctl.c and
 * dpu_hw_interrupts.c. Offsets below are relative to MDP (MDSS + 0x1000).
 * The ONLY MMIO accessor in these diagnostics is a volatile load. No IRQ ack.
 * All four PPs are observed: CTL's LM0/1/2/5 map to PP0/1/2/3; a static route
 * is only a candidate, not proof of a live transfer or of external TE edges. */
static uint32_t
ppDiagRead(vm_offset_t mdp, uint32_t offset)
{
	return *(volatile const uint32_t *)(mdp + offset);
}

void
IOMobileFramebuffer::traceInit(void)
{
	if (!MiniDisplayTraceEnabled()) {
		return;
	}
	uint32_t mb = gTraceMB >= 8 && gTraceMB <= 128 ? gTraceMB : 64;
	uint64_t bytes = (uint64_t) mb << 20;
	IOBufferMemoryDescriptor * memory = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task,
	    kIODirectionInOut | kIOMemoryPhysicallyContiguous, bytes, ~0ULL);
	if (memory == NULL) {
		IOLog("fbtrace: allocation failed; no binary timeline (not a pass)\n");
		return;
	}
	/* Retained for this boot, like loader_recording; the loader needs it after XNU returns. */
	struct hkdt_header * h = (struct hkdt_header *) memory->getBytesNoCopy();
	IOByteCount contiguous = 0;
	uint64_t physical = memory->getPhysicalSegment(0, &contiguous);
	if (h == NULL || physical == 0 || contiguous < bytes) {
		memory->release();
		IOLog("fbtrace: allocation is not a contiguous transport; disabled\n");
		return;
	}
	bzero(h, bytes);
	h->magic = HKDT_MAGIC;
	h->version = 1;
	h->header_bytes = HKDT_HEADER_BYTES;
	h->record_bytes = HKDT_RECORD_BYTES;
	h->capacity = (uint32_t) ((bytes - HKDT_HEADER_BYTES) / HKDT_RECORD_BYTES);
	h->buffer_bytes = bytes;
	h->cpu_fb_pa = vinfo.v_physaddr;
	h->width = fPanelWidth;
	h->height = fPanelHeight;
	h->row_bytes = fRowBytes;
	h->sample_us = gTraceUS >= 1000 && gTraceUS <= 100000 ? gTraceUS : 1000;
	loader_display_trace[0] = physical;
	loader_display_trace[1] = bytes;
	loader_display_trace[2] = (uint64_t) (uintptr_t) h;
	__atomic_store_n(&gDisplayTrace, h, __ATOMIC_RELEASE);
	thread_t thread;
	if (kernel_thread_start(traceSamplerMain, this, &thread) != KERN_SUCCESS) {
		displayTraceFreeze(HKDT_EARLY_RETURN);
		IOLog("fbtrace: sampler thread failed; timeline unavailable\n");
		return;
	}
	thread_set_thread_name(thread, "display: read-only observations");
	thread_deallocate(thread);
	IOLog("fbtrace: %u MiB, %u records, %u us poll, boot framebuffer PA=%#llx; no wrap, no IRQ ack\n",
	    mb, h->capacity, h->sample_us, h->cpu_fb_pa);
}

void
IOMobileFramebuffer::traceStart(void)
{
	struct hkdt_header * h = __atomic_load_n(&gDisplayTrace, __ATOMIC_ACQUIRE);
	if (h == NULL || __atomic_load_n(&h->state, __ATOMIC_ACQUIRE) != 0) {
		return;
	}
	/* SDM845 DT DSI0=0xae94000. Linux v6.6 dsi_cfg.h: DSI_6G_REG_SHIFT=4.
	 * STATUS0 0x004 and INTR_CTRL 0x10c are relative to that shifted base!
	 * Verify 6G v2.2.1 before sampling; do not enable clocks or reset anything. */
	fTraceDSI = ml_io_map(0x0ae94000UL, 0x4000);
	if (fTraceDSI != 0) {
		fTraceDSIMajor = ppDiagRead(fTraceDSI, 4 + 0x1f0) >> 24;
		fTraceDSIMinor = ppDiagRead(fTraceDSI, 0);
		fTraceDSIValid = fTraceDSIMajor == 3 && fTraceDSIMinor == 0x20020001;
	}
	IOLog("fbtrace: DSI0 major=%u minor=0x%x status sampling=%u; unknown version stays unread\n",
	    fTraceDSIMajor, fTraceDSIMinor, fTraceDSIValid);
	h->begin_us = micros(mach_absolute_time());
	/* Publishes fPPDiagMap and the DSI mapping/version to the sampler. */
	__atomic_store_n(&h->state, 1, __ATOMIC_RELEASE);
	traceHardware(HKDT_START);
}

void
IOMobileFramebuffer::traceHardware(uint32_t type)
{
	if (!MiniDisplayTraceActive()) {
		return;
	}
	struct hkdt_record r = {};
	r.type = type;
	r.begin_us = micros(mach_absolute_time());
	__asm__ volatile ("dsb sy" ::: "memory"); /* bound diagnostic MMIO reads, not a rendering/cache policy change */
	struct hkdt_hw_data * d = &r.data.hw;
	d->cpu_fb_pa = vinfo.v_physaddr;
	d->ctl_top = ppDiagRead(fPPDiagMap, 0x1014);
	d->lm_route = ppDiagRead(fPPDiagMap, 0x1000);
	/* Only the already-observed legacy CTL0/LM0/VIG0 route. Unknown routing is NOT inferred. */
	if (d->ctl_top == 0x20020 && d->lm_route == 0x1000005 &&
	    ppDiagRead(fPPDiagMap, 0x1040) == 0 && ppDiagRead(fPPDiagMap, 0x1070) == 0 &&
	    ppDiagRead(fPPDiagMap, 0x10a0) == 0) {
		d->valid |= HKDT_HW_ROUTE_VALID;
		d->sspp_address = ppDiagRead(fPPDiagMap, 0x4000 + 0x14);
		d->sspp_stride = ppDiagRead(fPPDiagMap, 0x4000 + 0x24);
		d->sspp_format = ppDiagRead(fPPDiagMap, 0x4000 + 0x30);
		d->sspp_op = ppDiagRead(fPPDiagMap, 0x4000 + 0x38);
	}
	d->pp_rd = ppDiagRead(fPPDiagMap, 0x70014);
	d->pp_wr = ppDiagRead(fPPDiagMap, 0x7002c);
	d->pp_tear = ppDiagRead(fPPDiagMap, 0x70000);
	d->pp_sync = ppDiagRead(fPPDiagMap, 0x70004);
	d->pp_autorefresh = ppDiagRead(fPPDiagMap, 0x70030);
	d->irq = ppDiagRead(fPPDiagMap, 0x14);
	d->irq2 = ppDiagRead(fPPDiagMap, 0xc);
	d->irq_enable = ppDiagRead(fPPDiagMap, 0x10);
	d->irq_enable2 = ppDiagRead(fPPDiagMap, 8);
	d->ctl_start = ppDiagRead(fPPDiagMap, 0x101c);
	d->dsi_major = fTraceDSIMajor;
	d->dsi_minor = fTraceDSIMinor;
	if (fTraceDSIValid) {
		d->valid |= HKDT_HW_DSI_VALID;
		d->dsi_status = ppDiagRead(fTraceDSI, 4 + 0x004);
		d->dsi_irq = ppDiagRead(fTraceDSI, 4 + 0x10c);
	}
	__asm__ volatile ("dsb sy" ::: "memory");
	r.end_us = micros(mach_absolute_time());
	MiniDisplayTraceAppend(&r);
}

void
IOMobileFramebuffer::traceSamplerMain(void * self, wait_result_t result __unused)
{
	IOMobileFramebuffer * fb = (IOMobileFramebuffer *) self;
	struct hkdt_header * h = __atomic_load_n(&gDisplayTrace, __ATOMIC_ACQUIRE);
	uint32_t seconds = gPPSeconds >= 1 && gPPSeconds <= 600 ? gPPSeconds : 300;
	while (__atomic_load_n(&h->state, __ATOMIC_ACQUIRE) != 2) {
		if (micros(mach_absolute_time() - fb->fPPDiagEpoch) >= ((uint64_t) gPPStart + seconds) * 1000000) {
			fb->traceHardware(HKDT_END);
			displayTraceFreeze(0);
			break;
		}
		if (MiniDisplayTraceActive()) {
			fb->traceHardware(HKDT_HW);
			struct hkdt_record progress = {};
			progress.type = HKDT_GPU_PROGRESS;
			MiniIOSurfaceTrace(NULL, &progress);
		}
		uint64_t deadline;
		clock_interval_to_deadline(h->sample_us, NSEC_PER_USEC, &deadline);
		clock_delay_until(deadline); /* diagnostic sampling only; never in the display/GPU scheduling path */
	}
}

bool
IOMobileFramebuffer::ppDiagActive(void)
{
	if (gPPDiag != 1 || !fGraphics || fPPDiagStopped) {
		return false;
	}
	uint64_t elapsed = micros(mach_absolute_time() - fPPDiagEpoch) / 1000000;
	uint32_t seconds = gPPSeconds >= 1 && gPPSeconds <= 600 ? gPPSeconds : 300;
	if (elapsed < gPPStart) {
		return false;
	}
	if (elapsed >= (uint64_t) gPPStart + seconds) {
		fPPDiagStopped = true;
		if (fPPDiagMap != 0) {
			ppDiagConfig();
			traceHardware(HKDT_END);
		}
		displayTraceFreeze(0);
		MiniSurfaceLeaseReport();
		IOLog("fbdiag: end frames=%u timeout_layers=%u changed_layers=%u pending_layers=%u anomaly_logs=%u\n",
		    fPPDiagFrames, fPPDiagTimeouts, fPPDiagChanged, fPPDiagPending, fPPDiagAnomalyLogs);
		return false;
	}
	if (!fPPDiagTried) {
		char version[128] = "";
		fPPDiagTried = true;
		if (!PE_parse_boot_argn("hakios_kver", version, sizeof(version)) ||
		    strnstr(version, "-sdm845-", sizeof(version)) == NULL) {
			IOLog("fbdiag: refused: only SDM845 catalogue is supported; no MMIO read\n");
			return false;
		}
		vm_offset_t mapped = ml_io_map(0x0ae00000UL, 0x80000);
		if (mapped == 0) {
			IOLog("fbdiag: refused: MDP mapping failed\n");
			return false;
		}
		fPPDiagMap = mapped + 0x1000;
		IOLog("fbdiag: begin t=%llu window=%u every=%u panel=%ux%u stride=%u threads=%u beam=%u; "
		    "single boot framebuffer; CPU copy is NOT kickoff/tx-done; IRQs sticky, snapshots non-atomic\n",
		    micros(mach_absolute_time()), seconds, gPPEvery, fPanelWidth, fPanelHeight, fRowBytes, fThreads, fBeamIntf != 0);
		ppDiagConfig();
		traceStart();
	}
	return fPPDiagMap != 0;
}

/* Repeat configuration near the observations and at the end: the loader's live
 * log on fajita does not expose this IOLog ring, and the one-shot initial dump
 * was overwritten before the first diagnostic kernel returned (215449-run.log).
 * This changes log retention only, never TE or presentation scheduling. */
void
IOMobileFramebuffer::ppDiagConfig(void)
{
	IOLog("fbdiag: config_at t=%llu n=%u\n", micros(mach_absolute_time()), fPPDiagFrames);
	for (unsigned ctl = 0; ctl < 5; ctl++) {
		uint32_t base = 0x1000 + ctl * 0x200;
		uint32_t top = ppDiagRead(fPPDiagMap, base + 0x14);
		IOLog("fbdiag: ctl=%u top=0x%x intf_code=%u cmd=%u start=0x%x flush=0x%x\n",
		    ctl, top, (top >> 4) & 15, (top >> 17) & 1,
		    ppDiagRead(fPPDiagMap, base + 0x1c), ppDiagRead(fPPDiagMap, base + 0x18));
		for (unsigned pp = 0; pp < 4; pp++) {
			unsigned lm = pp == 3 ? 5 : pp;
			IOLog("fbdiag: route ctl=%u lm=%u candidate_pp=%u layer=0x%x ext=0x%x ext2=0x%x ext3=0x%x\n",
			    ctl, lm, pp, ppDiagRead(fPPDiagMap, base + (lm == 5 ? 0x24 : lm * 4)),
			    ppDiagRead(fPPDiagMap, base + 0x40 + lm * 4),
			    ppDiagRead(fPPDiagMap, base + 0x70 + lm * 4),
			    ppDiagRead(fPPDiagMap, base + 0xa0 + lm * 4));
		}
	}
	for (unsigned pp = 0; pp < 4; pp++) {
		uint32_t base = 0x70000 + pp * 0x800;
		uint32_t sync = ppDiagRead(fPPDiagMap, base + 4);
		IOLog("fbdiag: config pp=%u phys=0x%x tear=0x%x sync=0x%x counter=%u ext_te=%u height=0x%x "
		    "init=0x%x threshold=0x%x start=0x%x rd_irq_cfg=0x%x wr_count_cfg=0x%x autorefresh=0x%x\n",
		    pp, 0x0ae01000u + base, ppDiagRead(fPPDiagMap, base), sync, (sync >> 19) & 1, (sync >> 20) & 1,
		    ppDiagRead(fPPDiagMap, base + 8), ppDiagRead(fPPDiagMap, base + 0x10),
		    ppDiagRead(fPPDiagMap, base + 0x18), ppDiagRead(fPPDiagMap, base + 0x1c),
		    ppDiagRead(fPPDiagMap, base + 0x20), ppDiagRead(fPPDiagMap, base + 0xc),
		    ppDiagRead(fPPDiagMap, base + 0x30));
	}
}

void
IOMobileFramebuffer::ppDiagSample(struct fb_pp_sample * s)
{
	s->begin = micros(mach_absolute_time());
	s->irq = ppDiagRead(fPPDiagMap, 0x14);
	s->irq2 = ppDiagRead(fPPDiagMap, 0xc);
	s->enable = ppDiagRead(fPPDiagMap, 0x10);
	s->enable2 = ppDiagRead(fPPDiagMap, 8);
	for (unsigned ctl = 0; ctl < 5; ctl++) {
		s->ctlStart[ctl] = ppDiagRead(fPPDiagMap, 0x1000 + ctl * 0x200 + 0x1c);
	}
	for (unsigned pp = 0; pp < 4; pp++) {
		s->count[pp] = ppDiagRead(fPPDiagMap, 0x70000 + pp * 0x800 + 0x14);
		s->line[pp] = ppDiagRead(fPPDiagMap, 0x70000 + pp * 0x800 + 0x2c);
	}
	s->end = micros(mach_absolute_time());
}

void
IOMobileFramebuffer::ppDiagPrint(uint32_t swapID, const char * phase, const struct fb_pp_sample * s)
{
	IOLog("fbdiag: sample swap=%u phase=%s t=%llu end=%llu irq=0x%x irq2=0x%x en=0x%x en2=0x%x "
	    "ctl_start=%x,%x,%x,%x,%x kickoff_latched=0x%x\n", swapID, phase, s->begin, s->end,
	    s->irq, s->irq2, s->enable, s->enable2, s->ctlStart[0], s->ctlStart[1], s->ctlStart[2],
	    s->ctlStart[3], s->ctlStart[4], (s->irq2 >> 9) & 31);
	for (unsigned pp = 0; pp < 4; pp++) {
		IOLog("fbdiag: pp swap=%u phase=%s pp=%u raw=0x%x rd_frame=%u rd_line=%u wr_line=%u "
		    "done_latched=%u rd_latched=%u\n", swapID, phase, pp, s->count[pp], s->count[pp] >> 16,
		    s->count[pp] & 0xffff, s->line[pp] & 0xffff, (s->irq >> (8 + pp)) & 1, (s->irq >> (12 + pp)) & 1);
	}
}

/* A swap's surfaces onto the panel, once the GPU is done with them. */
void
IOMobileFramebuffer::show(const uint8_t * swap, MiniIOSurface ** surfaces, const uint32_t * queuedDrawn, struct minisurf_lease *leases)
{
	uint32_t set = swapWord(swap, SWAP_LAYERS_SET);
	uint64_t began = mach_absolute_time(), nanos, ready, shown, drawn;
	uint32_t layers = 0;
	MiniIOSurface * recorded = NULL;
	bool report;
	fTraceSwap = swapWord(swap, SWAP_ID);
	bool diag = ppDiagActive();
	struct fb_pp_sample copyBegin = {}, copyEnd = {};
	struct minisurf_gpu_snapshot waitState[SWAP_LAYERS] = {}, copyState[SWAP_LAYERS] = {}, endState[SWAP_LAYERS] = {};
	uint32_t timeoutMask = 0;
	uint64_t waitAt = 0, copyAt = 0;

	if (diag) {
		waitAt = micros(mach_absolute_time());
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			MiniIOSurfaceGPUSnapshot(surfaces[layer], &waitState[layer]);
		}
	}
	fSourceFrameShown = false;
	if (MiniSurfaceLeaseEnabled()) {
		bool valid = true;
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			if (surfaces[layer] && !MiniSurfaceLeaseWait(&leases[layer], SWAP_GPU_MS)) valid = false;
		}
		if (!valid) {
			/* Do not show an unfinished/invalid generation. Caller releases every moved lease. */
			IOLockLock(fSwapLock);
			fSwapFirst = (fSwapFirst + 1) % SWAP_QUEUE;
			fSwapsWaiting--; fStatLost++;
			IOLockWakeup(fSwapLock, &fSwapsWaiting, true);
			IOLockUnlock(fSwapLock);
			return;
		}
	}
	for (unsigned layer = 0; !MiniSurfaceLeaseEnabled() && layer < SWAP_LAYERS; layer++) {
		if (surfaces[layer] != NULL && !MiniIOSurfaceDrawn(surfaces[layer], SWAP_GPU_MS, swapWord(swap, SWAP_ID), layer)) {
			timeoutMask |= 1u << layer;
			IOLog("MiniIOMobileFramebuffer: swap %u: the GPU is not done with surface %u after %u ms; shown as it is\n",
			    swapWord(swap, SWAP_ID), swapWord(swap, SWAP_SURFACE(layer)), SWAP_GPU_MS);
		}
	}
	fStatWaiting += mach_absolute_time() - began;
	began = ready = mach_absolute_time();
	fBeamScan = fBeamIntf != 0 ? beamNextScan(began) : 0;
	if (fBeamIntf != 0) {
		/* (on the panel when that scan reads it: that is the beat now, kept by the panel) */
		fStatOnBeat++;
	} else if (gOnTheBeat) {
		uint64_t period, aim, next;

		nanoseconds_to_absolutetime(NSEC_PER_SEC / refreshHz(), &period);
		aim = period * 3 / 8;
		next = fReady;
		fReady = began;
		if (fBeat == 0 || began - next > period * 3 / 2) {
			fBeat = began;
		} else {
			for (next = fBeat + period; next < began; next += period) {
			}
			if (next - began > aim) {
				next -= (next - began - aim) / 8;
			} else {
				next += (aim - (next - began)) / 8;
			}
			clock_delay_until(next);
			fBeat = next;
			fStatOnBeat++;
			fStatBeatWait += mach_absolute_time() - began;
			began = mach_absolute_time();
		}
	}
	bool sourceValid = true;
	if (MiniSurfaceLeaseEnabled()) {
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			if (surfaces[layer] && !MiniSurfaceLeaseValidate(&leases[layer])) sourceValid = false;
		}
	}
	shown = began;
	/* its turn has come: the swap after it may be handed over */
	IOLockLock(fSwapLock);
	fSwapFirst = (fSwapFirst + 1) % SWAP_QUEUE;
	fSwapsWaiting--;
	IOLockWakeup(fSwapLock, &fSwapsWaiting, true);
	IOLockUnlock(fSwapLock);
	if (!sourceValid) { fStatLost++; return; }
	IOLockLock(fLock);
	if (fLastFrame != 0) {
		absolutetime_to_nanoseconds(began - fLastFrame, &nanos);
		nanos /= NSEC_PER_MSEC;
		if (nanos >= FRAME_PAUSE) {
			fFramePauses++;
		} else {
			fFrameTimes[nanos < FRAME_TIMES ? nanos : FRAME_TIMES]++;
			fFrameLongest = nanos > fFrameLongest ? (uint32_t) nanos : fFrameLongest;
		}
	}
	fLastFrame = began;
	report = fSwapsShown < 8;
	if (report) {
		IOLog("MiniIOMobileFramebuffer: swap %u (#%u): surfaces %u %u %u %u, layers set 0x%x cleared 0x%x\n",
		    swapWord(swap, SWAP_ID), fSwapsShown, swapWord(swap, SWAP_SURFACE(0)), swapWord(swap, SWAP_SURFACE(1)),
		    swapWord(swap, SWAP_SURFACE(2)), swapWord(swap, SWAP_SURFACE(3)), set, swapWord(swap, SWAP_LAYERS_CLEARED));
	}
	if (diag) {
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			MiniIOSurfaceGPUSnapshot(surfaces[layer], &copyState[layer]);
		}
		ppDiagSample(&copyBegin);
		copyAt = micros(mach_absolute_time());
	}
	flipBegin();
	fRowsFrameSkipped = false;
	{
		unsigned activeDrawLayers = 0;
		bool hasClear = false;
		for (unsigned l = 0; l < SWAP_LAYERS; l++) {
			uint32_t lsid = swapWord(swap, SWAP_SURFACE(l));
			if (lsid == 0) {
				if (l == 0 && (set & 1) && fGraphics) hasClear = true;
			} else if (surfaces[l] != NULL && surfaces[l]->info.bytesPerElement == 4 && surfaces[l]->info.planeCount == 0) {
				activeDrawLayers++;
			}
		}
		fRowsSingleLayer = (gRows == 1 && !fTargetActive && !fDiff && !hasClear && activeDrawLayers == 1);
		if (gRows == 1 && !fRowsSingleLayer) {
			hkdr_invalidate_all(&gRowsState);
		}
	}
	for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
		fTraceLayer = layer;
		uint32_t sid = swapWord(swap, SWAP_SURFACE(layer));
		int32_t src[4], dst[4];
		MiniIOSurface * s;

		layers |= sid != 0 ? 1u << layer : 0;
		/* the frames' surfaces: is it a few, in turn? */
		for (unsigned i = 0; layer == 0 && sid != 0 && i < 8; i++) {
			if (fStatSurfaces[i] == 0 || fStatSurfaces[i] == sid) {
				fStatSurfaces[i] = sid;
				break;
			}
		}
		if (sid == 0) {
			/* the bottom layer taken away: nothing is shown, the screen is black */
			if (layer == 0 && (set & 1) && fGraphics) {
				targetBegin();
				uint8_t *clearTarget = fTargetActive ? fTargetStage : flipOutputBase();
				if (fTargetActive) fTargetReason |= HKDT_TGT_CLEAR;
				struct hkdt_record trace = {};
				trace.type = HKDT_CLEAR_BEGIN;
				trace.flags = fTargetActive ? HKDT_STAGING_COPY : 0;
				trace.data.gpu.swap = swapWord(swap, SWAP_ID);
				trace.data.gpu.target = __atomic_add_fetch(&gTraceCopySerial, 1, __ATOMIC_RELAXED);
				trace.data.gpu.destination_va = (uint64_t) (uintptr_t) clearTarget;
				trace.data.gpu.aux[1] = fPanelHeight;
				trace.data.gpu.aux[3] = fRowBytes;
				MiniDisplayTraceAppend(&trace);
				for (uint32_t y = 0; y < fPanelHeight; y++) {
					bzero(clearTarget + (size_t) y * fRowBytes, (size_t) fPanelWidth * 4);
				}
				trace.type = HKDT_CLEAR_END;
				trace.begin_us = trace.end_us = 0;
				MiniDisplayTraceAppend(&trace);
			}
			continue;
		}
		memcpy(src, swap + SWAP_SOURCE(layer), sizeof(src));
		memcpy(dst, swap + SWAP_DEST(layer), sizeof(dst));
		s = surfaces[layer];
		if (report) {
			IOLog("MiniIOMobileFramebuffer: swap %u layer %u: surface %u%s (%ux%u '%c%c%c%c') "
			    "from %d,%d %dx%d to %d,%d %dx%d, layers set 0x%x\n", swapWord(swap, SWAP_ID), layer, sid,
			    s ? "" : " MISSING", s ? s->info.width : 0, s ? s->info.height : 0,
			    s ? (int) (s->info.pixelFormat >> 24 & 0xff) : '?', s ? (int) (s->info.pixelFormat >> 16 & 0xff) : '?',
			    s ? (int) (s->info.pixelFormat >> 8 & 0xff) : '?', s ? (int) (s->info.pixelFormat & 0xff) : '?',
			    src[0], src[1], src[2], src[3], dst[0], dst[1], dst[2], dst[3], set);
		}
		if (s == NULL) {
			continue;
		}
		if (s->info.bytesPerElement == 4 && s->info.planeCount == 0) {
			if (!fGraphics) {
				/* the first picture: the kernel's text console must stop drawing over it */
				fGraphics = true;
				PE_initialize_console(NULL, kPEGraphicsMode);
			}
			targetBegin();
			fActiveSourceLease = MiniSurfaceLeaseEnabled() ? &leases[layer] : NULL;
			drawLayer(s, src, dst);
			fActiveSourceLease = NULL;
			if (layer == 0) {
				recorded = s;   /* (recorded once the frame is in the panel's memory: see below) */
				gShownSurface = sid;
			}
		}
	}
	drawn = mach_absolute_time();
	fSourceFrameShown = true;
	if (MiniSurfaceLeaseEnabled()) {
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			if (surfaces[layer] && !MiniSurfaceLeaseValidate(&leases[layer])) fSourceFrameShown = false;
		}
	}
	if (fTargetActive) {
		targetCommit(fSourceFrameShown);
		drawn = mach_absolute_time();
	}
	flipCommit(fSourceFrameShown && !fRowsFrameSkipped);
	fRowsSingleLayer = false;
	if (diag) {
		ppDiagSample(&copyEnd);
		bool anomaly = timeoutMask != 0;
		uint32_t changedMask = 0, pendingMask = 0;
		for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
			MiniIOSurfaceGPUSnapshot(surfaces[layer], &endState[layer]);
			if (surfaces[layer] == NULL) {
				continue;
			}
			const struct minisurf_gpu_snapshot * a = &copyState[layer], * b = &endState[layer];
			bool changed = queuedDrawn[layer] != waitState[layer].drawn || waitState[layer].drawn != a->drawn || a->drawn != b->drawn;
			bool pending = a->ready && a->drawn != 0 && (int32_t) (a->completed - a->drawn) < 0;
			changedMask |= changed ? 1u << layer : 0;
			pendingMask |= pending ? 1u << layer : 0;
			fPPDiagChanged += changed;
			fPPDiagPending += pending;
			fPPDiagTimeouts += (timeoutMask >> layer) & 1;
			anomaly |= changed || pending || a->faults != b->faults;
		}
		uint32_t every = gPPEvery >= 1 && gPPEvery <= 600 ? gPPEvery : 60;
		bool extra = anomaly && fPPDiagAnomalyLogs < 16;
		if (fPPDiagFrames++ < 8 || fPPDiagFrames % every == 0 || extra) {
			fPPDiagAnomalyLogs += extra;
			uint32_t id = swapWord(swap, SWAP_ID);
			IOLog("fbdiag: frame swap=%u n=%u wait_t=%llu ready=%llu copy_t=%llu cpu_done=%llu "
			    "timeout_mask=0x%x changed_mask=0x%x pending_mask=0x%x totals=%u,%u,%u\n",
			    id, fPPDiagFrames, waitAt, micros(ready), copyAt, micros(drawn), timeoutMask, changedMask, pendingMask,
			    fPPDiagTimeouts, fPPDiagChanged, fPPDiagPending);
			for (unsigned layer = 0; layer < SWAP_LAYERS; layer++) {
				if (surfaces[layer] == NULL) {
					continue;
				}
				const struct minisurf_gpu_snapshot * w = &waitState[layer], * a = &copyState[layer], * b = &endState[layer];
				IOLog("fbdiag: surface swap=%u layer=%u sid=%u stride=%u queued=%u wait=%u,%u,%u,%u,%u "
				    "copy=%u,%u,%u,%u,%u end=%u,%u,%u,%u,%u\n", id, layer, surfaces[layer]->sid,
				    surfaces[layer]->info.bytesPerRow, queuedDrawn[layer],
				    w->drawn, w->submitted, w->completed, w->faults, w->ready,
				    a->drawn, a->submitted, a->completed, a->faults, a->ready,
				    b->drawn, b->submitted, b->completed, b->faults, b->ready);
			}
			ppDiagPrint(id, "copy_begin", &copyBegin);
			ppDiagPrint(id, "cpu_done", &copyEnd);
		}
		if (fPPDiagFrames % 300 == 0) {
			ppDiagConfig();
		}
	}
	if (recorded != NULL) {
		record(recorded);
	}
	fSwapsShown++;
	if (gTouchLat) {
		hakios_tl("tl: v %u ready %llu shown %llu done %llu\n", swapWord(swap, SWAP_ID), micros(ready), micros(shown),
		    micros(drawn));
	}
	if (layers != fLayersShown) {
		IOLog("MiniIOMobileFramebuffer: swap #%u: surfaces in layers 0x%x now (0x%x before): %u %u %u %u\n", fSwapsShown, layers,
		    fLayersShown, swapWord(swap, SWAP_SURFACE(0)), swapWord(swap, SWAP_SURFACE(1)), swapWord(swap, SWAP_SURFACE(2)),
		    swapWord(swap, SWAP_SURFACE(3)));
		fLayersShown = layers;
	}

	/* every five seconds in which something was drawn: how many frames, and what each cost here */
	fStatFrames++;
	fStatDrawing += mach_absolute_time() - began;
	if (fStatSince == 0) {
		fStatSince = began;
	}
	absolutetime_to_nanoseconds(mach_absolute_time() - fStatSince, &nanos);
	if (nanos >= 5 * NSEC_PER_SEC) {
		uint64_t drawing, waiting, beat;
		unsigned different;
		MiniSurfaceLeaseReport(); /* lifetime balance over time; queued/in-flight leases remain counted */

		absolutetime_to_nanoseconds(fStatDrawing, &drawing);
		absolutetime_to_nanoseconds(fStatWaiting, &waiting);
		absolutetime_to_nanoseconds(fStatBeatWait, &beat);
		IOLog("MiniIOMobileFramebuffer: %u frames in %llu ms (%llu a second), %llu us each in the driver, after %llu us "
		    "waiting for the GPU and, %u of them, %llu us for the next refresh; %u swaps waited for the frame before, "
		    "%u gave up; %u swaps came a refresh late themselves; %u frames drawn again filtered; %u of %u too late for the next scan\n", fStatFrames, nanos / NSEC_PER_MSEC,
		    fStatFrames * NSEC_PER_SEC / nanos, drawing / fStatFrames / NSEC_PER_USEC,
		    waiting / fStatFrames / NSEC_PER_USEC, fStatOnBeat, fStatOnBeat ? beat / fStatOnBeat / NSEC_PER_USEC : 0,
		    fStatHeld, fStatLost, fStatSwapsLate, fStatSettled, fStatScansMissed, fStatScans);
		fStatScans = fStatScansMissed = 0;
		if (fBeamIntf != 0) {
			char shares[8 * 24] = "";
			size_t at = 0;

			for (unsigned share = 0; share < fThreads && share < 8; share++) {
				uint64_t took;

				absolutetime_to_nanoseconds(fStatShareTime[share], &took);
				at += (size_t) snprintf(shares + at, sizeof(shares) - at, " %llu/%u/%u", fStatShares[share] != 0 ? took / fStatShares[share] / NSEC_PER_USEC : 0,
				    fStatShareTorn[share], fStatShareClose[share]);
				fStatShareTime[share] = 0;
				fStatShares[share] = fStatShareTorn[share] = fStatShareClose[share] = 0;
			}
			IOLog("MiniIOMobileFramebuffer: shares of the rows, us each/torn/close:%s; %u not drawn again, their surface taken for the next frame\n", shares, fStatSettleReused);
			fStatSettleReused = 0;
		}
		fStatSwapsLate = 0;
		for (different = 0; different < 8 && fStatSurfaces[different] != 0; different++) {
		}
		if (different == 8 && fStatFrames > 8) {
			uint32_t made, freed, again;
			uint64_t making, freeing;

			/* (CoreAnimation has made itself a new surface for every frame: see "the frames' surfaces" above) */
			MiniIOSurfaceCost(&made, &making, &freed, &freeing, &again);
			IOLog("MiniIOMobileFramebuffer: the frames came in surfaces %u, %u, %u, %u, %u and on, none twice; in that time "
			    "%u surfaces of all kinds were made, in %llu us each (%u of them of memory kept from one before), and %u "
			    "freed, in %llu us each\n", fStatSurfaces[0], fStatSurfaces[1], fStatSurfaces[2], fStatSurfaces[3],
			    fStatSurfaces[4], made, making, again, freed, freeing);
		}
		bzero(fStatSurfaces, sizeof(fStatSurfaces));
		fStatHeld = fStatLost = fStatOnBeat = fStatSettled = 0;
		fStatWaiting = fStatBeatWait = 0;
		reportFrameTimes();
		if (fDiff) {
			IOLog("MiniIOMobileFramebuffer: %llu pixels of the panel changed a frame, all within %u,%u to %u,%u\n",
			    fDiffPixels / fStatFrames, fDiffLeft, fDiffTop, fDiffRight, fDiffBottom);
			fDiffPixels = 0;
			fDiffLeft = fDiffTop = ~0u;
			fDiffRight = fDiffBottom = 0;
		}
		fStatFrames = 0;
		fStatDrawing = 0;
		fStatSince = 0;
	}
	IOLockUnlock(fLock);
}

/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */

class IOMobileFramebufferUserClient : public IOUserClient
{
	OSDeclareDefaultStructors(IOMobileFramebufferUserClient);

	task_t                  fTask;
	IOMobileFramebuffer *   fOwner;
	IOLock *                fLock;
	mach_port_t             fPorts[kFBNotifyTypes];
	mach_vm_address_t       fCallbacks[kFBNotifyTypes];
	io_user_reference_t     fRefcons[kFBNotifyTypes];
	thread_call_t           fVSyncCall;
	uint64_t                fVSyncCount;
	uint64_t                fVSyncTime;             /* when the refresh being waited for is due */
	bool                    fVSyncRunning;
	bool                    fClosed;

	static void vsyncFired(thread_call_param_t self, thread_call_param_t unused);
	void vsync(void);
	void armVSync(void);

public:
	virtual bool initWithTask(task_t owningTask, void * securityID, UInt32 type, OSDictionary * properties) APPLE_KEXT_OVERRIDE;
	virtual bool start(IOService * provider) APPLE_KEXT_OVERRIDE;
	virtual IOReturn clientClose(void) APPLE_KEXT_OVERRIDE;
	virtual void free(void) APPLE_KEXT_OVERRIDE;
	virtual IOReturn registerNotificationPort(mach_port_t port, UInt32 type, io_user_reference_t refCon) APPLE_KEXT_OVERRIDE;
	virtual IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments * args,
	    IOExternalMethodDispatch * dispatch, OSObject * target, void * reference) APPLE_KEXT_OVERRIDE;
};

OSDefineMetaClassAndStructors(IOMobileFramebufferUserClient, IOUserClient);

bool
IOMobileFramebufferUserClient::initWithTask(task_t owningTask, void * securityID, UInt32 type, OSDictionary * properties)
{
	if (!IOUserClient::initWithTask(owningTask, securityID, type, properties)) {
		return false;
	}
	fTask = owningTask;
	return true;
}

bool
IOMobileFramebufferUserClient::start(IOService * provider)
{
	fOwner = OSDynamicCast(IOMobileFramebuffer, provider);
	if (fOwner == NULL || !IOUserClient::start(provider)) {
		return false;
	}
	fLock = IOLockAlloc();
	fVSyncCall = thread_call_allocate(&IOMobileFramebufferUserClient::vsyncFired, this);
	return fLock != NULL && fVSyncCall != NULL;
}

IOReturn
IOMobileFramebufferUserClient::clientClose(void)
{
	if (fLock != NULL) {
		IOLockLock(fLock);
		fClosed = true;
		IOLockUnlock(fLock);
	}
	if (fVSyncCall != NULL) {
		thread_call_cancel_wait(fVSyncCall);
	}
	if (!isInactive()) {
		terminate();
	}
	return kIOReturnSuccess;
}

void
IOMobileFramebufferUserClient::free(void)
{
	if (fVSyncCall != NULL) {
		thread_call_cancel_wait(fVSyncCall);
		thread_call_free(fVSyncCall);
		fVSyncCall = NULL;
	}
	for (unsigned i = 0; i < kFBNotifyTypes; i++) {
		if (fPorts[i] != NULL) {
			releaseNotificationPort(fPorts[i]);
			fPorts[i] = NULL;
		}
	}
	if (fLock != NULL) {
		IOLockFree(fLock);
		fLock = NULL;
	}
	IOUserClient::free();
}

IOReturn
IOMobileFramebufferUserClient::registerNotificationPort(mach_port_t port, UInt32 type, io_user_reference_t refCon)
{
	mach_port_t old;

	IOLog("MiniIOMobileFramebuffer: notification port for type %u\n", (unsigned) type);
	if (type >= kFBNotifyTypes) {
		return kIOReturnBadArgument;
	}
	IOLockLock(fLock);
	old = fPorts[type];
	fPorts[type] = port;
	IOLockUnlock(fLock);
	if (old != NULL) {
		releaseNotificationPort(old);
	}
	return kIOReturnSuccess;
}

void
IOMobileFramebufferUserClient::vsyncFired(thread_call_param_t self, thread_call_param_t unused)
{
	((IOMobileFramebufferUserClient *) self)->vsync();
}

/* With the lock held. */
void
IOMobileFramebufferUserClient::armVSync(void)
{
	uint64_t period, now = mach_absolute_time();

	/* one refresh after the last, not after whenever we got round to this: the rate does not drift */
	nanoseconds_to_absolutetime(NSEC_PER_SEC / refreshHz(), &period);
	fVSyncTime += period;
	if (fVSyncTime <= now || fVSyncTime > now + 2 * period) {
		fVSyncTime = now + period;
	}
	thread_call_enter_delayed(fVSyncCall, fVSyncTime);
}

/*
 * One refresh: tell the client, which gets three 64-bit numbers as six 32-bit halves --
 * the time of this refresh, the same again (the time it was presented), and a counter.
 */
void
IOMobileFramebufferUserClient::vsync(void)
{
	OSAsyncReference64 ref;
	io_user_reference_t args[6];
	uint64_t now;

	IOLockLock(fLock);
	now = fVSyncTime;
	if (fClosed || fCallbacks[kFBNotifyVSync] == 0 || fPorts[kFBNotifyVSync] == NULL) {
		fVSyncRunning = false;
	} else {
		fVSyncCount++;
		if (gDcs == 3 && !gDcsBacklightPublished && fVSyncCount >= 60) {
			dcsMaybePublishBacklight(fVSyncCount);
		}
		setAsyncReference64(ref, fPorts[kFBNotifyVSync], fCallbacks[kFBNotifyVSync], fRefcons[kFBNotifyVSync], fTask);
		args[0] = (uint32_t) now;
		args[1] = now >> 32;
		args[2] = (uint32_t) now;
		args[3] = now >> 32;
		args[4] = (uint32_t) fVSyncCount;
		args[5] = fVSyncCount >> 32;
		armVSync();
		/*
		 * sent with the lock held: registerNotificationPort() swaps the port under this lock and
		 * only then lets go of the old one, so the port in `ref` cannot be released while it is sent to
		 * (the send does not wait: a full queue drops the message)
		 */
		IOReturn sent = sendAsyncResult64WithOptions(ref, kIOReturnSuccess, args, 6, kIOUserNotifyOptionCanDrop);
		if (gTouchLat) {
			/* "tl: y COUNT due US at US SENT": the refresh told to the window server, when it was due, when it went, and
			 * whether it went (0) or was dropped on a full queue -- for the window server's idle gaps (tools/frames.py) */
			hakios_tl("tl: y %llu due %llu at %llu %#x\n", fVSyncCount, micros(now), micros(mach_absolute_time()), sent);
		}
	}
	IOLockUnlock(fLock);
}

IOReturn
IOMobileFramebufferUserClient::externalMethod(uint32_t selector, IOExternalMethodArguments * args,
    IOExternalMethodDispatch * dispatch, OSObject * target, void * reference)
{
	const uint64_t * in = args->scalarInput;
	uint64_t * out = args->scalarOutput;
	MiniIOSurface * s;

	if (selector < 128 && gFBCalls[selector] < gFBTrace) {
		char procname[32] = "?";

		gFBCalls[selector]++;
		proc_selfname(procname, sizeof(procname));
		IOLog("MiniIOMobileFramebuffer: %s[%d] selector %u (scalars %u in [0x%llx 0x%llx 0x%llx 0x%llx], %u out; "
		    "structure %u in, %u out)\n", procname, proc_selfpid(), selector, args->scalarInputCount,
		    args->scalarInputCount > 0 ? in[0] : 0, args->scalarInputCount > 1 ? in[1] : 0,
		    args->scalarInputCount > 2 ? in[2] : 0, args->scalarInputCount > 3 ? in[3] : 0, args->scalarOutputCount,
		    args->structureInputSize, args->structureOutputSize);
	}

	switch (selector) {
	case kFBMethodGetDisplaySize:                   /* out: width, height */
		if (args->scalarOutputCount < 2) {
			return kIOReturnBadArgument;
		}
		out[0] = fOwner->fWidth;
		out[1] = fOwner->fHeight;
		args->scalarOutputCount = 2;
		return kIOReturnSuccess;

	case kFBMethodGetID:
		if (args->scalarOutputCount < 1) {
			return kIOReturnBadArgument;
		}
		out[0] = 1;
		args->scalarOutputCount = 1;
		return kIOReturnSuccess;

	case kFBMethodGetDotPitch:                      /* out: pixels per inch */
		if (args->scalarOutputCount < 1) {
			return kIOReturnBadArgument;
		}
		out[0] = kFBDotsPerInch * fOwner->fWidth / kFBDefaultWidth;
		args->scalarOutputCount = 1;
		return kIOReturnSuccess;

	case kFBMethodGetLayerDefaultSurface:           /* in: size wanted (or 0, 0); out: a send right for the surface */
		if (args->scalarOutputCount < 1) {
			return kIOReturnBadArgument;
		}
		s = fOwner->defaultSurface();
		if (s == NULL) {
			return kIOReturnNoMemory;
		}
		out[0] = MiniIOSurfaceMakeSendRight(fTask, s);
		args->scalarOutputCount = 1;
		return out[0] != 0 ? kIOReturnSuccess : kIOReturnNoMemory;

	case kFBMethodSwapBegin:                        /* out: the number of the new swap */
		if (args->scalarOutputCount < 1) {
			return kIOReturnBadArgument;
		}
		out[0] = OSIncrementAtomic(&fOwner->fSwapID) + 1;
		args->scalarOutputCount = 1;
		return kIOReturnSuccess;

	case kFBMethodSwapEnd:
		if (args->structureInput == NULL || args->structureInputSize < SWAP_SIZE) {
			IOLog("MiniIOMobileFramebuffer: swap request of %u bytes, expected %u\n", args->structureInputSize, SWAP_SIZE);
			return kIOReturnBadArgument;
		}
		fOwner->present((const uint8_t *) args->structureInput);
		return kIOReturnSuccess;

	case kFBMethodSwapWait:                         /* a swap is on the screen as soon as it is made */
		if (gTouchLat) {
			hakios_tl("tl: w %llu %#llx %#llx at %llu\n", args->scalarInputCount > 0 ? in[0] : 0,
			    args->scalarInputCount > 1 ? in[1] : 0, args->scalarInputCount > 2 ? in[2] : 0, micros(mach_absolute_time()));
		}
		return kIOReturnSuccess;
	case kFBMethodSwapSignal:
	case kFBMethodSwapCancel:
	case kFBMethodSwapCancelAll:
	case kFBMethodRequestPowerChange:
	case kFBMethodChangeFrameInfo:
		return kIOReturnSuccess;

	case kFBMethodNotifications:                    /* in: callback (0 = off), its argument, type, 0 */
		if (args->scalarInputCount < 3 || in[2] >= kFBNotifyTypes) {
			return kIOReturnBadArgument;
		}
		IOLockLock(fLock);
		fCallbacks[in[2]] = in[0];
		fRefcons[in[2]] = in[1];
		if (in[2] == kFBNotifyVSync && in[0] != 0 && !fVSyncRunning && !fClosed) {
			fVSyncRunning = true;
			armVSync();
		}
		IOLockUnlock(fLock);
		return kIOReturnSuccess;

	case kFBMethodSupportedFrameInfo:               /* in: type; out: how many, and their tags: none */
		if (args->scalarOutputCount >= 1) {
			out[0] = 0;
			args->scalarOutputCount = 1;
		}
		if (args->structureOutput != NULL) {
			bzero(args->structureOutput, args->structureOutputSize);
		}
		return kIOReturnSuccess;

	case kFBMethodGetBlock:                         /* in: which block; out: its bytes */
		if (args->structureOutput == NULL) {
			return kIOReturnBadArgument;
		}
		bzero(args->structureOutput, args->structureOutputSize);
		if (args->scalarInputCount >= 1 && in[0] == 0x40 && args->structureOutputSize >= 12) {
			/* the current mode: its colour and timing identifiers */
			uint32_t ids[2] = { kFBColorID, kFBTimingID };

			memcpy((uint8_t *) args->structureOutput + 4, ids, sizeof(ids));
		}
		return kIOReturnSuccess;

	case kFBMethodGetCurrentAbsoluteTime:
		if (args->scalarOutputCount < 1) {
			return kIOReturnBadArgument;
		}
		out[0] = mach_absolute_time();
		args->scalarOutputCount = 1;
		return kIOReturnSuccess;

	case 67: /* SPLCGetBrightness (pixel3-ios 0150) */
		if (gDcs >= 2 && gDcsState.enabled && args->scalarOutputCount >= 1) {
			out[0] = gDcsState.current_level;
			args->scalarOutputCount = 1;
			return kIOReturnSuccess;
		}
		break;

	default:
		break;
	}

	if (selector < 128 && !(gFBLogged[selector / 64] & (1ULL << (selector % 64)))) {
		gFBLogged[selector / 64] |= 1ULL << (selector % 64);
		IOLog("MiniIOMobileFramebuffer: selector %u not implemented (scalars %u in [0x%llx 0x%llx 0x%llx], %u out; "
		    "structure %u in, %u out)\n", selector, args->scalarInputCount, args->scalarInputCount > 0 ? in[0] : 0,
		    args->scalarInputCount > 1 ? in[1] : 0, args->scalarInputCount > 2 ? in[2] : 0, args->scalarOutputCount,
		    args->structureInputSize, args->structureOutputSize);
	}
	/* a request that only sets something is accepted; one that wants an answer gets zeros */
	if (args->scalarOutputCount != 0) {
		bzero(out, args->scalarOutputCount * sizeof(out[0]));
	}
	if (args->structureOutput != NULL && args->structureOutputSize != 0) {
		bzero(args->structureOutput, args->structureOutputSize);
	}
	return kIOReturnSuccess;
}

/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */

/*
 * IOMobileFramebuffer.framework counts the displays it should wait for by looking for
 * children of /arm-io in the device tree whose device_type is "display-subsystem".
 */
static void
publishDisplayNode(void)
{
	IORegistryEntry * armio = IORegistryEntry::fromPath("/arm-io", gIODTPlane);
	IORegistryEntry * node;
	OSDictionary * props;
	OSData * data;

	if (armio == NULL) {
		IOLog("MiniIOMobileFramebuffer: no /arm-io in the device tree\n");
		return;
	}
	node = OSTypeAlloc(IORegistryEntry);
	props = OSDictionary::withCapacity(4);
	if (node != NULL && props != NULL) {
		data = OSData::withBytes("display-subsystem", sizeof("display-subsystem"));
		props->setObject("device_type", data);
		OSSafeReleaseNULL(data);
		data = OSData::withBytes("redwood,framebuffer", sizeof("redwood,framebuffer"));
		props->setObject("compatible", data);
		OSSafeReleaseNULL(data);
		data = OSData::withBytes("disp0", sizeof("disp0"));
		props->setObject("name", data);
		OSSafeReleaseNULL(data);
		if (node->init(props)) {
			node->setName("disp0");
			node->attachToParent(armio, gIODTPlane);
		}
	}
	OSSafeReleaseNULL(props);
	OSSafeReleaseNULL(node);
	armio->release();
}

/*
 * The graphics accelerator. There is none, but CoreAnimation waits half a minute for a
 * service of this class to appear before it looks for a GPU at all (once per process). An
 * accelerator without the properties that name its Metal and OpenGL ES drivers is passed
 * over by both, which leaves CoreAnimation with its software renderer, as before.
 */
class IOAcceleratorES : public IOService
{
	OSDeclareDefaultStructors(IOAcceleratorES);
};

OSDefineMetaClassAndStructors(IOAcceleratorES, IOService);

static void
publishAccelerator(IOService * provider)
{
	IOAcceleratorES * accelerator = OSTypeAlloc(IOAcceleratorES);

	if (accelerator != NULL && accelerator->init() && accelerator->attach(provider)) {
		uint32_t metal = 0;

		accelerator->setName("sgx");
		/*
		 * Boot-arg metal=1: say where Metal's device is (docs/metal-plan.md, step 1). Metal reads these two
		 * properties, opens /System/Library/Extensions/<name>.bundle and takes the class (userland/src/HakiosMetal.m).
		 * Never by default: with them a program that asks for Metal gets a device, and CoreAnimation would choose
		 * Metal for the screen; until that device can draw, a screen drawn without it is the working one.
		 */
		if (PE_parse_boot_argn("metal", &metal, sizeof(metal)) && metal != 0) {
			accelerator->setProperty("MetalPluginName", "HakiosMetal");
			accelerator->setProperty("MetalPluginClassName", "HakiosMetalDevice");
			IOLog("MiniIOMobileFramebuffer: metal=1: the accelerator names HakiosMetal as its Metal plug-in\n");
		}
		accelerator->registerService();
	}
	OSSafeReleaseNULL(accelerator);
}

/*
 * A picture from inside the kernel (the GPU driver's first ones): rows of 32-bit pixels, put at
 * the top left corner of the panel as they are and cut to its size.
 */
static void
targetExternalEvent(uint32_t type, uint64_t id, uint32_t columns, uint32_t rows)
{
	struct hkdt_record r = {};
	r.type = type;
	struct hkdt_target_data *d = &r.data.target_copy;
	d->present_id = id; d->buffer_pa = vinfo.v_physaddr;
	d->x1 = columns; d->y1 = rows; d->stride = vinfo.v_rowbytes;
	d->row_bytes = columns * 4; d->rows = rows;
	d->copied_bytes = (uint64_t)d->row_bytes * rows;
	d->span_bytes = rows ? (uint64_t)(rows-1)*d->stride+d->row_bytes : 0;
	d->reason = HKDT_TGT_EXTERNAL;
	d->external_epoch = __atomic_load_n(&gTargetExternalEpoch, __ATOMIC_ACQUIRE);
	MiniDisplayTraceAppend(&r);
}

extern "C" void
MiniIOMobileFramebufferShow(const uint8_t * pixels, uint32_t width, uint32_t height, uint32_t rowBytes)
{
	uint32_t columns = width < vinfo.v_width ? width : (uint32_t) vinfo.v_width;
	uint32_t rows = height < vinfo.v_height ? height : (uint32_t) vinfo.v_height;

	if (vinfo.v_baseaddr == 0 || vinfo.v_depth != 32) {
		return;
	}
	__atomic_fetch_add(&gTargetExternalWriters, 1, __ATOMIC_ACQ_REL);
	__atomic_fetch_add(&gTargetExternalEpoch, 1, __ATOMIC_ACQ_REL);
	uint64_t targetID = __atomic_add_fetch(&gTargetPresentSerial, 1, __ATOMIC_RELAXED);
	targetExternalEvent(HKDT_TARGET_EXTERNAL_BEGIN, targetID, columns, rows);
	struct hkdt_record trace = {};
	trace.type = HKDT_COPY_BEGIN;
	trace.flags = HKDT_SOURCE_UNTRACKED;
	trace.data.gpu.target = __atomic_add_fetch(&gTraceCopySerial, 1, __ATOMIC_RELAXED);
	trace.data.gpu.source_va = (uint64_t) (uintptr_t) pixels;
	trace.data.gpu.destination_va = vinfo.v_baseaddr;
	trace.data.gpu.aux[1] = rows;
	trace.data.gpu.aux[2] = rowBytes;
	trace.data.gpu.aux[3] = vinfo.v_rowbytes;
	MiniDisplayTraceAppend(&trace);
	for (uint32_t y = 0; y < rows; y++) {
		memcpy((void *) (vinfo.v_baseaddr + (size_t) y * vinfo.v_rowbytes), pixels + (size_t) y * rowBytes,
		    (size_t) columns * 4);
	}
	trace.type = HKDT_COPY_END;
	trace.begin_us = trace.end_us = 0;
	MiniDisplayTraceAppend(&trace);
	__atomic_fetch_add(&gTargetExternalEpoch, 1, __ATOMIC_ACQ_REL);
	__atomic_fetch_sub(&gTargetExternalWriters, 1, __ATOMIC_ACQ_REL);
	targetExternalEvent(HKDT_TARGET_EXTERNAL_END, targetID, columns, rows);
}

void
MiniIOMobileFramebufferStart(IOService * provider)
{
	IOMobileFramebuffer * fb = OSTypeAlloc(IOMobileFramebuffer);

	if (fb == NULL || !fb->init() || !fb->attach(provider)) {
		OSSafeReleaseNULL(fb);
		return;
	}
	if (fb->start(provider)) {
		publishDisplayNode();
		publishAccelerator(provider);
	} else {
		fb->detach(provider);
	}
	fb->release();
}
