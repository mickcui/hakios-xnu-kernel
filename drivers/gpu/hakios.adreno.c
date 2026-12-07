/*
 * The GPU of the POCO X5 Pro (redwood), an Adreno 642L, woken step by step up to a picture that
 * it fills and the panel shows. Every address below belongs to this phone, and nothing here is
 * touched unless a boot-arg asks for it.
 *
 * Boot-arg gpu=1, on the phone and with the GPU's firmware in the small image: the GPU is
 * started while the system starts and kept for the window server to draw with (the service
 * HakiosGPU; "the GPU kept on" below). Should a step fail, one line says which, and the system
 * draws in software as it does without the boot-arg.
 *
 * The steps are how this was found out, and they stay for looking: how much of the GPU a kernel
 * under Qualcomm's hypervisor may reach was not known, and an access the hypervisor does not
 * like ends the run, at once or a quarter of a minute later, and often without a word. adreno=N
 * performs steps 1 to N and stops; a step says what it is about to touch before it touches it
 * and what it found after, reads come before writes, and a step that does not find what it
 * needs ends the sequence instead of going on blind.
 *
 *   1  reads   what feeds the GPU from outside: its clocks in the global clock controller, and
 *              the names RPMh knows its supplies by
 *   2  reads   the fuses that say which GPU this is
 *   3  reads   the GPU's own clock controller, as the boot loader left it
 *   4  writes  the "CX" power switch on: the half of the GPU block that is not the 3D core --
 *              the power management processor ("GMU"), the bus interface, the GPU's SMMU
 *   5  writes  the clocks of that half on, and measures with the SoC's frequency counter whether
 *              they run: the control register of one of them does not say
 *   6  reads   the first words from the GPU block itself: registers of the GMU (among them a
 *              counter that should be seen counting) and of the bus interface
 *   7  reads   the GMU's own channel to RPMh
 *   8  reads   the SMMU in front of the GPU: its ID registers, and which stream goes where
 *   9  reads   that SMMU's first translation context
 *  10  writes  two words into the GMU's memory and reads them back: the way its firmware goes
 *  11  asks    TrustZone questions that pass no memory: whether it takes calls from this kernel,
 *              and which firmware images it says it authenticates
 *  12  asks    TrustZone to check the signature of the GPU's "zap shader", the signed image
 *              without which the 3D core stays locked in secure mode: its header goes from the
 *              small image (fw/a660_zap.mdt) into memory of ours that TrustZone is pointed at
 *  13  writes  page tables for the memory the GMU's firmware asks for, and the SMMU: a
 *              translation context with those tables, and the GMU's requests sent through it
 *  14  writes  the GMU's firmware (fw/a660_gmu.bin) into its own memory and into that memory
 *  15  writes  the GMU's configuration, and lets its processor out of reset: the firmware runs
 *  16  writes  the GMU's connection to RPMh; starts its message queues ("HFI")
 *  17  talks   to the GMU: the tables it needs, and the request to power the 3D core, whose
 *              registers are then read
 *  18  writes  the 3D core's translation context, with its ring and its microcode
 *              (fw/a660_sqe.fw) in it
 *  19  asks    TrustZone to load the zap shader (and first to give up the one a kernel before
 *              this one may have left; the stop at the end of a run asks for that too)
 *  20  writes  the 3D core's registers; starts its command processor and gives it its first
 *              command
 *  21  commands the 3D core out of secure mode, and to write a word into a page of ours
 *  22  commands a picture filled with three colours, and shows it on the panel
 * When the steps are over, what they started is stopped again, in reverse, and the CX half
 * switched off: nothing of the GPU block outlives the run (its SMMU contexts point into this
 * kernel's memory), and the next one starts from what the phone's own start leaves.
 *
 * The firmware is the phone's own, from /vendor/firmware of its Android. There is no register that holds the chip ID (0x06030500,
 * "qcom,chipid" in the device tree): the fuses of step 2 are all the hardware says about
 * itself, and the GMU's version is a property of its firmware.
 *
 * More boot-args:
 *   adreno_only=K      step K alone (what steps 6 to 10 need, they check for themselves: within
 *                      one session of the loader, power and clocks stay as an earlier run left them)
 *   adreno_skip=MASK   leave out the steps whose bits are set (bit 2 = step 2)
 *   adreno_pause=MS    how long the newest step waits after announcing a group of accesses
 *                      (default 2200). The loader, watching from another core (bootcpu=N), writes
 *                      the end of our log to storage every two seconds, and after a silent reset
 *                      that note is all there is.
 *   adreno_fine=1      the newest step waits like that before every single access
 *   adreno_keep=1      with adreno=21: the GPU is not stopped again but kept for the system to draw
 *                      with, through the service HakiosGPU (see "the GPU kept on" below); it is
 *                      given back when the run ends (adreno_dirty=1: left as a panic leaves it)
 *   adreno_speed=N     step 17 asks the GMU for the 3D core's Nth speed: 1 315 MHz, 2 450 MHz,
 *                      3 550 MHz (the default: the most this phone's GPU is rated for)
 *   adreno_blind=1     step 20 starts the command processor with its microcode nowhere, and
 *   adreno_stream1=N   step 18 leaves the core's second stream out (0) or gives it an empty
 *                      context of its own (2): what the SMMU then records shows what the core
 *                      asks for. With 0 and the microcode in place the phone resets.
 *   adreno_watch=S     after the last step, say once a second for S seconds (default 20) that
 *                      the machine is still alive, and what was written last
 *   adreno_return=1    when all is over, go back to the loader instead of starting the system
 *   display_probe=1    before any step: read what the firmware left the display controller
 *                      doing (display_probe() below; two clocks are turned on, nothing else written)
 * The system does not go on starting until all of this is over, so that the end of the log is
 * ours; the touch screen driver's start would talk across it (leave touchscreen=1 out).
 *
 * Addresses are from the phone's own device tree ("dt:" below; the nodes qcom,kgsl-3d0@3d00000,
 * qcom,gmu@3d69000, clock-controller@3d90000, qcom,gdsc@3d9106c, kgsl-smmu@3da0000,
 * qfprom@780000), register layouts from Linux, where SC7280 is this SoC: drivers/clk/qcom/
 * {gcc,gpucc}-sc7280.c, gdsc.c, clk-rcg2.c, drivers/gpu/drm/msm/adreno/a6xx_gmu.c with
 * registers/adreno/a6xx{,_gmu}.xml, drivers/iommu/arm/arm-smmu/arm-smmu.h, drivers/soc/qcom/
 * cmd-db.c, drivers/firmware/qcom/qcom_scm{,-smc}.c, drivers/soc/qcom/mdt_loader.c. The phone's
 * vendor kernel agrees on every offset used here, and is the only source for the frequency counter.
 */
#include <kern/clock.h>
#include <kern/sched_prim.h>
#include <libkern/libkern.h>
#include <mach/mach_types.h>
#include <mach/vm_param.h>
#include <pexpert/pexpert.h>
#include <sys/hakios.input.h>
#include <sys/stat.h>
#include <sys/systm.h>
#include <vm/vm_kern.h>

extern vm_offset_t ml_io_map(vm_offset_t phys_addr, vm_size_t size);
extern vm_offset_t ml_io_map_wcomb(vm_offset_t phys_addr, vm_size_t size);
extern uint64_t kvtophys(vm_offset_t va);       /* pmap_paddr_t */

static uint32_t last_step, skip_steps, pause_ms = 2200, fine, watch_seconds = 20;
static uint32_t step;                   /* the one being performed */
static uint32_t speed_bin;              /* which of the GPUs of this kind the fuses say this is (step 2) */
static uint32_t newest_step;            /* the highest one asked for: the one that has not been seen to work */
static char last_write[96] = "nothing written";
static bool quiet;                      /* repeating accesses that have been announced and seen to work: say nothing */

/*
 * The kernel's log reaches the loader when a run is over, and a run that ends in a reset
 * without a word leaves none. The loader also reads a log of the kernel's from another core
 * while it runs (loader_return.c; xl keeps it with XL_FOLLOW): every line said here goes there
 * as well, before the next register is touched.
 */
extern void loader_log_putc(char c);

static int say(const char *format, ...) __printflike(1, 2);

static int
say(const char *format, ...)
{
	char line[400];
	va_list list;

	va_start(list, format);
	vsnprintf(line, sizeof(line), format, list);
	va_end(list);
	for (const char *c = line; *c != 0; c++) {
		loader_log_putc(*c);
	}
	return printf("%s", line);
}
#define printf say

static void
sleep_us(uint32_t us)
{
	delay_for_interval(us, NSEC_PER_USEC);
}

static void
sleep_ms(uint32_t ms)
{
	delay_for_interval(ms, NSEC_PER_MSEC);
}

/* ---- register access ------------------------------------------------------------------------------- */

/*
 * One access is one plain load or store of a general register. Some of what is touched here (the
 * SMMU at least) is not the hardware but the hypervisor's imitation of it: the access traps and
 * is carried out on our behalf, which works for the simplest instruction forms only, and the
 * vendor's SMMU driver warns that this imitation "goes horribly wrong" for a store of the zero
 * register. So the compiler does not get to choose the instruction.
 */
static uint32_t __attribute__((noinline))
rd(vm_offset_t address)
{
	uint32_t value;

	__asm__ volatile ("ldr %w0, [%1]" : "=r" (value) : "r" (address) : "memory");
	return value;
}

static uint32_t __attribute__((noinline))
rd8(vm_offset_t address)
{
	uint32_t value;

	__asm__ volatile ("ldrb %w0, [%1]" : "=r" (value) : "r" (address) : "memory");
	return value;
}

static void __attribute__((noinline))
wr(vm_offset_t address, uint32_t value)
{
	__asm__ volatile ("str %w0, [%1]" : : "r" (value), "r" (address) : "memory");
}

/* A stretch of registers; mapped when a step first needs it. */
struct block {
	const char *name;
	uint32_t phys, size;
	vm_offset_t base;
};

static void
need(struct block *b)
{
	if (b->base == 0) {
		b->base = ml_io_map(b->phys, b->size);
	}
}

/* Time for the loader to note what has just been said, where it is not yet known to be harmless. */
static void
hold(bool single_access)
{
	if (step == newest_step && pause_ms && (!single_access || fine)) {
		sleep_ms(pause_ms);
	}
}

/* What a step is about to do, in a line. */
static void
announce(const char *what)
{
	printf("adreno: step %u: %s\n", step, what);
	hold(false);
}

static uint32_t
get(struct block *b, const char *name, uint32_t offset)
{
	uint32_t value;

	need(b);
	if (quiet) {
		return rd(b->base + offset);
	}
	if (step == newest_step) {
		printf("adreno: %u: about to read %s %s at %#x\n", step, b->name, name, b->phys + offset);
		hold(true);
	}
	value = rd(b->base + offset);
	printf("adreno: %u: %s %s (%#x) = %#x\n", step, b->name, name, b->phys + offset, value);
	return value;
}

static void
put(struct block *b, const char *name, uint32_t offset, uint32_t value)
{
	need(b);
	if (!quiet) {
		printf("adreno: %u: about to write %s %s at %#x: %#x\n", step, b->name, name, b->phys + offset, value);
		snprintf(last_write, sizeof(last_write), "step %u wrote %#x to %s %s at %#x", step, value, b->name, name,
		    b->phys + offset);
		hold(true);
	}
	wr(b->base + offset, value);
}

/* Set bits of a register unless they are set. Returns what the register holds afterwards. */
static uint32_t
set(struct block *b, const char *name, uint32_t offset, uint32_t bits)
{
	uint32_t was = get(b, name, offset);

	if ((was & bits) == bits) {
		return was;
	}
	put(b, name, offset, was | bits);
	return get(b, name, offset);
}

/* Look at a register that has been read before until the masked bits have the value, for so many milliseconds. */
static bool
wait_for(struct block *b, uint32_t offset, uint32_t mask, uint32_t value, uint32_t ms)
{
	for (uint32_t i = 0; i < ms * 10; i++) {
		if ((rd(b->base + offset) & mask) == value) {
			return true;
		}
		sleep_us(100);
	}
	return (rd(b->base + offset) & mask) == value;
}

/* ---- step 1: the clocks from outside, and RPMh's names ------------------------------------------------ */

/*
 * dt: clock-controller@100000 (qcom,yupik-gcc). The GPU's clocks there, by the names the GPU's
 * nodes give them: gcc_gpu_memnoc_gfx and gcc_gpu_snoc_dvm_gfx (its two bus connections),
 * "axi_clk" = gcc_ddrss_gpu_axi (memory), gcc_gpu_cfg_ahb (the registers of its clock controller);
 * and the two taps of the 600 MHz PLL that its clock controller takes as inputs. None of them is
 * among that node's protected-clocks, the ones the hypervisor keeps to itself. Offsets:
 * gcc-sc7280.c. The touch screen driver uses this controller too.
 */
static struct block gcc = { "gcc", 0x00100000, 0x80000 };
#define GCC_PLL_VOTE            0x52000         /* bit 15: gcc_gpu_gpll0_clk_src (600 MHz), bit 16: ..._div_clk_src (300 MHz) */
#define GCC_PLL_VOTE_GPU_DIV    (1u << 16)
#define GCC_GPU_CFG_AHB_CBCR    0x71004
#define GCC_GPU_MEMNOC_GFX_CBCR 0x7100c
#define GCC_GPU_SNOC_DVM_GFX_CBCR 0x71018
#define GCC_DDRSS_GPU_AXI_CBCR  0x71154
#define CBCR_ENABLE             (1u << 0)       /* a clock's control register: on */
#define CBCR_OFF                (1u << 31)      /* ... and whether it is in fact off */

/* dt: reserved-memory cmd_db@80860000: the boot loader's list of what RPMh can switch (cmd-db.c) */
#define CMD_DB_PHYS             0x80860000UL
#define CMD_DB_SIZE             0x20000UL

struct cmd_db_slave {
	uint16_t id, header_offset, data_offset, count, version, reserved[3];
};
struct cmd_db_header {
	uint32_t version;
	uint8_t magic[4];
	struct cmd_db_slave slave[8];
	uint32_t checksum, reserved;
	uint8_t data[];
};
struct cmd_db_entry {
	char id[8];
	uint32_t priority[2];
	uint32_t address;
	uint16_t length, offset;
};

static const struct cmd_db_header *cmd_db;

/*
 * Where RPMh has a resource (0: nowhere) and, for a supply rail, the levels it knows: the GMU's
 * firmware is told the levels by their position in this list.
 */
static uint32_t
rpmh_resource(const char *name, uint16_t *levels, unsigned *level_count)
{
	const struct cmd_db_header *db = cmd_db;
	char id[8] = { 0 };

	if (level_count != NULL) {
		*level_count = 0;
	}
	if (db == NULL) {
		db = cmd_db = (const struct cmd_db_header *)ml_io_map_wcomb(CMD_DB_PHYS, CMD_DB_SIZE);  /* memory, not registers */
	}
	if (db->magic[0] != 0xdb || db->magic[1] != 0x30 || db->magic[2] != 0x03 || db->magic[3] != 0x0c) {
		return 0;
	}
	strlcpy(id, name, sizeof(id));
	for (unsigned s = 0; s < 8; s++) {
		const struct cmd_db_slave *slave = &db->slave[s];
		const struct cmd_db_entry *entry = (const struct cmd_db_entry *)(db->data + slave->header_offset);

		if (slave->id == 0 || slave->count > 512) {
			continue;
		}
		for (unsigned i = 0; i < slave->count; i++) {
			const uint8_t *data = db->data + slave->data_offset + entry[i].offset;
			unsigned count = entry[i].length / 2u;

			if (memcmp(entry[i].id, id, sizeof(id)) != 0) {
				continue;
			}
			if ((unsigned)slave->data_offset + entry[i].offset + entry[i].length > CMD_DB_SIZE - 0x1000) {
				count = 0;
			}
			for (unsigned l = 0; levels != NULL && l < count && l < 16; l++) {
				levels[l] = (uint16_t)(data[2 * l] | data[2 * l + 1] << 8);
				if (l > 0 && levels[l] == 0) {
					break;
				}
				*level_count = l + 1;
			}
			return entry[i].address;
		}
	}
	return 0;
}

static void
show_rpmh_resource(const char *name)
{
	uint16_t level[16];
	unsigned count = 0;
	uint32_t address = rpmh_resource(name, level, &count);
	char levels[160];
	int at = 0;

	if (address == 0) {
		printf("adreno: %u: RPMh has no \"%s\"\n", step, name);
		return;
	}
	levels[0] = 0;
	for (unsigned l = 0; l < count && at < (int)sizeof(levels) - 8; l++) {
		at += snprintf(levels + at, sizeof(levels) - (size_t)at, " %u", level[l]);
	}
	printf("adreno: %u: RPMh has \"%s\" at %#x; levels:%s\n", step, name, address, levels);
}

static bool
step_outside(void)
{
	announce("read the GPU's clocks in the global clock controller (registers the touch screen driver uses too)");
	get(&gcc, "pll votes", GCC_PLL_VOTE);
	get(&gcc, "gpu_cfg_ahb", GCC_GPU_CFG_AHB_CBCR);
	get(&gcc, "gpu_memnoc_gfx", GCC_GPU_MEMNOC_GFX_CBCR);
	get(&gcc, "gpu_snoc_dvm_gfx", GCC_GPU_SNOC_DVM_GFX_CBCR);
	get(&gcc, "ddrss_gpu_axi", GCC_DDRSS_GPU_AXI_CBCR);

	announce("look up the GPU's supply rails in the boot loader's list of RPMh resources (memory at 0x80860000)");
	show_rpmh_resource("gfx.lvl");          /* the 3D core's own rail (dt: VDD_GFX_LEVEL, PM8350C S7) */
	show_rpmh_resource("cx.lvl");           /* the rail of the CX half, shared with most of the SoC */
	show_rpmh_resource("mx.lvl");           /* memories */
	return true;
}

/* ---- step 2: the fuses ------------------------------------------------------------------------------- */

/*
 * dt: qfprom@780000 with gpu_speed_bin@1e9 (two bytes, 8 bits from bit 5) and gpu_gaming_bin@1f5
 * (bit 5). Linux has the same cell 0x4000 further on, in the error-corrected copy of the fuses
 * (sc7280.dtsi: efuse@784000), and that is the copy it reads under this hypervisor on sibling
 * boards; so that one first.
 */
static struct block qfprom = { "qfprom", 0x00780000, 0x7000 };
#define QFPROM_CORRECTED        0x4000
#define QFPROM_GPU_SPEED_BIN    0x1e9
#define QFPROM_GPU_GAMING_BIN   0x1f5

static uint32_t
get8(struct block *b, const char *name, uint32_t offset)
{
	uint32_t value;

	need(b);
	if (step == newest_step) {
		printf("adreno: %u: about to read %s %s at %#x (a byte)\n", step, b->name, name, b->phys + offset);
		hold(true);
	}
	value = rd8(b->base + offset);
	printf("adreno: %u: %s %s (%#x) = %#x\n", step, b->name, name, b->phys + offset, value);
	return value;
}

static bool
step_fuses(void)
{
	uint32_t bin, gaming;

	announce("read the GPU's fuses in the error-corrected copy (0x784000), which Linux reads");
	bin = get8(&qfprom, "speed bin, low", QFPROM_CORRECTED + QFPROM_GPU_SPEED_BIN);
	bin |= get8(&qfprom, "speed bin, high", QFPROM_CORRECTED + QFPROM_GPU_SPEED_BIN + 1) << 8;
	bin = bin >> 5 & 0xff;
	speed_bin = bin;
	gaming = get8(&qfprom, "gaming bin", QFPROM_CORRECTED + QFPROM_GPU_GAMING_BIN) >> 5 & 1;
	/* dt: qcom,gpu-models: 0xac and 0xbe are sold as Adreno 643, anything else is the 642L */
	printf("adreno: %u: speed bin %u: an Adreno %s; gaming bin %u\n", step, bin, bin == 0xac || bin == 0xbe ? "643" : "642L",
	    gaming);

	announce("read the same fuses where the phone's device tree has them (0x780000)");
	bin = get8(&qfprom, "raw speed bin, low", QFPROM_GPU_SPEED_BIN);
	bin |= get8(&qfprom, "raw speed bin, high", QFPROM_GPU_SPEED_BIN + 1) << 8;
	printf("adreno: %u: raw speed bin %u\n", step, bin >> 5 & 0xff);
	return true;
}

/* ---- step 3: the GPU's clock controller ----------------------------------------------------------------- */

/*
 * dt: clock-controller@3d90000 (qcom,yupik-gpucc), 0x9000 long; offsets: gpucc-sc7280.c. Its
 * registers answer only while gcc_gpu_cfg_ahb runs, which Linux turns on for good when it
 * starts (gcc-sc7280.c, the end of the probe function).
 */
static struct block gpucc = { "gpucc", 0x03d90000, 0x9000 };
#define GPUCC_PLL0_MODE         0x0000          /* the 3D core's PLL: bit 31 locked, bit 0 output on; +4: times 19.2 MHz */
#define GPUCC_PLL1_MODE         0x0100          /* a 500 MHz PLL, an alternative source for the GMU's clock */
#define GPUCC_CXO_AON_CBCR      0x1004
#define GPUCC_GX_SW_RESET       0x1008          /* dt: gpu_gx_sw_reset */
#define GPUCC_GX_GDSCR          0x100c          /* dt: gpu_gx_gdsc, the 3D core's power switch: the GMU's to operate */
#define GPUCC_GX_GMU_CBCR       0x1064
#define GPUCC_CX_GDSCR          0x106c          /* dt: gpu_cx_gdsc */
#define GPUCC_AHB_CBCR          0x1078          /* gpu_cc_ahb_clk: the register bus inside the GPU block */
#define GPUCC_CX_GMU_CBCR       0x1098          /* gpu_cc_cx_gmu_clk: the GMU */
#define GPUCC_CXO_CBCR          0x109c          /* gpu_cc_cxo_clk: the crystal, for the GMU's timers */
#define GPUCC_GMU_RCGR          0x1120          /* gpu_cc_gmu_clk_src: +0 command, +4 source and divider */
#define GPUCC_CB_CBCR           0x1170          /* gpu_cc_cb_clk: Linux keeps it on always */
#define GPUCC_HUB_AON_CBCR      0x1178          /* gpu_cc_hub_aon_clk */
#define GPUCC_HUB_RCGR          0x117c          /* gpu_cc_hub_clk_src */
#define GPUCC_HUB_CX_INT_CBCR   0x1204          /* gpu_cc_hub_cx_int_clk */
#define GPUCC_CX_HW_CTRL        0x1540          /* dt: gpu_cx_hw_ctrl: bit 31 is where the vendor's driver sees CX come on */
#define GPUCC_GX_DOMAIN_MISC    0x158c          /* dt: gpu_gx_domain_addr */
#define GPUCC_SMMU_VOTE_CBCR    0x5000          /* gpu_cc_hlos1_vote_gpu_smmu_clk: our vote for the SMMU's clock */

#define GDSC_SW_COLLAPSE        (1u << 0)       /* a power switch's control register (gdsc.c): off, by software */
#define GDSC_HW_CONTROL         (1u << 1)       /* something else than software operates it */
#define GDSC_POWER_ON           (1u << 31)

static bool
step_gpucc(void)
{
	announce("make sure the clock of the GPU clock controller's registers runs (gcc_gpu_cfg_ahb)");
	if ((set(&gcc, "gpu_cfg_ahb", GCC_GPU_CFG_AHB_CBCR, CBCR_ENABLE) & CBCR_OFF) &&
	    !wait_for(&gcc, GCC_GPU_CFG_AHB_CBCR, CBCR_OFF, 0, 10)) {
		printf("adreno: %u: it stays off (%#x): the GPU's clock controller would not answer\n", step,
		    rd(gcc.base + GCC_GPU_CFG_AHB_CBCR));
		return false;
	}

	announce("read the GPU's clock controller (0x3d90000) as it is: the first access to the GPU's part of the SoC");
	get(&gpucc, "cx_gdscr", GPUCC_CX_GDSCR);
	get(&gpucc, "cx_hw_ctrl", GPUCC_CX_HW_CTRL);
	get(&gpucc, "gx_gdscr", GPUCC_GX_GDSCR);
	get(&gpucc, "gx_sw_reset", GPUCC_GX_SW_RESET);
	get(&gpucc, "gx_domain_misc", GPUCC_GX_DOMAIN_MISC);
	get(&gpucc, "pll0 mode", GPUCC_PLL0_MODE);
	get(&gpucc, "pll0 multiplier", GPUCC_PLL0_MODE + 4);
	get(&gpucc, "pll1 mode", GPUCC_PLL1_MODE);
	get(&gpucc, "pll1 multiplier", GPUCC_PLL1_MODE + 4);
	get(&gpucc, "gmu_clk_src command", GPUCC_GMU_RCGR);
	get(&gpucc, "gmu_clk_src source", GPUCC_GMU_RCGR + 4);
	get(&gpucc, "hub_clk_src command", GPUCC_HUB_RCGR);
	get(&gpucc, "hub_clk_src source", GPUCC_HUB_RCGR + 4);
	get(&gpucc, "cxo_aon", GPUCC_CXO_AON_CBCR);
	get(&gpucc, "gx_gmu", GPUCC_GX_GMU_CBCR);
	get(&gpucc, "ahb", GPUCC_AHB_CBCR);
	get(&gpucc, "cx_gmu", GPUCC_CX_GMU_CBCR);
	get(&gpucc, "cxo", GPUCC_CXO_CBCR);
	get(&gpucc, "cb", GPUCC_CB_CBCR);
	get(&gpucc, "hub_aon", GPUCC_HUB_AON_CBCR);
	get(&gpucc, "hub_cx_int", GPUCC_HUB_CX_INT_CBCR);
	get(&gpucc, "smmu vote", GPUCC_SMMU_VOTE_CBCR);
	return true;
}

/* ---- step 4: CX power --------------------------------------------------------------------------------- */

/* Not to touch the GPU's clock controller without the clock of its registers: where step 3 has not been. */
static bool
gpucc_answers(void)
{
	need(&gcc);
	need(&gpucc);
	if (rd(gcc.base + GCC_GPU_CFG_AHB_CBCR) & CBCR_OFF) {
		printf("adreno: %u: the GPU clock controller's registers have no clock (gcc gpu_cfg_ahb %#x): step 3\n", step,
		    rd(gcc.base + GCC_GPU_CFG_AHB_CBCR));
		return false;
	}
	return true;
}

static bool
cx_is_on(void)
{
	return (rd(gpucc.base + GPUCC_CX_GDSCR) | rd(gpucc.base + GPUCC_CX_HW_CTRL)) & GDSC_POWER_ON;
}

static void stale_stop(void);

/*
 * The switch hangs on the rail "cx.lvl", which is up for as long as the SoC runs at all; the
 * vendor's driver (gdsc-regulator.c) clears the collapse bit and waits for bit 31 of the register
 * the device tree calls hw-ctrl-addr, Linux for bit 31 of the control register itself.
 */
static bool
step_cx_power(void)
{
	uint32_t gdscr;

	if (!gpucc_answers()) {
		return false;
	}
	announce("switch the CX half of the GPU block on (gpu_cx_gdsc): clear the collapse bit of its power switch");
	gdscr = get(&gpucc, "cx_gdscr", GPUCC_CX_GDSCR);
	get(&gpucc, "cx_hw_ctrl", GPUCC_CX_HW_CTRL);
	if (cx_is_on()) {
		/*
		 * A kernel that kept the GPU for the system to use (adreno_keep) leaves it running when
		 * its run ends. What it left -- the GMU's processor, the 3D core's power, the GMU's
		 * votes in RPMh, the SMMU's contexts pointing into memory that is somebody else's now --
		 * is taken down as gpu_block_stop() would have, and the start is from nothing.
		 */
		printf("adreno: %u: CX is on already: an earlier kernel left the GPU block running; stopping it first\n", step);
		stale_stop();
		if (cx_is_on()) {
			printf("adreno: %u: CX stays on: going on with it as it is\n", step);
			return true;
		}
		gdscr = rd(gpucc.base + GPUCC_CX_GDSCR);
	}
	if (gdscr & GDSC_HW_CONTROL) {
		printf("adreno: %u: the switch is under hardware control: not ours to operate\n", step);
		return false;
	}
	put(&gpucc, "cx_gdscr", GPUCC_CX_GDSCR, gdscr & ~GDSC_SW_COLLAPSE);
	for (int i = 0; i < 500 && !cx_is_on(); i++) {
		sleep_us(100);
	}
	get(&gpucc, "cx_gdscr", GPUCC_CX_GDSCR);
	get(&gpucc, "cx_hw_ctrl", GPUCC_CX_HW_CTRL);
	if (!cx_is_on()) {
		printf("adreno: %u: CX does not come on\n", step);
		return false;
	}
	printf("adreno: %u: CX is on\n", step);
	if (rd(gpucc.base + GPUCC_GX_GDSCR) & GDSC_POWER_ON) {
		/*
		 * The 3D core kept its power while the rest of the block lost it: an ending that went
		 * wrong (a GMU that did not answer, before gpu_block_stop() switched the core off
		 * itself). Such a core is where it was, in the middle of things, and does not take the
		 * steps' commands (seen: step 21); switching it off from here has hung the whole phone
		 * (seen once). Left alone: no GPU until the phone has been restarted.
		 */
		printf("adreno: %u: THE 3D CORE HAS POWER ALREADY, left on by an earlier kernel: not usable until the phone is "
		    "restarted\n", step);
		return false;
	}
	return true;
}

/* ---- step 5: clocks ------------------------------------------------------------------------------------ */

#define RCG_UPDATE              (1u << 0)       /* command register (clk-rcg2.c): take the new source and divider */
#define RCG_SOURCE_MASK         0x371fu         /* [4:0] 2*divider-1, [10:8] source, [13:12] mode */
#define RCG_GPLL0_DIV(twice)    (6u << 8 | ((twice) - 1))       /* source 6: the 300 MHz tap; twice the divider wanted */

/* Turn a clock on and see it run. Not every clock's status can be believed (halt_check in Linux): `must` says which. */
static bool
clock_on(struct block *b, const char *name, uint32_t cbcr, bool must)
{
	if (!(set(b, name, cbcr, CBCR_ENABLE) & CBCR_OFF) || wait_for(b, cbcr, CBCR_OFF, 0, 10)) {
		return true;
	}
	printf("adreno: %u: %s %s stays off (%#x)%s\n", step, b->name, name, rd(b->base + cbcr),
	    must ? "" : "; its status bit is not one to rely on, going on");
	return !must;
}

static bool
clock_source(const char *name, uint32_t rcgr, uint32_t source)
{
	uint32_t was = get(&gpucc, name, rcgr + 4);

	if ((was & RCG_SOURCE_MASK) == source) {
		return true;
	}
	put(&gpucc, name, rcgr + 4, (was & ~RCG_SOURCE_MASK) | source);
	put(&gpucc, name, rcgr, rd(gpucc.base + rcgr) | RCG_UPDATE);
	if (!wait_for(&gpucc, rcgr, RCG_UPDATE, 0, 10)) {
		printf("adreno: %u: %s does not take its new source (command %#x)\n", step, name, rd(gpucc.base + rcgr));
		return false;
	}
	get(&gpucc, name, rcgr + 4);
	return true;
}

static bool measure_clocks(void);

/*
 * The clocks the device tree gives the GMU and the SMMU, at the rates both the vendor's driver
 * and Linux bring the GMU up with: 200 MHz for the GMU, 150 MHz for the "hub" (a6xx_gmu_resume).
 * Both come from the 300 MHz tap of the global 600 MHz PLL, which runs anyway: no PLL of the
 * GPU's own has to be started.
 */
static bool
step_clocks(void)
{
	if (!gpucc_answers()) {
		return false;
	}
	if (!cx_is_on()) {
		printf("adreno: %u: CX is off: step 4\n", step);
		return false;
	}
	announce("in the global clock controller: ask for the 300 MHz tap for the GPU; the GPU's bus and memory clocks on");
	set(&gcc, "pll votes", GCC_PLL_VOTE, GCC_PLL_VOTE_GPU_DIV);
	if (!clock_on(&gcc, "gpu_memnoc_gfx", GCC_GPU_MEMNOC_GFX_CBCR, false) ||
	    !clock_on(&gcc, "gpu_snoc_dvm_gfx", GCC_GPU_SNOC_DVM_GFX_CBCR, true) ||
	    !clock_on(&gcc, "ddrss_gpu_axi", GCC_DDRSS_GPU_AXI_CBCR, false)) {
		return false;
	}

	announce("in the GPU's clock controller: the GMU's clock to 200 MHz, the hub's to 150 MHz");
	if (!clock_source("gmu_clk_src", GPUCC_GMU_RCGR, RCG_GPLL0_DIV(3)) ||       /* 300 MHz / 1.5 */
	    !clock_source("hub_clk_src", GPUCC_HUB_RCGR, RCG_GPLL0_DIV(4))) {       /* 300 MHz / 2 */
		return false;
	}

	announce("in the GPU's clock controller: the clocks of the GMU and of the SMMU on");
	if (!clock_on(&gpucc, "cb", GPUCC_CB_CBCR, false) ||
	    !clock_on(&gpucc, "cxo", GPUCC_CXO_CBCR, true) ||
	    !clock_on(&gpucc, "ahb", GPUCC_AHB_CBCR, false) ||
	    !clock_on(&gpucc, "hub_aon", GPUCC_HUB_AON_CBCR, true) ||
	    !clock_on(&gpucc, "hub_cx_int", GPUCC_HUB_CX_INT_CBCR, true) ||
	    !clock_on(&gpucc, "cx_gmu", GPUCC_CX_GMU_CBCR, true) ||
	    !clock_on(&gpucc, "smmu vote", GPUCC_SMMU_VOTE_CBCR, false)) {
		return false;
	}
	return measure_clocks();
}

/*
 * Whether a clock runs is not always to be had from its control register: the one of the register
 * bus inside the GPU block, gpu_cc_ahb, reads 0 on this phone before and after its enable bit is
 * written (Linux, for which it has "no bit to check", writes the bit and waits 10 us). The SoC can
 * measure instead: a clock controller can put any of its clocks on a debug output, and the global
 * controller counts what it is given there against the crystal. The vendor's kernel shows the
 * result as "clk_measure"; registers, selections and procedure are its debugcc-yupik.c and
 * clk-debug.c (mainline Linux has no counterpart).
 */
#define GCC_DEBUG_MUX           0x62000         /* [9:0] which clock goes to the counter */
#define GCC_DEBUG_MUX_GPUCC     0x146           /* ... the debug output of the GPU's clock controller */
#define GCC_DEBUG_DIV           0x62004         /* [3:0] divider - 1; both controllers divide by 2 */
#define GCC_DEBUG_CBCR          0x62008
#define GCC_XO_DIV4_CBCR        0x6200c         /* the counter's time base: the crystal / 4, 4.8 MHz */
#define GCC_MEASURE_CTL         0x62038         /* [19:0] how many ticks of the time base to count for */
#define MEASURE_RUN             (1u << 20)
#define MEASURE_CLEAR           (1u << 21)
#define GCC_MEASURE_STATUS      0x6203c         /* [24:0] the count */
#define MEASURE_DONE            (1u << 25)
#define MEASURE_BRIEF           0x1000          /* ticks: a millisecond */
#define MEASURE_FULL            0x20000         /* 27 ms */
#define MEASURE_FAILED          0xffffffffu
#define GPUCC_DEBUG_DIV         0x10fc
#define GPUCC_DEBUG_CBCR        0x1100
#define GPUCC_DEBUG_MUX         0x1568          /* [7:0] which of the GPU's clocks */
#define GPUCC_DEBUG_CXO_AON     0x0b
#define GPUCC_DEBUG_GX_GFX3D    0x0d            /* the 3D core's own clock */
#define GPUCC_DEBUG_GX_GMU      0x11
#define GPUCC_DEBUG_AHB         0x12
#define GPUCC_DEBUG_CX_GMU      0x1a
#define GPUCC_DEBUG_CXO         0x1b
#define GPUCC_DEBUG_HUB_CX_INT  0x1c
#define GPUCC_DEBUG_CB          0x26
#define GPUCC_DEBUG_HUB_AON     0x27

/* Let the counter run for so many ticks of its time base; what it counted of the clock on its input. */
static uint32_t
count_clock(uint32_t ticks)
{
	uint32_t control = get(&gcc, "measure control", GCC_MEASURE_CTL) & ~(MEASURE_RUN | MEASURE_CLEAR | 0xfffffu);
	uint32_t status = 0;

	put(&gcc, "measure control", GCC_MEASURE_CTL, control | MEASURE_CLEAR);
	sleep_us(10);
	put(&gcc, "measure control", GCC_MEASURE_CTL, control | ticks);
	put(&gcc, "measure control", GCC_MEASURE_CTL, control | ticks | MEASURE_RUN);
	for (int i = 0; i < 2000 && !(status & MEASURE_DONE); i++) {
		sleep_us(100);
		status = rd(gcc.base + GCC_MEASURE_STATUS);
	}
	put(&gcc, "measure control", GCC_MEASURE_CTL, control | ticks);
	return status & MEASURE_DONE ? get(&gcc, "measure status", GCC_MEASURE_STATUS) & 0x1ffffff : MEASURE_FAILED;
}

/*
 * The rate in Hz of one of the GPU clock controller's clocks; 0 if it does not run, MEASURE_FAILED
 * if the counter does not finish. Everything that is changed for it is put back.
 */
static uint32_t
measure(uint32_t select)
{
	uint32_t gpu_mux = get(&gpucc, "debug mux", GPUCC_DEBUG_MUX), gpu_div = get(&gpucc, "debug divider", GPUCC_DEBUG_DIV);
	uint32_t gpu_cbcr = get(&gpucc, "debug output", GPUCC_DEBUG_CBCR), mux = get(&gcc, "debug mux", GCC_DEBUG_MUX);
	uint32_t div = get(&gcc, "debug divider", GCC_DEBUG_DIV), cbcr = get(&gcc, "debug input", GCC_DEBUG_CBCR);
	uint32_t base = get(&gcc, "crystal/4", GCC_XO_DIV4_CBCR), control = get(&gcc, "measure control", GCC_MEASURE_CTL);
	uint32_t brief, full;

	put(&gpucc, "debug mux", GPUCC_DEBUG_MUX, (gpu_mux & ~0xffu) | select);
	put(&gpucc, "debug divider", GPUCC_DEBUG_DIV, (gpu_div & ~0xfu) | 1);
	put(&gpucc, "debug output", GPUCC_DEBUG_CBCR, gpu_cbcr | CBCR_ENABLE);
	put(&gcc, "debug mux", GCC_DEBUG_MUX, (mux & ~0x3ffu) | GCC_DEBUG_MUX_GPUCC);
	put(&gcc, "debug divider", GCC_DEBUG_DIV, (div & ~0xfu) | 1);
	put(&gcc, "debug input", GCC_DEBUG_CBCR, cbcr | CBCR_ENABLE);
	put(&gcc, "crystal/4", GCC_XO_DIV4_CBCR, base | CBCR_ENABLE);
	/* a counter whose input stands still keeps its last count: the two counts differ only if the clock runs */
	brief = count_clock(MEASURE_BRIEF);
	full = brief == MEASURE_FAILED ? MEASURE_FAILED : count_clock(MEASURE_FULL);
	put(&gcc, "measure control", GCC_MEASURE_CTL, control);
	put(&gcc, "crystal/4", GCC_XO_DIV4_CBCR, base);
	put(&gcc, "debug input", GCC_DEBUG_CBCR, cbcr);
	put(&gcc, "debug divider", GCC_DEBUG_DIV, div);
	put(&gcc, "debug mux", GCC_DEBUG_MUX, mux);
	put(&gpucc, "debug output", GPUCC_DEBUG_CBCR, gpu_cbcr);
	put(&gpucc, "debug divider", GPUCC_DEBUG_DIV, gpu_div);
	put(&gpucc, "debug mux", GPUCC_DEBUG_MUX, gpu_mux);

	if (full == MEASURE_FAILED) {
		return MEASURE_FAILED;
	}
	if (full == brief) {
		return 0;
	}
	/* the vendor's formula; times 4 for the two dividers on the way to the counter */
	return (uint32_t)(((uint64_t)full * 10 + 15) * 4800000 / ((uint64_t)MEASURE_FULL * 10 + 35) * 4);
}

static uint32_t
measure_quietly(uint32_t select)
{
	uint32_t hz;

	quiet = true;
	hz = measure(select);
	quiet = false;
	return hz;
}

/*
 * Measure the clocks step 5 has turned on. The crystal's comes first and aloud: its rate is known,
 * so it shows whether the counter can be believed; one that is off (the 3D core's) comes last.
 */
static bool
measure_clocks(void)
{
	static const struct {
		const char *name;
		uint32_t select;
	} clocks[] = {
		{ "cx_gmu (200 MHz was asked for)", GPUCC_DEBUG_CX_GMU }, { "hub_cx_int (from 150 MHz)", GPUCC_DEBUG_HUB_CX_INT },
		{ "hub_aon", GPUCC_DEBUG_HUB_AON }, { "cb", GPUCC_DEBUG_CB }, { "cxo_aon", GPUCC_DEBUG_CXO_AON },
		{ "gx_gmu (should be off)", GPUCC_DEBUG_GX_GMU }, { "ahb, THE ONE IN QUESTION,", GPUCC_DEBUG_AHB },
	};
	uint32_t hz, ahb_hz = MEASURE_FAILED;

	announce("measure the GPU block's clocks with the SoC's frequency counter (debug registers at gcc 0x162000.., "
	    "gpucc 0x3d910fc, 0x3d91100, 0x3d91568)");
	hz = measure(GPUCC_DEBUG_CXO);
	if (hz == MEASURE_FAILED) {
		printf("adreno: %u: the counter did not finish: it cannot be used as it is set up here\n", step);
		return false;
	}
	printf("adreno: %u: measured: cxo runs at %u Hz (the crystal: 19200000)\n", step, hz);
	if (hz < 18600000 || hz > 19800000) {
		printf("adreno: %u: the counter does not show the crystal's rate: nothing it says can be used\n", step);
		return false;
	}
	for (unsigned i = 0; i < sizeof(clocks) / sizeof(clocks[0]); i++) {
		hz = measure_quietly(clocks[i].select);
		if (hz == MEASURE_FAILED) {
			printf("adreno: %u: measured: %s: the counter did not finish\n", step, clocks[i].name);
		} else {
			printf("adreno: %u: measured: %s runs at %u Hz\n", step, clocks[i].name, hz);
		}
		if (clocks[i].select == GPUCC_DEBUG_AHB) {
			ahb_hz = hz;
		}
	}
	if (ahb_hz != MEASURE_FAILED && ahb_hz >= 1000000) {
		printf("adreno: %u: THE REGISTER BUS OF THE GPU BLOCK HAS ITS CLOCK, whatever its control register says\n", step);
		return true;
	}
	/* for study: what else is there in the clock controller that could be its switch */
	printf("adreno: %u: the register bus of the GPU block has no clock; what is not 0 in gpucc 0x1000..0x15fc:\n", step);
	for (uint32_t offset = 0x1000; offset < 0x1600; offset += 16) {
		uint32_t row[4] = { rd(gpucc.base + offset), rd(gpucc.base + offset + 4), rd(gpucc.base + offset + 8),
			            rd(gpucc.base + offset + 12) };

		if (row[0] | row[1] | row[2] | row[3]) {
			printf("adreno: %u: gpucc %#x: %#x %#x %#x %#x\n", step, gpucc.phys + offset, row[0], row[1], row[2],
			    row[3]);
		}
	}
	return false;
}

/*
 * What every later step stands on: CX powered, the GMU's clock running by its control register,
 * and the register bus's clock running by measurement (see above).
 */
static bool
cx_ready(void)
{
	uint32_t gmu_clock, ahb_hz;

	if (!gpucc_answers()) {
		return false;
	}
	gmu_clock = rd(gpucc.base + GPUCC_CX_GMU_CBCR);
	if (!cx_is_on() || (gmu_clock & (CBCR_ENABLE | CBCR_OFF)) != CBCR_ENABLE) {
		printf("adreno: %u: needs CX on (it is %s) and the GMU's clock running (cx_gmu %#x): steps 4 and 5\n", step,
		    cx_is_on() ? "on" : "off", gmu_clock);
		return false;
	}
	ahb_hz = measure_quietly(GPUCC_DEBUG_AHB);
	if (ahb_hz == MEASURE_FAILED) {
		printf("adreno: %u: the frequency counter did not finish (step 5 shows whether it works)\n", step);
	} else {
		printf("adreno: %u: the GPU block's register bus clock (ahb) measures %u Hz\n", step, ahb_hz);
	}
	if (ahb_hz == MEASURE_FAILED || ahb_hz < 1000000) {
		printf("adreno: %u: without that clock a register of the GPU block would not answer: not touching it\n", step);
		return false;
	}
	return true;
}

/* ---- step 6: the first words from the GPU block ------------------------------------------------------- */

/*
 * dt: qcom,gmu "kgsl_gmu_reg" at 0x3d6a000, 0x34000 long. Offsets in a6xx_gmu.xml are in words.
 */
static struct block gmu = { "gmu", 0x03d6a000, 0x34000 };
#define GMU_WORD(n)             (4u * (n))
#define GMU_DTCM                GMU_WORD(0x1c00)        /* the processor's 16K of data memory (its code: 0x0c00) */
#define GMU_DTCM_VERSIONS       GMU_WORD(0x1c00 + 0xff8) /* five words where loaded firmware carries its versions */
#define GMU_CM3_SYSRESET        GMU_WORD(0x5000)        /* 1: the processor is held in reset */
#define GMU_CM3_BOOT_CONFIG     GMU_WORD(0x5001)
#define GMU_CM3_FW_INIT_RESULT  GMU_WORD(0x501c)        /* 0xbabeface once firmware has started */
#define GMU_CM3_CFG             GMU_WORD(0x502d)
#define GMU_ALWAYS_ON_COUNTER_L GMU_WORD(0x5088)        /* counts the 19.2 MHz crystal */
#define GMU_ALWAYS_ON_COUNTER_H GMU_WORD(0x5089)
#define GMU_SPTPRAC_PWR_CLK_STATUS GMU_WORD(0x50d0)     /* bit 6: the 3D core has no power, bit 7: no clock */
#define GMU_RPMH_POWER_STATE    GMU_WORD(0x50ec)
#define GMU_HFI_CTRL_STATUS     GMU_WORD(0x5180)
#define GMU_HFI_VERSION_INFO    GMU_WORD(0x5181)
#define GMU_GENERAL_7           GMU_WORD(0x51cc)
#define GMU_AO_HOST_INTERRUPT_STATUS GMU_WORD(0x9305)
#define GMU_RSCC_CONTROL_ACK    GMU_WORD(0x9308)
#define GMU_AO_GPU_CX_BUSY_STATUS GMU_WORD(0x930c)
#define GMU_AHB_FENCE_STATUS    GMU_WORD(0x9313)

/*
 * dt: qcom,kgsl-3d0 "kgsl_3d0_reg_memory" at 0x3d00000 is the 3D core, and without power (the GMU
 * gives it) not to be touched -- except its bus interface ("GBIF", words 0x3c00 on in a6xx.xml),
 * which is in the CX half: the vendor's driver writes GBIF_HALT before it starts the GMU.
 * "cx_misc" at 0x3d9e000 is a page of odds and ends in the CX half.
 */
static struct block gbif = { "gbif", 0x03d00000 + 4 * 0x3c00, 0x1000 };
#define GBIF_SCACHE_CNTL0       (4 * 0x01)
#define GBIF_HALT               (4 * 0x45)
#define GBIF_HALT_ACK           (4 * 0x46)
static struct block cx_misc = { "cx_misc", 0x03d9e000, 0x1000 };
#define CX_MISC_SYSTEM_CACHE_CNTL_0 (4 * 1)
#define CX_MISC_SYSTEM_CACHE_CNTL_1 (4 * 2)

static bool
step_first_words(void)
{
	uint64_t start, nanos;
	uint32_t before, hz;

	if (!cx_ready()) {
		return false;
	}
	announce("read registers of the GMU (0x3d6a000): the first words from the GPU block itself");
	get(&gmu, "cm3_sysreset", GMU_CM3_SYSRESET);
	get(&gmu, "cm3_boot_config", GMU_CM3_BOOT_CONFIG);
	get(&gmu, "cm3_fw_init_result", GMU_CM3_FW_INIT_RESULT);
	get(&gmu, "cm3_cfg", GMU_CM3_CFG);
	get(&gmu, "hfi_ctrl_status", GMU_HFI_CTRL_STATUS);
	get(&gmu, "hfi_version_info", GMU_HFI_VERSION_INFO);
	get(&gmu, "general_7", GMU_GENERAL_7);
	get(&gmu, "rpmh_power_state", GMU_RPMH_POWER_STATE);
	get(&gmu, "sptprac_pwr_clk_status", GMU_SPTPRAC_PWR_CLK_STATUS);
	get(&gmu, "ao_host_interrupt_status", GMU_AO_HOST_INTERRUPT_STATUS);
	get(&gmu, "ao_gpu_cx_busy_status", GMU_AO_GPU_CX_BUSY_STATUS);
	get(&gmu, "ahb_fence_status", GMU_AHB_FENCE_STATUS);
	get(&gmu, "always_on_counter_h", GMU_ALWAYS_ON_COUNTER_H);
	get(&gmu, "always_on_counter_l", GMU_ALWAYS_ON_COUNTER_L);
	start = mach_absolute_time();
	before = rd(gmu.base + GMU_ALWAYS_ON_COUNTER_L);
	sleep_ms(10);
	hz = rd(gmu.base + GMU_ALWAYS_ON_COUNTER_L) - before;
	absolutetime_to_nanoseconds(mach_absolute_time() - start, &nanos);
	hz = nanos ? (uint32_t)((uint64_t)hz * NSEC_PER_SEC / nanos) : 0;
	printf("adreno: %u: the GMU's counter counts at %u Hz: %s\n", step, hz, hz > 18000000 && hz < 20500000 ?
	    "the 19.2 MHz crystal: THE GPU BLOCK IS ALIVE" : "not the crystal's 19.2 MHz (firmware may start it): see the rest");
	for (uint32_t i = 0; i < 5; i++) {
		get(&gmu, "dtcm, where firmware has its versions", GMU_DTCM_VERSIONS + 4 * i);
	}

	announce("read the GPU's bus interface (0x3d0f000) and the CX odds and ends (0x3d9e000)");
	get(&gbif, "scache_cntl0", GBIF_SCACHE_CNTL0);
	get(&gbif, "halt", GBIF_HALT);
	get(&gbif, "halt_ack", GBIF_HALT_ACK);
	get(&cx_misc, "system_cache_cntl_0", CX_MISC_SYSTEM_CACHE_CNTL_0);
	get(&cx_misc, "system_cache_cntl_1", CX_MISC_SYSTEM_CACHE_CNTL_1);
	return true;
}

/* ---- step 7: the GMU's channel to RPMh ----------------------------------------------------------------- */

/*
 * dt: qcom,kgsl-3d0 "rscc" at 0x3de0000: the same kind of command slots through which this
 * kernel asks RPMh for the touch screen's supply, but the GMU's own; through them its firmware
 * raises the 3D core's rail. Offsets in words: a6xx_gmu.xml, domain A6XX_RSCC.
 */
static struct block rscc = { "rscc", 0x03de0000, 0x2000 };
#define RSCC_RSC_STATUS0_DRV0   (4 * 0x004)
#define RSCC_PDC_SLAVE_ID_DRV0  (4 * 0x00b)
#define RSCC_SEQ_BUSY_DRV0      (4 * 0x101)
#define RSCC_SEQ_MEM_0_DRV0     (4 * 0x180)
#define RSCC_TCS0_DRV0_STATUS   (4 * 0x346)
#define RSCC_ASLEEP             (1u << 16)      /* of rsc_status0: handed over to the always-on sequencer */
#define RSCC_DRV_CONFIG         0x00c
#define RSCC_SLOTS              0xd00           /* +0 interrupts enabled, +4 pending */
#define RSCC_SLOT_SIZE          0x2a0

/*
 * The channel's state and its four command slots (Linux's rpmh-rsc.c: slot n at 0xd00 + 0x2a0 n:
 * +0x10 commands whose completion is waited for, +0x14 control, +0x18 idle, +0x1c commands
 * enabled, then 20 bytes a command from +0x30: number, address, data, status).
 */
static void
rscc_show(void)
{
	get(&rscc, "drv config", RSCC_DRV_CONFIG);
	get(&rscc, "rsc_status0_drv0", RSCC_RSC_STATUS0_DRV0);
	get(&rscc, "seq_busy_drv0", RSCC_SEQ_BUSY_DRV0);
	get(&rscc, "slots' interrupts enabled", RSCC_SLOTS);
	get(&rscc, "slots' interrupts pending", RSCC_SLOTS + 4);
	for (uint32_t slot = 0; slot < 4; slot++) {
		vm_offset_t at = rscc.base + RSCC_SLOTS + RSCC_SLOT_SIZE * slot;

		printf("adreno: %u: rscc slot %u: wait %#x, control %#x, idle %#x, enabled %#x; commands (number, address, data, "
		    "status):\n", step, slot, rd(at + 0x10), rd(at + 0x14), rd(at + 0x18), rd(at + 0x1c));
		printf("adreno: %u:   %x %x %x %x | %x %x %x %x | %x %x %x %x | %x %x %x %x\n", step,
		    rd(at + 0x30), rd(at + 0x34), rd(at + 0x38), rd(at + 0x3c), rd(at + 0x44), rd(at + 0x48), rd(at + 0x4c),
		    rd(at + 0x50), rd(at + 0x58), rd(at + 0x5c), rd(at + 0x60), rd(at + 0x64), rd(at + 0x6c), rd(at + 0x70),
		    rd(at + 0x74), rd(at + 0x78));
	}
}

static bool
step_rscc(void)
{
	if (!cx_ready()) {
		return false;
	}
	announce("read the GMU's RPMh channel (0x3de0000)");
	get(&rscc, "rsc_status0_drv0", RSCC_RSC_STATUS0_DRV0);
	get(&rscc, "pdc_slave_id_drv0", RSCC_PDC_SLAVE_ID_DRV0);
	get(&rscc, "seq_busy_drv0", RSCC_SEQ_BUSY_DRV0);
	get(&rscc, "seq_mem_0_drv0", RSCC_SEQ_MEM_0_DRV0);
	get(&rscc, "tcs0_drv0_status", RSCC_TCS0_DRV0_STATUS);
	get(&gmu, "rscc_control_ack", GMU_RSCC_CONTROL_ACK);
	return true;
}

/* ---- steps 8 and 9: the SMMU --------------------------------------------------------------------------- */

/*
 * dt: kgsl-smmu@3da0000 (qcom,qsmmu-v500: an Arm MMU-500), 0x20000 long, with "qcom,skip-init":
 * the vendor's driver leaves its stream table as it finds it. Its streams (dt: qcom,kgsl-iommu
 * and qcom,gmu, "iommus"): 0 the GPU, 1 its low-priority twin, 2 secure content, 5 the GMU.
 * The global registers here are the ones the hypervisor imitates; offsets: arm-smmu.h.
 */
static struct block smmu = { "smmu", 0x03da0000, 0x20000 };
#define SMMU_SCR0               0x000
#define SMMU_IDR0               0x020           /* [7:0] stream match registers */
#define SMMU_IDR1               0x024           /* bit 31: 64K pages, [30:28] log2(pages)-1, [7:0] translation contexts */
#define SMMU_IDR2               0x028
#define SMMU_IDR7               0x03c
#define SMMU_SGFSR              0x048
#define SMMU_SMR(n)             (0x800 + 4 * (n))       /* bit 31 valid, [30:16] mask, [14:0] stream */
#define SMMU_S2CR(n)            (0xc00 + 4 * (n))       /* [17:16] 0 translate 1 bypass 2 fault, [7:0] context */
#define SMMU_CBAR(n)            (4 * (n))               /* in the second page; [17:16] kind of context */
#define SMMU_CB_SCTLR           0x00            /* a context's own page: bit 0 = translation on */
#define SMMU_CB_TTBR0           0x20
#define SMMU_CB_TCR             0x30
#define SMMU_CB_FSR             0x58

static uint32_t smmu_page, smmu_pages, smmu_contexts, smmu_matches;

/* The layout of the SMMU's register space from its ID registers; false if it is not what the device tree says. */
static bool
smmu_layout(void)
{
	uint32_t idr0 = get(&smmu, "idr0", SMMU_IDR0), idr1 = get(&smmu, "idr1", SMMU_IDR1);

	smmu_page = idr1 >> 31 ? 0x10000 : 0x1000;
	smmu_pages = 2u << (idr1 >> 28 & 7);
	smmu_contexts = idr1 & 0xff;
	smmu_matches = idr0 & 0xff;
	printf("adreno: %u: SMMU: %u stream match registers, %u contexts, %u pages of %#x before the contexts' own\n", step,
	    smmu_matches, smmu_contexts, smmu_pages, smmu_page);
	if (2 * smmu_pages * smmu_page != smmu.size) {
		printf("adreno: %u: that makes %#x of registers, the device tree says %#x: not reading further\n", step,
		    2 * smmu_pages * smmu_page, smmu.size);
		return false;
	}
	return true;
}

static bool
step_smmu(void)
{
	if (!cx_ready()) {
		return false;
	}
	announce("read the ID registers of the GPU's SMMU (0x3da0000): global registers, which the hypervisor answers for");
	if (!smmu_layout()) {
		return false;
	}
	get(&smmu, "idr2", SMMU_IDR2);
	get(&smmu, "idr7", SMMU_IDR7);
	get(&smmu, "scr0", SMMU_SCR0);
	get(&smmu, "sgfsr", SMMU_SGFSR);

	announce("read the SMMU's stream table and the kinds of its contexts, as the boot loader and hypervisor left them");
	for (uint32_t i = 0; i < smmu_matches && i < 16; i++) {
		get(&smmu, "smr", SMMU_SMR(i));
		get(&smmu, "s2cr", SMMU_S2CR(i));
	}
	for (uint32_t i = 0; i < smmu_contexts && i < 16; i++) {
		get(&smmu, "cbar", smmu_page + SMMU_CBAR(i));
	}
	return true;
}

/*
 * Only context 0, the one both the vendor's driver and Linux give the GPU itself: of the others
 * at least one belongs to TrustZone (secure content), and not all can be expected to answer.
 */
static bool
step_smmu_context(void)
{
	uint32_t context;

	if (!cx_ready()) {
		return false;
	}
	announce("read translation context 0 of the SMMU: registers of the hardware itself, not the hypervisor's");
	if (!smmu_layout()) {
		return false;
	}
	context = smmu_pages * smmu_page;
	get(&smmu, "cb0 sctlr", context + SMMU_CB_SCTLR);
	get(&smmu, "cb0 ttbr0, low", context + SMMU_CB_TTBR0);
	get(&smmu, "cb0 ttbr0, high", context + SMMU_CB_TTBR0 + 4);
	get(&smmu, "cb0 tcr", context + SMMU_CB_TCR);
	get(&smmu, "cb0 fsr", context + SMMU_CB_FSR);
	return true;
}

/* ---- step 10: the GMU's memory -------------------------------------------------------------------------- */

/*
 * Firmware is loaded by writing it through these registers into the processor's memory while
 * the processor is held in reset (a6xx_gmu_fw_load). Two words of data memory go there and back,
 * and what was there is put back.
 */
static bool
step_gmu_memory(void)
{
	static const uint32_t pattern[2] = { 0x600d0001, 0x0a110002 };
	uint32_t was[2], back[2];

	if (!cx_ready()) {
		return false;
	}
	announce("hold the GMU's processor in reset, write two words into its data memory (0x3d71000), read them back");
	if (get(&gmu, "cm3_fw_init_result", GMU_CM3_FW_INIT_RESULT) == 0xbabeface) {
		printf("adreno: %u: firmware is running in the GMU: leaving its memory alone\n", step);
		return false;
	}
	put(&gmu, "cm3_sysreset", GMU_CM3_SYSRESET, 1);
	get(&gmu, "cm3_sysreset", GMU_CM3_SYSRESET);
	for (int i = 0; i < 2; i++) {
		was[i] = get(&gmu, "dtcm", GMU_DTCM + 4 * i);
	}
	for (int i = 0; i < 2; i++) {
		put(&gmu, "dtcm", GMU_DTCM + 4 * i, pattern[i]);
	}
	for (int i = 0; i < 2; i++) {
		back[i] = get(&gmu, "dtcm", GMU_DTCM + 4 * i);
	}
	for (int i = 0; i < 2; i++) {
		put(&gmu, "dtcm", GMU_DTCM + 4 * i, was[i]);
	}
	printf("adreno: %u: the GMU's memory %s\n", step, back[0] == pattern[0] && back[1] == pattern[1] ?
	    "TAKES WHAT IS WRITTEN: its firmware can be loaded" : "does not hold what was written");
	return back[0] == pattern[0] && back[1] == pattern[1];
}

/* ---- memory the GPU block reaches ------------------------------------------------------------------- */

/*
 * Whatever in the GPU block reads or writes memory -- the GMU's processor, later the 3D core --
 * does it through the SMMU, which makes of the address it uses ("the GPU's address" below) a
 * physical one by walking page tables of ours, as a processor's MMU does: here always three
 * levels of 4K pages, 39 bits of address (dt: qcom,use-3-lvl-tables). The SMMU has seven such
 * translations ("contexts") and a table of which stream of requests -- 0 is the 3D core, 5 the
 * GMU (dt: iommus) -- goes through which. Formats and the order of programming: Linux
 * drivers/iommu/io-pgtable-arm.c and arm-smmu.c.
 */
#define PTE_TABLE               3ull
#define PTE_PAGE                3ull
#define PTE_CACHED              (1ull << 2)     /* memory attribute 1 of SMMU_MAIR0; without it 0, uncached */
#define PTE_UNPRIVILEGED        (1ull << 6)     /* the 3D core's accesses are; the GMU's are not */
#define PTE_SHARED              (2ull << 8)
#define PTE_ACCESSED            (1ull << 10)
#define PTE_NOT_GLOBAL          (1ull << 11)
#define PTE_ADDRESS             0x0000fffffffff000ull
#define PTE_GMU                 (PTE_SHARED | PTE_ACCESSED | PTE_NOT_GLOBAL)

#define SMMU_S2CR_FAULT         (2u << 16)
#define SMMU_SMR_VALID          (1u << 31)
#define SMMU_STREAM_MASK        0x400           /* dt: the second cell of every "iommus" of this SMMU */
#define SMMU_CBAR_STAGE_1       (1u << 16 | 3u << 8 | 0xfu << 12)       /* our tables alone decide; weakest defaults */
#define SMMU_CBA2R(n)           (0x800 + 4 * (n))                       /* in the second page, like CBAR */
#define SMMU_CBA2R_64_BIT       1
#define SMMU_CB_TCR2            0x10
#define SMMU_CB_TTBR1           0x28
#define SMMU_CB_MAIR0           0x38
#define SMMU_CB_MAIR1           0x3c
#define SMMU_CB_FAR             0x60
#define SMMU_CB_FSYNR0          0x68
#define SMMU_CB_TLBIASID        0x610
#define SMMU_CB_TLBSYNC         0x7f0
#define SMMU_CB_TLBSTATUS       0x7f4
#define SMMU_SCTLR_ON           (1u << 0 | 1u << 1 | 1u << 2 | 1u << 5 | 1u << 12) /* on; faults recorded, no interrupt */
#define SMMU_TCR_39_BITS        (25u | 1u << 8 | 1u << 10 | 3u << 12 | 1u << 23)   /* one table of 4K pages, cached walks */
#define SMMU_TCR2               (1u | 1u << 4 | 7u << 15)       /* 36 bits of physical address, 16 of context tag */
#define SMMU_MAIR0              0xf404ff44      /* Linux's: 0 uncached, 1 cached, 2 device */
#define SMMU_FSR_ALL            0xc00001fe      /* every kind of fault, and "several" */

extern void loader_return(void);

/* Until every write to memory so far has been carried out. */
static void
settle(void)
{
	__asm__ volatile ("dsb sy");
}

/* Push what this processor has written to a stretch of memory out of its cache, and forget it: the GPU block reads memory. */
static void
to_memory(vm_offset_t start, vm_size_t size)
{
	for (vm_offset_t line = start & ~(vm_offset_t)63; line < start + size; line += 64) {
		__asm__ volatile ("dc civac, %0" : : "r" (line));
	}
	settle();
}

#define SPACE_TABLES            1024            /* 2 GB of addresses, were they all in use */

struct gpu_space {
	const char *name;
	uint32_t context;               /* which of the SMMU's */
	uint32_t control;               /* bits of its control register besides the usual */
	uint32_t table_count;
	uint64_t *root;
	struct {
		uint64_t phys;
		uint64_t *table;
		bool changed;           /* since it was last written out of this processor's cache (space_commit()) */
	} tables[SPACE_TABLES];
	uint64_t *last_entry, *last_table;      /* the level 2 entry looked up last, and its table */
	uint32_t last_changed;                  /* the table an entry was written in last */
};

static uint64_t *
space_new_table(struct gpu_space *space)
{
	static vm_offset_t spare;
	static unsigned spare_left;
	uint64_t *table;

	if (space->table_count == SPACE_TABLES) {
		return NULL;
	}
	if (spare_left == 0) {
		if (kmem_alloc(kernel_map, &spare, PAGE_SIZE, KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) !=
		    KERN_SUCCESS) {
			return NULL;
		}
		spare_left = PAGE_SIZE / 4096;
	}
	table = (uint64_t *)(spare + PAGE_SIZE - 4096 * spare_left--);
	space->tables[space->table_count].phys = kvtophys((vm_offset_t)table);
	space->tables[space->table_count++].table = table;
	return table;
}

/* The table an entry of a higher table leads to; made if the entry is empty. */
/* An entry of one of the tables has been written: that table is to go out to memory. */
static void
space_changed(struct gpu_space *space, const uint64_t *entry)
{
	if ((uintptr_t)entry - (uintptr_t)space->tables[space->last_changed].table < 4096) {
		space->tables[space->last_changed].changed = true;      /* page after page of one buffer */
		return;
	}
	for (uint32_t i = space->table_count; i-- > 0;) {
		if ((uintptr_t)entry - (uintptr_t)space->tables[i].table < 4096) {
			space->tables[i].changed = true;
			space->last_changed = i;
			return;
		}
	}
}

/* The SMMU reads the tables from memory, not from this processor's cache. */
static void
space_commit(struct gpu_space *space)
{
	for (uint32_t i = 0; i < space->table_count; i++) {
		if (space->tables[i].changed) {
			to_memory((vm_offset_t)space->tables[i].table, 4096);
			space->tables[i].changed = false;
		}
	}
}

static uint64_t *
space_next(struct gpu_space *space, uint64_t *entry)
{
	uint64_t *table;

	if (*entry & 1) {
		for (uint32_t i = 0; i < space->table_count; i++) {
			if (space->tables[i].phys == (*entry & PTE_ADDRESS)) {
				return space->tables[i].table;
			}
		}
		return NULL;
	}
	table = space_new_table(space);
	if (table != NULL) {
		*entry = kvtophys((vm_offset_t)table) | PTE_TABLE;
		space_changed(space, entry);
	}
	return table;
}

/* One 4K page. */
static bool
space_map(struct gpu_space *space, uint64_t address, uint64_t phys, uint64_t attributes)
{
	uint64_t *level2, *level3;

	if (address >> 39 || (space->root == NULL && (space->root = space_new_table(space)) == NULL)) {
		return false;
	}
	level2 = space_next(space, &space->root[address >> 30 & 0x1ff]);
	if (level2 == NULL) {
		return false;
	}
	if (space->last_entry == &level2[address >> 21 & 0x1ff]) {
		level3 = space->last_table;             /* page after page of one buffer: the same table */
	} else {
		level3 = space_next(space, &level2[address >> 21 & 0x1ff]);
		space->last_entry = &level2[address >> 21 & 0x1ff];
		space->last_table = level3;
	}
	if (level3 == NULL) {
		space->last_entry = NULL;
		return false;
	}
	level3[address >> 12 & 0x1ff] = phys == 0 && attributes == 0 ? 0 : phys | attributes | PTE_PAGE;
	space_changed(space, level3);
	return true;
}

/* Memory of ours that the GPU block sees at an address of its own. */
struct gpu_block {
	uint64_t address;               /* the GPU's */
	uint32_t size;
	vm_offset_t memory;             /* ours */
};

static bool
block_new(struct gpu_space *space, struct gpu_block *block, uint64_t address, uint32_t size, uint64_t attributes)
{
	block->address = address;
	block->size = (size + 4095) & ~4095u;
	if (kmem_alloc(kernel_map, &block->memory, round_page(block->size), KMA_KOBJECT | KMA_ZERO | KMA_DATA,
	    VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
		return false;
	}
	for (uint32_t offset = 0; offset < block->size; offset += 4096) {
		if (!space_map(space, address + offset, kvtophys(block->memory + offset), attributes)) {
			return false;
		}
	}
	to_memory(block->memory, block->size);
	printf("adreno: %u: %s sees %#llx..%#llx in memory of ours (%#llx)\n", step, space->name, address,
	    address + block->size - 1, kvtophys(block->memory));
	return true;
}

/*
 * A second view of a block without this processor's cache in between, for memory that both
 * sides write a word at a time. Only blocks of one page of ours: those are in one piece.
 */
static vm_offset_t
block_uncached(const struct gpu_block *block)
{
	uint64_t phys = kvtophys(block->memory);

	for (uint32_t offset = 0; offset < block->size; offset += 4096) {
		if (kvtophys(block->memory + offset) != phys + offset) {
			return 0;
		}
	}
	return ml_io_map_wcomb(phys, block->size);
}

static uint32_t
smmu_context(const struct gpu_space *space)
{
	return (smmu_pages + space->context) * smmu_page;
}

/* What a context has recorded of a request it could not serve. */
static bool
space_faulted(const struct gpu_space *space)
{
	uint32_t context = smmu_context(space), status = rd(smmu.base + context + SMMU_CB_FSR);

	if ((status & SMMU_FSR_ALL) == 0) {             /* bits 10:9 only tell the format of the syndrome */
		return false;
	}
	printf("adreno: %u: THE SMMU REFUSED %s: status %#x, address %#llx, syndrome %#x\n", step, space->name, status,
	    (uint64_t)rd(smmu.base + context + SMMU_CB_FAR + 4) << 32 | rd(smmu.base + context + SMMU_CB_FAR),
	    rd(smmu.base + context + SMMU_CB_FSYNR0));
	return true;
}

/*
 * One more stream through a context that is on. A match is taken only as the device tree has
 * it, a stream and the mask 0x400: one entry for streams 0 and 1 (mask 0x401) reads back 0.
 */
static bool
space_stream(struct gpu_space *space, uint32_t match, uint32_t stream)
{
	put(&smmu, "s2cr", SMMU_S2CR(match), space->context);
	put(&smmu, "smr", SMMU_SMR(match), SMMU_SMR_VALID | SMMU_STREAM_MASK << 16 | stream);
	if (get(&smmu, "smr", SMMU_SMR(match)) != (SMMU_SMR_VALID | SMMU_STREAM_MASK << 16 | stream) ||
	    (get(&smmu, "s2cr", SMMU_S2CR(match)) & 0x300ff) != space->context) {
		printf("adreno: %u: the SMMU did not take what was written: stream %u is not going through context %u\n", step,
		    stream, space->context);
		return false;
	}
	return true;
}

/* Give a context our tables and send a stream through it; `match` is the entry of the stream table to use. */
static bool
space_on(struct gpu_space *space, uint32_t match, uint32_t stream)
{
	uint32_t context = smmu_context(space);
	uint64_t root = space->tables[0].phys | (uint64_t)space->context << 48;        /* tagged with the context's number */

	for (uint32_t i = 0; i < space->table_count; i++) {
		to_memory((vm_offset_t)space->tables[i].table, 4096);
	}
	put(&smmu, "cb sctlr", context + SMMU_CB_SCTLR, 0);
	put(&smmu, "cba2r", smmu_page + SMMU_CBA2R(space->context), SMMU_CBA2R_64_BIT);
	put(&smmu, "cbar", smmu_page + SMMU_CBAR(space->context), SMMU_CBAR_STAGE_1);
	put(&smmu, "cb tcr2", context + SMMU_CB_TCR2, SMMU_TCR2);
	put(&smmu, "cb tcr", context + SMMU_CB_TCR, SMMU_TCR_39_BITS);
	put(&smmu, "cb ttbr0, low", context + SMMU_CB_TTBR0, (uint32_t)root);
	put(&smmu, "cb ttbr0, high", context + SMMU_CB_TTBR0 + 4, (uint32_t)(root >> 32));
	put(&smmu, "cb ttbr1, low", context + SMMU_CB_TTBR1, 0);
	put(&smmu, "cb ttbr1, high", context + SMMU_CB_TTBR1 + 4, 0);
	put(&smmu, "cb mair0", context + SMMU_CB_MAIR0, SMMU_MAIR0);
	put(&smmu, "cb mair1", context + SMMU_CB_MAIR1, 0);
	put(&smmu, "cb fsr", context + SMMU_CB_FSR, SMMU_FSR_ALL);
	put(&smmu, "cb tlbiasid", context + SMMU_CB_TLBIASID, space->context);
	put(&smmu, "cb tlbsync", context + SMMU_CB_TLBSYNC, 1);
	if (!wait_for(&smmu, context + SMMU_CB_TLBSTATUS, 1, 0, 100)) {
		printf("adreno: %u: the SMMU does not finish forgetting old translations (%#x)\n", step,
		    rd(smmu.base + context + SMMU_CB_TLBSTATUS));
		return false;
	}
	put(&smmu, "cb sctlr", context + SMMU_CB_SCTLR, SMMU_SCTLR_ON | space->control);
	put(&smmu, "s2cr", SMMU_S2CR(match), space->context);
	put(&smmu, "smr", SMMU_SMR(match), SMMU_SMR_VALID | SMMU_STREAM_MASK << 16 | stream);

	/* the global ones are the hypervisor's to grant: see what it made of them */
	if (get(&smmu, "smr", SMMU_SMR(match)) != (SMMU_SMR_VALID | SMMU_STREAM_MASK << 16 | stream) ||
	    (get(&smmu, "s2cr", SMMU_S2CR(match)) & 0x300ff) != space->context ||
	    (get(&smmu, "cbar", smmu_page + SMMU_CBAR(space->context)) & 0x30000) != (SMMU_CBAR_STAGE_1 & 0x30000) ||
	    !(get(&smmu, "cb sctlr", context + SMMU_CB_SCTLR) & 1) ||
	    get(&smmu, "cb ttbr0, low", context + SMMU_CB_TTBR0) != (uint32_t)root ||
	    get(&smmu, "cb ttbr0, high", context + SMMU_CB_TTBR0 + 4) != (uint32_t)(root >> 32)) {
		printf("adreno: %u: the SMMU did not take what was written: stream %u is not going through context %u\n", step,
		    stream, space->context);
		return false;
	}
	get(&smmu, "cb tcr", context + SMMU_CB_TCR);
	get(&smmu, "cba2r", smmu_page + SMMU_CBA2R(space->context));
	get(&smmu, "cb tcr2", context + SMMU_CB_TCR2);
	get(&smmu, "cb fsr", context + SMMU_CB_FSR);
	get(&smmu, "sgfsr", SMMU_SGFSR);
	return true;
}

/* A stream goes nowhere again, and its context translates nothing. */
static void
space_off(struct gpu_space *space, uint32_t match)
{
	put(&smmu, "smr", SMMU_SMR(match), 0);
	put(&smmu, "s2cr", SMMU_S2CR(match), SMMU_S2CR_FAULT);
	put(&smmu, "cb sctlr", smmu_context(space) + SMMU_CB_SCTLR, 0);
}

/* ---- step 11: TrustZone -------------------------------------------------------------------------------- */

/*
 * The 3D core comes out of reset in "secure" mode, and on a phone only TrustZone lets it out: it
 * does when handed the vendor's signed zap shader to authenticate (a6xx_gpu.c: a6xx_hw_init;
 * qcom_scm.c: qcom_scm_pas_*; the GPU is image 13). Whether it will do that for this kernel
 * decides whether there can be a GPU at all. Questions that pass no memory show whether it
 * listens: the one Linux asks before anything else (is the call "is this call available"
 * available), whether the calls that authenticate an image are, and which images it says it
 * "supports". The last is asked of the GPU's and, for comparison, of images this phone is known
 * to start that way (dt: qcom,pas-id of the audio, modem and video firmware): no GPU driver asks
 * it, Linux's or the vendor's, so what the answer for the GPU means is not known beforehand.
 * A call is an SMC, which the hypervisor passes on; convention: qcom_scm-smc.c.
 */
#define SCM_FAST                (1ull << 31)            /* answered at once; without it a call may be preempted */
#define SCM_64                  (1ull << 30)
#define SCM_SIP                 (2ull << 24)            /* a call of the SoC maker's, not one of the Arm standard */
#define SCM_CALL(service, command) ((uint64_t)(service) << 8 | (command))
#define SCM_IS_CALL_AVAILABLE   SCM_CALL(6, 1)
#define SCM_PAS_INIT_IMAGE      SCM_CALL(2, 1)
#define SCM_PAS_AUTH_AND_RESET  SCM_CALL(2, 5)
#define SCM_PAS_SHUTDOWN        SCM_CALL(2, 6)
#define SCM_PAS_IS_SUPPORTED    SCM_CALL(2, 7)
#define SCM_ONE_VALUE           1                       /* the word describing the arguments: one, a plain number */
#define SCM_VALUE_AND_BUFFER    (2 | 2 << 6)            /* two: a number, and the address of memory it may read and write */
#define SCM_INTERRUPTED         1                       /* a call that was preempted says so, and is made again so */
#define PAS_GPU                 13

/* One call. What TrustZone returns: 0 or an error of its own, and a word of answer. */
static int32_t
scm(const char *what, uint64_t function, uint64_t arguments, uint64_t first, uint64_t second, uint64_t third,
    uint64_t *answer)
{
	uint64_t session = 0;

	printf("adreno: %u: about to ask TrustZone %s: smc %#llx, arguments %#llx, %#llx, %#llx\n", step, what, function, first,
	    second, third);
	snprintf(last_write, sizeof(last_write), "step %u asked TrustZone %#llx(%#llx, %#llx)", step, function, first, second);
	hold(true);
	for (int i = 0; i < 100; i++) {
		register uint64_t x0 __asm__("x0") = i == 0 ? function : SCM_INTERRUPTED;
		register uint64_t x1 __asm__("x1") = arguments;
		register uint64_t x2 __asm__("x2") = first;
		register uint64_t x3 __asm__("x3") = second;
		register uint64_t x4 __asm__("x4") = third;
		register uint64_t x5 __asm__("x5") = 0;
		register uint64_t x6 __asm__("x6") = session;
		register uint64_t x7 __asm__("x7") = 0;

		__asm__ volatile ("smc #0" : "+r" (x0), "+r" (x1), "+r" (x2), "+r" (x3), "+r" (x4), "+r" (x5), "+r" (x6),
		    "+r" (x7) : : "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory");
		session = x6;
		if (x0 != SCM_INTERRUPTED) {
			printf("adreno: %u: TrustZone returns %d, answer %#llx\n", step, (int32_t)x0, x1);
			*answer = x1;
			return (int32_t)x0;
		}
	}
	printf("adreno: %u: TrustZone keeps saying the call was interrupted\n", step);
	return -1;
}

static bool
step_trustzone(void)
{
	static const struct {
		const char *name;
		uint32_t id;
	} images[] = { { "audio", 1 }, { "modem", 4 }, { "video", 9 }, { "GPU zap shader", PAS_GPU } };
	uint64_t answer = 0, how = SCM_FAST | SCM_64 | SCM_SIP;
	uint32_t fast[4] = { 0 }, slow[4] = { 0 };

	announce("ask TrustZone what Linux asks it first: is the call \"is this call available\" available");
	if (scm("whether it can be asked", how | SCM_IS_CALL_AVAILABLE, SCM_ONE_VALUE, SCM_SIP | SCM_IS_CALL_AVAILABLE, 0,
	    0, &answer) != 0 || answer != 1) {
		how = SCM_FAST | SCM_SIP;       /* the same with 32-bit arguments, Linux's second try */
		if (scm("the same, the 32-bit way", how | SCM_IS_CALL_AVAILABLE, SCM_ONE_VALUE, SCM_SIP | SCM_IS_CALL_AVAILABLE,
		    0, 0, &answer) != 0 || answer != 1) {
			printf("adreno: %u: TrustZone does not answer the way it answers Linux\n", step);
			return false;
		}
	}

	announce("ask TrustZone whether it has the calls that authenticate a firmware image");
	scm("for the call that takes an image's signature", how | SCM_IS_CALL_AVAILABLE, SCM_ONE_VALUE,
	    SCM_SIP | SCM_PAS_INIT_IMAGE, 0, 0, &answer);
	scm("for the call that authenticates and starts an image", how | SCM_IS_CALL_AVAILABLE, SCM_ONE_VALUE,
	    SCM_SIP | SCM_PAS_AUTH_AND_RESET, 0, 0, &answer);

	announce("ask TrustZone which images it \"supports\": three this phone starts through it, and the GPU's; each asked "
	    "both ways, at once and (as Linux does) as a call that may be preempted");
	for (unsigned i = 0; i < 4; i++) {
		answer = 0;
		fast[i] = scm(images[i].name, how | SCM_PAS_IS_SUPPORTED, SCM_ONE_VALUE, images[i].id, 0, 0, &answer) == 0 && answer;
		answer = 0;
		slow[i] = scm(images[i].name, (how & ~SCM_FAST) | SCM_PAS_IS_SUPPORTED, SCM_ONE_VALUE, images[i].id, 0,
		    0, &answer) == 0 && answer;
	}
	printf("adreno: %u: \"supported\", asked at once / as Linux asks: audio %u/%u, modem %u/%u, video %u/%u, GPU %u/%u\n",
	    step, fast[0], slow[0], fast[1], slow[1], fast[2], slow[2], fast[3], slow[3]);
	printf("adreno: %u: %s\n", step, fast[3] || slow[3] ? "TrustZone lists the GPU's zap shader" :
	    fast[0] || slow[0] || fast[1] || slow[1] || fast[2] || slow[2] ?
	    "TrustZone lists others but not the GPU's: step 12 will show whether that matters" :
	    "TrustZone lists none, not even those the phone starts: this question tells nothing here");
	return true;
}

/* ---- step 12: the zap shader's signature ----------------------------------------------------------------- */

extern dev_t mdevlookup(int devid);
extern int mdevgetkernelrange(dev_t dev, vm_offset_t *base, uint64_t *size);


/*
 * A file of the small image that travels with the kernel -- userland/build.sh puts what is in
 * fw-gpu/ into its directory fw/ -- found in the memory of the RAM disk itself: at this point of
 * the start that image is the root if there is no system image, and not mounted at all if there
 * is one (it is /dev/md1 then; see userland/src/stage0.c).
 */
static bool image_asked_quietly;        /* image_file() says nothing: is the file there at all */

extern const uint8_t *hakios_image_file(const char *dir, const char *name, uint64_t *size, int *disk_out);
static const uint8_t *
image_file(const char *directory, const char *name, uint64_t *size)
{
	int disk = -1;
	const uint8_t *data = hakios_image_file(directory, name, size, &disk);  /* (hakios.image.c) */

	if (data != NULL) {
		if (!image_asked_quietly) {
			printf("adreno: %u: %s/%s: %llu bytes in the image of /dev/md%d\n", step, directory, name, *size, disk);
		}
		return data;
	}
	if (!image_asked_quietly) {
		printf("adreno: %u: no %s/%s in the small image: put the phone's /vendor/firmware/%s into fw-gpu/ and run "
		    "userland/build.sh\n", step, directory, name, name);
	}
	return NULL;
}

/*
 * The first of the three calls with which Linux has a zap shader loaded (mdt_loader.c:
 * qcom_mdt_pas_init, qcom_scm.c: qcom_scm_pas_init_image): TrustZone is given the image's header --
 * the ELF header and the block of hashes and certificates, which is all of the file a660_zap.mdt
 * -- and checks the signature. Nothing of the GPU is involved, so it can be asked now. The other
 * two (where the image will be, and "authenticate and start") need the 3D core powered.
 *
 * The header goes in memory of ours, page-aligned and in one piece. Qualcomm's note at that
 * call says that for these calls the hypervisor itself arranges TrustZone's access to the memory
 * ("creates SHM bridges on behalf of Linux"), and that TrustZone protects the memory while it
 * works: so it is not touched again here, and never freed.
 */
/* The zap shader's header in a page of ours, as TrustZone wants it; where that page is in physical memory. */
static bool
zap_header(uint64_t *phys)
{
	const uint8_t *header;
	vm_offset_t page = 0;
	uint64_t size = 0;
	uint32_t segments, hashes;

	header = image_file("fw", "a660_zap.mdt", &size);
	if (header == NULL) {
		return false;
	}
	/* a 32-bit ELF: the count of segments at 44, the table of them at 52, 32 bytes each, the file size of one at +16 */
	segments = size >= 52 + 2 * 32 ? header[44] | header[45] << 8 : 0;
	if (memcmp(header, "\177ELF\1", 5) != 0 || segments < 2 || size > PAGE_SIZE) {
		printf("adreno: %u: that is not such a header (%02x %02x %02x %02x, %u segments)\n", step, header[0], header[1],
		    header[2], header[3], segments);
		return false;
	}
	memcpy(&hashes, header + 52 + 32 + 16, sizeof(hashes));
	printf("adreno: %u: an ELF header of %u segments, %u bytes with its table, then %llu bytes; by the table, %u of hashes\n",
	    step, segments, 52 + 32 * segments, size - (52 + 32 * segments), hashes);
	if (52 + 32 * segments + (uint64_t)hashes != size) {
		printf("adreno: %u: the file is not the header followed by the hashes alone: not what TrustZone takes\n", step);
		return false;
	}
	if (kmem_alloc(kernel_map, &page, PAGE_SIZE, KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
		printf("adreno: %u: no memory\n", step);
		return false;
	}
	memcpy((void *)page, header, size);
	to_memory(page, PAGE_SIZE);             /* TrustZone reads memory, not this processor's cache */
	*phys = kvtophys(page);
	return true;
}

static bool
step_zap_signature(void)
{
	uint64_t header = 0, answer = ~0ull;
	int32_t result;

	announce("find the zap shader's header, fw/a660_zap.mdt, in the small image that came with the kernel");
	if (!zap_header(&header)) {
		return false;
	}
	announce("hand the header to TrustZone to check its signature (image 13); a call that may be preempted, as Linux's is");
	result = scm("to take the zap shader's signature", SCM_64 | SCM_SIP | SCM_PAS_INIT_IMAGE, SCM_VALUE_AND_BUFFER, PAS_GPU,
	    header, 0, &answer);
	if (result == 0 && answer == 0) {
		printf("adreno: %u: TRUSTZONE ACCEPTS THE ZAP SHADER'S SIGNATURE FROM THIS KERNEL\n", step);
		return true;
	}
	printf("adreno: %u: TrustZone does not take it: the call returns %d, its answer is %#llx\n", step, result, answer);
	return false;
}

/* ---- step 13: memory for the GMU ------------------------------------------------------------------------ */

/*
 * The GMU is a Cortex-M3 with 16K of code memory and 16K of data memory of its own (written
 * through registers, step 10); the rest of its firmware and everything it shares with us it
 * reaches through the SMMU, at addresses the firmware file names: a file of blocks, each "this
 * goes at address A" or, with no data, "I need N bytes at address A" (vendor's
 * adreno_a6xx_gmu.c: a6xx_gmu_parse_fw, a6xx_gmu_load_fw). Besides those, where the vendor's
 * driver puts them: 16K for the firmware's log and a page for the table and queues of the
 * message protocol ("HFI").
 */
#define GMU_ITCM_ADDRESS        0x00000000u
#define GMU_DTCM_ADDRESS        0x10004000u     /* a6xx_gmu_fw_load: the 650 family's */
#define GMU_TCM_SIZE            0x4000u
#define GMU_LOG_ADDRESS         0x60002000u     /* after the two pages the firmware asks for at 0x60000000 */
#define GMU_LOG_SIZE            0x4000u
#define GMU_HFI_ADDRESS         0x60006000u
#define GMU_STREAM              5
#define GMU_MATCH               1               /* entry of the stream table; 0 is kept for the 3D core */

struct gmu_firmware_block {
	uint32_t address, size, type, value;
};
#define GMU_FIRMWARE_NEEDS      1               /* types of blocks without data: memory wanted, value = bytes */
#define GMU_FIRMWARE_NEEDS_KEPT 7

static struct gpu_space gmu_space = { .name = "the GMU", .context = 1 };
static struct gpu_block gmu_blocks[12], gmu_log, gmu_hfi;
static unsigned gmu_block_count;
static const uint8_t *gmu_firmware;
static uint64_t gmu_firmware_size;
static bool gmu_space_is_on, gmu_runs, gmu_talks, core_is_on, rsc_awake, cx_off;
static void gmu_post_mortem(void);

static bool
in_tcm(uint32_t address)
{
	return address - GMU_ITCM_ADDRESS < GMU_TCM_SIZE || address - GMU_DTCM_ADDRESS < GMU_TCM_SIZE;
}

static bool
step_gmu_space(void)
{
	if (!cx_ready()) {
		return false;
	}
	announce("find the GMU's firmware, fw/a660_gmu.bin, in the small image, and make the memory it asks for");
	gmu_firmware = image_file("fw", "a660_gmu.bin", &gmu_firmware_size);
	if (gmu_firmware == NULL) {
		return false;
	}
	for (uint64_t at = 0; at + sizeof(struct gmu_firmware_block) <= gmu_firmware_size;) {
		struct gmu_firmware_block block;

		memcpy(&block, gmu_firmware + at, sizeof(block));
		at += sizeof(block) + block.size;
		if (at > gmu_firmware_size) {
			printf("adreno: %u: the file ends inside a block\n", step);
			return false;
		}
		if (block.size != 0 || (block.type != GMU_FIRMWARE_NEEDS && block.type != GMU_FIRMWARE_NEEDS_KEPT) ||
		    in_tcm(block.address)) {
			continue;
		}
		if (gmu_block_count == sizeof(gmu_blocks) / sizeof(gmu_blocks[0]) || (block.address & 4095) ||
		    block.value > 0x100000 || !block_new(&gmu_space, &gmu_blocks[gmu_block_count++], block.address, block.value,
		    PTE_GMU)) {
			printf("adreno: %u: cannot make %#x bytes at %#x for the firmware\n", step, block.value, block.address);
			return false;
		}
	}
	if (!block_new(&gmu_space, &gmu_log, GMU_LOG_ADDRESS, GMU_LOG_SIZE, PTE_GMU) ||
	    !block_new(&gmu_space, &gmu_hfi, GMU_HFI_ADDRESS, PAGE_SIZE, PTE_GMU)) {
		return false;
	}

	announce("give the SMMU's context 1 these tables and send the GMU's requests (stream 5) through it: the first "
	    "writes to the SMMU, the global ones (cbar, cba2r, s2cr, smr) through the hypervisor");
	if (!smmu_layout()) {
		return false;
	}
	gmu_space_is_on = true;         /* whatever of it has been written by the time something fails is taken back */
	return space_on(&gmu_space, GMU_MATCH, GMU_STREAM);
}

/* ---- step 14: the GMU's firmware ----------------------------------------------------------------------- */

#define GMU_ITCM                GMU_WORD(0x0c00)

static bool
step_gmu_firmware(void)
{
	uint32_t wrong = 0;

	if (!cx_ready() || gmu_firmware == NULL) {
		return false;
	}
	announce("load the GMU's firmware: its first 16K of code and of data through the GMU's registers (0x3d6d000, "
	    "0x3d71000), the rest into the memory just made");
	put(&gmu, "cm3_sysreset", GMU_CM3_SYSRESET, 1);
	for (int pass = 0; pass < 2; pass++) {
		for (uint64_t at = 0; at + sizeof(struct gmu_firmware_block) <= gmu_firmware_size;) {
			struct gmu_firmware_block block;
			const uint8_t *data = gmu_firmware + at + sizeof(block);

			memcpy(&block, gmu_firmware + at, sizeof(block));
			at += sizeof(block) + block.size;
			if (block.size == 0) {
				continue;
			}
			/* the end is worked out in 64 bits: a block whose address and size wrap past 4 GB is not "inside the TCM" and is not written */
			if (in_tcm(block.address) && (uint64_t)block.address + block.size <= 0x100000000ull &&
			    in_tcm(block.address + block.size - 1)) {
				uint32_t registers = block.address < GMU_DTCM_ADDRESS ? GMU_ITCM + block.address - GMU_ITCM_ADDRESS :
				    GMU_DTCM + block.address - GMU_DTCM_ADDRESS;

				for (uint32_t offset = 0; offset + 4 <= block.size; offset += 4) {
					uint32_t word;

					memcpy(&word, data + offset, sizeof(word));
					if (pass == 0) {
						wr(gmu.base + registers + offset, word);
					} else if (rd(gmu.base + registers + offset) != word) {
						wrong++;
					}
				}
				if (pass == 1) {
					printf("adreno: %u: %#x bytes at the GMU's %#x, through its registers\n", step, block.size,
					    block.address);
				}
				continue;
			}
			for (unsigned i = 0; pass == 0 && i <= gmu_block_count; i++) {
				if (i == gmu_block_count) {
					printf("adreno: %u: the firmware has %#x bytes for %#x, where it asked for no memory\n", step,
					    block.size, block.address);
					return false;
				}
				/* (64-bit sum: with 32 bits a block that wraps would pass and the copy would run past the block's memory) */
				if (block.address >= gmu_blocks[i].address &&
				    (uint64_t)block.address + block.size <= gmu_blocks[i].address + gmu_blocks[i].size) {
					memcpy((void *)(gmu_blocks[i].memory + (block.address - gmu_blocks[i].address)), data, block.size);
					to_memory(gmu_blocks[i].memory, gmu_blocks[i].size);
					printf("adreno: %u: %#x bytes at the GMU's %#x, in memory\n", step, block.size, block.address);
					break;
				}
			}
		}
	}
	snprintf(last_write, sizeof(last_write), "step %u wrote the GMU's firmware into its code and data memory", step);
	if (wrong) {
		printf("adreno: %u: %u words of the GMU's own memory do not read back as written\n", step, wrong);
		return false;
	}
	printf("adreno: %u: THE GMU'S FIRMWARE IS LOADED; its versions, read back from the GMU: core %#x, power %#x, HFI %#x\n",
	    step, rd(gmu.base + GMU_DTCM_VERSIONS), rd(gmu.base + GMU_DTCM_VERSIONS + 8), rd(gmu.base + GMU_DTCM_VERSIONS + 16));
	return true;
}

/* ---- step 15: start the GMU ---------------------------------------------------------------------------- */

#define GMU_ICACHE_CONFIG       GMU_WORD(0x4c00)
#define GMU_DCACHE_CONFIG       GMU_WORD(0x4c01)
#define GMU_SYS_BUS_CONFIG      GMU_WORD(0x4c0f)
#define GMU_PWR_COL_INTER_FRAME_CTRL GMU_WORD(0x50c0)
#define GMU_RPMH_CTRL           GMU_WORD(0x50e8)
#define GMU_RPMH_CTRL_ALL       0xf11           /* the RPMh interface, and every vote the firmware may cast */
#define GMU_CX_FAL_INTF         GMU_WORD(0x50f0)
#define GMU_CX_FALNEXT_INTF     GMU_WORD(0x50f1)
#define GMU_PWR_COL_CP_MSG      GMU_WORD(0x5100)        /* at start: where the log is, and its pages - 1 */
#define GMU_PWR_COL_CP_RESP     GMU_WORD(0x5101)        /* ... and how far it was written before */
#define GMU_HFI_SFR_ADDR        GMU_WORD(0x5182)        /* at start: which GPU this is */
#define GMU_HFI_QTBL_INFO       GMU_WORD(0x5184)
#define GMU_HFI_QTBL_ADDR       GMU_WORD(0x5185)
#define GMU_HFI_CTRL_INIT       GMU_WORD(0x5186)
#define GMU_GMU2HOST_INTR_CLR   GMU_WORD(0x5191)
#define GMU_GMU2HOST_INTR_INFO  GMU_WORD(0x5192)        /* bit 0: a message for us; bit 31: the 3D core is ours */
#define GMU_HOST2GMU_INTR_SET   GMU_WORD(0x5194)        /* bit 0: a message for the GMU; bit 30, 31: see step 17 */
#define GMU_RSCC_CONTROL_REQ    GMU_WORD(0x9307)
#define GMU_AO_AHB_FENCE_CTRL   GMU_WORD(0x9310)
#define GMU_AHB_FENCE_RANGE_0   GMU_WORD(0x9311)
#define GMU_CHIP                0x06035000      /* dt qcom,chipid 0x06030500 the way the firmware wants it */
#define GMU_STARTED_MASK        0x1ff           /* of fw_init_result, for firmware newer than core 0x20010004 */
#define GMU_STARTED             0x100
#define GMU_FAILED              0xe00

/* The table at the head of the HFI page and the three queues after it, as the vendor's driver lays them out. */
struct hfi_queue {
	uint32_t status, start, type, words, message_words, unused[5], read, write;
};
struct hfi_table {
	uint32_t version, words, first_queue, queue_words, queues, active_queues;
	struct hfi_queue queue[17];
};
#define HFI_QUEUES              3               /* 0: ours to the GMU; 1: its answers; 2: its debugging messages */
#define HFI_QUEUE_WORDS         1024
#define HFI_QUEUE_AT(n)         (((uint32_t)sizeof(struct hfi_table) + 15) / 16 * 16 + 4096 * (n))

static volatile struct hfi_table *hfi;  /* the uncached view */

/*
 * Everything the vendor's driver writes before it lets the processor go (a6xx_gmu_register_config,
 * a6xx_gmu_power_config), in its order; then out of reset (a6xx_gmu_device_start).
 */
static bool
step_gmu_start(void)
{
	static const uint8_t priority[HFI_QUEUES] = { 10, 10, 40 };
	uint32_t result = 0;

	if (!cx_ready() || !gmu_space_is_on) {
		return false;
	}
	hfi = (volatile struct hfi_table *)block_uncached(&gmu_hfi);
	if (hfi == NULL) {
		printf("adreno: %u: the page for the messages is not in one piece\n", step);
		return false;
	}
	hfi->words = sizeof(struct hfi_table) / 4;
	hfi->first_queue = 6;
	hfi->queue_words = sizeof(struct hfi_queue) / 4;
	hfi->queues = hfi->active_queues = HFI_QUEUES;
	for (unsigned i = 0; i < HFI_QUEUES; i++) {
		hfi->queue[i].start = GMU_HFI_ADDRESS + HFI_QUEUE_AT(i);
		hfi->queue[i].type = i | (uint32_t)priority[i] << 8;
		hfi->queue[i].words = HFI_QUEUE_WORDS;
		hfi->queue[i].status = 1;
	}

	announce("tell the GMU where things are, by its registers: the message table, the log, which GPU this is; its "
	    "caches and its use of RPMh; then let its processor out of reset");
	if (get(&gmu, "cm3_sysreset", GMU_CM3_SYSRESET) != 1) {
		printf("adreno: %u: the GMU's processor is not held in reset: not configuring it while it runs\n", step);
		return false;
	}
	/*
	 * Our own leaving (gpu_block_stop) hands the GMU's RPMh channel to the always-on sequencer, and
	 * until it is taken back nothing the GMU asks of RPMh gets there: the vendor's
	 * a6xx_rscc_wakeup_sequence, before the firmware starts.
	 */
	rscc_show();
	if (rd(rscc.base + RSCC_RSC_STATUS0_DRV0) & RSCC_ASLEEP) {
		put(&gmu, "rscc_control_req", GMU_RSCC_CONTROL_REQ, 2);
		if (!wait_for(&gmu, GMU_RSCC_CONTROL_ACK, 2, 2, 100) || !wait_for(&rscc, RSCC_SEQ_BUSY_DRV0, ~0u, 0, 100)) {
			printf("adreno: %u: the GMU's RPMh channel does not wake\n", step);
		}
		get(&gmu, "rscc_control_ack", GMU_RSCC_CONTROL_ACK);
		put(&gmu, "rscc_control_req", GMU_RSCC_CONTROL_REQ, 0);
		get(&rscc, "rsc_status0_drv0", RSCC_RSC_STATUS0_DRV0);
		get(&rscc, "seq_busy_drv0", RSCC_SEQ_BUSY_DRV0);
	}
	rsc_awake = true;
	put(&gmu, "cx_falnext_intf", GMU_CX_FALNEXT_INTF, 1);
	put(&gmu, "cx_fal_intf", GMU_CX_FAL_INTF, 1);
	put(&gmu, "general_7", GMU_GENERAL_7, 1);
	put(&gmu, "cm3_fw_init_result", GMU_CM3_FW_INIT_RESULT, 0);
	put(&gmu, "cm3_boot_config", GMU_CM3_BOOT_CONFIG, 2);
	put(&gmu, "hfi_qtbl_addr", GMU_HFI_QTBL_ADDR, GMU_HFI_ADDRESS);
	put(&gmu, "hfi_qtbl_info", GMU_HFI_QTBL_INFO, 1);
	put(&gmu, "ahb_fence_range_0", GMU_AHB_FENCE_RANGE_0, 1u << 31 | (0xa << 2) << 18 | 0x8a0);
	put(&gmu, "cm3_cfg", GMU_CM3_CFG, 0x4052);
	put(&gbif, "halt", GBIF_HALT, 0);
	put(&gmu, "pwr_col_cp_resp", GMU_PWR_COL_CP_RESP, 0);
	put(&gmu, "hfi_sfr_addr", GMU_HFI_SFR_ADDR, GMU_CHIP);
	put(&gmu, "pwr_col_cp_msg", GMU_PWR_COL_CP_MSG, GMU_LOG_ADDRESS | (GMU_LOG_SIZE / 4096 - 1));
	put(&gmu, "sys_bus_config", GMU_SYS_BUS_CONFIG, 1);
	put(&gmu, "icache_config", GMU_ICACHE_CONFIG, 1);
	put(&gmu, "dcache_config", GMU_DCACHE_CONFIG, 1);
	put(&gmu, "pwr_col_inter_frame_ctrl", GMU_PWR_COL_INTER_FRAME_CTRL, 0x9c40400);
	set(&gmu, "rpmh_ctrl", GMU_RPMH_CTRL, GMU_RPMH_CTRL_ALL);
	put(&gmu, "gmu2host_intr_clr", GMU_GMU2HOST_INTR_CLR, 0xffffffff);

	gmu_runs = true;
	put(&gmu, "cm3_sysreset", GMU_CM3_SYSRESET, 0);
	for (int i = 0; i < 5000 && (result & GMU_STARTED_MASK) != GMU_STARTED && !(result & GMU_FAILED); i++) {
		sleep_us(100);
		result = rd(gmu.base + GMU_CM3_FW_INIT_RESULT);
	}
	get(&gmu, "cm3_fw_init_result", GMU_CM3_FW_INIT_RESULT);
	get(&gmu, "gmu2host_intr_info", GMU_GMU2HOST_INTR_INFO);
	get(&gmu, "ao_host_interrupt_status", GMU_AO_HOST_INTERRUPT_STATUS);
	get(&gmu, "hfi_ctrl_status", GMU_HFI_CTRL_STATUS);
	if (space_faulted(&gmu_space) || (result & GMU_STARTED_MASK) != GMU_STARTED) {
		printf("adreno: %u: the GMU's firmware does not come up\n", step);
		gmu_post_mortem();
		return false;
	}
	printf("adreno: %u: THE GMU'S FIRMWARE RUNS\n", step);
	return true;
}

/* ---- step 16: the GMU's way to RPMh, and its message queues ------------------------------------------------ */

/*
 * The GMU raises and drops the 3D core's supply by itself, through command slots of its own
 * (step 7) and a sequencer in the always-on part of the SoC, "PDC". On this SoC the always-on
 * processor programs the PDC; left to us are its two enabling registers and the GMU side's
 * little program (vendor's a6xx_load_pdc_ucode with pdc_in_aop, a6xx_load_rsc_ucode: after the
 * firmware has started and before the message queues are).
 */
static struct block pdc = { "pdc", 0x0b290000, 0x10000 };       /* dt: qcom,gmu "kgsl_gmu_pdc_cfg" */
#define PDC_GPU_ENABLE          (4 * 0x1140)
#define PDC_GPU_SEQ_START_ADDR  (4 * 0x1148)
#define RSCC_PDC_SEQ_START_ADDR (4 * 0x008)
#define RSCC_PDC_MATCH_VALUE_LO (4 * 0x009)
#define RSCC_PDC_MATCH_VALUE_HI (4 * 0x00a)
#define RSCC_HIDDEN_TCS_CMD0_ADDR (4 * 0x00d)
#define RSCC_HIDDEN_TCS_CMD0_DATA (4 * 0x00e)
#define RSCC_OVERRIDE_START_ADDR (4 * 0x100)

static bool
step_gmu_queues(void)
{
	static const uint32_t program[5] = { 0xeaaae5a0, 0xe1a1ebab, 0xa2e0a581, 0xecac82e2, 0x0020edad };

	if (!cx_ready() || !gmu_runs) {
		return false;
	}
	announce("enable the GPU's part of the always-on sequencer (pdc, 0xb294500 and 0xb294520: a part of the SoC not "
	    "touched before)");
	get(&pdc, "gpu_enable", PDC_GPU_ENABLE);
	get(&pdc, "gpu_seq_start_addr", PDC_GPU_SEQ_START_ADDR);
	put(&pdc, "gpu_seq_start_addr", PDC_GPU_SEQ_START_ADDR, 0);
	put(&pdc, "gpu_enable", PDC_GPU_ENABLE, 0x80000001);
	get(&pdc, "gpu_enable", PDC_GPU_ENABLE);

	announce("give the GMU's RPMh channel its sleep and wake program (rscc, 0x3de0000), unless it has it");
	if (get(&rscc, "seq_mem_0_drv0", RSCC_SEQ_MEM_0_DRV0) == program[0] &&
	    get(&rscc, "hidden_tcs_cmd2_data", RSCC_HIDDEN_TCS_CMD0_DATA + 4 * 4) == 0x80000021) {
		goto programmed;
	}
	put(&rscc, "rsc_status0_drv0", RSCC_RSC_STATUS0_DRV0, 1u << 24);
	put(&rscc, "pdc_slave_id_drv0", RSCC_PDC_SLAVE_ID_DRV0, 1);
	put(&rscc, "hidden_tcs_cmd0_data", RSCC_HIDDEN_TCS_CMD0_DATA, 0);
	put(&rscc, "hidden_tcs_cmd0_addr", RSCC_HIDDEN_TCS_CMD0_ADDR, 0);
	put(&rscc, "hidden_tcs_cmd1_data", RSCC_HIDDEN_TCS_CMD0_DATA + 4 * 2, 0);
	put(&rscc, "hidden_tcs_cmd1_addr", RSCC_HIDDEN_TCS_CMD0_ADDR + 4 * 2, 0);
	put(&rscc, "hidden_tcs_cmd2_data", RSCC_HIDDEN_TCS_CMD0_DATA + 4 * 4, 0x80000021);    /* a650 and later */
	put(&rscc, "hidden_tcs_cmd2_addr", RSCC_HIDDEN_TCS_CMD0_ADDR + 4 * 4, 0);
	put(&rscc, "override_start_addr", RSCC_OVERRIDE_START_ADDR, 0);
	put(&rscc, "pdc_seq_start_addr", RSCC_PDC_SEQ_START_ADDR, 0x4520);
	put(&rscc, "pdc_match_value_lo", RSCC_PDC_MATCH_VALUE_LO, 0x4510);
	put(&rscc, "pdc_match_value_hi", RSCC_PDC_MATCH_VALUE_HI, 0x4514);
	for (unsigned i = 0; i < 5; i++) {
		put(&rscc, "seq_mem_drv0", RSCC_SEQ_MEM_0_DRV0 + 4 * i, program[i]);
	}
	get(&rscc, "seq_mem_0_drv0", RSCC_SEQ_MEM_0_DRV0);

programmed:
	announce("ask the GMU to start its message queues");
	put(&gmu, "hfi_ctrl_init", GMU_HFI_CTRL_INIT, 1);
	if (!wait_for(&gmu, GMU_HFI_CTRL_STATUS, 1, 1, 500)) {
		get(&gmu, "hfi_ctrl_status", GMU_HFI_CTRL_STATUS);
		get(&gmu, "cm3_fw_init_result", GMU_CM3_FW_INIT_RESULT);
		space_faulted(&gmu_space);
		printf("adreno: %u: the GMU does not start its message queues\n", step);
		return false;
	}
	get(&gmu, "hfi_ctrl_status", GMU_HFI_CTRL_STATUS);
	get(&gmu, "hfi_version_info", GMU_HFI_VERSION_INFO);
	gmu_talks = true;
	printf("adreno: %u: THE GMU'S MESSAGE QUEUES ARE UP\n", step);
	return !space_faulted(&gmu_space);
}

/* ---- step 17: talk to the GMU; the 3D core powered ---------------------------------------------------------- */

/*
 * A message is words: the first says which (bits 7:0), how many words (15:8), a request or an
 * answer (19:16), and a number (31:20) that the answer repeats in its second word; the third word
 * of an answer is the GMU's verdict, 0 for done. Vendor's adreno_a6xx_hfi.c, Linux a6xx_hfi.c.
 */
#define HFI_BW_TABLE            3
#define HFI_PERF_TABLE          4
#define HFI_START               10
#define HFI_CORE_FW_START       14
#define HFI_GX_BW_PERF_VOTE     30
#define HFI_PREPARE_SLUMBER     33
#define HFI_ERROR               100
#define HFI_ANSWER              1               /* in bits 19:16 */
#define HFI_NO_INDEX            0xff

struct hfi_perf_table {
	uint32_t header, gpu_levels, gmu_levels;
	struct {
		uint32_t vote, acd, khz;
	} gpu[16];
	struct {
		uint32_t vote, khz;
	} gmu[4];
};
struct hfi_bw_table {
	uint32_t header, levels, cnoc_commands, ddr_commands, cnoc_wait, ddr_wait;
	uint32_t cnoc_address[6], cnoc_data[2][6], ddr_address[8], ddr_data[16][8];
};

static uint32_t hfi_number;
static bool post_mortem_done;

/* Everything waiting in a queue of the GMU's; true if the answer to the message numbered `number` was among it. */
static bool
hfi_receive(unsigned which, uint32_t number, uint32_t *verdict)
{
	volatile struct hfi_queue *queue = &hfi->queue[which];
	volatile uint32_t *data = (volatile uint32_t *)((vm_offset_t)hfi + HFI_QUEUE_AT(which));
	bool answered = false;

	while (queue->read != queue->write) {
		uint32_t message[8] = { 0 }, at = queue->read % HFI_QUEUE_WORDS, words = data[at] >> 8 & 0xff;

		for (uint32_t i = 0; i < words; i++) {
			if (i < 8) {
				message[i] = data[at];
			}
			at = (at + 1) % HFI_QUEUE_WORDS;
		}
		queue->read = (at + 3) / 4 * 4 % HFI_QUEUE_WORDS;
		if ((message[0] >> 16 & 0xf) == HFI_ANSWER && message[1] >> 20 == number) {
			*verdict = message[2];
			answered = true;
		} else {
			message[7] = 0;
			if ((message[0] & 0xff) == HFI_ERROR) {         /* vendor's adreno_a6xx_receive_err_req */
				printf("adreno: %u: THE GMU REPORTS AN ERROR: %u, %u, \"%s\"\n", step, message[1] >> 16,
				    message[1] & 0xffff, (const char *)&message[2]);
			} else {
				printf("adreno: %u: the GMU says (queue %u, %u words): %#x %#x %#x %#x %#x %#x\n", step, which, words,
				    message[0], message[1], message[2], message[3], message[4], message[5]);
			}
		}
		if (words == 0) {
			break;
		}
	}
	return answered;
}

/* A word of the GMU's own data, by the GMU's address for it; only what lies in memory of ours. */
static uint32_t
gmu_data(uint32_t address)
{
	for (unsigned i = 0; i < gmu_block_count; i++) {
		if (address - (uint32_t)gmu_blocks[i].address < gmu_blocks[i].size - 3) {
			vm_offset_t at = gmu_blocks[i].memory + (address - (uint32_t)gmu_blocks[i].address);

			to_memory(at, 4);               /* what the GMU wrote, not what our cache remembers */
			return *(volatile uint32_t *)at;
		}
	}
	return 0xdeadbeef;
}

/*
 * What can be seen of a GMU that has stopped answering: the tail of its log (16 bytes an event:
 * which, the crystal's counter, two values; the firmware's function at 0x1a98; where it writes
 * next is in pwr_col_cp_resp), its record of what it was asked for and what it has (firmware
 * 1.8's data at 0x108454: +0x28 is what is in flight, +0x40.. what is in force), its RPMh
 * channel, and the 3D core's switch and PLLs, which only the GMU's firmware writes.
 */
#define GMU_STATE_ADDRESS       0x108454

static void
gmu_post_mortem(void)
{
	uint32_t next = rd(gmu.base + GMU_PWR_COL_CP_RESP) & 0xffff, entries = GMU_LOG_SIZE / 16;
	const volatile uint32_t *log = (const volatile uint32_t *)gmu_log.memory;

	to_memory(gmu_log.memory, GMU_LOG_SIZE);
	printf("adreno: %u: the GMU's log (event, time, two values), %u events in, the last 40:\n", step, next);
	for (uint32_t i = next > 40 ? next - 40 : 0; i < next && i + 4 <= entries; i += 4) {
		printf("adreno: %u:   %x %x %x %x | %x %x %x %x | %x %x %x %x | %x %x %x %x\n", step,
		    log[4 * i], log[4 * i + 1], log[4 * i + 2], log[4 * i + 3],
		    log[4 * i + 4], log[4 * i + 5], log[4 * i + 6], log[4 * i + 7],
		    log[4 * i + 8], log[4 * i + 9], log[4 * i + 10], log[4 * i + 11],
		    log[4 * i + 12], log[4 * i + 13], log[4 * i + 14], log[4 * i + 15]);
	}
	for (uint32_t i = 0; i < 24; i += 8) {
		printf("adreno: %u: the GMU's state +%#x: %x %x %x %x %x %x %x %x\n", step, 4 * i,
		    gmu_data(GMU_STATE_ADDRESS + 4 * i), gmu_data(GMU_STATE_ADDRESS + 4 * i + 4),
		    gmu_data(GMU_STATE_ADDRESS + 4 * i + 8), gmu_data(GMU_STATE_ADDRESS + 4 * i + 12),
		    gmu_data(GMU_STATE_ADDRESS + 4 * i + 16), gmu_data(GMU_STATE_ADDRESS + 4 * i + 20),
		    gmu_data(GMU_STATE_ADDRESS + 4 * i + 24), gmu_data(GMU_STATE_ADDRESS + 4 * i + 28));
	}
	rscc_show();
	get(&gpucc, "gx_gdscr", GPUCC_GX_GDSCR);
	get(&gpucc, "gx_sw_reset", GPUCC_GX_SW_RESET);
	get(&gpucc, "gx_domain_misc", GPUCC_GX_DOMAIN_MISC);
	get(&gpucc, "pll0 mode", GPUCC_PLL0_MODE);
	get(&gpucc, "pll0 multiplier", GPUCC_PLL0_MODE + 4);
	get(&gpucc, "pll1 mode", GPUCC_PLL1_MODE);
	get(&gpucc, "pll1 multiplier", GPUCC_PLL1_MODE + 4);
	get(&gmu, "rpmh_power_state", GMU_RPMH_POWER_STATE);
	get(&gmu, "sptprac_pwr_clk_status", GMU_SPTPRAC_PWR_CLK_STATUS);
	get(&gmu, "ao_host_interrupt_status", GMU_AO_HOST_INTERRUPT_STATUS);
	get(&gmu, "ahb_fence_status", GMU_AHB_FENCE_STATUS);
}

/* Send a message whose first word is yet to be made and wait for the GMU's verdict on it. */
static bool
hfi_send(const char *what, uint32_t id, uint32_t *message, uint32_t words)
{
	volatile struct hfi_queue *queue = &hfi->queue[0];
	volatile uint32_t *data = (volatile uint32_t *)((vm_offset_t)hfi + HFI_QUEUE_AT(0));
	uint32_t at = queue->write % HFI_QUEUE_WORDS, number = ++hfi_number & 0xfff, verdict = 0, waiting = 0;
	bool answered = false;

	message[0] = id | words << 8 | number << 20;
	printf("adreno: %u: about to send the GMU %s: message %u, %u words, number %u\n", step, what, id, words, number);
	snprintf(last_write, sizeof(last_write), "step %u sent the GMU message %u (%s)", step, id, what);
	hold(true);
	for (uint32_t i = 0; i < (words + 3) / 4 * 4; i++) {
		data[at] = i < words ? message[i] : 0xfafafafa;
		at = (at + 1) % HFI_QUEUE_WORDS;
	}
	queue->write = at;
	settle();
	wr(gmu.base + GMU_HOST2GMU_INTR_SET, 1);
	for (int i = 0; i < 10000 && !answered; i++) {
		sleep_us(100);
		waiting = rd(gmu.base + GMU_GMU2HOST_INTR_INFO);
		if (waiting & 1) {
			wr(gmu.base + GMU_GMU2HOST_INTR_CLR, 1);
			answered = hfi_receive(1, number, &verdict);
		}
		if (rd(gmu.base + GMU_CM3_FW_INIT_RESULT) & GMU_FAILED) {
			break;
		}
	}
	hfi_receive(2, ~0u, &waiting);
	if (!answered || verdict != 0) {
		printf("adreno: %u: the GMU %s (%#x) to %s; fw_init_result %#x, gmu2host_intr_info %#x\n", step,
		    answered ? "says no" : "does not answer", verdict, what, rd(gmu.base + GMU_CM3_FW_INIT_RESULT),
		    rd(gmu.base + GMU_GMU2HOST_INTR_INFO));
		space_faulted(&gmu_space);
		if (!post_mortem_done) {
			post_mortem_done = true;
			gmu_post_mortem();
		}
		return false;
	}
	printf("adreno: %u: the GMU accepts %s\n", step, what);
	return true;
}

/*
 * A vote for a level of a supply: the level, its place in RPMh's list for the rail, and the place
 * of the level the memories' rail must have with it (vendor's setup_volt_dependency_tbl).
 */
static bool
rail_vote(uint32_t level, const uint16_t *rail, unsigned rail_levels, const uint16_t *mx, unsigned mx_levels, uint32_t *vote)
{
	unsigned at, with = 0;

	for (at = 0; at < rail_levels && rail[at] < level; at++) {
	}
	if (at == rail_levels || mx_levels == 0) {
		return false;
	}
	while (with + 1 < mx_levels && mx[with] < rail[at]) {
		with++;
	}
	*vote = (uint32_t)rail[at] << 16 | with << 8 | at;
	return true;
}

/* dt: kgsl_3d0_reg_memory: the 3D core's registers; a6xx.xml counts in words */
static struct block gpu = { "gpu", 0x03d00000, 0x40000 };
#define GPU_WORD(n)             (4u * (n))
#define RBBM_INT_0_STATUS       GPU_WORD(0x0201)
#define RBBM_STATUS             GPU_WORD(0x0210)
#define RBBM_CLOCK_CNTL         GPU_WORD(0x00ae)
#define CP_RB_BASE              GPU_WORD(0x0800)
#define GMU_CORE_REQUEST        (1u << 30)      /* of host2gmu_intr_set: keep the 3D core up for us; bit 31: no more */
#define GMU_CORE_GRANTED        (1u << 31)      /* of gmu2host_intr_info */

static uint32_t core_khz;               /* the 3D core's speed, as asked of the GMU */

/*
 * What the vendor's driver sends at this point (a6xx_hfi_start; Linux the same with fewer
 * levels): the table of speeds of the 3D core with the supply level each needs -- the phone's
 * three lowest (dt: qcom,gpu-pwrlevels: 315, 450, 550 MHz at "levels" 64, 128, 192) -- and of the
 * GMU itself; the table of bus bandwidth votes, of which Linux gets by with the one for "off"
 * (a6xx_hfi.c: adreno_7c3_build_bw_table); "start"; and the speed wanted now. Then the request
 * to keep the 3D core powered while we use it (a6xx_gmu_oob_set), and its registers can be read.
 */
static bool
step_core_power(void)
{
	static const struct {
		uint32_t khz, level;
	} speeds[] = { { 0, 0 }, { 315000, 64 }, { 450000, 128 }, { 550000, 192 } };
	static struct hfi_perf_table perf;
	static struct hfi_bw_table bw;
	uint32_t core_start[2] = { 0, 0 }, start[1] = { 0 }, vote[4] = { 0, 1, 3, HFI_NO_INDEX }, granted = 0, speed = 0;
	uint16_t gfx[16], cx[16], mx[16];
	unsigned gfx_levels, cx_levels, mx_levels;

	if (!cx_ready() || !gmu_talks) {
		return false;
	}
	if (!rpmh_resource("gfx.lvl", gfx, &gfx_levels) || !rpmh_resource("cx.lvl", cx, &cx_levels) ||
	    !rpmh_resource("mx.lvl", mx, &mx_levels)) {
		printf("adreno: %u: RPMh's list lacks one of the rails\n", step);
		return false;
	}
	perf.gpu_levels = sizeof(speeds) / sizeof(speeds[0]);
	for (unsigned i = 0; i < perf.gpu_levels; i++) {
		perf.gpu[i].khz = speeds[i].khz;
		perf.gpu[i].acd = 0xffffffff;           /* no adaptive clocking */
		if (!rail_vote(speeds[i].level, gfx, gfx_levels, mx, mx_levels, &perf.gpu[i].vote)) {
			printf("adreno: %u: RPMh has no level %u for the 3D core's rail\n", step, speeds[i].level);
			return false;
		}
	}
	perf.gmu_levels = 2;
	perf.gmu[1].khz = 200000;
	if (!rail_vote(0, cx, cx_levels, mx, mx_levels, &perf.gmu[0].vote) ||
	    !rail_vote(48, cx, cx_levels, mx, mx_levels, &perf.gmu[1].vote)) {  /* "minimum SVS", the vendor's choice */
		return false;
	}
	printf("adreno: %u: votes: 3D core %#x %#x %#x %#x, GMU %#x %#x\n", step, perf.gpu[0].vote, perf.gpu[1].vote,
	    perf.gpu[2].vote, perf.gpu[3].vote, perf.gmu[0].vote, perf.gmu[1].vote);

	bw.levels = 1;
	bw.ddr_commands = 3;
	bw.ddr_wait = 7;
	bw.ddr_address[0] = rpmh_resource("SH0", NULL, NULL);
	bw.ddr_address[1] = rpmh_resource("MC0", NULL, NULL);
	bw.ddr_address[2] = rpmh_resource("ACV", NULL, NULL);
	bw.ddr_data[0][0] = bw.ddr_data[0][1] = bw.ddr_data[0][2] = 0x40000000;
	bw.cnoc_commands = 1;
	bw.cnoc_wait = 1;
	bw.cnoc_address[0] = rpmh_resource("CN0", NULL, NULL);
	bw.cnoc_data[0][0] = 0x40000000;
	bw.cnoc_data[1][0] = 0x60000001;
	printf("adreno: %u: RPMh's bus resources: SH0 %#x, MC0 %#x, ACV %#x, CN0 %#x (Linux has 0x50004, 0x50000, 0x50088, "
	    "0x5006c)\n", step, bw.ddr_address[0], bw.ddr_address[1], bw.ddr_address[2], bw.cnoc_address[0]);
	if (bw.ddr_address[0] == 0 || bw.ddr_address[1] == 0 || bw.ddr_address[2] == 0 || bw.cnoc_address[0] == 0) {
		return false;
	}

	if (PE_parse_boot_argn("adreno_speed", &speed, sizeof(speed)) && speed >= 1 && speed < perf.gpu_levels) {
		vote[2] = speed;
	}
	core_khz = speeds[vote[2]].khz;
	printf("adreno: %u: the speed wanted: %u MHz\n", step, core_khz / 1000);
	announce("send the GMU its tables (speeds and supply levels, bus votes), \"start\", and the speed wanted; "
	    "from here on it casts votes in RPMh by itself");
	if (!hfi_send("the table of speeds", HFI_PERF_TABLE, &perf.header, sizeof(perf) / 4) ||
	    !hfi_send("the table of bus votes", HFI_BW_TABLE, &bw.header, sizeof(bw) / 4) ||
	    !hfi_send("\"start the core firmware\"", HFI_CORE_FW_START, core_start, 2) ||
	    !hfi_send("the speed wanted", HFI_GX_BW_PERF_VOTE, vote, 4)) {
		return false;
	}

	announce("ask the GMU to power the 3D core and keep it powered");
	get(&gmu, "sptprac_pwr_clk_status", GMU_SPTPRAC_PWR_CLK_STATUS);
	get(&gpucc, "gx_gdscr", GPUCC_GX_GDSCR);
	put(&gmu, "host2gmu_intr_set", GMU_HOST2GMU_INTR_SET, GMU_CORE_REQUEST);
	for (int i = 0; i < 5000 && !(granted & GMU_CORE_GRANTED); i++) {
		sleep_us(100);
		granted = rd(gmu.base + GMU_GMU2HOST_INTR_INFO);
	}
	core_is_on = true;                      /* asked for, at least: to be given back */
	put(&gmu, "gmu2host_intr_clr", GMU_GMU2HOST_INTR_CLR, GMU_CORE_GRANTED);
	get(&gmu, "sptprac_pwr_clk_status", GMU_SPTPRAC_PWR_CLK_STATUS);
	get(&gpucc, "gx_gdscr", GPUCC_GX_GDSCR);
	get(&gmu, "rpmh_power_state", GMU_RPMH_POWER_STATE);
	if (!(granted & GMU_CORE_GRANTED) || (rd(gmu.base + GMU_SPTPRAC_PWR_CLK_STATUS) & 0xc0) != 0) {
		printf("adreno: %u: the GMU does not power the 3D core (gmu2host_intr_info %#x, fw_init_result %#x)\n", step,
		    granted, rd(gmu.base + GMU_CM3_FW_INIT_RESULT));
		space_faulted(&gmu_space);
		return false;
	}
	if (!hfi_send("\"start\"", HFI_START, start, 1)) {
		return false;
	}
	printf("adreno: %u: measured: the 3D core's clock runs at %u Hz (%u MHz was asked for), the GMU's in it at %u Hz\n", step,
	    measure_quietly(GPUCC_DEBUG_GX_GFX3D), core_khz / 1000, measure_quietly(GPUCC_DEBUG_GX_GMU));

	announce("read registers of the 3D core itself (0x3d00000): the first time it has power");
	get(&gpu, "rbbm_status", RBBM_STATUS);
	get(&gpu, "rbbm_int_0_status", RBBM_INT_0_STATUS);
	get(&gpu, "rbbm_clock_cntl", RBBM_CLOCK_CNTL);
	get(&gpu, "cp_rb_base", CP_RB_BASE);
	printf("adreno: %u: THE 3D CORE HAS POWER AND ANSWERS\n", step);
	return !space_faulted(&gmu_space);
}

/* ---- step 18: the 3D core's memory and its microcode -------------------------------------------------------- */

/*
 * The 3D core takes its orders as words in a ring of memory, which a small processor inside it
 * ("SQE", with microcode of its own: a660_sqe.fw) reads up to where a register says we have
 * written. Like the GMU it reaches memory through the SMMU: stream 0, to which this gives
 * context 0, with tables of ours that hold the ring, the microcode and later what is drawn into.
 * What is written to the core's registers before its processor is started, and in what order,
 * is Linux's a6xx_gpu.c hw_init for this GPU, less what only matters once it draws (clock gating,
 * the protection of registers against user programs' commands, counters).
 */
#define CORE_STREAM             0
#define CORE_MATCH              0
#define PTE_CORE                (PTE_GMU | PTE_UNPRIVILEGED)
#define PTE_READ_ONLY           (1ull << 7)     /* Linux gives the core its microcode so (MSM_BO_GPU_READONLY) */
#define CORE_RING_ADDRESS       0x01000000u
#define CORE_RING_SIZE          0x8000u         /* Linux's; 8192 words */
#define CORE_SQE_ADDRESS        0x01100000u
#define CORE_SCRATCH_ADDRESS    0x01200000u
#define CORE_TARGET_ADDRESS     0x10000000u
#define CORE_NOWHERE            0x7f000000u     /* never given anything */

#define GBIF_QSB_SIDE0          (4 * 0x03)      /* of the bus interface (step 6) */
#define RBBM_GBIF_CLIENT_QOS_CNTL GPU_WORD(0x0011)
#define RBBM_GBIF_HALT          GPU_WORD(0x0016)
#define RBBM_GBIF_HALT_ACK      GPU_WORD(0x0017)
#define RBBM_INTERFACE_HANG_INT_CNTL GPU_WORD(0x001f)
#define RBBM_PERFCTR_CNTL       GPU_WORD(0x0500)
#define RBBM_PERFCTR_GPU_BUSY_MASKED GPU_WORD(0x050b)
#define CP_RB_CNTL              GPU_WORD(0x0802)
#define CP_RB_RPTR              GPU_WORD(0x0806)
#define CP_RB_WPTR              GPU_WORD(0x0807)
#define CP_SQE_CNTL             GPU_WORD(0x0808)
#define CP_HW_FAULT             GPU_WORD(0x0821)
#define CP_INTERRUPT_STATUS     GPU_WORD(0x0823)
#define CP_PROTECT_STATUS       GPU_WORD(0x0824)
#define CP_SQE_INSTR_BASE       GPU_WORD(0x0830)
#define CP_CHICKEN_DBG          GPU_WORD(0x0841)
#define CP_ADDR_MODE_CNTL       GPU_WORD(0x0842)
#define CP_APRIV_CNTL           GPU_WORD(0x0844)
#define CP_ROQ_THRESHOLDS_1     GPU_WORD(0x08c1)
#define CP_ROQ_THRESHOLDS_2     GPU_WORD(0x08c2)
#define CP_MEM_POOL_SIZE        GPU_WORD(0x08c3)
#define CP_AHB_CNTL             GPU_WORD(0x098d)
#define CP_LPAC_PROG_FIFO_SIZE  GPU_WORD(0x0b34)
#define UCHE_WRITE_RANGE_MAX    GPU_WORD(0x0e05)
#define UCHE_WRITE_THRU_BASE    GPU_WORD(0x0e07)
#define UCHE_TRAP_BASE          GPU_WORD(0x0e09)
#define UCHE_CACHE_WAYS         GPU_WORD(0x0e17)
#define UCHE_FILTER_CNTL        GPU_WORD(0x0e18)
#define UCHE_CLIENT_PF          GPU_WORD(0x0e19)
#define RB_DBG_ECO_CNTL         GPU_WORD(0x8e04)
#define PC_DBG_ECO_CNTL         GPU_WORD(0x9e00)
#define RBBM_SECVID_TSB_TRUSTED_BASE GPU_WORD(0xf800)
#define RBBM_SECVID_TSB_TRUSTED_SIZE GPU_WORD(0xf802)
#define RBBM_SECVID_TSB_CNTL    GPU_WORD(0xf803)
#define RBBM_SECVID_TSB_ADDR_MODE_CNTL GPU_WORD(0xf810)
#define CP_RB_CNTL_VALUE        (12u | 2u << 8 | 1u << 27)      /* 2^12 pairs of words; do not copy the read position to memory */

/* commands (Mesa's adreno_pm4.xml); a packet is a header word and so many more */
#define CP_NOP                  0x10
#define CP_WAIT_FOR_IDLE        0x26
#define CP_BLIT                 0x2c
#define CP_MEM_WRITE            0x3d
#define CP_EVENT_WRITE          0x46
#define CP_ME_INIT              0x48
#define CP_SET_MARKER           0x65
#define CP_SET_SECURE_MODE      0x66

/*
 * Linux (qcom_adreno_smmu_write_sctlr): after a fault the core's other requests are served, or it
 * hangs. And the core has a second stream, 1 (dt: gfx3d_lpac; Linux's sc7280.dtsi gives the GPU
 * both): once started, the microcode starts a second command processor ("LPAC"), which fetches
 * its own part of the microcode as that stream at once -- seen on the phone as a request for
 * 0x7e60 into the microcode, refused by an empty context given to stream 1 (adreno_stream1=2).
 * With nothing at all set up for stream 1 the phone resets without a word the moment the
 * command processor is started (adreno_stream1=0); a start with the microcode nowhere
 * (adreno_blind=1) does not get that far.
 */
#define SMMU_SCTLR_SERVE_AFTER_FAULT (1u << 8)
static struct gpu_space core_space = { .name = "the 3D core", .context = 0, .control = SMMU_SCTLR_SERVE_AFTER_FAULT };
/* adreno_stream1=2: the second stream gets a context of its own with nothing in it, to see what it asks for */
static struct gpu_space second_space = {
	.name = "the 3D core's second stream", .context = 2, .control = SMMU_SCTLR_SERVE_AFTER_FAULT,
};
#define SECOND_MATCH            2
static bool second_space_is_on, second_stream_is_on;
static struct gpu_block core_ring, core_sqe, core_scratch, core_target;
static bool core_space_is_on, core_runs, zap_is_loaded;
#define RING_WORDS              (CORE_RING_SIZE / 4)
static uint32_t ring_at;                /* where the next word goes: the ring goes round */
static uint32_t ring_sent;              /* up to where the core has been told to read */

static uint32_t
odd_parity(uint32_t v)
{
	return 0x9669 >> (0xf & (v ^ v >> 4 ^ v >> 8 ^ v >> 12 ^ v >> 16 ^ v >> 20 ^ v >> 24 ^ v >> 28)) & 1;
}

static void
ring(uint32_t word)
{
	((uint32_t *)core_ring.memory)[ring_at] = word;
	ring_at = (ring_at + 1) % RING_WORDS;
}

/* The header of a command with so many words after it. */
static void
ring_command(uint32_t command, uint32_t words)
{
	ring(7u << 28 | words | odd_parity(words) << 15 | command << 16 | odd_parity(command) << 23);
}

/* A register of the 3D core (by its word number) written by command, in the order of the other commands. */
static void
ring_register(uint32_t number, uint32_t value)
{
	ring(4u << 28 | 1 | odd_parity(1) << 7 | number << 8 | odd_parity(number) << 27);
	ring(value);
}

/* What has been written to the ring since the last time: out to memory, and the core told how far to read. */
static void
ring_send(void)
{
	if (ring_at >= ring_sent) {
		to_memory(core_ring.memory + 4 * ring_sent, 4 * (ring_at - ring_sent));
	} else {
		to_memory(core_ring.memory + 4 * ring_sent, 4 * (RING_WORDS - ring_sent));
		to_memory(core_ring.memory, 4 * ring_at);
	}
	ring_sent = ring_at;
	wr(gpu.base + CP_RB_WPTR, ring_at);
}

/* Let the 3D core have what is in the ring, and wait until it has taken all of it and rests. */
static bool
ring_run(const char *what)
{
	uint32_t taken = ~0u, status = ~0u;

	printf("adreno: %u: about to have the 3D core %s: the ring up to word %u\n", step, what, ring_at);
	snprintf(last_write, sizeof(last_write), "step %u had the 3D core %s", step, what);
	hold(true);
	ring_send();
	for (int i = 0; i < 20000 && (taken != ring_at || (status & ~1u)); i++) {
		sleep_us(100);
		taken = rd(gpu.base + CP_RB_RPTR);
		status = rd(gpu.base + RBBM_STATUS);
	}
	if (taken == ring_at && !(status & ~1u) && rd(gpu.base + CP_HW_FAULT) == 0 && !space_faulted(&core_space)) {
		printf("adreno: %u: the 3D core has done it (ring read up to %u, status %#x)\n", step, taken, status);
		return true;
	}
	printf("adreno: %u: the 3D core does not get through: ring read up to %u of %u, status %#x, interrupts %#x, "
	    "command processor: fault %#x, interrupts %#x, protection %#x\n", step, taken, ring_at, status,
	    rd(gpu.base + RBBM_INT_0_STATUS), rd(gpu.base + CP_HW_FAULT), rd(gpu.base + CP_INTERRUPT_STATUS),
	    rd(gpu.base + CP_PROTECT_STATUS));
	space_faulted(&core_space);
	return false;
}

static void
put64(struct block *b, const char *name, uint32_t offset, uint64_t value)
{
	put(b, name, offset, (uint32_t)value);
	put(b, name, offset + 4, (uint32_t)(value >> 32));
}

static bool
step_core_space(void)
{
	const uint8_t *microcode;
	uint64_t size = 0;
	uint32_t stream1 = 1;

	if (!cx_ready() || !core_is_on) {
		return false;
	}
	PE_parse_boot_argn("adreno_stream1", &stream1, sizeof(stream1));
	announce("make the 3D core's memory: its ring, its microcode (fw/a660_sqe.fw), a page to try writing to");
	microcode = image_file("fw", "a660_sqe.fw", &size);
	if (microcode == NULL || size < 8 || size > 0x40000 ||
	    !block_new(&core_space, &core_ring, CORE_RING_ADDRESS, CORE_RING_SIZE, PTE_CORE) ||
	    !block_new(&core_space, &core_sqe, CORE_SQE_ADDRESS, (uint32_t)size - 4, PTE_CORE | PTE_READ_ONLY) ||
	    !block_new(&core_space, &core_scratch, CORE_SCRATCH_ADDRESS, 4096, PTE_CORE)) {
		return false;
	}
	memcpy((void *)core_sqe.memory, microcode + 4, size - 4);       /* the file's first word is not microcode */
	to_memory(core_sqe.memory, core_sqe.size);

	announce("give the SMMU's context 0 these tables and send the 3D core's requests (stream 0) through it");
	core_space_is_on = true;
	if (!space_on(&core_space, CORE_MATCH, CORE_STREAM)) {
		return false;
	}
	if (stream1 == 2) {
		if ((second_space.root = space_new_table(&second_space)) == NULL) {
			return false;
		}
		second_space_is_on = true;
		if (!space_on(&second_space, SECOND_MATCH, 1)) {
			return false;
		}
	} else if (stream1 == 1) {
		second_stream_is_on = true;
		if (!space_stream(&core_space, SECOND_MATCH, 1)) {
			return false;
		}
	}
	get(&gpu, "rbbm_status", RBBM_STATUS);
	return !space_faulted(&core_space);
}

/* ---- step 19: the zap shader, loaded -------------------------------------------------------------------- */

/*
 * The rest of what Linux does with the zap shader (mdt_loader.c: qcom_mdt_pas_init,
 * qcom_mdt_load; adreno_gpu.c: zap_shader_load_mdt): after the header (step 12), TrustZone is
 * told where the image will be -- the two pages the device tree reserves for it
 * (reserved-memory gpu_micro_code@8b71a000, the zap-shader node's memory-region) --, the image's
 * one segment (the file a660_zap.b02, relocatable: at the start of that memory) is put there,
 * and TrustZone is asked to authenticate it and run it. The vendor's driver does this before it
 * starts the 3D core's command processor (a6xx_rb_start: a6xx_microcode_load), Linux after;
 * this phone's own order is kept. Once that is done the memory is TrustZone's, and nothing
 * here can see whether it is so; to write there again would be the end of the run. Our kernels
 * come and go without the phone restarting, so a kernel leaves no zap shader behind: when it
 * gives the GPU back it has TrustZone take the shader away again (gpu_block_stop(); the
 * vendor's driver does the same when it is unloaded: kgsl_zap_shader_unload), and the next one
 * loads it as if the phone had just started. A kernel that did not end in order cannot have
 * done that. So the same request is made here first: TrustZone answers it with success whether
 * it had a shader or not, and hands the memory back cleared (it then reads as zeroes). Should
 * it ever refuse, and then refuse the header or the place too, that is taken to mean that it
 * has a zap shader from before and keeps it: it is used as it is, and nothing is written.
 * (Step 21 is what tells whether the 3D core gets out of secure mode with it.) There was a
 * boot-arg adreno_zap=0 for the second and later runs of a started phone; nothing reads it now.
 */
#define ZAP_MEMORY              0x8b71a000ull
#define ZAP_MEMORY_SIZE         0x2000u
#define SCM_PAS_MEM_SETUP       SCM_CALL(2, 2)
#define SCM_THREE_VALUES        3

/* TrustZone is to give the zap shader up, and its memory with it. */
static bool
zap_unload(void)
{
	uint64_t answer = ~0ull;

	return scm("to give up the zap shader", SCM_64 | SCM_SIP | SCM_PAS_SHUTDOWN, SCM_ONE_VALUE, PAS_GPU, 0, 0, &answer) == 0 &&
	       answer == 0;
}

static bool
step_zap_load(void)
{
	const uint8_t *segment;
	volatile uint8_t *memory;
	uint64_t size = 0, header = 0, answer = ~0ull;

	if (!cx_ready() || !core_is_on) {
		return false;
	}
	announce("ask TrustZone to give up a zap shader that a kernel before this one may have left");
	printf("adreno: %u: %s\n", step, zap_unload() ? "TrustZone has given up what it had (it says so with none, too)" :
	    "TRUSTZONE DOES NOT GIVE IT UP: the next answers tell whether it keeps one");
	segment = image_file("fw", "a660_zap.b02", &size);
	if (segment == NULL || size == 0 || size > 0x1000) {
		return false;
	}
	announce("hand the zap shader's header to TrustZone, tell it where the image goes, put the image there, and ask "
	    "TrustZone to authenticate and run it");
	if (!zap_header(&header)) {
		return false;
	}
	if (scm("to take the zap shader's signature", SCM_64 | SCM_SIP | SCM_PAS_INIT_IMAGE, SCM_VALUE_AND_BUFFER, PAS_GPU,
	    header, 0, &answer) != 0 || answer != 0) {
		printf("adreno: %u: TrustZone does not take the signature (%#llx): TAKEN TO MEAN THAT IT KEEPS A ZAP SHADER FROM "
		    "BEFORE, which is used as it is\n", step, answer);
		zap_is_loaded = true;
		return true;
	}
	if (scm("where the image will be", SCM_64 | SCM_SIP | SCM_PAS_MEM_SETUP, SCM_THREE_VALUES, PAS_GPU, ZAP_MEMORY, 0x1000,
	    &answer) != 0 || answer != 0) {
		printf("adreno: %u: TrustZone does not take the place (%#llx): TAKEN TO MEAN THAT IT KEEPS A ZAP SHADER FROM "
		    "BEFORE, which is used as it is\n", step, answer);
		zap_is_loaded = true;
		return true;
	}
	/* (the memory is looked at only now: TrustZone has just said that it is not its own) */
	memory = (volatile uint8_t *)ml_io_map_wcomb(ZAP_MEMORY, ZAP_MEMORY_SIZE);
	printf("adreno: %u: the reserved memory begins %02x %02x %02x %02x, the zap shader %02x %02x %02x %02x\n", step,
	    memory[0], memory[1], memory[2], memory[3], segment[0], segment[1], segment[2], segment[3]);
	printf("adreno: %u: about to write %llu bytes at %#llx\n", step, size, ZAP_MEMORY);
	snprintf(last_write, sizeof(last_write), "step %u wrote the zap shader into memory at %#llx", step, ZAP_MEMORY);
	hold(true);
	for (uint64_t i = 0; i < 0x1000; i++) {
		memory[i] = i < size ? segment[i] : 0;
	}
	settle();
	if (scm("to authenticate the zap shader and run it", SCM_64 | SCM_SIP | SCM_PAS_AUTH_AND_RESET, SCM_ONE_VALUE, PAS_GPU, 0,
	    0, &answer) != 0 || answer != 0) {
		printf("adreno: %u: TrustZone does not authenticate the zap shader (%#llx)\n", step, answer);
		return false;
	}
	printf("adreno: %u: TRUSTZONE HAS AUTHENTICATED AND STARTED THE ZAP SHADER\n", step);
	zap_is_loaded = true;
	return true;
}

/* ---- step 20: the 3D core's registers, its command processor started, its first command ------------------- */

static bool
step_core_start(void)
{
	static const uint32_t address_modes[] = { 0x0842, 0x0c01, 0x8601, 0x8e05, 0x9e01, 0xbe05, 0xa601, 0x9601, 0x0e00, 0xae01,
		                                  0xb601, 0xf810 };
	uint32_t blind = 0;

	if (!cx_ready() || !core_is_on || !core_space_is_on) {
		return false;
	}
	announce("write the 3D core's registers as Linux does before it starts the command processor: the first writes "
	    "to the core itself");
	put(&gbif, "halt", GBIF_HALT, 0);
	put(&gpu, "rbbm_gbif_halt", RBBM_GBIF_HALT, 0);
	put(&gpu, "rbbm_secvid_tsb_cntl", RBBM_SECVID_TSB_CNTL, 0);
	put64(&gpu, "rbbm_secvid_tsb_trusted_base", RBBM_SECVID_TSB_TRUSTED_BASE, 0);
	put(&gpu, "rbbm_secvid_tsb_trusted_size", RBBM_SECVID_TSB_TRUSTED_SIZE, 0);
	for (unsigned i = 0; i < sizeof(address_modes) / sizeof(address_modes[0]); i++) {
		put(&gpu, "address mode: 64 bits", GPU_WORD(address_modes[i]), 1);
	}
	for (unsigned i = 0; i < 4; i++) {
		put(&gbif, "qsb_side", GBIF_QSB_SIDE0 + 4 * i, 0x00071620);
	}
	put(&gpu, "rbbm_gbif_client_qos_cntl", RBBM_GBIF_CLIENT_QOS_CNTL, 3);
	put(&gpu, "rbbm_perfctr_gpu_busy_masked", RBBM_PERFCTR_GPU_BUSY_MASKED, 0xffffffff);
	put64(&gpu, "uche_write_range_max", UCHE_WRITE_RANGE_MAX, 0x0001ffffffffffc0ull);
	put64(&gpu, "uche_trap_base", UCHE_TRAP_BASE, 0x0001fffffffff000ull);
	put64(&gpu, "uche_write_thru_base", UCHE_WRITE_THRU_BASE, 0x0001fffffffff000ull);
	put(&gpu, "uche_filter_cntl", UCHE_FILTER_CNTL, 0x804);
	put(&gpu, "uche_cache_ways", UCHE_CACHE_WAYS, 0x4);
	put(&gpu, "cp_roq_thresholds_2", CP_ROQ_THRESHOLDS_2, 0x02000140);
	put(&gpu, "cp_roq_thresholds_1", CP_ROQ_THRESHOLDS_1, 0x8040362c);
	put(&gpu, "cp_lpac_prog_fifo_size", CP_LPAC_PROG_FIFO_SIZE, 0x20);
	put(&gpu, "cp_mem_pool_size", CP_MEM_POOL_SIZE, 128);
	put(&gpu, "pc_dbg_eco_cntl", PC_DBG_ECO_CNTL, 0x00200200);
	put(&gpu, "cp_ahb_cntl", CP_AHB_CNTL, 1);
	/*
	 * How textures in the GPU's own tiled and compressed layouts are laid out in memory (Linux's
	 * a6xx_calc_ubwc_config, a6xx_set_ubwc_config for this GPU: highest bank bit 14, and the
	 * rest as below); Mesa is told the same (hakios_gpu_parameter()).
	 */
	put(&gpu, "rb_nc_mode_cntl", GPU_WORD(0x8e08), 1u << 11 | 1u << 4 | 1u << 1);
	put(&gpu, "tpl1_nc_mode_cntl", GPU_WORD(0xb604), 1u << 1);
	put(&gpu, "sp_nc_mode_cntl", GPU_WORD(0xae02), 2u << 4 | 1u << 1);
	put(&gpu, "uche_mode_cntl", GPU_WORD(0x0e01), 1u << 21);
	put(&gpu, "rbbm_nc_mode_cntl", GPU_WORD(0x0534), 1);
	put(&gpu, "rbbm_perfctr_cntl", RBBM_PERFCTR_CNTL, 1);
	put(&gpu, "rbbm_interface_hang_int_cntl", RBBM_INTERFACE_HANG_INT_CNTL, 1u << 30 | 0x1fffff);
	put(&gpu, "uche_client_pf", UCHE_CLIENT_PF, 1u << 7 | 1);
	put(&gpu, "cp_chicken_dbg", CP_CHICKEN_DBG, 1);
	put(&gpu, "rbbm_gbif_client_qos_cntl", RBBM_GBIF_CLIENT_QOS_CNTL, 0);
	put(&gpu, "cp_apriv_cntl", CP_APRIV_CNTL, 1u << 6 | 1u << 5 | 1u << 3 | 1u << 2 | 1u << 1);
	put(&gpu, "rb_dbg_eco_cntl", RB_DBG_ECO_CNTL, 0x04100000);     /* Mesa's value for this GPU */
	/*
	 * adreno_blind=1: the command processor is started with its microcode at an address where
	 * nothing is. All it can do then is ask the SMMU for it, and the SMMU's record of the refusal
	 * shows that its requests come through context 0 as meant, and what they look like.
	 */
	PE_parse_boot_argn("adreno_blind", &blind, sizeof(blind));
	put64(&gpu, "cp_sqe_instr_base", CP_SQE_INSTR_BASE, blind ? CORE_NOWHERE : CORE_SQE_ADDRESS);
	put64(&gpu, "cp_rb_base", CP_RB_BASE, CORE_RING_ADDRESS);
	put(&gpu, "cp_rb_cntl", CP_RB_CNTL, CP_RB_CNTL_VALUE);
	get(&gpu, "cp_sqe_instr_base", CP_SQE_INSTR_BASE);
	get(&gpu, "cp_rb_base", CP_RB_BASE);
	get(&gpu, "cp_rb_cntl", CP_RB_CNTL);
	get(&gpu, "cp_apriv_cntl", CP_APRIV_CNTL);
	get(&gpu, "rbbm_status", RBBM_STATUS);

	announce(blind ? "start the 3D core's command processor with its microcode nowhere" :
	    "start the 3D core's command processor");
	core_runs = true;
	put(&gpu, "cp_sqe_cntl", CP_SQE_CNTL, 1);
	sleep_ms(20);
	printf("adreno: %u: alive after it; status %#x, interrupts %#x, command processor: fault %#x, interrupts %#x, "
	    "protection %#x, ring read up to %u\n", step, rd(gpu.base + RBBM_STATUS), rd(gpu.base + RBBM_INT_0_STATUS),
	    rd(gpu.base + CP_HW_FAULT), rd(gpu.base + CP_INTERRUPT_STATUS), rd(gpu.base + CP_PROTECT_STATUS),
	    rd(gpu.base + CP_RB_RPTR));
	get(&smmu, "sgfsr", SMMU_SGFSR);
	get(&smmu, "sgfsynr0", SMMU_SGFSR + 8);
	get(&smmu, "sgfsynr1", SMMU_SGFSR + 12);
	if (blind) {
		return space_faulted(&core_space);
	}
	if (second_space_is_on) {
		sleep_ms(200);
		return space_faulted(&second_space) | !space_faulted(&core_space);
	}
	if (space_faulted(&core_space)) {
		return false;
	}

	announce("give the 3D core its first command, \"initialize\"");
	ring_command(CP_ME_INIT, 8);            /* a6xx_cp_init */
	ring(0x0000002f);
	ring(0x00000003);                       /* several hardware contexts */
	ring(0x20000000);                       /* error detection */
	ring(0);
	ring(0);
	ring(0);
	ring(0);
	ring(0);
	if (!ring_run("initialize its command processor")) {
		return false;
	}
	printf("adreno: %u: THE 3D CORE TAKES COMMANDS\n", step);
	return true;
}

/* ---- step 21: out of secure mode; a word written on command ------------------------------------------------ */

static bool
step_core_commands(void)
{
	volatile uint32_t *scratch = (volatile uint32_t *)core_scratch.memory;

	if (!cx_ready() || !core_runs) {
		return false;
	}
	announce("command the 3D core out of secure mode (it asks the zap shader), then to write a word into a page of ours");
	ring_command(CP_SET_SECURE_MODE, 1);
	ring(0);
	if (!ring_run("leave secure mode")) {
		return false;
	}
	ring_command(CP_MEM_WRITE, 3);
	ring(CORE_SCRATCH_ADDRESS);
	ring(0);
	ring(0x600dc0de);
	if (!ring_run("write a word to memory")) {
		return false;
	}
	to_memory(core_scratch.memory, 64);
	printf("adreno: %u: the page reads %#x: %s\n", step, scratch[0], scratch[0] == 0x600dc0de ?
	    "THE 3D CORE WRITES OUR MEMORY ON COMMAND" : "not what it was told to write");
	return scratch[0] == 0x600dc0de;
}

/* ---- step 22: a frame filled by the GPU, on the panel ------------------------------------------------------ */

/*
 * The simplest thing the 3D core draws: its 2D engine filling a rectangle with one colour (Mesa's
 * fd6_blitter.cc: fd6_clear_surface; the registers under their older names, as in Linux's
 * a6xx.xml), three times for three bands. The picture is 32-bit pixels in rows of a multiple of
 * 64 bytes, in memory of ours; the framebuffer driver copies it to the panel.
 */
#define RB_CCU_CNTL             0x8e07          /* register numbers: these are written by command */
#define GRAS_2D_BLIT_CNTL       0x8400
#define GRAS_2D_DST_TL          0x8405
#define GRAS_2D_DST_BR          0x8406
#define RB_2D_BLIT_CNTL         0x8c00
#define RB_2D_PIXEL_CNTL        0x8c01
#define RB_2D_DST_INFO          0x8c17
#define RB_2D_DST               0x8c18
#define RB_2D_DST_PITCH         0x8c1a
#define RB_2D_SRC_SOLID_C0      0x8c2c
#define SP_2D_DST_FORMAT        0xacc0
#define FORMAT_8888             0x30
#define BLIT_SOLID_8888         (1u << 7 | FORMAT_8888 << 8 | 0xfu << 20 | 0x10u << 24) /* one colour; all channels; 8-bit */
#define DST_BGRA_LINEAR         (FORMAT_8888 | 1u << 10)        /* rows of pixels, blue first in memory */
#define EVENT_FLUSH_COLOR       0x1d
#define EVENT_CACHE_FLUSH       0x04
#define TARGET_WIDTH            1080
#define TARGET_HEIGHT           2400
#define TARGET_ROW              4352            /* 1088 pixels: the next multiple of 64 bytes */

extern void MiniIOMobileFramebufferShow(const uint8_t *pixels, uint32_t width, uint32_t height, uint32_t row_bytes);

static void
ring_fill(uint32_t top, uint32_t bottom, uint32_t red, uint32_t green, uint32_t blue)
{
	ring_register(GRAS_2D_DST_TL, top << 16);
	ring_register(GRAS_2D_DST_BR, (TARGET_WIDTH - 1) | (bottom - 1) << 16);
	ring_register(RB_2D_SRC_SOLID_C0, red);         /* a register for each part of the colour, 0 to 255 */
	ring_register(RB_2D_SRC_SOLID_C0 + 1, green);
	ring_register(RB_2D_SRC_SOLID_C0 + 2, blue);
	ring_register(RB_2D_SRC_SOLID_C0 + 3, 255);
	ring_register(RB_2D_BLIT_CNTL, BLIT_SOLID_8888);
	ring_register(GRAS_2D_BLIT_CNTL, BLIT_SOLID_8888);
	ring_register(SP_2D_DST_FORMAT, 1 | FORMAT_8888 << 3 | 0xfu << 12);
	ring_register(RB_2D_PIXEL_CNTL, 0);
	ring_register(RB_2D_DST_INFO, DST_BGRA_LINEAR);
	ring_register(RB_2D_DST, CORE_TARGET_ADDRESS);
	ring_register(RB_2D_DST + 1, 0);
	ring_register(RB_2D_DST_PITCH, TARGET_ROW >> 6);
	ring_command(CP_WAIT_FOR_IDLE, 0);
	ring_command(CP_BLIT, 1);
	ring(3);                                /* "scale": the 2D engine's one operation */
}

static bool
step_frame(void)
{
	const volatile uint8_t *pixel;

	if (!cx_ready() || !core_runs) {
		return false;
	}
	announce("make a picture's worth of memory for the 3D core (10 MB) and have it fill three bands of colour");
	if (!block_new(&core_space, &core_target, CORE_TARGET_ADDRESS, TARGET_ROW * TARGET_HEIGHT, PTE_CORE)) {
		return false;
	}
	/* tables that the SMMU has in use have grown: it has not seen these addresses, so nothing stale to forget */
	for (uint32_t i = 0; i < core_space.table_count; i++) {
		to_memory((vm_offset_t)core_space.tables[i].table, 4096);
	}
	ring_command(CP_SET_MARKER, 1);
	ring(12);                               /* "2D blits follow" */
	ring_register(RB_CCU_CNTL, 0x10000004); /* Mesa's for this GPU when it draws straight into memory */
	ring_fill(0, 800, 255, 128, 0);         /* orange */
	ring_fill(800, 1600, 255, 255, 255);
	ring_fill(1600, TARGET_HEIGHT, 0, 128, 255);
	/*
	 * What it has drawn out of its caches into memory. Each of the two events is followed by an
	 * address and a word that the core writes there when it is done (Linux's a6xx_submit; Mesa's
	 * tu6_emit_event_write: the events named ..._TS): the core takes those three words whether
	 * they are there or not.
	 */
	ring_command(CP_EVENT_WRITE, 4);
	ring(EVENT_FLUSH_COLOR);
	ring(CORE_SCRATCH_ADDRESS + 32);
	ring(0);
	ring(0x0c0c0c0c);
	ring_command(CP_EVENT_WRITE, 4);
	ring(EVENT_CACHE_FLUSH);
	ring(CORE_SCRATCH_ADDRESS + 16);
	ring(0);
	ring(0x0d0e0d0e);
	ring_command(CP_WAIT_FOR_IDLE, 0);
	if (!ring_run("fill a picture")) {
		return false;
	}
	to_memory(core_scratch.memory, 64);
	printf("adreno: %u: the words it writes when its caches are in memory: %#x, %#x (told: 0xc0c0c0c, 0xd0e0d0e)\n", step,
	    ((volatile uint32_t *)core_scratch.memory)[8], ((volatile uint32_t *)core_scratch.memory)[4]);
	to_memory(core_target.memory, core_target.size);
	pixel = (const volatile uint8_t *)core_target.memory;
	printf("adreno: %u: the picture's first pixel is %02x %02x %02x %02x (blue green red alpha; told: 00 80 ff ff), one in "
	    "the middle %02x %02x %02x %02x, one in the last row %02x %02x %02x %02x\n", step, pixel[0], pixel[1], pixel[2],
	    pixel[3], pixel[1200 * TARGET_ROW + 2160], pixel[1200 * TARGET_ROW + 2161], pixel[1200 * TARGET_ROW + 2162],
	    pixel[1200 * TARGET_ROW + 2163], pixel[2399 * TARGET_ROW + 4316], pixel[2399 * TARGET_ROW + 4317],
	    pixel[2399 * TARGET_ROW + 4318], pixel[2399 * TARGET_ROW + 4319]);
	if ((pixel[0] | pixel[1] | pixel[2]) == 0 || pixel[1200 * TARGET_ROW + 2160] == 0 || (pixel[2399 * TARGET_ROW + 4316] |
	    pixel[2399 * TARGET_ROW + 4317] | pixel[2399 * TARGET_ROW + 4318]) == 0) {
		printf("adreno: %u: the picture is not what the 3D core was told to draw\n", step);
		return false;
	}
	MiniIOMobileFramebufferShow((const uint8_t *)core_target.memory, TARGET_WIDTH, TARGET_HEIGHT, TARGET_ROW);
	printf("adreno: %u: A PICTURE DRAWN BY THE GPU IS ON THE PANEL: orange, white, blue from the top\n", step);
	return true;
}

/* ---- the way back ------------------------------------------------------------------------------------- */

/*
 * Nothing of the GPU block may outlive the kernel that started it: the memory its SMMU context
 * points into is the next kernel's to use. In the order of Linux's a6xx_gmu_shutdown: the 3D
 * core given back, the GMU told to drop its votes ("slumber") and stopped, its RPMh channel put
 * to sleep; then the processor into reset and its stream sent nowhere.
 */
/*
 * The 3D core's own power switch is the GMU's to operate. Where the GMU is gone and has left it
 * on (it is in reset; it did not answer when told to slumber), the switch is turned off from
 * here (vendor's a6xx_gmu_suspend): a core that keeps its power while the rest of the block
 * loses it is found by the next start as the last one left it, in the middle of things.
 */
static void
gx_off(void)
{
	uint32_t gx = get(&gpucc, "gx_gdscr", GPUCC_GX_GDSCR);

	if (gx & GDSC_POWER_ON) {
		put(&gpucc, "gx_gdscr", GPUCC_GX_GDSCR, gx | GDSC_SW_COLLAPSE);
		wait_for(&gpucc, GPUCC_GX_GDSCR, GDSC_POWER_ON, 0, 100);
		get(&gpucc, "gx_gdscr", GPUCC_GX_GDSCR);
	}
}

/* What step 4 does when it finds the GPU block running: see there. Nothing here has been set up by this kernel. */
static void
stale_stop(void)
{
	need(&gmu);
	need(&rscc);
	put(&gmu, "cm3_sysreset", GMU_CM3_SYSRESET, 1);
	gx_off();
	if (rd(rscc.base + RSCC_SEQ_MEM_0_DRV0) == 0xeaaae5a0 && !(rd(rscc.base + RSCC_RSC_STATUS0_DRV0) & RSCC_ASLEEP)) {
		put(&gmu, "rscc_control_req", GMU_RSCC_CONTROL_REQ, 1);
		wait_for(&rscc, RSCC_RSC_STATUS0_DRV0, RSCC_ASLEEP, RSCC_ASLEEP, 100);
		get(&rscc, "rsc_status0_drv0", RSCC_RSC_STATUS0_DRV0);
		put(&gmu, "rscc_control_req", GMU_RSCC_CONTROL_REQ, 0);
	}
	if (smmu_layout()) {
		for (uint32_t match = 0; match < 3; match++) {
			put(&smmu, "smr", SMMU_SMR(match), 0);
			put(&smmu, "s2cr", SMMU_S2CR(match), SMMU_S2CR_FAULT);
			put(&smmu, "cb sctlr", (smmu_pages + match) * smmu_page + SMMU_CB_SCTLR, 0);
		}
	}
	put(&gpucc, "cx_gdscr", GPUCC_CX_GDSCR, rd(gpucc.base + GPUCC_CX_GDSCR) | GDSC_SW_COLLAPSE);
	for (int i = 0; i < 1000 && cx_is_on(); i++) {
		sleep_us(100);
	}
	get(&gpucc, "cx_gdscr", GPUCC_CX_GDSCR);
	get(&gpucc, "cx_hw_ctrl", GPUCC_CX_HW_CTRL);
}

/*
 * The GPU block's bus interface is told to let what is under way finish and to start nothing
 * more (Linux's a6xx_bus_clear_pending_transactions). (Without it, a core whose SMMU context is
 * taken away under a draw leaves the SMMU waiting for good, and the CX half cannot be switched
 * off any more: only a restart of the phone gets the GPU back.)
 * `for_good`: the 3D core may be in the middle of a frame and nobody will tell it to stop (a
 * panic; a core that does not come to rest): its own side is halted too, and all of it stays
 * halted, so that nothing of it reaches memory after this, whatever becomes of its tables.
 * Otherwise the halt is lifted again at once, as Linux does: the GMU reaches its memory through
 * the same interface, and one that cannot read its messages does not answer "slumber".
 */
static void
core_bus_halt(bool for_good)
{
	if (for_good) {
		wr(gpu.base + RBBM_GBIF_HALT, 1);
		for (int i = 0; i < 100000 && !(rd(gpu.base + RBBM_GBIF_HALT_ACK) & 1); i++) {
		}
	}
	wr(gbif.base + GBIF_HALT, 1);
	for (int i = 0; i < 100000 && !(rd(gbif.base + GBIF_HALT_ACK) & 1); i++) {
	}
	wr(gbif.base + GBIF_HALT, 2);
	for (int i = 0; i < 100000 && !(rd(gbif.base + GBIF_HALT_ACK) & 2); i++) {
	}
	if (!for_good) {
		wr(gbif.base + GBIF_HALT, 0);
	}
}

static bool core_stuck;                 /* the 3D core has not finished what it was given, and is not waited for */

static void
gpu_block_stop(void)
{
	uint32_t slumber[3] = { 0, 0, 0 };
	bool power_off = false;

	step = 0;
	newest_step = ~0u;
	if (core_runs && core_is_on) {
		/* (what the core looks like when it is given back: a GMU that then does not answer may have its reasons here) */
		printf("adreno: %u: the 3D core before it is stopped: status %#x, interrupts %#x, ring read up to %u of %u; the GMU "
		    "sees it busy: %#x\n", step, rd(gpu.base + RBBM_STATUS), rd(gpu.base + RBBM_INT_0_STATUS),
		    rd(gpu.base + CP_RB_RPTR), ring_at, rd(gmu.base + GMU_AO_GPU_CX_BUSY_STATUS));
		core_bus_halt(core_stuck);
		printf("adreno: %u: the GPU block's bus has been halted%s (rbbm_gbif_halt_ack %#x, gbif halt_ack %#x)\n", step,
		    core_stuck ? ", the 3D core's side too, and stays so" : " and let go again", rd(gpu.base + RBBM_GBIF_HALT_ACK),
		    rd(gbif.base + GBIF_HALT_ACK));
	}
	if (core_is_on) {
		put(&gmu, "host2gmu_intr_set", GMU_HOST2GMU_INTR_SET, 1u << 31);
		core_is_on = false;
	}
	if (gmu_talks) {
		hfi_send("\"slumber\"", HFI_PREPARE_SLUMBER, slumber, 3);
		if (!wait_for(&gmu, GMU_AO_GPU_CX_BUSY_STATUS, 1u << 23, 0, 100)) {
			get(&gmu, "ao_gpu_cx_busy_status", GMU_AO_GPU_CX_BUSY_STATUS);
		}
		get(&gmu, "sptprac_pwr_clk_status", GMU_SPTPRAC_PWR_CLK_STATUS);
		get(&gpucc, "gx_gdscr", GPUCC_GX_GDSCR);
		gmu_talks = false;
	}
	if (gmu_runs) {
		put(&gmu, "cm3_sysreset", GMU_CM3_SYSRESET, 1);
		gmu_runs = false;
		gx_off();                               /* (a GMU that has slumbered has done it itself) */
	}
	if (zap_is_loaded) {
		/* the next kernel loads its own: see step_zap_load() */
		printf("adreno: %u: the zap shader: %s\n", step, zap_unload() ? "TrustZone has given it up" :
		    "TRUSTZONE DOES NOT GIVE IT UP; the next kernel will find it there");
		zap_is_loaded = false;
	}
	/* vendor's a6xx_rscc_sleep_sequence: the GMU's votes in RPMh are dropped, by the always-on sequencer */
	if (rsc_awake && rd(rscc.base + RSCC_SEQ_MEM_0_DRV0) == 0xeaaae5a0) {
		put(&gmu, "rscc_control_req", GMU_RSCC_CONTROL_REQ, 1);
		if (!wait_for(&rscc, RSCC_RSC_STATUS0_DRV0, RSCC_ASLEEP, RSCC_ASLEEP, 100)) {
			printf("adreno: %u: the GMU's RPMh channel does not go to sleep\n", step);
		}
		get(&rscc, "rsc_status0_drv0", RSCC_RSC_STATUS0_DRV0);
		put(&gmu, "rscc_control_req", GMU_RSCC_CONTROL_REQ, 0);
	}
	rsc_awake = false;
	if (gmu_space_is_on) {
		space_faulted(&gmu_space);
		space_off(&gmu_space, GMU_MATCH);
		gmu_space_is_on = false;
		power_off = true;
	}
	if (second_space_is_on) {
		space_faulted(&second_space);
		space_off(&second_space, SECOND_MATCH);
		second_space_is_on = false;
	}
	if (second_stream_is_on) {
		put(&smmu, "smr", SMMU_SMR(SECOND_MATCH), 0);
		put(&smmu, "s2cr", SMMU_S2CR(SECOND_MATCH), SMMU_S2CR_FAULT);
		second_stream_is_on = false;
	}
	if (core_space_is_on) {
		space_faulted(&core_space);
		space_off(&core_space, CORE_MATCH);
		core_space_is_on = core_runs = false;
	}
	/*
	 * And the CX half off again, as it was when the phone started: the GMU with all it remembers
	 * and the SMMU lose their power, and the next time starts from nothing (vendor's
	 * a6xx_gmu_suspend). The switch takes votes; ours is all this withdraws.
	 */
	if (power_off && gpucc_answers()) {
		put(&gpucc, "cx_gdscr", GPUCC_CX_GDSCR, rd(gpucc.base + GPUCC_CX_GDSCR) | GDSC_SW_COLLAPSE);
		for (int i = 0; i < 1000 && cx_is_on(); i++) {
			sleep_us(100);
		}
		get(&gpucc, "cx_gdscr", GPUCC_CX_GDSCR);
		get(&gpucc, "cx_hw_ctrl", GPUCC_CX_HW_CTRL);
		cx_off = !cx_is_on();
	}
}

/*
 * The same when there is no time for asking: the kernel is on its way back to the loader (the
 * end of a run, a panic). Only the two writes that keep the GMU out of memory that is no longer
 * its to use.
 */
void
hakios_adreno_quiesce(void)
{
	if (cx_off) {
		return;
	}
	if (gmu_runs) {
		wr(gmu.base + GMU_CM3_SYSRESET, 1);
		gmu_runs = false;
	}
	if (core_runs) {
		core_bus_halt(true);
		core_runs = false;
	}
	if (gmu_space_is_on) {
		wr(smmu.base + smmu_context(&gmu_space) + SMMU_CB_SCTLR, 0);
		gmu_space_is_on = false;
	}
	if (core_space_is_on) {
		wr(smmu.base + smmu_context(&core_space) + SMMU_CB_SCTLR, 0);
		core_space_is_on = false;
	}
	if (second_space_is_on) {
		wr(smmu.base + smmu_context(&second_space) + SMMU_CB_SCTLR, 0);
		second_space_is_on = false;
	}
}

/* ---- the GPU kept on, for the system to draw with --------------------------------------------------- */

/*
 * With boot-arg adreno_keep=1 the steps are not undone: the GPU block stays as step 21 leaves it,
 * the 3D core powered and taking commands, and the service HakiosGPU (drivers/gpu/hakios.gpu.cpp)
 * hands it to programs through the interface of Linux's msm driver, which is what Mesa's
 * freedreno speaks. That file keeps the buffers and the clients; what is the GPU's is here:
 * addresses in the 3D core's SMMU context, the ring, and the word by which the core says how
 * far it has got (a "fence": a submission's number, written by the core when it is through
 * with it). The caller holds one lock around all of these.
 */
#define GPU_CHIP_ID             0x06030500ull   /* dt: qcom,chipid */
#define GPU_ADDRESSES_START     0x20000000ull   /* above everything the steps use; below 4 GB, as Linux keeps them */
#define GPU_ADDRESSES_SIZE      0xe0000000ull
#define GPU_FENCE_AT            0x40            /* in the scratch page */
#define GPU_TIMES_AT            0x400           /* ... and when the core began and ended each of its last submissions */
#define GPU_TIMES               64
#define CP_ALWAYS_ON_COUNTER    0x0980          /* ticks of the 19.2 MHz crystal, 64 bits: for the core to read itself */
#define CP_REG_TO_MEM           0x3e
#define CP_SCRATCH_REG2         0x0885
#define CP_IB1_BASE             GPU_WORD(0x0928)
#define CP_IB1_REM_SIZE         GPU_WORD(0x092a)
#define CP_IB2_BASE             GPU_WORD(0x092b)
#define CP_IB2_REM_SIZE         GPU_WORD(0x092d)
#define CP_INDIRECT_BUFFER      0x3f
#define EVENT_INVALIDATE_DEPTH  0x18
#define EVENT_INVALIDATE_COLOR  0x19

static bool gpu_kept;
static uint32_t gpu_fence;              /* the number of the last submission */
static uint32_t gpu_timed;              /* ... of the last whose times have been added up */
static uint64_t gpu_ticks;              /* how long the core has worked on the submissions added up */
static uint32_t gpu_timed_count;
static uint32_t gpu_timed_by[7];        /* ... how many of them under 0.1, 0.25, 0.5, 1, 2, 4 ms, and longer */
static uint32_t gpu_exact = 1;          /* boot-arg gpu_exact=0: the core does not wait to be idle before it notes the time */
uint32_t gpu_log;                       /* boot-arg gpu_log=1: a line for every submission and the time the core spent on it */
extern void hakios_tl(const char *format, ...) __printflike(1, 2);
static struct {
	uint64_t start, size;
} gpu_free[1024];                       /* the addresses not in use, in order */
static unsigned gpu_free_count;

extern void HakiosGPUStart(void);
extern void HakiosGPUStop(void);       /* takes the clients' lock, then calls hakios_gpu_stop() */
static void gpu_block_stop(void);
static bool is_sdm845(void);
static void mi8_adreno_init(void);
bool mi8_gpu_kept(void);
void mi8_gpu_stop(void);
bool mi8_gpu_parameter(uint32_t which, uint64_t *value);
uint64_t mi8_gpu_address(uint64_t size);
void mi8_gpu_address_free(uint64_t address, uint64_t size);
bool mi8_gpu_map(uint64_t address, uint64_t phys, bool read_only);
void mi8_gpu_mapped(void);
void mi8_gpu_unmap(uint64_t address, uint64_t size);
void mi8_gpu_to_memory(void *start, uint64_t size);
bool mi8_gpu_done(uint32_t fence);
uint32_t mi8_gpu_last(void);
static uint32_t mi8_gpu_completed(void);
void mi8_gpu_worked(uint64_t *microseconds, uint32_t *submissions, uint32_t by[7]);
uint32_t mi8_gpu_submit(const uint64_t *addresses, const uint32_t *words, uint32_t count);
void mi8_gpu_report(const char *why);
bool mi8_gpu_recover(void);
uint32_t mi8_gpu_faults(void);

/*
 * A run that ends in order -- its time is up, the host asks for the end, five fingers on the
 * screen, a halt: whoever is about to call loader_return() for one of these calls
 * hakios_adreno_stop() first, from a thread that may wait -- gives the GPU back as the steps'
 * own ending does, and the next kernel finds the GPU block as the phone's start leaves it. A
 * panic cannot: it leaves the GPU block running but quiet (hakios_adreno_quiesce()), and the
 * next kernel's step 4 takes it down (stale_stop()). Boot-arg adreno_dirty=1 makes every ending
 * a panic's in this respect, to see that work.
 */
void
hakios_gpu_stop(void)
{
	if (mi8_gpu_kept()) {
		mi8_gpu_stop();
		return;
	}
	if (gpu_kept) {
		uint32_t waited = 0;

		gpu_kept = false;                       /* (nothing more is taken) */
		quiet = false;
		/*
		 * What the core has been given, it finishes first: told to slumber in the middle of a
		 * frame, the GMU may not answer. Half a second at the most; then its bus is halted
		 * for good, and its power switched off from here.
		 */
		while (!hakios_gpu_done(gpu_fence) && waited < 5000) {
			sleep_us(100);
			waited++;
		}
		core_stuck = !hakios_gpu_done(gpu_fence);
		printf("adreno: the run is about to end: the GPU is given back (%s after %u us)\n",
		    core_stuck ? "STILL AT WORK" : "it had finished what it was given", 100 * waited);
		gpu_block_stop();
	}
}

void
hakios_adreno_stop(void)
{
	uint32_t dirty = 0;

	if ((gpu_kept || mi8_gpu_kept()) && !(PE_parse_boot_argn("adreno_dirty", &dirty, sizeof(dirty)) && dirty)) {
		HakiosGPUStop();
	}
}

bool
hakios_gpu_ready(void)
{
	if (mi8_gpu_kept()) {
		return true;
	}
	return gpu_kept;
}

/* The answers to msm's GET_PARAM (Linux's adreno_get_param for this GPU; the numbers are msm_drm.h's). */
bool
hakios_gpu_parameter(uint32_t which, uint64_t *value)
{
	if (mi8_gpu_kept()) {
		return mi8_gpu_parameter(which, value);
	}
	switch (which) {
	case 0x01:                              /* GPU_ID: none, the chip ID says it */
	case 0x06:                              /* GMEM_BASE */
	case 0x08:                              /* PP_PGTABLE */
	case 0x09:                              /* FAULTS */
	case 0x0a:                              /* SUSPENDS */
	case 0x11:                              /* RAYTRACING */
		*value = 0;
		return true;
	case 0x02:                              /* GMEM_SIZE */
		*value = 512 * 1024;
		return true;
	case 0x03:                              /* CHIP_ID, with the speed bin above it */
		*value = GPU_CHIP_ID | (uint64_t)speed_bin << 32;
		return true;
	case 0x04:                              /* MAX_FREQ */
		*value = core_khz * 1000ull;
		return true;
	case 0x05:                              /* TIMESTAMP */
		*value = mach_absolute_time();
		return true;
	case 0x07:                              /* PRIORITIES */
		*value = 1;
		return true;
	case 0x10:                              /* HIGHEST_BANK_BIT */
		*value = 14;
		return true;
	case 0x12:                              /* UBWC_SWIZZLE */
		*value = 6;
		return true;
	case 0x13:                              /* MACROTILE_MODE */
		*value = 1;
		return true;
	default:                                /* among them VA_START, VA_SIZE: addresses are ours to give */
		return false;
	}
}

/* Addresses for a buffer of so many bytes; 0: none left. */
uint64_t
hakios_gpu_address(uint64_t size)
{
	if (mi8_gpu_kept()) {
		return mi8_gpu_address(size);
	}
	size = (size + 0xffff) & ~0xffffull;
	for (unsigned i = 0; i < gpu_free_count; i++) {
		if (gpu_free[i].size >= size) {
			uint64_t address = gpu_free[i].start;

			gpu_free[i].start += size;
			gpu_free[i].size -= size;
			if (gpu_free[i].size == 0) {
				memmove(&gpu_free[i], &gpu_free[i + 1], (--gpu_free_count - i) * sizeof(gpu_free[0]));
			}
			return address;
		}
	}
	return 0;
}

void
hakios_gpu_address_free(uint64_t address, uint64_t size)
{
	unsigned at;

	if (mi8_gpu_kept()) {
		mi8_gpu_address_free(address, size);
		return;
	}
	size = (size + 0xffff) & ~0xffffull;
	for (at = 0; at < gpu_free_count && gpu_free[at].start < address; at++) {
	}
	/* a range that overlaps one that is free already was given back twice: leave the list as it is, instead of merging it into nonsense */
	if ((at > 0 && gpu_free[at - 1].start + gpu_free[at - 1].size > address) ||
	    (at < gpu_free_count && address + size > gpu_free[at].start)) {
		printf("adreno: the addresses %#llx (%#llx bytes) are free already: not given back again\n", address, size);
		return;
	}
	if (at > 0 && gpu_free[at - 1].start + gpu_free[at - 1].size == address) {
		gpu_free[at - 1].size += size;
		if (at < gpu_free_count && address + size == gpu_free[at].start) {
			gpu_free[at - 1].size += gpu_free[at].size;
			memmove(&gpu_free[at], &gpu_free[at + 1], (--gpu_free_count - at) * sizeof(gpu_free[0]));
		}
	} else if (at < gpu_free_count && address + size == gpu_free[at].start) {
		gpu_free[at].start = address;
		gpu_free[at].size += size;
	} else if (gpu_free_count < sizeof(gpu_free) / sizeof(gpu_free[0])) {
		memmove(&gpu_free[at + 1], &gpu_free[at], (gpu_free_count++ - at) * sizeof(gpu_free[0]));
		gpu_free[at].start = address;
		gpu_free[at].size = size;
	}                                       /* (or else these addresses are lost) */
}

/* One 4K page of ours at an address of the 3D core's; after the last of a buffer's, hakios_gpu_mapped(). */
bool
hakios_gpu_map(uint64_t address, uint64_t phys, bool read_only)
{
	if (mi8_gpu_kept()) {
		return mi8_gpu_map(address, phys, read_only);
	}
	return space_map(&core_space, address, phys, PTE_CORE | (read_only ? PTE_READ_ONLY : 0));
}

void
hakios_gpu_mapped(void)
{
	if (mi8_gpu_kept()) {
		mi8_gpu_mapped();
		return;
	}
	space_commit(&core_space);
}

void
hakios_gpu_unmap(uint64_t address, uint64_t size)
{
	if (mi8_gpu_kept()) {
		mi8_gpu_unmap(address, size);
		return;
	}
	uint32_t context = smmu_context(&core_space);

	for (uint64_t offset = 0; offset < size; offset += 4096) {
		space_map(&core_space, address + offset, 0, 0);
	}
	space_commit(&core_space);
	wr(smmu.base + context + SMMU_CB_TLBIASID, core_space.context);
	wr(smmu.base + context + SMMU_CB_TLBSYNC, 1);
	for (int i = 0; i < 1000 && (rd(smmu.base + context + SMMU_CB_TLBSTATUS) & 1); i++) {
	}
}

/* Memory that the 3D core and a program see without this processor's cache in between: out of that cache. */
void
hakios_gpu_to_memory(void *start, uint64_t size)
{
	if (mi8_gpu_kept()) {
		mi8_gpu_to_memory(start, size);
		return;
	}
	to_memory((vm_offset_t)start, size);
}

/* How far the 3D core has got. */
bool
hakios_gpu_done(uint32_t fence)
{
	if (mi8_gpu_kept()) {
		return mi8_gpu_done(fence);
	}
	volatile uint32_t *word = (volatile uint32_t *)(core_scratch.memory + GPU_FENCE_AT);

	to_memory((vm_offset_t)word, 4);
	return (int32_t)(*word - fence) >= 0;
}

uint32_t
hakios_gpu_last(void)
{
	if (mi8_gpu_kept()) {
		return mi8_gpu_last();
	}
	return gpu_fence;
}

/* Diagnostic only, caller holds the GPU clients' lock. Cache maintenance on the fence's
 * RAM word, not MMIO, and no wait/retirement/recovery. The A630 recovery path may advance
 * that word without executing work, so always return its fault count alongside it. */
bool
hakios_gpu_snapshot(uint32_t *submitted, uint32_t *completed, uint32_t *faults)
{
	*submitted = *completed = *faults = 0;
	if (mi8_gpu_kept()) {
		*submitted = mi8_gpu_last();
		*completed = mi8_gpu_completed();
		*faults = mi8_gpu_faults();
		return true;
	}
	if (!gpu_kept) {
		return false;
	}
	volatile uint32_t *word = (volatile uint32_t *)(core_scratch.memory + GPU_FENCE_AT);
	to_memory((vm_offset_t)word, 4);
	*submitted = gpu_fence;
	*completed = *word;
	return true;
}

/* The core is to write down what time it is: at one end of submission `fence`. */
static void
ring_time(uint32_t fence, uint32_t end)
{
	ring_command(CP_REG_TO_MEM, 3);
	ring(CP_ALWAYS_ON_COUNTER | 2u << 18 | 1u << 30);       /* two words, a 64-bit register */
	ring(CORE_SCRATCH_ADDRESS + GPU_TIMES_AT + 16 * (fence % GPU_TIMES) + 8 * end);
	ring(0);
}

/* Add up the times of the submissions the core has finished since this was last done. */
static void
gpu_times(void)
{
	volatile uint64_t *times = (volatile uint64_t *)(core_scratch.memory + GPU_TIMES_AT);
	uint32_t done;

	to_memory(core_scratch.memory, 4096);
	done = *(volatile uint32_t *)(core_scratch.memory + GPU_FENCE_AT);
	if (done - gpu_timed > GPU_TIMES) {
		gpu_timed = done - GPU_TIMES;           /* (the older ones have been written over) */
	}
	while (gpu_timed != done) {
		uint32_t slot = ++gpu_timed % GPU_TIMES;

		if (gpu_timed != 0 && times[2 * slot + 1] > times[2 * slot]) {
			static const uint32_t under[6] = { 1920, 4800, 9600, 19200, 38400, 76800 };     /* (19.2 ticks a microsecond) */
			uint64_t ticks = times[2 * slot + 1] - times[2 * slot];
			unsigned by = 0;

			if (gpu_log) {
				/* "tl: q FENCE took US": what the core spent on that submission (drivers/gpu/hakios.gpu.cpp: tl: Q) */
				hakios_tl("tl: q %u took %llu\n", gpu_timed, ticks * 10 / 192);
			}

			while (by < 6 && ticks >= under[by]) {
				by++;
			}
			gpu_timed_by[by]++;
			gpu_ticks += ticks;
			gpu_timed_count++;
		}
	}
}

/*
 * How long the 3D core has worked since this was last asked, on how many submissions, and how
 * many of those took it under 0.1, 0.25, 0.5, 1, 2, 4 milliseconds and longer.
 */
void
hakios_gpu_worked(uint64_t *microseconds, uint32_t *submissions, uint32_t by[7])
{
	if (mi8_gpu_kept()) {
		mi8_gpu_worked(microseconds, submissions, by);
		return;
	}
	gpu_times();
	*microseconds = gpu_ticks * 10 / 192;
	*submissions = gpu_timed_count;
	memcpy(by, gpu_timed_by, sizeof(gpu_timed_by));
	bzero(gpu_timed_by, sizeof(gpu_timed_by));
	gpu_ticks = 0;
	gpu_timed_count = 0;
}

/*
 * Command buffers for the 3D core to run, in order: each an address and a count of words. As
 * Linux's a6xx_submit puts them in the ring. Returns the submission's number; 0: the ring is
 * full and the core is not reading it.
 */
uint32_t
hakios_gpu_submit(const uint64_t *addresses, const uint32_t *words, uint32_t count)
{
	if (mi8_gpu_kept()) {
		return mi8_gpu_submit(addresses, words, count);
	}
	uint32_t wanted = 26 + 4 * count, room = 0;

	for (int i = 0; i < 20000; i++) {
		room = (rd(gpu.base + CP_RB_RPTR) + RING_WORDS - ring_at - 1) % RING_WORDS;
		if (room >= wanted) {
			break;
		}
		sleep_us(100);
	}
	if (room < wanted) {
		return 0;
	}
	gpu_times();
	if (++gpu_fence == 0) {
		gpu_fence = 1;
	}
	ring_time(gpu_fence, 0);
	ring_command(CP_EVENT_WRITE, 1);
	ring(EVENT_INVALIDATE_DEPTH);
	ring_command(CP_EVENT_WRITE, 1);
	ring(EVENT_INVALIDATE_COLOR);
	for (uint32_t i = 0; i < count; i++) {
		ring_command(CP_INDIRECT_BUFFER, 3);
		ring((uint32_t)addresses[i]);
		ring((uint32_t)(addresses[i] >> 32));
		ring(words[i]);
	}
	if (gpu_exact) {
		ring_command(CP_WAIT_FOR_IDLE, 0);      /* the time is the pipeline's, not the command processor's, which is ahead of it */
	}
	ring_time(gpu_fence, 1);
	ring_register(CP_SCRATCH_REG2, gpu_fence);
	ring_command(CP_EVENT_WRITE, 4);
	ring(EVENT_CACHE_FLUSH);
	ring(CORE_SCRATCH_ADDRESS + GPU_FENCE_AT);
	ring(0);
	ring(gpu_fence);
	ring_send();
	return gpu_fence;
}

/* After a report: the core reset and the run going on, where that is done (the A630's, mi8_gpu_recover, with
 * gpu_recover=1); false where it is not, and the GPU then stays stopped as before. */
bool
hakios_gpu_recover(void)
{
	return mi8_gpu_kept() && mi8_gpu_recover();
}

/* A submission does not come back: what the 3D core and its SMMU context say. */
void
hakios_gpu_report(const char *why)
{
	if (mi8_gpu_kept()) {
		mi8_gpu_report(why);
		return;
	}
	uint32_t context = smmu_context(&core_space);

	printf("adreno: gpu: %s: submission %u is the last, the core has done %u; ring: read up to %u, written up to %u; status "
	    "%#x, interrupts %#x; command processor: fault %#x, interrupts %#x, protection %#x\n", why, gpu_fence,
	    *(volatile uint32_t *)(core_scratch.memory + GPU_FENCE_AT), rd(gpu.base + CP_RB_RPTR), ring_at,
	    rd(gpu.base + RBBM_STATUS), rd(gpu.base + RBBM_INT_0_STATUS), rd(gpu.base + CP_HW_FAULT),
	    rd(gpu.base + CP_INTERRUPT_STATUS), rd(gpu.base + CP_PROTECT_STATUS));
	printf("adreno: gpu:   in the first command buffer at %#llx, %u words to go; in the second at %#llx, %u to go\n",
	    (uint64_t)rd(gpu.base + CP_IB1_BASE + 4) << 32 | rd(gpu.base + CP_IB1_BASE), rd(gpu.base + CP_IB1_REM_SIZE),
	    (uint64_t)rd(gpu.base + CP_IB2_BASE + 4) << 32 | rd(gpu.base + CP_IB2_BASE), rd(gpu.base + CP_IB2_REM_SIZE));
	step = 0;
	if (space_faulted(&core_space)) {
		wr(smmu.base + context + SMMU_CB_FSR, SMMU_FSR_ALL);    /* so that the next one shows */
	}
}

/* ---- all of it together ---------------------------------------------------------------------------- */

static bool(*const steps[])(void) = {
	step_outside, step_fuses, step_gpucc, step_cx_power, step_clocks, step_first_words, step_rscc, step_smmu,
	step_smmu_context, step_gmu_memory, step_trustzone, step_zap_signature, step_gmu_space, step_gmu_firmware,
	step_gmu_start, step_gmu_queues, step_core_power, step_core_space, step_zap_load, step_core_start, step_core_commands,
	step_frame,
};
#define STEPS                   ((uint32_t)(sizeof(steps) / sizeof(steps[0])))

/* ---- beside the steps: how warm the GPU is ------------------------------------------------------------------ */

/*
 * The SoC's temperature sensors report by themselves, in a block that is always on (dt: tsens1,
 * whose readings are at 0xc265000; Linux's tsens-v2.c): a status word a sensor, the last reading
 * in its low 12 bits, signed, in tenths of a degree, and bit 21 when there is one. Sensors 1 and
 * 2 sit at the GPU (dt: gpuss-0, gpuss-1). Read, never written: once a minute while the GPU is
 * kept, for the line beside the kernel's line about memory (osfmk/arm64/loader_return.c). A
 * sensor caught between two readings has none for a moment and is asked again; one that still
 * has none is put down as -273.0.
 */
static struct block tsens = { "tsens1", 0x0c265000, 0x200 };
#define TSENS_STATUS(sensor)    (0xa0 + 4 * (sensor))
#define TSENS_VALID             (1u << 21)

void
hakios_adreno_minute(void)
{
	int32_t tenths[2];

	if (!gpu_kept) {
		return;
	}
	need(&tsens);
	for (unsigned i = 0; i < 2; i++) {
		tenths[i] = -2730;
		for (unsigned again = 0; again < 16 && tenths[i] == -2730; again++) {
			uint32_t status = rd(tsens.base + TSENS_STATUS(1 + i));

			if (status & TSENS_VALID) {
				tenths[i] = (int32_t)(status << 20) >> 20;
			}
		}
	}
	printf("adreno: the GPU's sensors read %d.%d and %d.%d degrees; its clock is set to %u MHz\n", tenths[0] / 10,
	    tenths[0] % 10 < 0 ? -(tenths[0] % 10) : tenths[0] % 10, tenths[1] / 10,
	    tenths[1] % 10 < 0 ? -(tenths[1] % 10) : tenths[1] % 10, core_khz / 1000);
}

/* ---- beside the steps: what the firmware left the display doing (boot-arg display_probe=1) ---------------- */

/*
 * The panel is a DSI video panel (dt: qcom,mdss_dsi_m20_36_02_0a_dsc_vid: 1080 x 2400 at 120
 * frames a second, 2432 lines with the porches; or at 60 with a longer vertical front porch):
 * the display controller sends it the framebuffer over and over at the rate of its timing
 * registers, which nobody has touched since the firmware. This reads them. Each read is behind
 * a check that what it reads has its clock: the bus clock of the display's clock controller (by
 * GCC, which answers always; the firmware leaves it off, Linux keeps it on always, and so it is
 * turned on here: one write), in that controller the display block's power switch and the bus
 * clock of its registers (the firmware set the panel going and took that clock away again; it
 * is turned on here: the other write, and the last), then the timing of the interface the panel
 * hangs on (Linux's dpu_hw_intf.c has the registers' meaning) and its two counters, read twice a
 * known time apart: how many frames a second the panel is really sent. Neither clock is turned
 * off again. Every access is announced and waited for (adreno_pause), as in the newest step.
 *
 * Seen: 476 clocks a line (360 of them picture: the panel takes it compressed three to one),
 * 2432 lines a frame of which 2400 are shown, and 119.93 frames a second: the panel runs in
 * its 120 Hz mode, whatever is put into the framebuffer 60 times a second. The two counters
 * count although the register that enables them reads 0; the line counter goes from 0 to 2431,
 * 429 lines in 1.47 ms. (The first clock is found off again by the next kernel.)
 */
static struct block dispcc = { "dispcc", 0x0af00000, 0x2000 };          /* dt: clock-controller@af00000 */
static struct block disp_intf = { "intf1", 0x0ae36000, 0x300 };         /* dt: mdss_dsi0's mdp_intf_base */
#define GCC_DISP_AHB_CBCR       0x27004
#define DISPCC_MDSS_CORE_GDSCR  0x1004          /* dt: disp_cc_mdss_core_gdsc */
#define DISPCC_MDSS_PCLK0_CBCR  0x1010
#define DISPCC_MDSS_MDP_CBCR    0x1014
#define DISPCC_MDSS_AHB_CBCR    0x1050
#define INTF_TIMING_ENGINE_EN   0x000
#define INTF_HSYNC_CTL          0x008           /* clocks a line << 16 | of which the pulse */
#define INTF_VSYNC_PERIOD       0x00c           /* clocks a frame */
#define INTF_DISPLAY_V_START    0x01c           /* clocks before the first line shown, and */
#define INTF_DISPLAY_V_END      0x024           /* ... up to the last */
#define INTF_DISPLAY_HCTL       0x03c
#define INTF_FRAME_LINE_COUNT_EN 0x0a8
#define INTF_FRAME_COUNT        0x0ac
#define INTF_LINE_COUNT         0x0b0

static void
display_probe(void)
{
	uint32_t saved_fine = fine, line, frame, shown, counting, frames[2], lines[2], bus;
	uint64_t times[2];

	step = newest_step = 0;
	fine = 1;
	announce("the display: has its clock controller its bus clock (gcc 0x127004; GCC answers always)");
	if (get(&gcc, "disp_ahb_cbcr", GCC_DISP_AHB_CBCR) & CBCR_OFF) {
		announce("turn the bus clock of the display's clock controller on (gcc 0x127004 bit 0: THE ONE WRITE)");
		put(&gcc, "disp_ahb_cbcr", GCC_DISP_AHB_CBCR, rd(gcc.base + GCC_DISP_AHB_CBCR) | CBCR_ENABLE);
		sleep_ms(10);
	}
	/*
	 * Turned on, the register still says the clock is off (seen: 0x8000000b). Its bit 1 is
	 * set as the firmware left it: the clock is gated by the hardware itself while nobody
	 * talks to the block, and that is what "off" then means. Linux turns the clock on the same
	 * way, never looks at this bit and reads the clock controller next; so does this, if the
	 * clock is at least asked for.
	 */
	if (!(get(&gcc, "disp_ahb_cbcr", GCC_DISP_AHB_CBCR) & CBCR_ENABLE)) {
		printf("adreno: 0: the display's clock controller has no bus clock, and does not get one: nothing more is read\n");
		goto out;
	}
	announce("the display block's power switch and clocks, in its clock controller (0xaf00000: NOT READ BEFORE)");
	get(&dispcc, "mdss_mdp_cbcr", DISPCC_MDSS_MDP_CBCR);
	get(&dispcc, "mdss_pclk0_cbcr", DISPCC_MDSS_PCLK0_CBCR);
	if (!(get(&dispcc, "mdss_core_gdscr", DISPCC_MDSS_CORE_GDSCR) & GDSC_POWER_ON)) {
		printf("adreno: 0: the display block is without power: nothing more is read\n");
		goto out;
	}
	bus = get(&dispcc, "mdss_ahb_cbcr", DISPCC_MDSS_AHB_CBCR);
	if (bus & CBCR_OFF) {
		/* (seen: the power switch on, the display's own clock and the pixel clock running, this one off: 0x80000000) */
		announce("turn the bus clock of the display block's registers on (dispcc 0xaf01050 bit 0: THE ONE WRITE THERE)");
		put(&dispcc, "mdss_ahb_cbcr", DISPCC_MDSS_AHB_CBCR, bus | CBCR_ENABLE);
		sleep_ms(10);
		bus = get(&dispcc, "mdss_ahb_cbcr", DISPCC_MDSS_AHB_CBCR);
	}
	if (bus & CBCR_OFF) {
		/* (Linux waits for this bit to go, and gives up if it does not: there is no clock to read the block with) */
		printf("adreno: 0: the bus clock of the display block's registers does not run (%#x): nothing more is read\n", bus);
		goto out;
	}
	announce("the timing of the interface the panel hangs on (0xae36000: NOT READ BEFORE)");
	get(&disp_intf, "timing_engine_en", INTF_TIMING_ENGINE_EN);
	line = get(&disp_intf, "hsync_ctl", INTF_HSYNC_CTL) >> 16;
	frame = get(&disp_intf, "vsync_period", INTF_VSYNC_PERIOD);
	shown = get(&disp_intf, "display_v_end", INTF_DISPLAY_V_END) - get(&disp_intf, "display_v_start", INTF_DISPLAY_V_START);
	get(&disp_intf, "display_hctl", INTF_DISPLAY_HCTL);
	counting = get(&disp_intf, "frame_line_count_en", INTF_FRAME_LINE_COUNT_EN);
	frames[0] = get(&disp_intf, "frame_count", INTF_FRAME_COUNT);
	lines[0] = get(&disp_intf, "line_count", INTF_LINE_COUNT);
	/* the two counters together, twice, a second apart by our own clock */
	quiet = true;
	for (int i = 0; i < 2; i++) {
		frames[i] = rd(disp_intf.base + INTF_FRAME_COUNT);
		lines[i] = rd(disp_intf.base + INTF_LINE_COUNT);
		absolutetime_to_nanoseconds(mach_absolute_time(), &times[i]);
		if (rd(disp_intf.base + INTF_FRAME_COUNT) != frames[i]) {
			i--;                            /* (a frame began between the two reads: once more) */
			continue;
		}
		if (i == 0) {
			sleep_ms(1000);
		}
	}
	quiet = false;
	if (line != 0) {
		printf("adreno: 0: THE DISPLAY: %u lines a frame, of which %u shown, %u clocks a line (the device tree's timing "
		    "for 120 frames a second has 2432 lines; for 60, about twice that)\n", frame / line, (shown + 1) / line, line);
	}
	printf("adreno: 0: the interface's counters (frame_line_count_en %#x): frame %u line %u, then frame %u line %u %llu us "
	    "later\n", counting, frames[0], lines[0], frames[1], lines[1], (times[1] - times[0]) / 1000);
	if (line != 0 && frame >= line && frames[1] != frames[0] && times[1] > times[0]) {
		/* in thousandths of a frame a second: the frames gone by, and the part of one that the lines say */
		uint64_t per_frame = frame / line;
		uint64_t gone = (uint64_t)(frames[1] - frames[0]) * per_frame + lines[1] - lines[0];
		uint64_t rate = gone * 1000000000ull / per_frame * 1000 / (times[1] - times[0]);

		printf("adreno: 0: THE PANEL IS SENT %llu.%03llu FRAMES A SECOND (%llu lines in that time)\n", rate / 1000, rate % 1000,
		    gone);
	}
	/* where the scan is, read eight times a millisecond and a bit apart: how fast it goes down the panel */
	for (int i = 0; i < 8; i++) {
		uint64_t nanos;

		absolutetime_to_nanoseconds(mach_absolute_time(), &nanos);
		printf("adreno: 0: the scan: at %llu us line %u of frame %u\n", nanos / 1000 % 1000000, rd(disp_intf.base + INTF_LINE_COUNT),
		    rd(disp_intf.base + INTF_FRAME_COUNT));
		sleep_us(1300);
	}
out:
	fine = saved_fine;
	newest_step = 0;
}

/*
 * Boot-arg gpu=1: is this the phone, and is its GPU's firmware in the small image? Then the
 * GPU is started and kept for the system to draw with, which is what
 * "adreno=21 adreno_skip=0x1c00 adreno_pause=0 adreno_keep=1" asks for at length: the steps
 * that only look (10 to 12) left out, no pauses, no watch. Anywhere else -- QEMU, whose machine
 * has its peripherals elsewhere -- not one register of the above is touched.
 */
#define HAKIOS_SOC_BASE        0x00400000ul    /* where the loader says the phone's peripherals begin (its "redwood") */

extern vm_offset_t pe_arm_get_soc_base_phys(void);

static bool
start_by_itself(void)
{
	static const char *const files[] = { "a660_gmu.bin", "a660_sqe.fw", "a660_zap.mdt", "a660_zap.b02" };
	const char *missing = NULL;
	uint64_t size;

	if (pe_arm_get_soc_base_phys() != HAKIOS_SOC_BASE) {
		printf("adreno: THE GPU IS NOT STARTED: gpu=1 is for the phone, and this is not it\n");
		return false;
	}
	image_asked_quietly = true;
	for (unsigned i = 0; i < sizeof(files) / sizeof(files[0]) && missing == NULL; i++) {
		if (image_file("fw", files[i], &size) == NULL) {
			missing = files[i];
		}
	}
	image_asked_quietly = false;
	if (missing != NULL) {
		printf("adreno: THE GPU IS NOT STARTED: the small image has no fw/%s (the phone's /vendor/firmware/%s goes into "
		    "fw-gpu/); the system draws with its software renderer\n", missing, missing);
		return false;
	}
	return true;
}

/*
 * Called while the system starts, before there is a root file system, and the start waits: for
 * as long as the steps and the watch after them last, nothing else writes to the log, so that
 * its end -- all that the loader's notes keep -- is about what is being done here.
 */
void
hakios_adreno_init(void)
{
	static const char *const what[] = {
		"", "the clocks outside", "the fuses", "the clock controller", "the CX half's power", "the clocks", "the first words",
		"the GMU's RPMh sequencer", "the SMMU", "an SMMU context", "the GMU's memory", "TrustZone", "the zap shader's header",
		"the GMU's address space", "the GMU's firmware", "the GMU's start", "the GMU's message queues", "the 3D core's power",
		"the 3D core's address space", "the zap shader", "the 3D core's start", "the 3D core's first commands", "a frame"
	};
	uint32_t only = 0, done = 0, failed = 0, keep = 0;
	bool by_itself = false;

	if (is_sdm845()) {
		mi8_adreno_init();
		return;
	}
	if (PE_parse_boot_argn("display_probe", &only, sizeof(only)) && only) {
		display_probe();
	}
	if (!PE_parse_boot_argn("adreno", &last_step, sizeof(last_step))) {
		if (!(PE_parse_boot_argn("gpu", &only, sizeof(only)) && only) || !start_by_itself()) {
			return;
		}
		by_itself = true;
		last_step = 21;
		skip_steps = 1u << 10 | 1u << 11 | 1u << 12;
		pause_ms = 0;
		watch_seconds = 0;
		keep = 1;
	}
	PE_parse_boot_argn("adreno_skip", &skip_steps, sizeof(skip_steps));
	if (PE_parse_boot_argn("adreno_only", &only, sizeof(only)) && only > 0 && only <= STEPS) {
		last_step = only;
		skip_steps = ~(1u << only);
	}
	PE_parse_boot_argn("adreno_pause", &pause_ms, sizeof(pause_ms));
	PE_parse_boot_argn("adreno_fine", &fine, sizeof(fine));
	if (last_step == 0) {
		return;                                 /* (adreno=0: the GPU is left alone) */
	}
	if (last_step > STEPS) {
		last_step = STEPS;
	}
	PE_parse_boot_argn("adreno_watch", &watch_seconds, sizeof(watch_seconds));
	for (newest_step = last_step; newest_step > 0 && (skip_steps & 1u << newest_step); newest_step--) {
	}

	printf("adreno: steps up to %u, without those in mask %#x; step %u is the new one and waits %u ms %s\n", last_step,
	    skip_steps, newest_step, pause_ms, fine ? "before every access" : "after each announcement");
	for (step = 1; step <= last_step; step++) {
		if (skip_steps & 1u << step) {
			continue;
		}
		if (!steps[step - 1]()) {
			printf("adreno: step %u: FAILED; the steps after it are not attempted\n", step);
			failed = step;
			break;
		}
		printf("adreno: step %u: done\n", step);
		done = step;
	}
	PE_parse_boot_argn("adreno_keep", &keep, sizeof(keep));
	if (keep) {
		if (done >= 21 && core_runs) {
			gpu_free[0].start = GPU_ADDRESSES_START;
			gpu_free[0].size = GPU_ADDRESSES_SIZE;
			gpu_free_count = 1;
			bzero((void *)core_scratch.memory, 4096);
			to_memory(core_scratch.memory, 4096);
			PE_parse_boot_argn("gpu_exact", &gpu_exact, sizeof(gpu_exact));
			PE_parse_boot_argn("gpu_log", &gpu_log, sizeof(gpu_log));
			gpu_kept = true;
			quiet = true;
			printf("adreno: THE GPU STAYS ON for the system to draw with: the service HakiosGPU\n");
			HakiosGPUStart();
			return;
		}
		if (!by_itself) {
			printf("adreno: not kept: the steps did not get as far as a 3D core that takes commands\n");
		}
	}
	if (by_itself) {
		/* (one line for whoever wonders why the picture is drawn slowly; the steps' own lines are above it) */
		printf("adreno: THE GPU IS NOT STARTED: step %u (%s) failed; the system draws with its software renderer\n",
		    failed != 0 ? failed : 21, what[failed != 0 && failed <= STEPS ? failed : 21]);
	}
	/*
	 * Punishment for a write may come late (a reset some 17 seconds after it has been seen):
	 * keep the end of the log saying where things stand.
	 */
	for (uint32_t second = 1; second <= watch_seconds; second++) {
		sleep_ms(1000);
		printf("adreno: alive %u s after step %u; %s\n", second, done, last_write);
	}
	gpu_block_stop();
	if (PE_parse_boot_argn("adreno_return", &only, sizeof(only)) && only) {
		printf("adreno: over; back to the loader (adreno_return)\n");
		loader_return();
	}
	printf("adreno: over; the system goes on starting\n");
}

/* =====================================================================================================================
 * SDM845 Adreno 630 (OnePlus 6T / fajita)
 * ===================================================================================================================== */
#include <console/video_console.h>
extern struct vc_info vinfo;
extern kern_return_t thread_terminate(thread_t thread);

static bool
is_sdm845(void)
{
	uint64_t midr = __builtin_arm_rsr64("MIDR_EL1");
	uint32_t impl = (uint32_t)(midr >> 24) & 0xff;
	uint32_t part = (uint32_t)(midr >> 4) & 0xfff;

	return (impl == 0x51 && (part == 0x802 || part == 0x803)) || PE_state.video.v_baseAddr == 0x9d400000UL;
}
#undef CBCR_ENABLE
#undef CBCR_OFF
#undef CMD_DB_PHYS
#undef CMD_DB_SIZE
#undef GMU_DTCM
#undef GMU_ITCM
#undef GMU_STREAM
#undef GMU_TCM_SIZE
#undef GMU_WORD
#undef GPUCC_CXO_CBCR
#undef GPUCC_CX_GDSCR
#undef GPUCC_CX_GMU_CBCR
#undef GPUCC_GX_GDSCR
#undef HFI_QUEUE_WORDS
#undef PTE_ACCESSED
#undef PTE_ADDRESS
#undef PTE_GMU
#undef PTE_NOT_GLOBAL
#undef PTE_PAGE
#undef PTE_SHARED
#undef PTE_TABLE
#undef SMMU_CBA2R
#undef SMMU_CBAR
#undef SMMU_S2CR
#undef SMMU_SCR0
#undef SMMU_SGFSR
#undef SMMU_SMR
#undef SMMU_SMR_VALID
#undef STEPS
/* ---- the global clock controller ----------------------------------------------------------------- */

#define GCC_PHYS                0x00100000UL
#define GCC_SIZE                0x001f0000UL
#define CBCR_OFF                (1u << 31)      /* the branch is off */
#define GCC_APPS_VOTE_0         0x52004         /* the apps processor's enables: GPLL0 to the GPU at bit 15, its /2 at 16 */

static vm_offset_t a630_gcc;

static const struct {
	const char *name;
	uint32_t reg;
} gcc_branches[] = {
	{ "gcc_gpu_cfg_ahb_clk", 0x71004 },             /* the GPU's register bus: GPUCC and the GPU block need it */
	{ "gcc_gpu_memnoc_gfx_clk", 0x7100c },
	{ "gcc_gpu_snoc_dvm_gfx_clk", 0x71018 },
	{ "gcc_gpu_iref_clk", 0x8c010 },
	{ "gcc_gpu_vs_clk", 0x7a04c },
	{ "gcc_ddrss_gpu_axi_clk", 0x44038 },
};
#define GCC_GPU_CFG_AHB         0x71004

static bool
step_gcc(void)
{
	uint32_t votes;
	bool ahb_on = false;

	a630_gcc = ml_io_map(GCC_PHYS, GCC_SIZE);
	for (unsigned i = 0; i < sizeof(gcc_branches) / sizeof(gcc_branches[0]); i++) {
		uint32_t v = rd(a630_gcc + gcc_branches[i].reg);

		printf("mi8gpu: %-26s %#07x = %#010x: %s\n", gcc_branches[i].name, gcc_branches[i].reg, v, (v & CBCR_OFF) ? "OFF" : "on");
		if (gcc_branches[i].reg == GCC_GPU_CFG_AHB) {
			ahb_on = !(v & CBCR_OFF);
		}
	}
	votes = rd(a630_gcc + GCC_APPS_VOTE_0);
	printf("mi8gpu: apps votes %#x = %#010x: GPLL0 to the GPU %s, its /2 %s\n", GCC_APPS_VOTE_0, votes,
	    (votes & (1u << 15)) ? "voted" : "not voted", (votes & (1u << 16)) ? "voted" : "not voted");
	printf("mi8gpu: the GPU's register bus (gcc_gpu_cfg_ahb_clk) is %s\n", ahb_on ? "on" : "OFF: step 3 will not touch GPUCC");
	return true;
}

/* ---- RPMh's command database ----------------------------------------------------------------------- */

#define CMD_DB_PHYS             0x85fe0000UL    /* EXP-0067: where the boot loader left it on this phone */
#define CMD_DB_SIZE             0x20000UL

struct a630_cmd_db_slave {
	uint16_t id, header_offset, data_offset, count, version, reserved[3];
};
struct a630_cmd_db_header {
	uint32_t version;
	uint8_t magic[4];
	struct a630_cmd_db_slave slave[8];
	uint32_t checksum, reserved;
	uint8_t data[];
};
struct a630_cmd_db_entry {
	char id[8];
	uint32_t priority[2];
	uint32_t address;
	uint16_t length, offset;
};

/* The command database is mapped once: every ml_io_map() takes address space for good, and the window for it is small
 * (EXP-0127: the touch driver's start failed with kmem_alloc 16384 after a few more of them). */
static vm_offset_t
cmd_db_map(void)
{
	static vm_offset_t va;

	if (va == 0) {
		va = (vm_offset_t)ml_io_map(CMD_DB_PHYS, CMD_DB_SIZE);
	}
	return va;
}

static uint32_t
rpmh_address(const struct a630_cmd_db_header *db, const char *name)
{
	char id[8] = { 0 };

	strlcpy(id, name, sizeof(id));
	for (unsigned s = 0; s < 8; s++) {
		const struct a630_cmd_db_slave *slave = &db->slave[s];
		const struct a630_cmd_db_entry *entry = (const struct a630_cmd_db_entry *)(db->data + slave->header_offset);

		if (slave->id == 0 || slave->header_offset >= CMD_DB_SIZE - 0x1000 || slave->count > 512) {
			continue;
		}
		for (unsigned i = 0; i < slave->count; i++) {
			if (memcmp(entry[i].id, id, sizeof(id)) == 0) {
				return entry[i].address;
			}
		}
	}
	return 0;
}

static bool
step_rpmh(void)
{
	static const char *const names[] = { "cx.lvl", "mx.lvl", "gfx.lvl", "gmx.lvl", "ldoa17", "vddcx", "vddgfx" };
	const struct a630_cmd_db_header *db = (const struct a630_cmd_db_header *)cmd_db_map();

	if (db->magic[0] != 0xdb || db->magic[1] != 0x30 || db->magic[2] != 0x03 || db->magic[3] != 0x0c) {
		printf("mi8gpu: no command database at %#lx (magic %02x %02x %02x %02x)\n", CMD_DB_PHYS, db->magic[0], db->magic[1],
		    db->magic[2], db->magic[3]);
		return false;
	}
	for (unsigned i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
		uint32_t address = rpmh_address(db, names[i]);

		if (address != 0) {
			printf("mi8gpu: RPMh resource \"%s\" is at %#x\n", names[i], address);
		} else {
			printf("mi8gpu: RPMh knows no resource \"%s\"\n", names[i]);
		}
	}
	return true;
}

/* ---- the GPU's own clock controller ---------------------------------------------------------------- */

#define GPUCC_PHYS              0x05090000UL
#define GPUCC_SIZE              0x9000UL
#define GDSC_PWR_ON             (1u << 31)      /* GDSCR: the switch is on */

static vm_offset_t a630_gpucc;

static bool
a630_step_gpucc(void)
{
	static const struct {
		const char *name;
		uint32_t reg;
	} regs[] = {
		{ "GX GDSCR (gpu_gx_gdsc)", 0x100c },
		{ "CX GDSCR (gpu_cx_gdsc)", 0x106c },
		{ "gpu_cc_cx_gmu_clk CBCR", 0x1098 },
		{ "gpu_cc_cxo_clk CBCR", 0x109c },
		{ "GMU clock source RCG CMD", 0x1120 },
		{ "GMU clock source RCG CFG", 0x1124 },
		{ "CX GDSC hardware control", 0x1540 },
		{ "GX clamp IO control", 0x1508 },
	};
	vm_offset_t cc;

	if (rd(a630_gcc + GCC_GPU_CFG_AHB) & CBCR_OFF) {
		printf("mi8gpu: gcc_gpu_cfg_ahb_clk is off: GPUCC is not read (an access could hang the bus)\n");
		return false;
	}
	cc = a630_gpucc = ml_io_map(GPUCC_PHYS, GPUCC_SIZE);
	for (unsigned i = 0; i < sizeof(regs) / sizeof(regs[0]); i++) {
		uint32_t v = rd(cc + regs[i].reg);

		printf("mi8gpu: GPUCC %-26s %#06x = %#010x%s\n", regs[i].name, regs[i].reg, v,
		    (regs[i].reg == 0x100c || regs[i].reg == 0x106c) ? ((v & GDSC_PWR_ON) ? ": power ON" : ": power off") : "");
	}
	return true;
}


/* ---- step 4: the CX power switch ------------------------------------------------------------------- */

#define GPUCC_GX_GDSCR          0x100c
#define GPUCC_CX_GDSCR          0x106c
#define GPUCC_CX_GDSC_HWCTRL    0x1540          /* gpu_cx_gdsc's gds_hw_ctrl: where its status is read (bit 31 power on) */
#define GDSCR_SW_COLLAPSE       (1u << 0)
#define GDSCR_CLK_DIS_WAIT_MASK (0xfu << 12)
#define GDSCR_CLK_DIS_WAIT(x)   ((uint32_t)(x) << 12)
#define CX_CLK_DIS_WAIT_VAL     8               /* the device tree's qcom,clk-dis-wait-val */
#define GDSC_POLL_US            2000            /* gdsc.c: STATUS_POLL_TIMEOUT_US */

static bool cx_on;


/* Waits for the power-on bit in the hardware-control register to be `on`; returns whether it is. */
static bool
cx_wait(bool on)
{
	for (uint32_t waited = 0; waited <= GDSC_POLL_US; waited += 10) {
		if (!!(rd(a630_gpucc + GPUCC_CX_GDSC_HWCTRL) & GDSC_PWR_ON) == on) {
			return true;
		}
		sleep_us(10);
	}
	return false;
}

static bool
step_cx_on(void)
{
	uint32_t v;

	if (a630_gpucc == 0) {
		printf("mi8gpu: GPUCC was not read (step 3): the CX switch is not touched\n");
		return false;
	}
	v = rd(a630_gpucc + GPUCC_CX_GDSCR);
	printf("mi8gpu: CX GDSCR before: %#010x, hardware control %#010x\n", v, rd(a630_gpucc + GPUCC_CX_GDSC_HWCTRL));
	if (v & GDSC_PWR_ON) {
		printf("mi8gpu: the CX switch is already on: not touched\n");
		return false;
	}
	/* gdsc_init(): the delay of the clock-disable sequence from the device tree; then gdsc_toggle_logic(ON) */
	wr(a630_gpucc + GPUCC_CX_GDSCR, (v & ~GDSCR_CLK_DIS_WAIT_MASK) | GDSCR_CLK_DIS_WAIT(CX_CLK_DIS_WAIT_VAL));
	v = rd(a630_gpucc + GPUCC_CX_GDSCR);
	wr(a630_gpucc + GPUCC_CX_GDSCR, v & ~GDSCR_SW_COLLAPSE);
	sleep_us(1);    /* gdsc.c: the hardware controller takes about 8 XO cycles to update its status bit */
	cx_on = cx_wait(true);
	printf("mi8gpu: CX GDSCR after: %#010x, hardware control %#010x: the switch is %s\n", rd(a630_gpucc + GPUCC_CX_GDSCR),
	    rd(a630_gpucc + GPUCC_CX_GDSC_HWCTRL), cx_on ? "ON" : "STILL OFF (2 ms)");
	return cx_on;
}


/* ---- step 5: the clocks of the CX half ------------------------------------------------------------- */

#define GCC_GPU_MEMNOC_GFX      0x7100c
#define GCC_GPU_SNOC_DVM_GFX    0x71018
#define GPUCC_CX_GMU_CBCR       0x1098
#define GPUCC_CXO_CBCR          0x109c
#define GPUCC_GMU_RCG_CMD       0x1120
#define GPUCC_GMU_RCG_CFG       0x1124
#define CBCR_ENABLE             (1u << 0)
#define RCG_CMD_UPDATE          (1u << 0)
#define RCG_CMD_ROOT_EN         (1u << 1)       /* force the root on (parked clocks use it) */
#define RCG_CMD_ROOT_OFF        (1u << 31)
#define CX_GMU_CBCR_WAKE_SLEEP  ((0xfu << 8) | (0xfu << 4))     /* a630_gpucc-sdm845.c probe: recommended wakeup/sleep settings */

static bool gcc_memnoc_on, gcc_snoc_on, rcg_on, cxo_on, gmu_clk_on;

/* Enables a branch (bit 0) and waits for its status bit (31: off) to say it runs; the register is the branch's own. */
static bool
branch_enable(vm_offset_t base, uint32_t reg, const char *name)
{
	wr(base + reg, rd(base + reg) | CBCR_ENABLE);
	for (uint32_t waited = 0; waited <= 1000; waited += 5) {
		if (!(rd(base + reg) & CBCR_OFF)) {
			printf("mi8gpu: %s on: %#010x\n", name, rd(base + reg));
			return true;
		}
		sleep_us(5);
	}
	printf("mi8gpu: %s does not come on: %#010x\n", name, rd(base + reg));
	return false;
}

static void
branch_disable(vm_offset_t base, uint32_t reg, const char *name)
{
	wr(base + reg, rd(base + reg) & ~CBCR_ENABLE);
	sleep_us(10);
	printf("mi8gpu: %s off again: %#010x\n", name, rd(base + reg));
}

static bool
a630_step_clocks(void)
{
	uint32_t v;
	bool done;

	if (!cx_on) {
		printf("mi8gpu: the CX switch is off (step 4): the clocks are not touched\n");
		return false;
	}
	if (!(gcc_memnoc_on = branch_enable(a630_gcc, GCC_GPU_MEMNOC_GFX, "gcc_gpu_memnoc_gfx_clk")) ||
	    !(gcc_snoc_on = branch_enable(a630_gcc, GCC_GPU_SNOC_DVM_GFX, "gcc_gpu_snoc_dvm_gfx_clk"))) {
		return false;
	}
	/* the GMU's clock source: crystal, undivided (parent index 0, divider field 0), then the update bit */
	v = rd(a630_gpucc + GPUCC_GMU_RCG_CFG);
	wr(a630_gpucc + GPUCC_GMU_RCG_CFG, v & ~((7u << 8) | 0x1fu));
	wr(a630_gpucc + GPUCC_GMU_RCG_CMD, rd(a630_gpucc + GPUCC_GMU_RCG_CMD) | RCG_CMD_ROOT_EN | RCG_CMD_UPDATE);
	rcg_on = true;
	done = false;
	for (uint32_t waited = 0; waited <= 1000 && !done; waited += 5) {
		v = rd(a630_gpucc + GPUCC_GMU_RCG_CMD);
		done = !(v & RCG_CMD_UPDATE) && !(v & RCG_CMD_ROOT_OFF);
		if (!done) {
			sleep_us(5);
		}
	}
	printf("mi8gpu: GMU clock source: CMD %#010x CFG %#010x: %s\n", rd(a630_gpucc + GPUCC_GMU_RCG_CMD), rd(a630_gpucc + GPUCC_GMU_RCG_CFG),
	    done ? "updated, root on" : "NOT UPDATED");
	if (!done) {
		return false;
	}
	wr(a630_gpucc + GPUCC_CX_GMU_CBCR, (rd(a630_gpucc + GPUCC_CX_GMU_CBCR) & ~CX_GMU_CBCR_WAKE_SLEEP) | CX_GMU_CBCR_WAKE_SLEEP);
	return (cxo_on = branch_enable(a630_gpucc, GPUCC_CXO_CBCR, "gpu_cc_cxo_clk")) &&
	       (gmu_clk_on = branch_enable(a630_gpucc, GPUCC_CX_GMU_CBCR, "gpu_cc_cx_gmu_clk"));
}

/* ---- step 6: the GMU's registers --------------------------------------------------------------------- */

#define GMU_PHYS                0x0506a000UL
#define GMU_SIZE                0x30000UL
#define GMU_WORD(w)             ((w) * 4u)

static bool
step_gmu_registers(void)
{
	static const struct {
		const char *name;
		uint32_t word;
	} regs[] = {
		{ "GMU_CM3_SYSRESET", 0x5000 },
		{ "GMU_CM3_BOOT_CONFIG", 0x5001 },
		{ "GMU_CM3_FW_INIT_RESULT", 0x501c },
		{ "GMU_CM3_CFG", 0x502d },
		{ "GMU_CX_GMU_POWER_COUNTER_ENABLE", 0x5040 },
		{ "GMU_GMU_PWR_COL_KEEPALIVE", 0x50c3 },
		{ "GMU_RPMH_CTRL", 0x50e8 },
		{ "GMU_HFI_CTRL_STATUS", 0x5180 },
		{ "GMU_GENERAL_0", 0x51c5 },
	};
	vm_offset_t gmu;
	uint32_t first, second, high;
	uint64_t start, now, ns;

	if (!gmu_clk_on) {
		printf("mi8gpu: the GMU's clock is not running (step 5): the GMU is not read\n");
		return false;
	}
	gmu = ml_io_map(GMU_PHYS, GMU_SIZE);
	for (unsigned i = 0; i < sizeof(regs) / sizeof(regs[0]); i++) {
		printf("mi8gpu: GMU %-34s word %#06x (offset %#07x) = %#010x\n", regs[i].name, regs[i].word, GMU_WORD(regs[i].word),
		    rd(gmu + GMU_WORD(regs[i].word)));
	}
	first = rd(gmu + GMU_WORD(0x5088));
	start = mach_absolute_time();
	sleep_us(1000);
	second = rd(gmu + GMU_WORD(0x5088));
	now = mach_absolute_time();
	high = rd(gmu + GMU_WORD(0x5089));
	absolutetime_to_nanoseconds(now - start, &ns);
	printf("mi8gpu: GMU always-on counter: %u then %u (high word %u) over %llu us: %llu kHz\n", first, second, high, ns / 1000,
	    ns ? (uint64_t)(second - first) * 1000000 / ns : 0);
	return second != first;
}

/* ---- a630_steps 7 and 8: the GPU's SMMU ------------------------------------------------------------------ */

#define SMMU_PHYS               0x05040000UL
#define SMMU_SIZE               0x10000UL
/* the global register space 0 (ARM SMMU architecture 2.0; the layout Linux's arm-a630_smmu.h has) */
#define SMMU_SCR0               0x000
#define SMMU_SCR1               0x004
#define SMMU_SCR2               0x008
#define SMMU_SACR               0x010
#define SMMU_ID0                0x020
#define SMMU_ID1                0x024
#define SMMU_ID2                0x028
#define SMMU_ID7                0x03c
#define SMMU_SGFSR              0x048
#define SMMU_SGFSYNR0           0x050
#define SMMU_SMR(n)             (0x800 + 4 * (n))
#define SMMU_S2CR(n)            (0xc00 + 4 * (n))
/* register space 1: the context banks' attributes */
#define SMMU_GR1                0x1000
#define SMMU_CBAR(n)            (SMMU_GR1 + 4 * (n))
#define SMMU_CBA2R(n)           (SMMU_GR1 + 0x800 + 4 * (n))
/* one context bank (page n of the second half) */
#define CB_SCTLR                0x00
#define CB_TCR2                 0x10
#define CB_TTBR0_LO             0x20
#define CB_TTBR0_HI             0x24
#define CB_TCR                  0x30
#define CB_CONTEXTIDR           0x34
#define CB_MAIR0                0x38
#define CB_FSR                  0x58
#define CB_FSYNR0               0x68

static vm_offset_t a630_smmu;
static uint32_t smmu_pages_cb_base;     /* where the context banks start, from the base */
static uint32_t smmu_page_size = 0x1000, smmu_num_cb, smmu_num_smr, smmu_id0;

static bool
step_smmu_global(void)
{
	uint32_t id0, id1;

	if (!cx_on || !gcc_memnoc_on) {
		printf("mi8gpu: the CX switch or the GPU's memory clock is off (a630_steps 4, 5): the SMMU is not touched\n");
		return false;
	}
	a630_smmu = ml_io_map(SMMU_PHYS, SMMU_SIZE);
	id0 = rd(a630_smmu + SMMU_ID0);
	id1 = rd(a630_smmu + SMMU_ID1);
	smmu_id0 = id0;
	printf("mi8gpu: SMMU sCR0 %#010x sCR1 %#010x sCR2 %#010x sACR %#010x\n", rd(a630_smmu + SMMU_SCR0), rd(a630_smmu + SMMU_SCR1),
	    rd(a630_smmu + SMMU_SCR2), rd(a630_smmu + SMMU_SACR));
	printf("mi8gpu: SMMU ID0 %#010x ID1 %#010x ID2 %#010x ID7 %#010x (architecture %u.%u)\n", id0, id1, rd(a630_smmu + SMMU_ID2),
	    rd(a630_smmu + SMMU_ID7), (rd(a630_smmu + SMMU_ID7) >> 4) & 15, rd(a630_smmu + SMMU_ID7) & 15);
	printf("mi8gpu: SMMU global fault status sGFSR %#010x sGFSYNR0 %#010x\n", rd(a630_smmu + SMMU_SGFSR), rd(a630_smmu + SMMU_SGFSYNR0));
	smmu_num_smr = id0 & 0xff;
	smmu_num_cb = id1 & 0xff;
	smmu_page_size = (id1 & (1u << 31)) ? 0x10000 : 0x1000;
	/* arm-a630_smmu.h: the context banks start after 2^(NUMPAGENDXB+1) pages (ARM_SMMU_CB). EXP-0083: a /2 here read the
	 * implementation's pages in between (0x5044000), and that read never came back. The device tree's gpu-offset
	 * 0x48000 is 0x5040000 + 0x8000, which this gives for NUMPAGENDXB = 2. */
	smmu_pages_cb_base = (1u << (((id1 >> 28) & 7) + 1)) * smmu_page_size;
	if (smmu_pages_cb_base + smmu_page_size * smmu_num_cb > SMMU_SIZE) {
		printf("mi8gpu: the context banks would lie outside the SMMU's registers (%#x + %u pages): stopping\n", smmu_pages_cb_base, smmu_num_cb);
		return false;
	}
	printf("mi8gpu: SMMU: %u stream-mapping entries, %u context banks, page size %u, context banks from %#x (stage 1 %s, stage 2 %s, "
	    "stream matching %s, address translation operations %s)\n",
	    smmu_num_smr, smmu_num_cb, smmu_page_size, smmu_pages_cb_base, (id0 & (1u << 30)) ? "yes" : "no",
	    (id0 & (1u << 29)) ? "yes" : "no", (id0 & (1u << 27)) ? "yes" : "no", (id0 & (1u << 26)) ? "NO" : "yes");
	printf("mi8gpu: SMMU: unmatched streams %s (sCR0.USFCFG %u)\n", (rd(a630_smmu + SMMU_SCR0) & (1u << 10)) ? "FAULT" : "pass",
	    (rd(a630_smmu + SMMU_SCR0) >> 10) & 1);
	for (uint32_t n = 0; n < smmu_num_smr && n < 64; n++) {
		uint32_t smr = rd(a630_smmu + SMMU_SMR(n)), s2cr = rd(a630_smmu + SMMU_S2CR(n));

		if ((smr & (1u << 31)) || s2cr != 0) {
			printf("mi8gpu: SMMU stream entry %2u: SMR %#010x (id %#x mask %#x%s) S2CR %#010x (type %u, context bank %u)\n", n, smr,
			    smr & 0x7fff, (smr >> 16) & 0x7fff, (smr & (1u << 31)) ? ", valid" : "", s2cr, (s2cr >> 16) & 3, s2cr & 0xff);
		}
	}
	return true;
}

static bool
step_smmu_contexts(void)
{
	if (a630_smmu == 0) {
		printf("mi8gpu: the SMMU was not read (step 7)\n");
		return false;
	}
	unsigned used = 0;

	for (uint32_t n = 0; n < smmu_num_cb && n < 32; n++) {
		uint32_t cbar = rd(a630_smmu + SMMU_CBAR(n));
		vm_offset_t cb = a630_smmu + smmu_pages_cb_base + smmu_page_size * n;

		if (cbar == 0 && rd(cb + CB_SCTLR) == 0) {
			continue;
		}
		used++;
		printf("mi8gpu: SMMU context bank %u: CBAR %#010x CBA2R %#010x; SCTLR %#010x TTBR0 %#010x%08x TCR %#010x TCR2 %#010x "
		    "MAIR0 %#010x FSR %#010x\n", n, cbar, rd(a630_smmu + SMMU_CBA2R(n)), rd(cb + CB_SCTLR), rd(cb + CB_TTBR0_HI),
		    rd(cb + CB_TTBR0_LO), rd(cb + CB_TCR), rd(cb + CB_TCR2), rd(cb + CB_MAIR0), rd(cb + CB_FSR));
	}
	printf("mi8gpu: SMMU: %u of %u context banks are in use (CBAR or SCTLR not zero)\n", used, smmu_num_cb);
	return true;
}

/* ---- a630_steps 9 and 10: the GMU's memory ------------------------------------------------------------------ */

#define GMU_ITCM                GMU_WORD(0xc00)         /* a6xx_gmu.xml GMU_CM3_ITCM_START 0x1b400, less the 0x1a800 of the GMU's place */
#define GMU_DTCM                GMU_WORD(0x1c00)        /* GMU_CM3_DTCM_START 0x1c400; 16 KB after the instruction memory's start */
#define GMU_TCM_SIZE            0x8000u                 /* legacy: one image of 32 KB, a6xx_gmu_fw_load() */

static vm_offset_t gmu_base;

static bool
step_gmu_tcm_test(void)
{
	static const uint32_t pattern[2] = { 0xa5a5a5a5u, 0x5a5a5a5au };
	static const uint32_t offsets[2] = { GMU_ITCM, GMU_DTCM };
	static const char *const names[2] = { "instruction memory", "data memory" };
	bool good = true;

	if (!gmu_clk_on) {
		printf("mi8gpu: the GMU's clock is not running (step 5): its memory is not touched\n");
		return false;
	}
	gmu_base = ml_io_map(GMU_PHYS, GMU_SIZE);
	if (rd(gmu_base + GMU_WORD(0x5000)) != 1) {
		printf("mi8gpu: the GMU's processor is not held in reset (GMU_CM3_SYSRESET %#x): its memory is not touched\n",
		    rd(gmu_base + GMU_WORD(0x5000)));
		return false;
	}
	for (int m = 0; m < 2; m++) {
		uint32_t old[2], back[2];

		old[0] = rd(gmu_base + offsets[m]);
		old[1] = rd(gmu_base + offsets[m] + 4);
		wr(gmu_base + offsets[m], pattern[0]);
		wr(gmu_base + offsets[m] + 4, pattern[1]);
		back[0] = rd(gmu_base + offsets[m]);
		back[1] = rd(gmu_base + offsets[m] + 4);
		wr(gmu_base + offsets[m], old[0]);
		wr(gmu_base + offsets[m] + 4, old[1]);
		printf("mi8gpu: GMU %s (offset %#x): was %#010x %#010x; wrote %#010x %#010x, read back %#010x %#010x: %s; restored %#010x %#010x\n",
		    names[m], offsets[m], old[0], old[1], pattern[0], pattern[1], back[0], back[1],
		    (back[0] == pattern[0] && back[1] == pattern[1]) ? "same" : "DIFFERENT", rd(gmu_base + offsets[m]),
		    rd(gmu_base + offsets[m] + 4));
		good = good && back[0] == pattern[0] && back[1] == pattern[1];
	}
	return good;
}

static bool
a630_step_gmu_firmware(void)
{
	uint64_t size = 0;
	const uint8_t *fw;
	uint32_t wrong = 0, sum = 0, first_wrong = 0;

	if (gmu_base == 0) {
		printf("mi8gpu: the GMU's memory was not tried (step 9)\n");
		return false;
	}
	fw = image_file("fw", "a630_gmu.bin", &size);
	if (fw == NULL) {
		printf("mi8gpu: the small image has no fw/a630_gmu.bin: stopping\n");
		return false;
	}
	printf("mi8gpu: fw/a630_gmu.bin: %llu bytes, first words %08x %08x %08x %08x\n", size, ((const uint32_t *)fw)[0],
	    ((const uint32_t *)fw)[1], ((const uint32_t *)fw)[2], ((const uint32_t *)fw)[3]);
	if (size == 0 || size > GMU_TCM_SIZE || (size & 3)) {
		printf("mi8gpu: that is not a size the GMU's memory takes (up to %#x, whole words): stopping\n", GMU_TCM_SIZE);
		return false;
	}
	for (uint32_t i = 0; i < size / 4; i++) {
		wr(gmu_base + GMU_ITCM + 4 * i, ((const uint32_t *)fw)[i]);
		sum += ((const uint32_t *)fw)[i];
	}
	for (uint32_t i = 0; i < size / 4; i++) {
		if (rd(gmu_base + GMU_ITCM + 4 * i) != ((const uint32_t *)fw)[i]) {
			if (wrong++ == 0) {
				first_wrong = i;
			}
		}
	}
	printf("mi8gpu: the firmware is in the GMU's memory (word sum %#010x): %u of %llu words read back wrong%s\n", sum, wrong,
	    size / 4, wrong ? "" : " -- all of it is as written");
	if (wrong) {
		printf("mi8gpu: the first wrong word is %u: %#010x, should be %#010x\n", first_wrong,
		    rd(gmu_base + GMU_ITCM + 4 * first_wrong), ((const uint32_t *)fw)[first_wrong]);
	}
	return wrong == 0;
}

/* ---- step 11: the RSC and the PDC (the GPU's RPMh sequencer) ----------------------------------------- */

#define PDC_PHYS                0x0b280000UL    /* sdm845.dtsi "gmu_pdc": the PDC's registers for the GPU's domain */
#define PDC_SEQ_PHYS            0x0b480000UL    /* "gmu_pdc_seq": the PDC's sequencer memory */
#define PDC_SIZE                0x10000UL
#define RSCC_OFFSET             0x23000u        /* a6xx_gmu.c: gmu->rscc = gmu->mmio + 0x23000 for a630 */

enum { RS_RSCC, RS_PDC, RS_SEQ };

/*
 * a6xx_gmu_rpmh_init() of Linux 7.2.10, the path for a630 (not a618/a640 family, not a619, not a650 family: the PDC's
 * sequencer is loaded by us, pdc_address_offset 0x30080, TCS3 command 1 data 3). The offsets are the register's word
 * offsets in its own region (Linux's gmu_write_rscc()/pdc_write() shift them left by two).
 */
static struct rs_write {
	uint8_t region;
	uint16_t word;
	const char *name;
	uint32_t value;
	uint32_t old;
} rs_writes[] = {
	{ RS_RSCC, 0x0004, "RSC_STATUS0_DRV0", 1u << 24, 0 },
	{ RS_RSCC, 0x000b, "RSCC_PDC_SLAVE_ID_DRV0", 1, 0 },
	{ RS_RSCC, 0x000e, "RSCC_HIDDEN_TCS_CMD0_DATA", 0, 0 },
	{ RS_RSCC, 0x000d, "RSCC_HIDDEN_TCS_CMD0_ADDR", 0, 0 },
	{ RS_RSCC, 0x0010, "RSCC_HIDDEN_TCS_CMD0_DATA+2", 0, 0 },
	{ RS_RSCC, 0x000f, "RSCC_HIDDEN_TCS_CMD0_ADDR+2", 0, 0 },
	{ RS_RSCC, 0x0012, "RSCC_HIDDEN_TCS_CMD0_DATA+4", 0x80000000u, 0 },
	{ RS_RSCC, 0x0011, "RSCC_HIDDEN_TCS_CMD0_ADDR+4", 0, 0 },
	{ RS_RSCC, 0x0100, "RSCC_OVERRIDE_START_ADDR", 0, 0 },
	{ RS_RSCC, 0x0008, "RSCC_PDC_SEQ_START_ADDR", 0x4520, 0 },
	{ RS_RSCC, 0x0009, "RSCC_PDC_MATCH_VALUE_LO", 0x4510, 0 },
	{ RS_RSCC, 0x000a, "RSCC_PDC_MATCH_VALUE_HI", 0x4514, 0 },
	{ RS_RSCC, 0x0180, "RSCC_SEQ_MEM_0_DRV0", 0xa7a506a0u, 0 },
	{ RS_RSCC, 0x0181, "RSCC_SEQ_MEM_0_DRV0+1", 0xa1e6a6e7u, 0 },
	{ RS_RSCC, 0x0182, "RSCC_SEQ_MEM_0_DRV0+2", 0xa2e081e1u, 0 },
	{ RS_RSCC, 0x0183, "RSCC_SEQ_MEM_0_DRV0+3", 0xe9a982e2u, 0 },
	{ RS_RSCC, 0x0184, "RSCC_SEQ_MEM_0_DRV0+4", 0x0020e8a8u, 0 },
	{ RS_SEQ, 0x0000, "PDC_GPU_SEQ_MEM_0", 0xfebea1e1u, 0 },
	{ RS_SEQ, 0x0001, "PDC_GPU_SEQ_MEM_0+1", 0xa5a4a3a2u, 0 },
	{ RS_SEQ, 0x0002, "PDC_GPU_SEQ_MEM_0+2", 0x8382a6e0u, 0 },
	{ RS_SEQ, 0x0003, "PDC_GPU_SEQ_MEM_0+3", 0xbce3e284u, 0 },
	{ RS_SEQ, 0x0004, "PDC_GPU_SEQ_MEM_0+4", 0x002081fcu, 0 },
	{ RS_PDC, 0x1573, "PDC_GPU_TCS1_CMD_ENABLE_BANK", 7, 0 },
	{ RS_PDC, 0x1574, "PDC_GPU_TCS1_CMD_WAIT_FOR_CMPL_BANK", 0, 0 },
	{ RS_PDC, 0x1572, "PDC_GPU_TCS1_CONTROL", 0, 0 },
	{ RS_PDC, 0x1575, "PDC_GPU_TCS1_CMD0_MSGID", 0x10108, 0 },
	{ RS_PDC, 0x1576, "PDC_GPU_TCS1_CMD0_ADDR", 0x30010, 0 },
	{ RS_PDC, 0x1577, "PDC_GPU_TCS1_CMD0_DATA", 1, 0 },
	{ RS_PDC, 0x1579, "PDC_GPU_TCS1_CMD0_MSGID+4", 0x10108, 0 },
	{ RS_PDC, 0x157a, "PDC_GPU_TCS1_CMD0_ADDR+4", 0x30000, 0 },
	{ RS_PDC, 0x157b, "PDC_GPU_TCS1_CMD0_DATA+4", 0, 0 },
	{ RS_PDC, 0x157d, "PDC_GPU_TCS1_CMD0_MSGID+8", 0x10108, 0 },
	{ RS_PDC, 0x157e, "PDC_GPU_TCS1_CMD0_ADDR+8", 0x30080, 0 },
	{ RS_PDC, 0x157f, "PDC_GPU_TCS1_CMD0_DATA+8", 0, 0 },
	{ RS_PDC, 0x15d7, "PDC_GPU_TCS3_CMD_ENABLE_BANK", 7, 0 },
	{ RS_PDC, 0x15d8, "PDC_GPU_TCS3_CMD_WAIT_FOR_CMPL_BANK", 0, 0 },
	{ RS_PDC, 0x15d6, "PDC_GPU_TCS3_CONTROL", 0, 0 },
	{ RS_PDC, 0x15d9, "PDC_GPU_TCS3_CMD0_MSGID", 0x10108, 0 },
	{ RS_PDC, 0x15da, "PDC_GPU_TCS3_CMD0_ADDR", 0x30010, 0 },
	{ RS_PDC, 0x15db, "PDC_GPU_TCS3_CMD0_DATA", 2, 0 },
	{ RS_PDC, 0x15dd, "PDC_GPU_TCS3_CMD0_MSGID+4", 0x10108, 0 },
	{ RS_PDC, 0x15de, "PDC_GPU_TCS3_CMD0_ADDR+4", 0x30000, 0 },
	{ RS_PDC, 0x15df, "PDC_GPU_TCS3_CMD0_DATA+4", 3, 0 },
	{ RS_PDC, 0x15e1, "PDC_GPU_TCS3_CMD0_MSGID+8", 0x10108, 0 },
	{ RS_PDC, 0x15e2, "PDC_GPU_TCS3_CMD0_ADDR+8", 0x30080, 0 },
	{ RS_PDC, 0x15e3, "PDC_GPU_TCS3_CMD0_DATA+8", 3, 0 },
	{ RS_PDC, 0x1148, "PDC_GPU_SEQ_START_ADDR", 0, 0 },
	{ RS_PDC, 0x1140, "PDC_GPU_ENABLE_PDC", 0x80000001u, 0 },
};
#define RS_COUNT ((uint32_t)(sizeof(rs_writes) / sizeof(rs_writes[0])))

static vm_offset_t rs_region[3];
static uint32_t rs_written;     /* how many table entries need restoring */
static bool rs_saved;
static uint32_t rs_old_enable;

static vm_offset_t
rs_address(const struct rs_write *w)
{
	return rs_region[w->region] + 4u * w->word;
}

/*
 * Which bits of a register read back as written. EXP-0087: the three RSCC_HIDDEN_TCS_CMD0_ADDR words read back
 * 0x822045xx whatever is written (they follow the match values), and the PDC's CMD0_MSGID does not keep bit 3 (0x10108
 * reads 0x10100). Linux writes them the same way.
 */
static uint32_t
rs_mask(const struct rs_write *w)
{
	if (w->region == RS_RSCC && (w->word == 0x000d || w->word == 0x000f || w->word == 0x0011)) {
		return 0;
	}
	if (w->region == RS_PDC && (w->word == 0x1575 || w->word == 0x1579 || w->word == 0x157d || w->word == 0x15d9 ||
	    w->word == 0x15dd || w->word == 0x15e1)) {
		return ~0x8u;
	}
	return ~0u;
}

static bool
step_rsc_pdc(void)
{
	uint32_t different = 0;

	if (gmu_base == 0 || !gmu_clk_on) {
		printf("mi8gpu: the GMU's registers are not mapped or its clock is not running: the RSC is not touched\n");
		return false;
	}
	rs_region[RS_RSCC] = gmu_base + RSCC_OFFSET;
	printf("mi8gpu: RSC at GMU+%#x: RSC_STATUS0_DRV0 %#010x, SEQ_BUSY_DRV0 %#010x, SEQ_START %#010x\n", RSCC_OFFSET,
	    rd(rs_region[RS_RSCC] + 4 * 0x4), rd(rs_region[RS_RSCC] + 4 * 0x101), rd(rs_region[RS_RSCC] + 4 * 0x8));
	printf("mi8gpu: mapping the PDC at %#lx and its sequencer memory at %#lx\n", PDC_PHYS, PDC_SEQ_PHYS);
	rs_region[RS_PDC] = ml_io_map(PDC_PHYS, PDC_SIZE);
	rs_region[RS_SEQ] = ml_io_map(PDC_SEQ_PHYS, PDC_SIZE);
	printf("mi8gpu: PDC: ENABLE_PDC %#010x\n", rd(rs_region[RS_PDC] + 4 * 0x1140));
	printf("mi8gpu: PDC: SEQ_START_ADDR %#010x, TCS1 CONTROL %#010x, TCS3 CONTROL %#010x\n",
	    rd(rs_region[RS_PDC] + 4 * 0x1148), rd(rs_region[RS_PDC] + 4 * 0x1572), rd(rs_region[RS_PDC] + 4 * 0x15d6));
	printf("mi8gpu: PDC sequencer memory: %#010x %#010x %#010x %#010x %#010x\n", rd(rs_region[RS_SEQ]),
	    rd(rs_region[RS_SEQ] + 4), rd(rs_region[RS_SEQ] + 8), rd(rs_region[RS_SEQ] + 12), rd(rs_region[RS_SEQ] + 16));

	/* A previous interrupted run may leave PDC enabled. Never edit its live tables. */
	if (rd(gmu_base + 4 * 0x5000) != 1 || (rd(a630_gpucc + GPUCC_GX_GDSCR) & (GDSC_PWR_ON | GDSCR_SW_COLLAPSE)) != GDSCR_SW_COLLAPSE ||
	    rd(rs_region[RS_RSCC] + 4 * 0x101) != 0) {
		printf("mi8gpu: RSC/PDC not idle with GMU reset/GX off; no programming\n");
		return false;
	}
	for (uint32_t i = 0; i < RS_COUNT; i++) {
		rs_writes[i].old = rd(rs_address(&rs_writes[i]));
	}
	rs_old_enable = rd(rs_region[RS_PDC] + 4 * 0x1140);
	rs_saved = true;
	wr(rs_region[RS_PDC] + 4 * 0x1140, rs_old_enable & ~1u);
	__asm__ volatile ("dsb sy" ::: "memory");
	printf("mi8gpu: PDC disabled for programming: %#010x (entry %#010x)\n",
	    rd(rs_region[RS_PDC] + 4 * 0x1140), rs_old_enable);
	if (rd(rs_region[RS_PDC] + 4 * 0x1140) & 1u) {
		return false;
	}
	for (uint32_t i = 0; i < RS_COUNT; i++) {
		struct rs_write *w = &rs_writes[i];
		uint32_t back;

		wr(rs_address(w), w->value);
		rs_written = i + 1;
		back = rd(rs_address(w));
		bool same = ((back ^ w->value) & rs_mask(w)) == 0;

		if (!same) {
			different++;
		}
		printf("mi8gpu:   %-40s was %#010x, wrote %#010x, read back %#010x%s\n", w->name, w->old, w->value, back,
		    same ? (back == w->value ? "" : "  (bits the hardware keeps fixed)") : "  DIFFERENT");
	}
	printf("mi8gpu: RSC after: RSC_STATUS0_DRV0 %#010x, SEQ_BUSY_DRV0 %#010x\n", rd(rs_region[RS_RSCC] + 4 * 0x4),
	    rd(rs_region[RS_RSCC] + 4 * 0x101));
	return different == 0;
}

static bool
rsc_pdc_restore(void)
{
	uint32_t count = rs_written, different = 0;

	if (!rs_saved) {
		return true;
	}
	wr(rs_region[RS_PDC] + 4 * 0x1140, rd(rs_region[RS_PDC] + 4 * 0x1140) & ~1u);
	__asm__ volatile ("dsb sy" ::: "memory");
	printf("mi8gpu: PDC disabled for restoration: %#010x\n", rd(rs_region[RS_PDC] + 4 * 0x1140));
	if (rd(rs_region[RS_PDC] + 4 * 0x1140) & 1u) {
		printf("mi8gpu: PDC did not disable; tables not changed\n");
		return false;
	}
	while (rs_written > 0) {
		struct rs_write *w = &rs_writes[--rs_written];
		if (!(w->region == RS_PDC && w->word == 0x1140)) {
			wr(rs_address(w), w->old);
		}
	}
	__asm__ volatile ("dsb sy" ::: "memory");
	wr(rs_region[RS_PDC] + 4 * 0x1140, rs_old_enable);
	__asm__ volatile ("dsb sy" ::: "memory");
	for (uint32_t i = 0; i < count; i++) {
		struct rs_write *w = &rs_writes[i];
		uint32_t back = rd(rs_address(w));
		if ((back ^ w->old) & rs_mask(w)) {
			printf("mi8gpu: RSC/PDC restore mismatch %s: wanted %#010x got %#010x\n", w->name, w->old, back);
			different++;
		}
	}
	if (rd(rs_region[RS_PDC] + 4 * 0x1140) != rs_old_enable) {
		different++;
	}
	printf("mi8gpu: RSC/PDC restoration %s (%u table entries, fixed-bit masks); ENABLE_PDC %#010x\n",
	    different ? "FAIL" : "PASS", count, rd(rs_region[RS_PDC] + 4 * 0x1140));
	rs_saved = false;
	return different == 0;
}

/* ---- step 12: the GMU's address space in the SMMU --------------------------------------------------------- */

/*
 * The GMU's processor reaches memory through the SMMU as stream 5 (dt: gmu_kernel iommus 5; Linux sdm845.dtsi
 * "iommus = <&adreno_smmu 5>"). Linux (a6xx_gmu_memory_probe/alloc) maps for a630 a 4 KB "dummy" page at
 * 0x60000000 and then the 16 KB "debug", "log" and "hfi" regions upward from 0x60001000, in tables of 4 KB pages.
 * Here: one context bank (2, retained from EXP-0088; Linux reserves bank 0 for the 3D core), three levels of 4K pages, 39 bits, the stream
 * programmed into entry 0 of the stream table, memory of ours behind each region. The SMMU's own address translation
 * (ATOS, ID0.ATOSNS = 0) asks it what it makes of an address, so no GMU is needed to see it work. Formats and order:
 * Linux drivers/iommu/io-pgtable-arm.c, arm-a630_smmu.c; the values of the registers are those of the upstream (a660)
 * driver of this project, which Linux's arm-a630_smmu produces for a 4 KB-page stage 1 context too.
 */
#define GMU_CTX                 2u
#define GMU_STREAM              5u
#define GMU_STREAM_MASK         0x400u
#define GMU_SMR_ENTRY           0u

#define PTE_TABLE               3ull
#define PTE_PAGE                3ull
#define PTE_SHARED              (2ull << 8)
#define PTE_ACCESSED            (1ull << 10)
#define PTE_NOT_GLOBAL          (1ull << 11)
#define PTE_ADDRESS             0x0000fffffffff000ull
#define PTE_GMU                 (PTE_SHARED | PTE_ACCESSED | PTE_NOT_GLOBAL)    /* memory attribute 0: not cached */

#define SMMU_SMR_VALID          (1u << 31)
#define CBAR_STAGE_1            (1u << 16 | 3u << 8 | 0xfu << 12)       /* our tables alone decide; weakest defaults */
#define CBA2R_64_BIT            1u
#define CB_TLBIASID             0x610
#define CB_TLBSYNC              0x7f0
#define CB_TLBSTATUS            0x7f4
#define CB_PAR                  0x50
#define CB_ATS1PR               0x800
#define CB_ATSR                 0x8f0
#define CB_TTBR1_LO             0x28
#define CB_TTBR1_HI             0x2c
#define CB_MAIR1                0x3c
#define CB_FAR_LO               0x60
#define SCTLR_ON                (1u << 0 | 1u << 1 | 1u << 2 | 1u << 5 | 1u << 12)      /* on; faults recorded, no interrupt */
#define TCR_39_BITS             (25u | 1u << 8 | 1u << 10 | 3u << 12 | 1u << 23)        /* one table of 4K pages */
#define TCR2_36_BITS            (1u | 1u << 4 | 7u << 15)       /* 36 bits of physical address, 16 of context tag */
#define MAIR0_LINUX             0xf404ff44u     /* attribute 0 not cached, 1 cached, 2 device */
#define FSR_ALL                 0xc00001feu

static struct gmu_region {
	const char *name;
	uint64_t address;               /* the GMU's */
	uint32_t size;
	vm_offset_t memory;             /* ours: one kernel page each */
} gmu_regions[] = {
	{ "dummy", 0x60000000ull, 0x1000, 0 },
	{ "debug", 0x60001000ull, 0x4000, 0 },
	{ "log", 0x60005000ull, 0x4000, 0 },
	{ "hfi", 0x60009000ull, 0x4000, 0 },
};
#define GMU_REGIONS ((uint32_t)(sizeof(gmu_regions) / sizeof(gmu_regions[0])))

static uint32_t smr_used;               /* the stream-matching entry the SMMU took */
static vm_offset_t gmu_tables;          /* one kernel page: three tables of 4 KB (levels 1 to 3; all regions lie in one 2 MB) */
static struct {
	bool saved;
	uint32_t smr, s2cr, cbar, cba2r, sctlr, tcr, tcr2, ttbr0_lo, ttbr0_hi, ttbr1_lo, ttbr1_hi, mair0, mair1;
} smmu_old;

static vm_offset_t
smmu_cb(uint32_t n)
{
	return a630_smmu + smmu_pages_cb_base + smmu_page_size * n;
}

/* The SMMU reads the tables from memory, not from this processor's cache; the GMU reads its regions from memory. */

/* A timeout is not evidence that an unmapped address was rejected. */
enum smmu_translation { SMMU_TIMEOUT = -1, SMMU_FAULT = 0, SMMU_TRANSLATED = 1 };
static enum smmu_translation
smmu_translate_in(uint32_t ctx, uint64_t iova, uint64_t *phys)
{
	vm_offset_t cb = smmu_cb(ctx);
	uint64_t par;

	*phys = 0;
	printf("mi8gpu: ATOS request %#llx at CB%u+0x800\n", iova, ctx);
	__asm__ volatile ("str %0, [%1]" : : "r" (iova & ~0xfffull), "r" (cb + CB_ATS1PR) : "memory");
	__asm__ volatile ("dsb sy");
	for (int i = 0; i < 100 && (rd(cb + CB_ATSR) & 1); i++) {
		sleep_us(10);
	}
	if (rd(cb + CB_ATSR) & 1) {
		printf("mi8gpu: ATOS TIMEOUT for %#llx\n", iova);
		return SMMU_TIMEOUT;
	}
	__asm__ volatile ("ldr %0, [%1]" : "=r" (par) : "r" (cb + CB_PAR) : "memory");
	printf("mi8gpu: ATOS result %#llx PAR %#llx\n", iova, par);
	if (par & 1) {
		printf("mi8gpu:   %#llx: the SMMU refuses it (PAR %#llx)\n", iova, par);
		return SMMU_FAULT;
	}
	*phys = par & PTE_ADDRESS;
	return SMMU_TRANSLATED;
}

static enum smmu_translation
smmu_translate(uint64_t iova, uint64_t *phys)
{
	return smmu_translate_in(GMU_CTX, iova, phys);
}

static void
gmu_smmu_free(void)
{
	for (uint32_t r = 0; r < GMU_REGIONS; r++) {
		if (gmu_regions[r].memory != 0) {
			kmem_free(kernel_map, gmu_regions[r].memory, PAGE_SIZE);
			gmu_regions[r].memory = 0;
		}
	}
	if (gmu_tables != 0) {
		kmem_free(kernel_map, gmu_tables, PAGE_SIZE);
		gmu_tables = 0;
	}
}

static void
a630_smmu_restore_s2cr(uint32_t entry, uint32_t old_s2cr)
{
	wr(a630_smmu + SMMU_S2CR(entry), old_s2cr);
	/* SDM845 arm-smmu-qcom.c: firmware ignores direct FAULT (0x200ff) writes on an
	 * inactive SMR and translates BYPASS+0xff (0x100ff) into 0x200ff. Only permit
	 * this encoding while SMR is verified invalid. */
	if (old_s2cr == 0x200ffu && rd(a630_smmu + SMMU_SMR(entry)) == 0 &&
	    rd(a630_smmu + SMMU_S2CR(entry)) != old_s2cr) {
		wr(a630_smmu + SMMU_S2CR(entry), 0x100ffu);
	}
}

static void
gmu_smmu_restore(void)
{
	vm_offset_t cb;

	if (!smmu_old.saved) {
		return;
	}
	cb = smmu_cb(GMU_CTX);
	wr(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY), 0);
	wr(cb + CB_SCTLR, 0);
	__asm__ volatile ("dsb sy");
	wr(cb + CB_TLBIASID, GMU_CTX);
	wr(cb + CB_TLBSYNC, 1);
	for (int i = 0; i < 100 && (rd(cb + CB_TLBSTATUS) & 1); i++) {
		sleep_us(10);
	}
	if (rd(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY)) != 0 || rd(cb + CB_SCTLR) != 0 ||
	    (rd(cb + CB_TLBSTATUS) & 1)) {
		printf("mi8gpu: SMMU RESTORE FAILED to stop translation; retaining memory\n");
		return;
	}
	a630_smmu_restore_s2cr(GMU_SMR_ENTRY, smmu_old.s2cr);
	wr(a630_smmu + SMMU_CBA2R(GMU_CTX), smmu_old.cba2r);
	wr(a630_smmu + SMMU_CBAR(GMU_CTX), smmu_old.cbar);
	printf("mi8gpu: put back CBAR: wrote %#010x, read %#010x\n", smmu_old.cbar, rd(a630_smmu + SMMU_CBAR(GMU_CTX)));
	wr(cb + CB_TCR, smmu_old.tcr);
	wr(cb + CB_TCR2, smmu_old.tcr2);
	wr(cb + CB_TTBR0_LO, smmu_old.ttbr0_lo);
	wr(cb + CB_TTBR0_HI, smmu_old.ttbr0_hi);
	wr(cb + CB_TTBR1_LO, smmu_old.ttbr1_lo);
	wr(cb + CB_TTBR1_HI, smmu_old.ttbr1_hi);
	wr(cb + CB_MAIR0, smmu_old.mair0);
	wr(cb + CB_MAIR1, smmu_old.mair1);
	wr(cb + CB_FSR, FSR_ALL);
	wr(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY), smmu_old.smr);
	wr(cb + CB_SCTLR, smmu_old.sctlr);
	printf("mi8gpu: put back S2CR: wrote %#010x, read %#010x\n", smmu_old.s2cr, rd(a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY)));
	smmu_old.saved = false;
	printf("mi8gpu: SMMU put back: entry %u SMR %#010x S2CR %#010x, context bank %u CBAR %#010x SCTLR %#010x\n", GMU_SMR_ENTRY,
	    rd(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY)), rd(a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY)), GMU_CTX, rd(a630_smmu + SMMU_CBAR(GMU_CTX)),
	    rd(cb + CB_SCTLR));
	const struct { vm_offset_t address; uint32_t expected; } restored[] = {
		{ a630_smmu + SMMU_SMR(GMU_SMR_ENTRY), smmu_old.smr },
		{ a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY), smmu_old.s2cr },
		{ a630_smmu + SMMU_CBAR(GMU_CTX), smmu_old.cbar },
		{ a630_smmu + SMMU_CBA2R(GMU_CTX), smmu_old.cba2r },
		{ cb + CB_SCTLR, smmu_old.sctlr }, { cb + CB_TCR, smmu_old.tcr },
		{ cb + CB_TCR2, smmu_old.tcr2 }, { cb + CB_TTBR0_LO, smmu_old.ttbr0_lo },
		{ cb + CB_TTBR0_HI, smmu_old.ttbr0_hi }, { cb + CB_TTBR1_LO, smmu_old.ttbr1_lo },
		{ cb + CB_TTBR1_HI, smmu_old.ttbr1_hi }, { cb + CB_MAIR0, smmu_old.mair0 },
		{ cb + CB_MAIR1, smmu_old.mair1 },
	};
	bool same = true;
	for (uint32_t i = 0; i < sizeof(restored) / sizeof(restored[0]); i++) {
		uint32_t back = rd(restored[i].address);
		if (back != restored[i].expected) {
			/* Stage-1-only Adreno SMMU (ID0.S2TS==0) may retain CBAR=0x1f300
			 * when writing Stage-2 TYPE=0; accept ONLY when translation is off
			 * and SMR/S2CR are verified inactive/FAULT. */
			if (restored[i].address == a630_smmu + SMMU_CBAR(GMU_CTX) &&
			    restored[i].expected == 0 && back == 0x1f300u &&
			    !(smmu_id0 & (1u << 29)) && rd(cb + CB_SCTLR) == 0 &&
			    rd(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY)) == 0 &&
			    rd(a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY)) == 0x200ffu) {
				printf("mi8gpu: CBAR %#x retained on S1-only SMMU (SCTLR=0, SMR=0, S2CR=0x200ff)\n", back);
				continue;
			}
			printf("mi8gpu: SMMU restore mismatch offset %#lx expected %#x read %#x\n",
			    restored[i].address - a630_smmu, restored[i].expected, back);
			same = false;
		}
	}
	printf("mi8gpu: SMMU restoration %s\n", same ? "PASS (13 registers)" : "FAIL -- retaining memory");
	if (same) {
		gmu_smmu_free();
	}
}

static bool
gmu_smmu_idle(void)
{
	vm_offset_t cb = smmu_cb(GMU_CTX);
	vm_offset_t gmu = ml_io_map(GMU_PHYS, GMU_SIZE);
	uint32_t cbar = rd(a630_smmu + SMMU_CBAR(GMU_CTX));
	uint32_t s2cr = rd(a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY));

	printf("mi8gpu: SMMU idle check: reset %#x GX %#x S2CR %#x CBAR %#x\n",
	    rd(gmu + GMU_WORD(0x5000)), rd(a630_gpucc + 0x100c), s2cr, cbar);
	if (rd(gmu + GMU_WORD(0x5000)) != 1 || (rd(a630_gpucc + 0x100c) & GDSC_PWR_ON) ||
	    (s2cr != 0x200ff && s2cr != GMU_CTX) || (cbar != 0 && cbar != CBAR_STAGE_1) ||
	    rd(cb + CB_SCTLR) || rd(cb + CB_TTBR0_LO) || rd(cb + CB_TTBR0_HI) ||
	    rd(cb + CB_TTBR1_LO) || rd(cb + CB_TTBR1_HI)) {
		printf("mi8gpu: SMMU idle preconditions not met: untouched\n");
		return false;
	}
	for (uint32_t n = 0; n < smmu_num_smr; n++) {
		if (rd(a630_smmu + SMMU_SMR(n)) != 0) {
			printf("mi8gpu: SMR %u is not empty: untouched\n", n);
			return false;
		}
	}
	return true;
}

static bool
gmu_smr_probe(void)
{
	static const uint32_t candidates[] = { 0x80000005u, 0x84000005u, 0x80040005u };
	uint32_t accepted = 0;

	if (!gmu_smmu_idle()) {
		return false;
	}
	for (uint32_t c = 0; c < sizeof(candidates) / sizeof(candidates[0]); c++) {
		uint32_t back;

		printf("mi8gpu: SMR-only about to write candidate %u: %#010x\n", c, candidates[c]);
		wr(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY), candidates[c]);
		back = rd(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY));
		printf("mi8gpu: SMR candidate %u: wrote %#010x, read back %#010x, global fault %#x\n",
		    c, candidates[c], back, rd(a630_smmu + SMMU_SGFSR));
		wr(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY), 0);
		if (rd(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY)) != 0) {
			printf("mi8gpu: SMR-only RESTORE FAILED: stop\n");
			return false;
		}
		if (back == candidates[c]) {
			accepted = back;
			break;
		}
	}
	printf("mi8gpu: SMR-only accepted %#010x; restored SMR %#x S2CR %#x CBAR %#x; no ATOS or GMU start\n",
	    accepted, rd(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY)), rd(a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY)), rd(a630_smmu + SMMU_CBAR(GMU_CTX)));
	/* This diagnostic does not satisfy step 12, even when a candidate sticks. */
	return false;
}


/* ---- step 20, first half: the 3D core's own address space (stream 0 -> context bank 1) and its SQE/ring memory --- */

static uint32_t gmu_last_step;      /* mi8gpu=N */

#define G3D_CTX                 1u
#define G3D_SMR_ENTRY           1u
#define G3D_STREAM              0u      /* qcom,gfx3d_user: iommus <a630_smmu 0x0> (the phone's device tree; Linux: adreno_smmu 0) */

/* the screen's frame buffer, seen by the 3D core at 0x20000000 (1080 x 2248, BGRA, 4320 bytes a row; F-015, F-023) */
#define G3D_FB_PHYS             0x9d400000ull
#define G3D_FB_IOVA             0x20000000ull
#define G3D_FB_WIDTH            1080u
#define G3D_FB_HEIGHT           2340u
#define G3D_FB_BYTES            (G3D_FB_WIDTH * 4u * G3D_FB_HEIGHT)
#define G3D_TABLE_POOL          (16u * 0x1000u) /* L1 + L2 + 14 level-3 tables */

static struct g3d_region {
	const char *name;
	uint64_t address;
	uint32_t size;
	vm_offset_t memory;
	uint64_t phys;          /* for a region that is not ours to allocate */
} g3d_regions[] = {
	{ "sqe", 0x10000000ull, 0xc000, 0 },    /* the SQE microcode (a630_sqe.fw less its first 4 bytes, adreno_fw_create_bo) */
	{ "ring", 0x1000c000ull, 0x8000, 0 },   /* MSM_GPU_RINGBUFFER_SZ = 32 KB */
	{ "memptrs", 0x10014000ull, 0x1000, 0 },
	{ "screen", G3D_FB_IOVA, G3D_FB_BYTES, 0, G3D_FB_PHYS },
};
#define G3D_REGIONS ((uint32_t)(sizeof(g3d_regions) / sizeof(g3d_regions[0])))
#define G3D_SQE_FILE_SKIP       4u
#define PTE_AP_UNPRIV           (1ull << 6)     /* AP[1]: the 3D core's accesses are not privileged (EXP-0108: permission fault at FAR 0x10000000) */

static vm_offset_t g3d_tables;
static struct {
	bool saved;
	uint32_t smr, s2cr, cbar, cba2r, sctlr, tcr, tcr2, ttbr0_lo, ttbr0_hi, ttbr1_lo, ttbr1_hi, mair0, mair1;
} g3d_old;
static bool g3d_ready;

static void
g3d_free(void)
{
	for (uint32_t r = 0; r < G3D_REGIONS; r++) {
		if (g3d_regions[r].memory != 0) {
			kmem_free(kernel_map, g3d_regions[r].memory, round_page(g3d_regions[r].size));
			g3d_regions[r].memory = 0;
		}
	}
	if (g3d_tables != 0) {
		kmem_free(kernel_map, g3d_tables, round_page(G3D_TABLE_POOL));
		g3d_tables = 0;
	}
}

static void
g3d_smmu_restore(void)
{
	vm_offset_t cb = smmu_cb(G3D_CTX);
	bool stopped;

	if (!g3d_old.saved) {
		return;
	}
	g3d_ready = false;
	wr(a630_smmu + SMMU_SMR(G3D_SMR_ENTRY), 0);
	wr(cb + CB_SCTLR, 0);
	__asm__ volatile ("dsb sy");
	wr(cb + CB_TLBIASID, G3D_CTX);
	wr(cb + CB_TLBSYNC, 1);
	for (int i = 0; i < 100 && (rd(cb + CB_TLBSTATUS) & 1); i++) {
		sleep_us(10);
	}
	stopped = rd(a630_smmu + SMMU_SMR(G3D_SMR_ENTRY)) == 0 && rd(cb + CB_SCTLR) == 0 && !(rd(cb + CB_TLBSTATUS) & 1);
	if (!stopped) {
		printf("mi8gpu: 3D core SMMU RESTORE FAILED to stop translation; retaining memory\n");
		return;
	}
	a630_smmu_restore_s2cr(G3D_SMR_ENTRY, g3d_old.s2cr);
	wr(a630_smmu + SMMU_CBA2R(G3D_CTX), g3d_old.cba2r);
	wr(a630_smmu + SMMU_CBAR(G3D_CTX), g3d_old.cbar);
	wr(cb + CB_TCR, g3d_old.tcr);
	wr(cb + CB_TCR2, g3d_old.tcr2);
	wr(cb + CB_TTBR0_LO, g3d_old.ttbr0_lo);
	wr(cb + CB_TTBR0_HI, g3d_old.ttbr0_hi);
	wr(cb + CB_TTBR1_LO, g3d_old.ttbr1_lo);
	wr(cb + CB_TTBR1_HI, g3d_old.ttbr1_hi);
	wr(cb + CB_MAIR0, g3d_old.mair0);
	wr(cb + CB_MAIR1, g3d_old.mair1);
	wr(cb + CB_FSR, FSR_ALL);
	printf("mi8gpu: 3D core SMMU put back: SMR %#010x (was %#010x) S2CR %#010x (was %#010x) CBAR %#010x (was %#010x) SCTLR %#010x\n",
	    rd(a630_smmu + SMMU_SMR(G3D_SMR_ENTRY)), g3d_old.smr, rd(a630_smmu + SMMU_S2CR(G3D_SMR_ENTRY)), g3d_old.s2cr,
	    rd(a630_smmu + SMMU_CBAR(G3D_CTX)), g3d_old.cbar, rd(cb + CB_SCTLR));
	g3d_old.saved = false;
	g3d_free();
}

static bool
g3d_smmu_setup(void)
{
	uint64_t *l1, *l2, *l3, root, phys, expected;
	vm_offset_t cb = smmu_cb(G3D_CTX);
	uint32_t wrong = 0, pages = 0, smr_value = SMMU_SMR_VALID | G3D_STREAM;
	uint64_t fw_size = 0;
	const uint8_t *fw = image_file("fw", "a630_sqe.fw", &fw_size);

	if (fw == NULL || fw_size <= G3D_SQE_FILE_SKIP || fw_size - G3D_SQE_FILE_SKIP > g3d_regions[0].size) {
		printf("mi8gpu: a630_sqe.fw missing or not the expected size (%llu)\n", fw_size);
		return false;
	}
	if (smmu_num_cb <= G3D_CTX || smmu_num_smr <= G3D_SMR_ENTRY || rd(a630_smmu + SMMU_SMR(G3D_SMR_ENTRY)) != 0 ||
	    rd(cb + CB_SCTLR) != 0 || rd(cb + CB_TTBR0_LO) != 0 ||
	    (rd(a630_smmu + SMMU_S2CR(G3D_SMR_ENTRY)) != 0x200ff && rd(a630_smmu + SMMU_S2CR(G3D_SMR_ENTRY)) != G3D_CTX)) {
		printf("mi8gpu: 3D core SMMU entry %u / context bank %u are not idle (SMR %#x S2CR %#x SCTLR %#x): untouched\n", G3D_SMR_ENTRY,
		    G3D_CTX, rd(a630_smmu + SMMU_SMR(G3D_SMR_ENTRY)), rd(a630_smmu + SMMU_S2CR(G3D_SMR_ENTRY)), rd(cb + CB_SCTLR));
		return false;
	}
	printf("mi8gpu: a630_sqe.fw: %llu bytes, first words %08x %08x %08x %08x\n", fw_size, ((const uint32_t *)fw)[0],
	    ((const uint32_t *)fw)[1], ((const uint32_t *)fw)[2], ((const uint32_t *)fw)[3]);
	if (kmem_alloc(kernel_map, &g3d_tables, round_page(G3D_TABLE_POOL), KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
		return false;
	}
	for (uint32_t r = 0; r < G3D_REGIONS; r++) {
		if (g3d_regions[r].phys != 0) {
			continue;
		}
		if (kmem_alloc_contig(kernel_map, &g3d_regions[r].memory, round_page(g3d_regions[r].size), PAGE_MASK, 0, 0,
		    KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
			printf("mi8gpu: no memory for %s\n", g3d_regions[r].name);
			g3d_free();
			return false;
		}
	}
	memcpy((void *)g3d_regions[0].memory, fw + G3D_SQE_FILE_SKIP, fw_size - G3D_SQE_FILE_SKIP);
	l1 = (uint64_t *)g3d_tables;
	l2 = (uint64_t *)(g3d_tables + 0x1000);
	root = kvtophys((vm_offset_t)l1);
	l1[(g3d_regions[0].address >> 30) & 0x1ff] = kvtophys((vm_offset_t)l2) | PTE_TABLE;
	uint32_t next_l3 = 2;
	for (uint32_t r = 0; r < G3D_REGIONS; r++) {
		struct g3d_region *g = &g3d_regions[r];

		for (uint32_t off = 0; off < g->size; off += 0x1000) {
			uint64_t va = g->address + off, pa = g->memory ? kvtophys(g->memory) + off : g->phys + off;
			uint64_t *entry = &l2[(va >> 21) & 0x1ff];

			if (*entry == 0) {
				if (next_l3 >= G3D_TABLE_POOL / 0x1000) {
					printf("mi8gpu: out of level-3 tables\n");
					g3d_free();
					return false;
				}
				*entry = kvtophys(g3d_tables + 0x1000 * next_l3++) | PTE_TABLE;
			}
			l3 = NULL;
			for (uint32_t t = 2; t < next_l3; t++) {
				if (kvtophys(g3d_tables + 0x1000 * t) == (*entry & PTE_ADDRESS)) {
					l3 = (uint64_t *)(g3d_tables + 0x1000 * t);
				}
			}
			l3[(va >> 12) & 0x1ff] = pa | PTE_GMU | PTE_AP_UNPRIV | PTE_PAGE;
			pages++;
		}
		if (g->memory) {
			to_memory(g->memory, round_page(g->size));
		}
		printf("mi8gpu: the 3D core will see %#llx..%#llx (%s) in memory at %#llx\n", g->address, g->address + g->size - 1,
		    g->name, g->memory ? kvtophys(g->memory) : g->phys);
	}
	to_memory(g3d_tables, round_page(G3D_TABLE_POOL));
	g3d_old.smr = rd(a630_smmu + SMMU_SMR(G3D_SMR_ENTRY));
	g3d_old.s2cr = rd(a630_smmu + SMMU_S2CR(G3D_SMR_ENTRY));
	g3d_old.cbar = rd(a630_smmu + SMMU_CBAR(G3D_CTX));
	g3d_old.cba2r = rd(a630_smmu + SMMU_CBA2R(G3D_CTX));
	g3d_old.sctlr = rd(cb + CB_SCTLR);
	g3d_old.tcr = rd(cb + CB_TCR);
	g3d_old.tcr2 = rd(cb + CB_TCR2);
	g3d_old.ttbr0_lo = rd(cb + CB_TTBR0_LO);
	g3d_old.ttbr0_hi = rd(cb + CB_TTBR0_HI);
	g3d_old.ttbr1_lo = rd(cb + CB_TTBR1_LO);
	g3d_old.ttbr1_hi = rd(cb + CB_TTBR1_HI);
	g3d_old.mair0 = rd(cb + CB_MAIR0);
	g3d_old.mair1 = rd(cb + CB_MAIR1);
	g3d_old.saved = true;

	root |= (uint64_t)G3D_CTX << 48;
	wr(cb + CB_SCTLR, 0);
	wr(a630_smmu + SMMU_CBA2R(G3D_CTX), CBA2R_64_BIT);
	wr(a630_smmu + SMMU_CBAR(G3D_CTX), CBAR_STAGE_1);
	wr(cb + CB_TCR2, TCR2_36_BITS);
	wr(cb + CB_TCR, TCR_39_BITS);
	wr(cb + CB_TTBR0_LO, (uint32_t)root);
	wr(cb + CB_TTBR0_HI, (uint32_t)(root >> 32));
	wr(cb + CB_TTBR1_LO, 0);
	wr(cb + CB_TTBR1_HI, 0);
	wr(cb + CB_MAIR0, MAIR0_LINUX);
	wr(cb + CB_MAIR1, 0);
	wr(cb + CB_FSR, FSR_ALL);
	wr(cb + CB_TLBIASID, G3D_CTX);
	wr(cb + CB_TLBSYNC, 1);
	for (int i = 0; i < 100 && (rd(cb + CB_TLBSTATUS) & 1); i++) {
		sleep_us(10);
	}
	wr(cb + CB_SCTLR, SCTLR_ON | (1u << 8));
	wr(a630_smmu + SMMU_S2CR(G3D_SMR_ENTRY), G3D_CTX);
	wr(a630_smmu + SMMU_SMR(G3D_SMR_ENTRY), smr_value);
	printf("mi8gpu: 3D core context bank %u: CBAR %#010x SCTLR %#010x TTBR0 %#010x%08x; entry %u SMR %#010x S2CR %#010x\n", G3D_CTX,
	    rd(a630_smmu + SMMU_CBAR(G3D_CTX)), rd(cb + CB_SCTLR), rd(cb + CB_TTBR0_HI), rd(cb + CB_TTBR0_LO), G3D_SMR_ENTRY,
	    rd(a630_smmu + SMMU_SMR(G3D_SMR_ENTRY)), rd(a630_smmu + SMMU_S2CR(G3D_SMR_ENTRY)));
	if (rd(a630_smmu + SMMU_SMR(G3D_SMR_ENTRY)) != smr_value || (rd(a630_smmu + SMMU_S2CR(G3D_SMR_ENTRY)) & 0x300ff) != G3D_CTX ||
	    !(rd(cb + CB_SCTLR) & 1)) {
		printf("mi8gpu: the SMMU did not take what was written for the 3D core\n");
		return false;
	}
	for (uint32_t r = 0; r < G3D_REGIONS; r++) {
		uint32_t prior = wrong;

		for (uint32_t off = 0; off < g3d_regions[r].size; off += (g3d_regions[r].phys ? 0x1000 * 97 : 0x1000)) {
			expected = (g3d_regions[r].memory ? kvtophys(g3d_regions[r].memory) : g3d_regions[r].phys) + off;
			if (smmu_translate_in(G3D_CTX, g3d_regions[r].address + off, &phys) != SMMU_TRANSLATED || phys != expected) {
				wrong++;
				printf("mi8gpu:   %s +%#x: expected %#llx, the SMMU says %#llx\n", g3d_regions[r].name, off, expected, phys);
			}
		}
		printf("mi8gpu: 3D %s: %u pages checked wrong%s\n", g3d_regions[r].name, wrong - prior, g3d_regions[r].phys ? " (every 97th page)" : "");
	}
	const uint64_t holes[] = { 0x10100000ull, 0x00001000ull };
	for (uint32_t h = 0; h < 2; h++) {
		enum smmu_translation result = smmu_translate_in(G3D_CTX, holes[h], &phys);

		printf("mi8gpu: 3D unmapped %#llx: %s\n", holes[h],
		    result == SMMU_FAULT ? "explicit translation fault" : result == SMMU_TIMEOUT ? "TIMEOUT -- FAIL" : "TRANSLATED -- FAIL");
		if (result != SMMU_FAULT) {
			wrong++;
		}
	}
	printf("mi8gpu: 3D core address space: %u pages, %u wrong; context fault status %#010x\n", pages, wrong, rd(cb + CB_FSR));
	g3d_ready = wrong == 0;
	return g3d_ready;
}

static bool
step_gmu_smmu(void)
{
	uint64_t *l1, *l2, *l3, root, phys, expected;
	vm_offset_t cb;
	uint32_t wrong = 0, pages = 0;

	if (a630_smmu == 0 || smmu_num_cb <= GMU_CTX || smmu_num_smr <= GMU_SMR_ENTRY) {
		printf("mi8gpu: the SMMU was not read (step 7), or has too few context banks\n");
		return false;
	}
	cb = smmu_cb(GMU_CTX);
	int smr_probe = 0;
	if (0 && smr_probe == 1) {
		return gmu_smr_probe();
	}
	if (!gmu_smmu_idle()) {
		return false;
	}
	if (kmem_alloc(kernel_map, &gmu_tables, PAGE_SIZE, KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
		printf("mi8gpu: no memory for the tables\n");
		return false;
	}
	for (uint32_t r = 0; r < GMU_REGIONS; r++) {
		if (kmem_alloc(kernel_map, &gmu_regions[r].memory, PAGE_SIZE, KMA_KOBJECT | KMA_ZERO | KMA_DATA,
		    VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
			printf("mi8gpu: no memory for %s\n", gmu_regions[r].name);
			gmu_smmu_free();
			return false;
		}
	}
	/* the three tables: level 1 (indexed by address bits 38:30), level 2 (29:21), level 3 (20:12) */
	l1 = (uint64_t *)gmu_tables;
	l2 = (uint64_t *)(gmu_tables + 0x1000);
	l3 = (uint64_t *)(gmu_tables + 0x2000);
	root = kvtophys((vm_offset_t)l1);
	for (uint32_t r = 0; r < GMU_REGIONS; r++) {
		struct gmu_region *g = &gmu_regions[r];

		if ((g->address >> 30) != (gmu_regions[0].address >> 30) || (g->address >> 21) != (gmu_regions[0].address >> 21) ||
		    ((g->address + g->size - 1) >> 21) != (gmu_regions[0].address >> 21)) {
			printf("mi8gpu: %s is not in the 2 MB the tables of this step cover\n", g->name);
			gmu_smmu_free();
			return false;
		}
		l1[(g->address >> 30) & 0x1ff] = kvtophys((vm_offset_t)l2) | PTE_TABLE;
		l2[(g->address >> 21) & 0x1ff] = kvtophys((vm_offset_t)l3) | PTE_TABLE;
		for (uint32_t off = 0; off < g->size; off += 0x1000) {
			l3[((g->address + off) >> 12) & 0x1ff] = (kvtophys(g->memory) + off) | PTE_GMU | PTE_PAGE;
			pages++;
		}
		to_memory(g->memory, PAGE_SIZE);
		printf("mi8gpu: the GMU will see %#llx..%#llx (%s) in memory of ours at %#llx\n", g->address, g->address + g->size - 1,
		    g->name, kvtophys(g->memory));
	}
	to_memory(gmu_tables, PAGE_SIZE);
	printf("mi8gpu: tables at %#llx (level 1), %u pages mapped\n", root, pages);

	/* remember what is there, to put it back */
	smmu_old.smr = rd(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY));
	smmu_old.s2cr = rd(a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY));
	smmu_old.cbar = rd(a630_smmu + SMMU_CBAR(GMU_CTX));
	smmu_old.cba2r = rd(a630_smmu + SMMU_CBA2R(GMU_CTX));
	smmu_old.sctlr = rd(cb + CB_SCTLR);
	smmu_old.tcr = rd(cb + CB_TCR);
	smmu_old.tcr2 = rd(cb + CB_TCR2);
	smmu_old.ttbr0_lo = rd(cb + CB_TTBR0_LO);
	smmu_old.ttbr0_hi = rd(cb + CB_TTBR0_HI);
	smmu_old.ttbr1_lo = rd(cb + CB_TTBR1_LO);
	smmu_old.ttbr1_hi = rd(cb + CB_TTBR1_HI);
	smmu_old.mair0 = rd(cb + CB_MAIR0);
	smmu_old.mair1 = rd(cb + CB_MAIR1);
	smmu_old.saved = true;
	printf("mi8gpu: before: SMR %#010x S2CR %#010x CBAR %#010x CBA2R %#010x SCTLR %#010x TCR %#010x TCR2 %#010x TTBR0 %#010x%08x MAIR0 %#010x\n",
	    smmu_old.smr, smmu_old.s2cr, smmu_old.cbar, smmu_old.cba2r, smmu_old.sctlr, smmu_old.tcr, smmu_old.tcr2,
	    smmu_old.ttbr0_hi, smmu_old.ttbr0_lo, smmu_old.mair0);

	/* arm-a630_smmu.c: the context is made complete and tagged before it is switched on, then the stream is sent to it */
	root |= (uint64_t)GMU_CTX << 48;
	wr(cb + CB_SCTLR, 0);
	wr(a630_smmu + SMMU_CBA2R(GMU_CTX), CBA2R_64_BIT);
	wr(a630_smmu + SMMU_CBAR(GMU_CTX), CBAR_STAGE_1);
	wr(cb + CB_TCR2, TCR2_36_BITS);
	wr(cb + CB_TCR, TCR_39_BITS);
	wr(cb + CB_TTBR0_LO, (uint32_t)root);
	wr(cb + CB_TTBR0_HI, (uint32_t)(root >> 32));
	wr(cb + CB_TTBR1_LO, 0);
	wr(cb + CB_TTBR1_HI, 0);
	wr(cb + CB_MAIR0, MAIR0_LINUX);
	wr(cb + CB_MAIR1, 0);
	wr(cb + CB_FSR, FSR_ALL);
	wr(cb + CB_TLBIASID, GMU_CTX);
	wr(cb + CB_TLBSYNC, 1);
	for (int i = 0; i < 100 && (rd(cb + CB_TLBSTATUS) & 1); i++) {
		sleep_us(10);
	}
	if (rd(cb + CB_TLBSTATUS) & 1) {
		printf("mi8gpu: the SMMU does not finish forgetting old translations (%#x)\n", rd(cb + CB_TLBSTATUS));
		return false;
	}
	wr(cb + CB_SCTLR, SCTLR_ON);
	wr(a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY), GMU_CTX);
	/* EXP-0091 verified this exact value on the phone; both SDM845 device trees use SID 5 without a mask. */
	smr_used = SMMU_SMR_VALID | GMU_STREAM;
	wr(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY), smr_used);
	if (rd(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY)) != smr_used) {
		smr_used = 0;
	}
	printf("mi8gpu: wrote context bank %u: CBAR %#010x CBA2R %#x SCTLR %#010x TTBR0 %#010x%08x TCR %#010x TCR2 %#010x MAIR0 %#010x\n",
	    GMU_CTX, rd(a630_smmu + SMMU_CBAR(GMU_CTX)), rd(a630_smmu + SMMU_CBA2R(GMU_CTX)), rd(cb + CB_SCTLR), rd(cb + CB_TTBR0_HI),
	    rd(cb + CB_TTBR0_LO), rd(cb + CB_TCR), rd(cb + CB_TCR2), rd(cb + CB_MAIR0));
	printf("mi8gpu: stream entry %u: SMR %#010x S2CR %#010x\n", GMU_SMR_ENTRY, rd(a630_smmu + SMMU_SMR(GMU_SMR_ENTRY)),
	    rd(a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY)));
	if (smr_used == 0 ||
	    (rd(a630_smmu + SMMU_S2CR(GMU_SMR_ENTRY)) & 0x300ff) != GMU_CTX || !(rd(cb + CB_SCTLR) & 1) ||
	    rd(cb + CB_TTBR0_LO) != (uint32_t)root) {
		printf("mi8gpu: the SMMU did not take what was written\n");
		return false;
	}

	/* what the SMMU makes of every page of the regions, and of two addresses nothing maps */
	for (uint32_t r = 0; r < GMU_REGIONS; r++) {
		uint32_t prior_wrong = wrong;
		for (uint32_t off = 0; off < gmu_regions[r].size; off += 0x1000) {
			expected = kvtophys(gmu_regions[r].memory) + off;
			if (smmu_translate(gmu_regions[r].address + off, &phys) != SMMU_TRANSLATED || phys != expected) {
				wrong++;
				printf("mi8gpu:   %s +%#x: expected %#llx, the SMMU says %#llx\n", gmu_regions[r].name, off, expected, phys);
			}
		}
		printf("mi8gpu: %s: %u of %u pages wrong\n", gmu_regions[r].name, wrong - prior_wrong, gmu_regions[r].size / 0x1000);
	}
	printf("mi8gpu: %u of %u pages translated wrong\n", wrong, pages);
	const uint64_t holes[] = { 0x60100000ull, 0x00001000ull };
	for (uint32_t h = 0; h < 2; h++) {
		enum smmu_translation result = smmu_translate(holes[h], &phys);
		printf("mi8gpu: unmapped %#llx: %s\n", holes[h],
		    result == SMMU_FAULT ? "explicit translation fault" : result == SMMU_TIMEOUT ? "TIMEOUT -- FAIL" : "TRANSLATED -- FAIL");
		if (result != SMMU_FAULT) {
			wrong++;
		}
	}
	printf("mi8gpu: context fault status %#010x, global %#010x\n", rd(cb + CB_FSR), rd(a630_smmu + SMMU_SGFSR));
	if (wrong == 0) {
		uint32_t want3d = 0;

		if (0 || gmu_last_step >= 20) {
			return g3d_smmu_setup();
		}
	}
	return wrong == 0;
}

/* ---- step 13: numerical SCM queries only; never hand TrustZone memory here --------------------------- */
#define MI8_SCM_FAST       (1ull << 31)
#define MI8_SCM_64         (1ull << 30)
#define MI8_SCM_SIP        (2ull << 24)
#define MI8_SCM_AVAILABLE  0x601ull
#define MI8_SCM_SUPPORTED  0x207ull

static int32_t
mi8_scm_query(uint64_t function, uint64_t argument, uint64_t *answer)
{
	uint64_t session = 0;

	*answer = 0;
	printf("mi8gpu: SCM query function %#llx arg %#llx (one value, no memory)\n", function, argument);
	for (unsigned i = 0; i < 100; i++) {
		register uint64_t x0 __asm__("x0") = i ? 1 : function;
		register uint64_t x1 __asm__("x1") = 1;
		register uint64_t x2 __asm__("x2") = argument;
		register uint64_t x3 __asm__("x3") = 0;
		register uint64_t x4 __asm__("x4") = 0;
		register uint64_t x5 __asm__("x5") = 0;
		register uint64_t x6 __asm__("x6") = session;
		register uint64_t x7 __asm__("x7") = 0;
		__asm__ volatile ("smc #0" : "+r" (x0), "+r" (x1), "+r" (x2), "+r" (x3), "+r" (x4),
		    "+r" (x5), "+r" (x6), "+r" (x7) : : "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15",
		    "x16", "x17", "memory", "cc");
		session = x6;
		if (x0 != 1) {
			*answer = x1;
			printf("mi8gpu: SCM result rc %d answer %#llx auxiliary %#llx/%#llx\n", (int32_t)x0, x1, x2, x3);
			return (int32_t)x0;
		}
	}
	printf("mi8gpu: SCM interrupted retry limit\n");
	return -1;
}

static bool
a630_step_trustzone(void)
{
	static const uint32_t pas_queries[] = { 0x201, 0x202, 0x205, 0x206, 0x207 };
	uint64_t how = MI8_SCM_FAST | MI8_SCM_64 | MI8_SCM_SIP, answer = 0;
	bool available = true;

	if (mi8_scm_query(how | MI8_SCM_AVAILABLE, MI8_SCM_SIP | MI8_SCM_AVAILABLE, &answer) || answer != 1) {
		how &= ~MI8_SCM_64;
		if (mi8_scm_query(how | MI8_SCM_AVAILABLE, MI8_SCM_SIP | MI8_SCM_AVAILABLE, &answer) || answer != 1) {
			printf("mi8gpu: SCM convention not established; no other calls\n");
			return false;
		}
	}
	printf("mi8gpu: SCM convention SMC%u\n", (how & MI8_SCM_64) ? 64 : 32);
	/* Linux uses ordinary calls after the atomic convention probe. */
	how &= ~MI8_SCM_FAST;
	for (uint32_t i = 0; i < sizeof(pas_queries) / sizeof(pas_queries[0]); i++) {
		if (mi8_scm_query(how | MI8_SCM_AVAILABLE, MI8_SCM_SIP | pas_queries[i], &answer) || answer != 1) {
			available = false;
		}
		printf("mi8gpu: PAS call %#x available answer %#llx\n", pas_queries[i], answer);
	}
	if (!available) {
		printf("mi8gpu: required PAS calls not all available; no PAS request\n");
		return false;
	}
	if (mi8_scm_query((how & ~MI8_SCM_FAST) | MI8_SCM_SUPPORTED, 13, &answer)) {
		return false;
	}
	printf("mi8gpu: PAS id 13 supported answer %#llx; no image supplied or authenticated\n", answer);
	if (answer > 1) {
		return false;
	}
	printf("mi8gpu: SCM queries completed; zap authentication remains unverified (PAS_SUPPORTED=%llu)\n", answer);
	return true;
}

/* ---- step 14 preflight: configuration with the M3 still held in reset ---- */

/* a6xx_gmu.xml word offsets relative to 0x1a800; a6xx_gmu_fw_start/power_config.
 * RPMH_CTRL ORs the requested bits into the saved value, preserving other votes. */
static struct {
	const char *name;
	uint32_t word, value, old;
} gmu_boot_regs[] = {
	{ "GMU_GENERAL_7", 0x51cc, 0x1, 0 },
	{ "GMU_CM3_FW_INIT_RESULT", 0x501c, 0x0, 0 },
	{ "GMU_CM3_BOOT_CONFIG", 0x5001, 0x2, 0 },
	{ "GMU_HFI_QTBL_ADDR", 0x5185, 0x60009000, 0 },
	{ "GMU_HFI_QTBL_INFO", 0x5184, 0x1, 0 },
	{ "GMU_AHB_FENCE_RANGE_0", 0x9311, 0x802800a0, 0 },
	{ "GMU_CM3_CFG", 0x502d, 0x4052, 0 },
	{ "GMU_HFI_SFR_ADDR", 0x5182, 0x6030100, 0 },
	{ "GPU_GMU_CX_GMU_PWR_COL_CP_MSG", 0x5100, 0x60005003, 0 },
	{ "GMU_SYS_BUS_CONFIG", 0x4c0f, 0x1, 0 },
	{ "GMU_ICACHE_CONFIG", 0x4c00, 0x1, 0 },
	{ "GMU_DCACHE_CONFIG", 0x4c01, 0x1, 0 },
	{ "GMU_PWR_COL_INTER_FRAME_CTRL", 0x50c0, 0x9c40400, 0 },
	{ "GMU_RPMH_CTRL", 0x50e8, 0xf11, 0 },
	{ "GPU_GMU_CX_GMU_PWR_COL_CP_RESP", 0x5101, 0x0, 0 },
};
#define GMU_BOOT_REGS ((uint32_t)(sizeof(gmu_boot_regs) / sizeof(gmu_boot_regs[0])))
static uint32_t gmu_boot_written;

struct mi8_hfi_table {
	uint32_t version, size, qhdr0_offset, qhdr_size, num_queues, active_queues;
};
struct mi8_hfi_queue {
	uint32_t status, iova, type, size, msg_size, dropped;
	uint32_t rx_watermark, tx_watermark, rx_request, tx_request, read_index, write_index;
};
_Static_assert(sizeof(struct mi8_hfi_table) == 24, "HFI table layout");
_Static_assert(sizeof(struct mi8_hfi_queue) == 48, "HFI queue layout");

/* Linux a630_gpucc-sdm845: GPLL0 / 2 then HID divider 1.5, parent selector 6. */
static bool gmu_fast_clock_saved;
static uint32_t gmu_old_cfg, gmu_old_vote;

static bool
gmu_clock_update(uint32_t cfg)
{
	wr(a630_gpucc + GPUCC_GMU_RCG_CFG, cfg);
	wr(a630_gpucc + GPUCC_GMU_RCG_CMD, rd(a630_gpucc + GPUCC_GMU_RCG_CMD) | RCG_CMD_UPDATE);
	for (uint32_t i = 0; i < 200; i++) {
		uint32_t cmd = rd(a630_gpucc + GPUCC_GMU_RCG_CMD);
		if (!(cmd & (RCG_CMD_UPDATE | RCG_CMD_ROOT_OFF))) {
			return rd(a630_gpucc + GPUCC_GMU_RCG_CFG) == cfg;
		}
		sleep_us(5);
	}
	return false;
}

static bool
gmu_clock_200(void)
{
	uint32_t mode, l, frac, user, cfg;
	uint64_t hz;

	printf("mi8gpu: reading GPLL0 FABIA mode/L/frac/user at GCC +0/+4/+0x38/+0xc\n");
	mode = rd(a630_gcc);
	l = rd(a630_gcc + 4);
	frac = rd(a630_gcc + 0x38);
	user = rd(a630_gcc + 0xc);
	hz = 19200000ull * l + ((19200000ull * (frac & 0xffff)) >> 16);
	printf("mi8gpu: GPLL0 mode %#x L %#x frac %#x user %#x: derived %llu Hz, postdiv encoding %u\n",
	    mode, l, frac, user, hz, (user >> 8) & 0xf);
	if (!(mode & (1u << 31)) || hz < 599999000 || hz > 600001000 || ((user >> 8) & 0xf) != 1) {
		printf("mi8gpu: GPLL0 prerequisites not confirmed; no clock changes\n");
		return false;
	}
	gmu_old_cfg = rd(a630_gpucc + GPUCC_GMU_RCG_CFG);
	gmu_old_vote = rd(a630_gcc + GCC_APPS_VOTE_0) & (1u << 16);
	gmu_fast_clock_saved = true;
	wr(a630_gcc + GCC_APPS_VOTE_0, rd(a630_gcc + GCC_APPS_VOTE_0) | (1u << 16));
	__asm__ volatile ("dsb sy" ::: "memory");
	sleep_us(10); /* a630_gcc branch uses BRANCH_HALT_DELAY, no branch status register */
	if (!(rd(a630_gcc + GCC_APPS_VOTE_0) & (1u << 16))) {
		return false;
	}
	cfg = (gmu_old_cfg & ~0x71fu) | 0x602u;
	bool ok = gmu_clock_update(cfg);
	printf("mi8gpu: GMU 200MHz config %s: CMD %#x CFG %#x vote %#x (frequency derived, not measured)\n",
	    ok ? "PASS" : "FAIL", rd(a630_gpucc + GPUCC_GMU_RCG_CMD), rd(a630_gpucc + GPUCC_GMU_RCG_CFG), rd(a630_gcc + GCC_APPS_VOTE_0));
	return ok;
}

static bool
gmu_clock_restore(void)
{
	if (!gmu_fast_clock_saved) {
		return true;
	}
	if (rd(gmu_base + 4 * 0x5000) != 1 || !gmu_clock_update(gmu_old_cfg)) {
		printf("mi8gpu: GMU clock restore failed; keeping parent vote\n");
		return false;
	}
	wr(a630_gcc + GCC_APPS_VOTE_0, (rd(a630_gcc + GCC_APPS_VOTE_0) & ~(1u << 16)) | gmu_old_vote);
	__asm__ volatile ("dsb sy" ::: "memory");
	bool ok = (rd(a630_gcc + GCC_APPS_VOTE_0) & (1u << 16)) == gmu_old_vote;
	printf("mi8gpu: GMU clock restoration %s: CFG %#x vote %#x\n", ok ? "PASS" : "FAIL",
	    rd(a630_gpucc + GPUCC_GMU_RCG_CFG), rd(a630_gcc + GCC_APPS_VOTE_0));
	if (ok) {
		gmu_fast_clock_saved = false;
	}
	return ok;
}

static bool
step_gmu_prepare(void)
{
	struct gmu_region *hfi = &gmu_regions[3];
	struct mi8_hfi_table *t = (void *)hfi->memory;
	struct mi8_hfi_queue *q = (void *)(hfi->memory + sizeof(*t));
	static const uint32_t ids[] = { 0, 4, 5 }; /* legacy response/debug IDs */

	if (!gmu_clk_on || !smmu_old.saved || hfi->memory == 0 || hfi->size != 0x4000 ||
	    hfi->address != 0x60009000 || gmu_regions[2].address != 0x60005000 || gmu_regions[2].size != 0x4000 ||
	    rd(gmu_base + 4 * 0x5000) != 1 ||
	    (rd(a630_gpucc + GPUCC_GX_GDSCR) & (GDSC_PWR_ON | GDSCR_SW_COLLAPSE)) != GDSCR_SW_COLLAPSE) {
		printf("mi8gpu: GMU boot preflight prerequisites not met\n");
		return false;
	}
	uint32_t fast_clock = 0;
	if (0 && fast_clock && !gmu_clock_200()) {
		return false;
	}
	bzero((void *)hfi->memory, hfi->size);
	t->version = 0;
	/* Follow a6xx_hfi_init's byte count (despite the header's dwords comment). */
	t->size = sizeof(*t) + 3 * sizeof(*q);
	t->qhdr0_offset = sizeof(*t) / 4;
	t->qhdr_size = sizeof(*q) / 4;
	t->num_queues = t->active_queues = 3;
	for (uint32_t i = 0; i < 3; i++) {
		q[i].status = 1;
		q[i].iova = (uint32_t)hfi->address + 0x1000 * (i + 1);
		q[i].type = (10u << 8) | ids[i];
		q[i].size = 0x1000 / 4;
		q[i].rx_watermark = q[i].tx_watermark = q[i].rx_request = 1;
		printf("mi8gpu: HFI preflight queue %u id %u iova %#x type %#x capacity %u words\n",
		    i, ids[i], q[i].iova, q[i].type, q[i].size);
	}
	to_memory(hfi->memory, hfi->size);
	printf("mi8gpu: HFI table bytes %u header offset/size %u/%u words, queues %u; not started\n",
	    t->size, t->qhdr0_offset, t->qhdr_size, t->num_queues);
	for (uint32_t i = 0; i < GMU_BOOT_REGS; i++) {
		vm_offset_t addr = gmu_base + 4 * gmu_boot_regs[i].word;
		uint32_t back, value = gmu_boot_regs[i].value;
		printf("mi8gpu: boot config %s offset %#x (reset held)\n", gmu_boot_regs[i].name, 4 * gmu_boot_regs[i].word);
		gmu_boot_regs[i].old = rd(addr);
		if (gmu_boot_regs[i].word == 0x50e8) {
			value |= gmu_boot_regs[i].old;
		}
		wr(addr, value);
		gmu_boot_written = i + 1;
		back = rd(addr);
		printf("mi8gpu: boot config was %#010x wrote %#010x read %#010x\n", gmu_boot_regs[i].old, value, back);
		if (back != value) {
			return false;
		}
	}
	printf("mi8gpu: boot preflight configured %u registers; SYSRESET %#x FW_INIT_RESULT %#x GX %#x; not released\n",
	    GMU_BOOT_REGS, rd(gmu_base + 4 * 0x5000), rd(gmu_base + 4 * 0x501c), rd(a630_gpucc + GPUCC_GX_GDSCR));
	return rd(gmu_base + 4 * 0x5000) == 1 && rd(gmu_base + 4 * 0x501c) == 0;
}

static bool
gmu_boot_restore(void)
{
	uint32_t count = gmu_boot_written, different = 0;
	if (!count) {
		return true;
	}
	/* This is only a reset-state restore, not a shutdown procedure for a running GMU. */
	if (rd(gmu_base + 4 * 0x5000) != 1) {
		printf("mi8gpu: GMU no longer in reset; cannot restore/free live resources\n");
		return false;
	}
	while (gmu_boot_written > 0) {
		uint32_t i = --gmu_boot_written;
		wr(gmu_base + 4 * gmu_boot_regs[i].word, gmu_boot_regs[i].old);
	}
	__asm__ volatile ("dsb sy" ::: "memory");
	for (uint32_t i = 0; i < count; i++) {
		uint32_t back = rd(gmu_base + 4 * gmu_boot_regs[i].word);
		if (back != gmu_boot_regs[i].old) {
			printf("mi8gpu: boot restore mismatch %s wanted %#x got %#x\n", gmu_boot_regs[i].name, gmu_boot_regs[i].old, back);
			different++;
		}
	}
	printf("mi8gpu: boot configuration restoration %s (%u registers)\n", different ? "FAIL" : "PASS", count);
	return different == 0;
}

/* ---- step 15: release the GMU's reset once, look at FW_INIT_RESULT, stop it again --------------------------- */

/* a6xx_gmu.xml word offsets relative to 0x1a800 (checked against the XML of the Linux 7.2.10 tree). */
#define GMU_CM3_SYSRESET_W      0x5000u
#define GMU_CM3_INIT_RESULT_W   0x501cu
#define GMU_GMU2HOST_MASK_W     0x5193u         /* GMU_GMU2HOST_INTR_MASK 0x1f993 */
#define GMU_PWR_COL_CP_RESP_W   0x5101u
#define GMU_GENERAL_7_W         0x51ccu
#define GMU_AO_HOST_MASK_W      0x9306u         /* GMU_AO_HOST_INTERRUPT_MASK 0x23b06 */
#define GMU_RSCC_REQ_W          0x9307u         /* GMU_RSCC_CONTROL_REQ 0x23b07 */
#define GMU_RSCC_ACK_W          0x9308u
#define GMU_AO_FENCE_CTRL_W     0x9310u         /* GMU_AO_AHB_FENCE_CTRL 0x23b10 */
#define GMU_FENCE_STATUS_W      0x9313u
#define GMU_FENCE_CLR_W         0x9314u
#define RSCC_STATUS0_DRV0_W     0x4u            /* GPU_RSCC_RSC_STATUS0_DRV0, in the RSC block at GMU+0x23000 */
#define RSCC_SEQ_BUSY_DRV0_W    0x101u

/* Set from the moment the reset is released: the processor may run and the RSC may sleep. While set, teardown keeps
 * every clock, table and page the GMU might still use. */
static bool gmu_unsafe;

static bool
gmu_poll(vm_offset_t address, uint32_t mask, uint32_t want, uint32_t tries, uint32_t step_us)
{
	for (uint32_t i = 0; i < tries; i++) {
		if ((rd(address) & mask) == want) {
			return true;
		}
		sleep_us(step_us);
	}
	return (rd(address) & mask) == want;
}

/* a6xx_gmu_rpmh_off: look (do not fail) at whether the four RSC command sets are idle. */
static void
gmu_rpmh_idle_look(vm_offset_t rscc)
{
	static const uint32_t status[4] = { 0x346, 0x3ee, 0x496, 0x53e };

	for (uint32_t i = 0; i < 4; i++) {
		bool idle = gmu_poll(rscc + 4 * status[i], 1, 1, 100, 100);
		printf("mi8gpu: RSC TCS%u DRV0 status %#010x (%s)\n", i, rd(rscc + 4 * status[i]), idle ? "idle" : "NOT idle");
	}
}

/* a6xx_rpmh_stop, then a6xx_rpmh_start at once: the RSC goes back to the state it was found in. */
static bool
gmu_rsc_sleep_wake(vm_offset_t rscc)
{
	bool ok;

	wr(gmu_base + GMU_WORD(GMU_RSCC_REQ_W), 1);
	ok = gmu_poll(rscc + 4 * RSCC_STATUS0_DRV0_W, 1u << 16, 1u << 16, 100, 100);
	printf("mi8gpu: RSC sleep request: RSC_STATUS0_DRV0 %#010x (bit 16 %s)\n", rd(rscc + 4 * RSCC_STATUS0_DRV0_W), ok ? "set" : "NOT set");
	wr(gmu_base + GMU_WORD(GMU_RSCC_REQ_W), 0);
	if (!ok) {
		return false;
	}
	wr(gmu_base + GMU_WORD(GMU_RSCC_REQ_W), 1u << 1);
	ok = gmu_poll(gmu_base + GMU_WORD(GMU_RSCC_ACK_W), 1u << 1, 1u << 1, 100, 100);
	printf("mi8gpu: RSC wake request: CONTROL_ACK %#010x (bit 1 %s)\n", rd(gmu_base + GMU_WORD(GMU_RSCC_ACK_W)), ok ? "set" : "NOT set");
	if (ok) {
		ok = gmu_poll(rscc + 4 * RSCC_SEQ_BUSY_DRV0_W, ~0u, 0, 100, 100);
		printf("mi8gpu: RSC wake: SEQ_BUSY_DRV0 %#010x (%s)\n", rd(rscc + 4 * RSCC_SEQ_BUSY_DRV0_W), ok ? "idle" : "BUSY");
	}
	wr(gmu_base + GMU_WORD(GMU_RSCC_REQ_W), 0);
	return ok;
}


#define GMU_BOOT_SLUMBER_OPT_W  0x23f8u         /* GMU_BOOT_SLUMBER_OPTION 0x1cbf8 */
#define GMU_GX_VOTE_IDX_W       0x23f9u
#define GMU_MX_VOTE_IDX_W       0x23fau
#define GMU_H2G_INTR_SET_W      0x5194u         /* GMU_HOST2GMU_INTR_SET 0x1f994 */
#define GMU_G2H_INTR_INFO_W     0x5192u         /* GMU_GMU2HOST_INTR_INFO 0x1f992 */
#define GMU_G2H_INTR_CLR_W      0x5191u
#define GMU_RPMH_POWER_STATE_W  0x50ecu         /* GPU_GMU_CX_GMU_RPMH_POWER_STATE 0x1f8ec */
#define GMU_POWER_COUNTER_EN_W  0x5040u         /* GMU_CX_GMU_POWER_COUNTER_ENABLE 0x1f840 */
#define GMU_SPTPRAC_STATUS_W    0x50d0u         /* GMU_SPTPRAC_PWR_CLK_STATUS 0x1f8d0 */
#define GMU_SPTPRAC_CTRL_W      0x81u           /* GMU_GX_SPTPRAC_POWER_CONTROL 0x1a881 */
#define GMU_GX_GDSCR_ALIAS_W    0x9c03u         /* GPU_CC_GX_GDSCR 0x24403 */
#define GMU_BUSY_STATUS_W       0x930cu         /* GPU_GMU_AO_GPU_CX_BUSY_STATUS 0x23b0c */
#define OOB_BOOT_SLUMBER_SET    22u             /* a6xx_gmu_oob_bits[BOOT_SLUMBER], legacy: set/ack/clear */
#define OOB_BOOT_SLUMBER_ACK    30u
#define OOB_GPU_SET             16u             /* a6xx_gmu_oob_bits[GPU_SET], legacy: set 16 / ack 24 / clear 24 */
#define OOB_GPU_SET_ACK         24u

/* a6xx_gmu_rpmh_arc_votes_init for one level: the command database's "auxiliary data" of a resource is its list of
 * u16 levels (cmd_db_read_aux_data: slave data_offset + entry offset). */
static const uint16_t *
rpmh_levels(const struct a630_cmd_db_header *db, const char *name, uint32_t *count)
{
	char id[8] = { 0 };

	strlcpy(id, name, sizeof(id));
	for (unsigned s = 0; s < 8; s++) {
		const struct a630_cmd_db_slave *slave = &db->slave[s];
		const struct a630_cmd_db_entry *entry = (const struct a630_cmd_db_entry *)(db->data + slave->header_offset);

		if (slave->id == 0 || slave->header_offset >= CMD_DB_SIZE - 0x1000 || slave->count > 512) {
			continue;
		}
		for (unsigned i = 0; i < slave->count; i++) {
			if (memcmp(entry[i].id, id, sizeof(id)) == 0) {
				if (entry[i].length < 2 || entry[i].length > 64 || slave->data_offset + entry[i].offset + entry[i].length >= CMD_DB_SIZE - 0x1000) {
					return NULL;
				}
				*count = entry[i].length / 2;
				return (const uint16_t *)(db->data + slave->data_offset + entry[i].offset);
			}
		}
	}
	return NULL;
}

static bool
gmu_gx_votes(uint32_t level, uint32_t *gx_idx, uint32_t *mx_idx)
{
	const struct a630_cmd_db_header *db = (const struct a630_cmd_db_header *)cmd_db_map();
	const uint16_t *pri, *sec;
	uint32_t pc = 0, sc = 0, pindex = 0, sindex = 0, j;

	pri = rpmh_levels(db, "gfx.lvl", &pc);
	sec = rpmh_levels(db, "mx.lvl", &sc);
	if (pri == NULL || sec == NULL) {
		printf("mi8gpu: no auxiliary level data for gfx.lvl/mx.lvl\n");
		return false;
	}
	for (j = 0; j < pc; j++) {
		printf("mi8gpu: gfx.lvl[%u] = %u\n", j, pri[j]);
	}
	for (j = 0; j < sc; j++) {
		printf("mi8gpu: mx.lvl[%u] = %u\n", j, sec[j]);
	}
	for (j = 0; j < pc; j++) {
		if (pri[j] >= level) {
			pindex = j;
			break;
		}
	}
	if (j == pc) {
		printf("mi8gpu: level %u not in gfx.lvl\n", level);
		return false;
	}
	for (j = 0; j < sc; j++) {
		if (sec[j] >= level) {
			sindex = j;
			break;
		} else if (sec[j]) {
			sindex = j;
		}
	}
	*gx_idx = pindex;
	*mx_idx = sindex;
	printf("mi8gpu: GX vote for level %u: gfx.lvl index %u (%u), mx.lvl index %u (%u)\n", level, pindex, pri[pindex], sindex, sec[sindex]);
	return true;
}


/* a6xx_gmu_rpmh_arc_votes_init for one level of one pair of resources. */
static bool
arc_vote(const struct a630_cmd_db_header *db, const char *pri_name, const char *sec_name, uint32_t level, uint32_t *vote)
{
	const uint16_t *pri, *sec;
	uint32_t pc = 0, sc = 0, pindex = 0, sindex = 0, j;

	pri = rpmh_levels(db, pri_name, &pc);
	sec = rpmh_levels(db, sec_name, &sc);
	if (pri == NULL || sec == NULL) {
		return false;
	}
	for (j = 0; j < pc; j++) {
		if (pri[j] >= level) {
			pindex = j;
			break;
		}
	}
	if (j == pc) {
		return false;
	}
	for (j = 0; j < sc; j++) {
		if (sec[j] >= level) {
			sindex = j;
			break;
		} else if (sec[j]) {
			sindex = j;
		}
	}
	*vote = ((pri[pindex] & 0xffffu) << 16) | (sindex << 8) | pindex;
	return true;
}

/* ---- HFI (legacy, a6xx_hfi.c): the host's command queue 0, the GMU's response queue 1 ------------------------ */

#define GMU_HFI_CTRL_STATUS_W   0x5180u         /* GMU_HFI_CTRL_STATUS 0x1f980 */
#define GMU_HFI_CTRL_INIT_W     0x5186u         /* GMU_HFI_CTRL_INIT 0x1f986 */
#define HFI_H2F_MSG_INIT        0u
#define HFI_H2F_MSG_FW_VERSION  1u
#define HFI_H2F_MSG_BW_TABLE    3u
#define HFI_H2F_MSG_PERF_TABLE  4u
#define HFI_H2F_MSG_TEST        5u
#define HFI_F2H_MSG_ERROR       100u
#define HFI_QUEUE_WORDS         1024u

static uint32_t hfi_seqnum;

/* the two sides share cache lines of the header page and the GMU reads/writes memory directly */
static struct mi8_hfi_queue *
hfi_header(uint32_t q)
{
	struct gmu_region *hfi = &gmu_regions[3];

	return (struct mi8_hfi_queue *)(hfi->memory + sizeof(struct mi8_hfi_table)) + q;
}

static uint32_t *
hfi_data(uint32_t q)
{
	return (uint32_t *)(gmu_regions[3].memory + 0x1000 * (q + 1));
}

static bool
a630_hfi_send(uint32_t id, uint32_t *msg, uint32_t dwords, uint32_t *payload, uint32_t payload_words)
{
	struct mi8_hfi_queue *cq = hfi_header(0), *rq = hfi_header(1);
	uint32_t seq = ++hfi_seqnum % 0xfff, index, space;

	to_memory(gmu_regions[3].memory, 0x1000);       /* take the GMU's view of the headers */
	index = cq->write_index;
	space = (cq->read_index - index - 1) & (HFI_QUEUE_WORDS - 1);
	if (space < dwords) {
		printf("mi8gpu: HFI command queue full\n");
		return false;
	}
	msg[0] = (seq << 20) | (0u << 16) | (dwords << 8) | id;
	for (uint32_t i = 0; i < dwords; i++) {
		hfi_data(0)[index] = msg[i];
		index = (index + 1) & (HFI_QUEUE_WORDS - 1);
	}
	to_memory((vm_offset_t)hfi_data(0), 0x1000);
	cq->write_index = index;
	to_memory(gmu_regions[3].memory, 0x1000);
	wr(gmu_base + GMU_WORD(GMU_H2G_INTR_SET_W), 1);
	__asm__ volatile ("dsb sy" ::: "memory");
	for (unsigned round = 0; round < 3; round++) {
		if (!gmu_poll(gmu_base + GMU_WORD(GMU_G2H_INTR_INFO_W), 1, 1, 10000, 100)) {
			printf("mi8gpu: HFI message id %u seq %u: no response within 1 s (INTR_INFO %#x, queue write %u read %u)\n", id, seq,
			    rd(gmu_base + GMU_WORD(GMU_G2H_INTR_INFO_W)), cq->write_index, cq->read_index);
			return false;
		}
		wr(gmu_base + GMU_WORD(GMU_G2H_INTR_CLR_W), 1);
		for (;;) {
			uint32_t resp[19], hdr, n, ri;

			to_memory(gmu_regions[3].memory, 0x1000);
			to_memory((vm_offset_t)hfi_data(1), 0x1000);
			if (rq->read_index == rq->write_index) {
				break;
			}
			ri = rq->read_index;
			hdr = hfi_data(1)[ri];
			n = (hdr >> 8) & 0xff;
			if (n == 0 || n > 19) {
				printf("mi8gpu: HFI response header %#x has size %u\n", hdr, n);
				return false;
			}
			for (uint32_t i = 0; i < n; i++) {
				resp[i] = hfi_data(1)[ri];
				ri = (ri + 1) & (HFI_QUEUE_WORDS - 1);
			}
			rq->read_index = ri;
			to_memory(gmu_regions[3].memory, 0x1000);
			if ((hdr & 0xff) == HFI_F2H_MSG_ERROR) {
				printf("mi8gpu: HFI firmware error message: code %u\n", resp[1]);
				continue;
			}
			if (n < 3 || ((resp[1] >> 20) & 0xfff) != seq) {
				printf("mi8gpu: HFI unexpected response (header %#x ret_header %#x), waiting on\n", hdr, n > 1 ? resp[1] : 0);
				continue;
			}
			printf("mi8gpu: HFI message id %u seq %u acknowledged: error %u payload0 %#x\n", id, seq, resp[2], n > 3 ? resp[3] : 0);
			if (resp[2] != 0) {
				return false;
			}
			if (payload != NULL) {
				for (uint32_t i = 0; i < payload_words && 3 + i < n; i++) {
					payload[i] = resp[3 + i];
				}
			}
			return true;
		}
	}
	printf("mi8gpu: HFI message id %u: response queue stayed empty\n", id);
	return false;
}

static const struct { uint32_t khz, level; } gpu_perf[] = {
	{ 0, 0 }, { 257000, 64 }, { 342000, 128 }, { 414000, 192 }, { 520000, 256 }, { 596000, 320 }, { 675000, 384 }, { 710000, 416 },
};
static const struct { uint32_t khz, level; } gmu_perf[] = { { 0, 0 }, { 200000, 48 }, { 400000, 128 } };

static bool
gmu_hfi_start(void)
{
	const struct a630_cmd_db_header *db = (const struct a630_cmd_db_header *)cmd_db_map();
	uint32_t init[5] = { 0 }, ver[2] = { 0 }, test[1] = { 0 }, version = 0;
	uint32_t perf[43] = { 0 }, bw[160] = { 0 };
	bool ok;

	wr(gmu_base + GMU_WORD(GMU_HFI_CTRL_INIT_W), 1);
	ok = gmu_poll(gmu_base + GMU_WORD(GMU_HFI_CTRL_STATUS_W), 1, 1, 100, 100);
	printf("mi8gpu: HFI_CTRL_INIT: HFI_CTRL_STATUS %#x (%s)\n", rd(gmu_base + GMU_WORD(GMU_HFI_CTRL_STATUS_W)), ok ? "started" : "NOT started");
	if (!ok) {
		return false;
	}
	/* a6xx_hfi_send_gmu_init: segment 0, debug buffer, cold boot (GMU_COLD_BOOT = 1) */
	init[2] = (uint32_t)gmu_regions[1].address;
	init[3] = gmu_regions[1].size;
	init[4] = 1;
	if (!a630_hfi_send(HFI_H2F_MSG_INIT, init, 5, NULL, 0)) {
		return false;
	}
	/* a6xx_hfi_get_fw_version: ask for 1.10 */
	ver[1] = (1u << 28) | (1u << 19) | (1u << 17);
	if (!a630_hfi_send(HFI_H2F_MSG_FW_VERSION, ver, 2, &version, 1)) {
		return false;
	}
	printf("mi8gpu: GMU firmware reports HFI version %#x\n", version);
	/* a6xx_hfi_send_perf_table_v1: levels with their RPMh ARC votes (gfx.lvl+mx.lvl for the GPU, cx.lvl+mx.lvl for the GMU) */
	perf[1] = sizeof(gpu_perf) / sizeof(gpu_perf[0]);
	perf[2] = sizeof(gmu_perf) / sizeof(gmu_perf[0]);
	for (uint32_t i = 0; i < perf[1]; i++) {
		uint32_t vote;

		if (!arc_vote(db, "gfx.lvl", "mx.lvl", gpu_perf[i].level, &vote)) {
			printf("mi8gpu: no GX vote for level %u\n", gpu_perf[i].level);
			return false;
		}
		perf[3 + 2 * i] = vote;
		perf[4 + 2 * i] = gpu_perf[i].khz;
		printf("mi8gpu: perf GX[%u] %u kHz level %u vote %#x\n", i, gpu_perf[i].khz, gpu_perf[i].level, vote);
	}
	for (uint32_t i = 0; i < perf[2]; i++) {
		uint32_t vote;

		if (!arc_vote(db, "cx.lvl", "mx.lvl", gmu_perf[i].level, &vote)) {
			printf("mi8gpu: no CX vote for level %u\n", gmu_perf[i].level);
			return false;
		}
		perf[3 + 32 + 2 * i] = vote;
		perf[4 + 32 + 2 * i] = gmu_perf[i].khz;
		printf("mi8gpu: perf CX[%u] %u kHz level %u vote %#x\n", i, gmu_perf[i].khz, gmu_perf[i].level, vote);
	}
	if (!a630_hfi_send(HFI_H2F_MSG_PERF_TABLE, perf, 43, NULL, 0)) {
		return false;
	}
	/* a6xx_build_bw_table: the 630 GMU does not do bus scaling; one "off" level with fixed CX/DDR commands */
	bw[1] = 1;              /* bw_level_num */
	bw[2] = 3;              /* cnoc_cmds_num */
	bw[3] = 3;              /* ddr_cmds_num */
	bw[4] = 0x05;           /* cnoc_wait_bitmask */
	bw[5] = 0x07;           /* ddr_wait_bitmask */
	bw[6] = 0x50034; bw[7] = 0x5007c; bw[8] = 0x5004c;      /* cnoc_cmds_addrs[6] */
	/* cnoc_cmds_data[2][6] at 12 */
	bw[12] = 0x40000000; bw[13] = 0x00000000; bw[14] = 0x40000000;
	bw[18] = 0x60000001; bw[19] = 0x20000001; bw[20] = 0x60000001;
	bw[24] = 0x50000; bw[25] = 0x5005c; bw[26] = 0x5000c;   /* ddr_cmds_addrs[8] */
	/* ddr_cmds_data[16][8] at 32 */
	bw[32] = 0x40000000; bw[33] = 0x40000000; bw[34] = 0x40000000;
	if (!a630_hfi_send(HFI_H2F_MSG_BW_TABLE, bw, 160, NULL, 0)) {
		return false;
	}
	return a630_hfi_send(HFI_H2F_MSG_TEST, test, 1, NULL, 0);
}

/* a6xx_gmu_set_oob / clear_oob (legacy bits) */
static bool
gmu_oob_set(uint32_t set, uint32_t ack)
{
	bool ok;

	wr(gmu_base + GMU_WORD(GMU_H2G_INTR_SET_W), 1u << set);
	__asm__ volatile ("dsb sy" ::: "memory");
	ok = gmu_poll(gmu_base + GMU_WORD(GMU_G2H_INTR_INFO_W), 1u << ack, 1u << ack, 1000, 100);
	printf("mi8gpu: OOB request bit %u: GMU2HOST_INTR_INFO %#010x (ack bit %u %s)\n", set,
	    rd(gmu_base + GMU_WORD(GMU_G2H_INTR_INFO_W)), ack, ok ? "set" : "NOT set within 100 ms");
	wr(gmu_base + GMU_WORD(GMU_G2H_INTR_CLR_W), 1u << ack);
	return ok;
}

static void
gmu_oob_clear(uint32_t bit)
{
	wr(gmu_base + GMU_WORD(GMU_H2G_INTR_SET_W), 1u << bit);
	__asm__ volatile ("dsb sy" ::: "memory");
}

/* a6xx_gmu_set_freq, legacy firmware: the wanted level's index in the table of the HFI PERF_TABLE message, the bus left to the
 * firmware (index 0xff), and the DCVS out-of-band request (set 23, ack 31, clear 31) to make the GMU act on it. */
#define GMU_DCVS_ACK_OPTION_W   0x23fcu
#define GMU_DCVS_PERF_SETTING_W 0x23fdu
#define GMU_DCVS_BW_SETTING_W   0x23feu
#define GMU_DCVS_RETURN_W       0x23ffu

static bool
gmu_set_freq_quiet(uint32_t index)
{
	bool ok;

	wr(gmu_base + GMU_WORD(GMU_DCVS_ACK_OPTION_W), 0);
	wr(gmu_base + GMU_WORD(GMU_DCVS_PERF_SETTING_W), (3u << 28) | index);
	wr(gmu_base + GMU_WORD(GMU_DCVS_BW_SETTING_W), 0xff);
	ok = gmu_oob_set(23, 31);
	gmu_oob_clear(31);
	return ok && rd(gmu_base + GMU_WORD(GMU_DCVS_RETURN_W)) == 0;
}

static bool
gmu_set_freq(uint32_t index)
{
	bool ok;

	wr(gmu_base + GMU_WORD(GMU_DCVS_ACK_OPTION_W), 0);
	wr(gmu_base + GMU_WORD(GMU_DCVS_PERF_SETTING_W), (3u << 28) | index);
	wr(gmu_base + GMU_WORD(GMU_DCVS_BW_SETTING_W), 0xff);
	ok = gmu_oob_set(23, 31);
	gmu_oob_clear(31);
	sleep_us(1000);
	printf("mi8gpu: GPU frequency index %u asked for (%u kHz): DCVS request %s, GMU_DCVS_RETURN %#x\n", index,
	    index < sizeof(gpu_perf) / sizeof(gpu_perf[0]) ? gpu_perf[index].khz : 0, ok ? "acknowledged" : "NOT acknowledged",
	    rd(gmu_base + GMU_WORD(GMU_DCVS_RETURN_W)));
	return ok;
}

static void
gmu_power_look(const char *when)
{
	printf("mi8gpu: %s: GX GDSCR %#010x (alias %#010x) RPMH_POWER_STATE %#x SPTPRAC %#x BUSY %#010x INTR_INFO %#010x\n", when,
	    rd(a630_gpucc + GPUCC_GX_GDSCR), rd(gmu_base + GMU_WORD(GMU_GX_GDSCR_ALIAS_W)),
	    rd(gmu_base + GMU_WORD(GMU_RPMH_POWER_STATE_W)), rd(gmu_base + GMU_WORD(GMU_SPTPRAC_STATUS_W)),
	    rd(gmu_base + GMU_WORD(GMU_BUSY_STATUS_W)), rd(gmu_base + GMU_WORD(GMU_G2H_INTR_INFO_W)));
}

/* a6xx_sptprac_enable / a6xx_sptprac_disable (legacy, idle level ACTIVE: the host owns SPTP power collapse) */
static void
gmu_sptprac_enable(void)
{
	wr(gmu_base + GMU_WORD(GMU_SPTPRAC_CTRL_W), 0x778000);
	bool ok = gmu_poll(gmu_base + GMU_WORD(GMU_SPTPRAC_STATUS_W), 0x38, 0x28, 100, 1);
	printf("mi8gpu: SPTPRAC enable: status %#x (%s)\n", rd(gmu_base + GMU_WORD(GMU_SPTPRAC_STATUS_W)), ok ? "on" : "NOT on");
}

static void
gmu_sptprac_disable(void)
{
	wr(gmu_base + GMU_WORD(GMU_GX_GDSCR_ALIAS_W), rd(gmu_base + GMU_WORD(GMU_GX_GDSCR_ALIAS_W)) | (1u << 11));
	wr(gmu_base + GMU_WORD(GMU_SPTPRAC_CTRL_W), 0x778001);
	bool ok = gmu_poll(gmu_base + GMU_WORD(GMU_SPTPRAC_STATUS_W), 0x04, 0x04, 100, 100);
	printf("mi8gpu: SPTPRAC disable: status %#x (%s), GX GDSCR %#010x\n", rd(gmu_base + GMU_WORD(GMU_SPTPRAC_STATUS_W)),
	    ok ? "off" : "NOT off", rd(a630_gpucc + GPUCC_GX_GDSCR));
}


/* ---- step 18: read the 3D core's registers while the GMU holds GPU_SET (nothing is written) -------------------- */

#define GPU_PHYS                0x05000000UL    /* qcom,kgsl-3d0 (F-029) */
#define GPU_SIZE                0x40000UL

static vm_offset_t gpu3d;

/* ml_io_map allocates new address space on every call (and panics when it runs out, EXP-0106): map once. */
static vm_offset_t
gpu_map(void)
{
	if (gpu3d == 0) {
		gpu3d = ml_io_map(GPU_PHYS, GPU_SIZE);
	}
	return gpu3d;
}

static void
gpu_look(void)
{
	static const struct { const char *name; uint32_t word; } regs[] = {
		{ "RBBM_STATUS", 0x0210 }, { "RBBM_STATUS3", 0x0213 }, { "RBBM_INT_0_STATUS", 0x0201 },
		{ "RBBM_VBIF_GX_RESET_STATUS", 0x0215 }, { "RBBM_SECVID_TRUST_CNTL", 0xf400 }, { "RBBM_CLOCK_CNTL", 0x00ae },
		{ "RBBM_PERFCTR_CNTL", 0x0500 }, { "CP_SQE_CNTL", 0x0808 }, { "CP_RB_RPTR", 0x0806 }, { "CP_RB_WPTR", 0x0807 },
		{ "CP_CHICKEN_DBG", 0x0841 },
	};
	vm_offset_t gpu = gpu_map();

	for (uint32_t i = 0; i < sizeof(regs) / sizeof(regs[0]); i++) {
		printf("mi8gpu: reading 3D core %s (word %#x)\n", regs[i].name, regs[i].word);
		printf("mi8gpu: 3D core %-28s = %#010x\n", regs[i].name, rd(gpu + 4 * regs[i].word));
	}
}


/* ---- step 19: the a630 hw_init register writes, in TASK-002's ranges, each read back (no SQE, no CP, no IRQ) ---- */

/* Adreno 630 (SDM845) hardware init register tables (Mesa src/freedreno/registers/adreno/a6xx.xml). */
static const struct {
	uint32_t reg;
	uint32_t value;
	const char *name;
} a630_hw_init_table[] = {
	/* ADDRESS: Linux hw_init:1217-1231; SECVID_ADDR_MODE remains caller-owned. */
	{ 0x00842u, 0x00000001u, "REG_A6XX_CP_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1219 hw_init(); a6xx.xml:270 */
	{ 0x00c01u, 0x00000001u, "REG_A6XX_VSC_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1220 hw_init(); a6xx.xml:549 */
	{ 0x08601u, 0x00000001u, "REG_A6XX_GRAS_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1221 hw_init(); a6xx.xml:2215 */
	{ 0x08e05u, 0x00000001u, "REG_A6XX_RB_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1222 hw_init(); a6xx.xml:2823 */
	{ 0x09e01u, 0x00000001u, "REG_A6XX_PC_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1223 hw_init(); a6xx.xml:3430 */
	{ 0x0be05u, 0x00000001u, "REG_A6XX_HLSQ_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1224 hw_init(); a6xx.xml:4963 */
	{ 0x0a601u, 0x00000001u, "REG_A6XX_VFD_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1225 hw_init(); a6xx.xml:3579 */
	{ 0x09601u, 0x00000001u, "REG_A6XX_VPC_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1226 hw_init(); a6xx.xml:3247 */
	{ 0x00e00u, 0x00000001u, "REG_A6XX_UCHE_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1227 hw_init(); a6xx.xml:1201 */
	{ 0x0ae01u, 0x00000001u, "REG_A6XX_SP_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1228 hw_init(); a6xx.xml:4330 */
	{ 0x0b601u, 0x00000001u, "REG_A6XX_TPL1_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1229 hw_init(); a6xx.xml:4541 */
	/* HWCG: Linux a6xx_set_hwcg:705-714; SP clock must already be gated. */
	{ 0x000b0u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_SP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:186; a6xx.xml:816 */
	{ 0x000b1u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_SP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:187; a6xx.xml:817 */
	{ 0x000b2u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_SP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:188; a6xx.xml:818 */
	{ 0x000b3u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_SP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:189; a6xx.xml:819 */
	{ 0x000b4u, 0x02022220u, "REG_A6XX_RBBM_CLOCK_CNTL2_SP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:190; a6xx.xml:820 */
	{ 0x000b5u, 0x02022220u, "REG_A6XX_RBBM_CLOCK_CNTL2_SP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:191; a6xx.xml:821 */
	{ 0x000b6u, 0x02022220u, "REG_A6XX_RBBM_CLOCK_CNTL2_SP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:192; a6xx.xml:822 */
	{ 0x000b7u, 0x02022220u, "REG_A6XX_RBBM_CLOCK_CNTL2_SP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:193; a6xx.xml:823 */
	{ 0x000b8u, 0x00000080u, "REG_A6XX_RBBM_CLOCK_DELAY_SP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:194; a6xx.xml:824 */
	{ 0x000b9u, 0x00000080u, "REG_A6XX_RBBM_CLOCK_DELAY_SP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:195; a6xx.xml:825 */
	{ 0x000bau, 0x00000080u, "REG_A6XX_RBBM_CLOCK_DELAY_SP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:196; a6xx.xml:826 */
	{ 0x000bbu, 0x00000080u, "REG_A6XX_RBBM_CLOCK_DELAY_SP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:197; a6xx.xml:827 */
	{ 0x000bcu, 0x0000f3cfu, "REG_A6XX_RBBM_CLOCK_HYST_SP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:198; a6xx.xml:828 */
	{ 0x000bdu, 0x0000f3cfu, "REG_A6XX_RBBM_CLOCK_HYST_SP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:199; a6xx.xml:829 */
	{ 0x000beu, 0x0000f3cfu, "REG_A6XX_RBBM_CLOCK_HYST_SP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:200; a6xx.xml:830 */
	{ 0x000bfu, 0x0000f3cfu, "REG_A6XX_RBBM_CLOCK_HYST_SP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:201; a6xx.xml:831 */
	{ 0x000c0u, 0x02222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:202; a6xx.xml:832 */
	{ 0x000c1u, 0x02222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:203; a6xx.xml:833 */
	{ 0x000c2u, 0x02222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:204; a6xx.xml:834 */
	{ 0x000c3u, 0x02222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:205; a6xx.xml:835 */
	{ 0x000c4u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:206; a6xx.xml:836 */
	{ 0x000c5u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:207; a6xx.xml:837 */
	{ 0x000c6u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:208; a6xx.xml:838 */
	{ 0x000c7u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:209; a6xx.xml:839 */
	{ 0x000c8u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:210; a6xx.xml:840 */
	{ 0x000c9u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:211; a6xx.xml:841 */
	{ 0x000cau, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:212; a6xx.xml:842 */
	{ 0x000cbu, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:213; a6xx.xml:843 */
	{ 0x000ccu, 0x00022222u, "REG_A6XX_RBBM_CLOCK_CNTL4_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:214; a6xx.xml:844 */
	{ 0x000cdu, 0x00022222u, "REG_A6XX_RBBM_CLOCK_CNTL4_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:215; a6xx.xml:845 */
	{ 0x000ceu, 0x00022222u, "REG_A6XX_RBBM_CLOCK_CNTL4_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:216; a6xx.xml:846 */
	{ 0x000cfu, 0x00022222u, "REG_A6XX_RBBM_CLOCK_CNTL4_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:217; a6xx.xml:847 */
	{ 0x000e0u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:218; a6xx.xml:864 */
	{ 0x000e1u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:219; a6xx.xml:865 */
	{ 0x000e2u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:220; a6xx.xml:866 */
	{ 0x000e3u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:221; a6xx.xml:867 */
	{ 0x000e4u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST2_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:222; a6xx.xml:868 */
	{ 0x000e5u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST2_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:223; a6xx.xml:869 */
	{ 0x000e6u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST2_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:224; a6xx.xml:870 */
	{ 0x000e7u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST2_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:225; a6xx.xml:871 */
	{ 0x000e8u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST3_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:226; a6xx.xml:872 */
	{ 0x000e9u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST3_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:227; a6xx.xml:873 */
	{ 0x000eau, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST3_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:228; a6xx.xml:874 */
	{ 0x000ebu, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST3_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:229; a6xx.xml:875 */
	{ 0x000ecu, 0x00077777u, "REG_A6XX_RBBM_CLOCK_HYST4_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:230; a6xx.xml:876 */
	{ 0x000edu, 0x00077777u, "REG_A6XX_RBBM_CLOCK_HYST4_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:231; a6xx.xml:877 */
	{ 0x000eeu, 0x00077777u, "REG_A6XX_RBBM_CLOCK_HYST4_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:232; a6xx.xml:878 */
	{ 0x000efu, 0x00077777u, "REG_A6XX_RBBM_CLOCK_HYST4_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:233; a6xx.xml:879 */
	{ 0x000d0u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:234; a6xx.xml:848 */
	{ 0x000d1u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:235; a6xx.xml:849 */
	{ 0x000d2u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:236; a6xx.xml:850 */
	{ 0x000d3u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:237; a6xx.xml:851 */
	{ 0x000d4u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY2_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:238; a6xx.xml:852 */
	{ 0x000d5u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY2_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:239; a6xx.xml:853 */
	{ 0x000d6u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY2_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:240; a6xx.xml:854 */
	{ 0x000d7u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY2_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:241; a6xx.xml:855 */
	{ 0x000d8u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY3_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:242; a6xx.xml:856 */
	{ 0x000d9u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY3_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:243; a6xx.xml:857 */
	{ 0x000dau, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY3_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:244; a6xx.xml:858 */
	{ 0x000dbu, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY3_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:245; a6xx.xml:859 */
	{ 0x000dcu, 0x00011111u, "REG_A6XX_RBBM_CLOCK_DELAY4_TP0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:246; a6xx.xml:860 */
	{ 0x000ddu, 0x00011111u, "REG_A6XX_RBBM_CLOCK_DELAY4_TP1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:247; a6xx.xml:861 */
	{ 0x000deu, 0x00011111u, "REG_A6XX_RBBM_CLOCK_DELAY4_TP2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:248; a6xx.xml:862 */
	{ 0x000dfu, 0x00011111u, "REG_A6XX_RBBM_CLOCK_DELAY4_TP3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:249; a6xx.xml:863 */
	{ 0x0010bu, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_UCHE" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:250; a6xx.xml:903 */
	{ 0x0010cu, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_UCHE" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:251; a6xx.xml:904 */
	{ 0x0010du, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_UCHE" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:252; a6xx.xml:905 */
	{ 0x0010eu, 0x00222222u, "REG_A6XX_RBBM_CLOCK_CNTL4_UCHE" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:253; a6xx.xml:906 */
	{ 0x00110u, 0x00000004u, "REG_A6XX_RBBM_CLOCK_HYST_UCHE" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:254; a6xx.xml:908 */
	{ 0x0010fu, 0x00000002u, "REG_A6XX_RBBM_CLOCK_DELAY_UCHE" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:255; a6xx.xml:907 */
	{ 0x000f0u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_RB0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:256; a6xx.xml:880 */
	{ 0x000f1u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_RB1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:257; a6xx.xml:881 */
	{ 0x000f2u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_RB2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:258; a6xx.xml:882 */
	{ 0x000f3u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_RB3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:259; a6xx.xml:883 */
	{ 0x000f4u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_CNTL2_RB0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:260; a6xx.xml:884 */
	{ 0x000f5u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_CNTL2_RB1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:261; a6xx.xml:885 */
	{ 0x000f6u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_CNTL2_RB2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:262; a6xx.xml:886 */
	{ 0x000f7u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_CNTL2_RB3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:263; a6xx.xml:887 */
	{ 0x000f8u, 0x00002220u, "REG_A6XX_RBBM_CLOCK_CNTL_CCU0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:264; a6xx.xml:888 */
	{ 0x000f9u, 0x00002220u, "REG_A6XX_RBBM_CLOCK_CNTL_CCU1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:265; a6xx.xml:889 */
	{ 0x000fau, 0x00002220u, "REG_A6XX_RBBM_CLOCK_CNTL_CCU2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:266; a6xx.xml:890 */
	{ 0x000fbu, 0x00002220u, "REG_A6XX_RBBM_CLOCK_CNTL_CCU3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:267; a6xx.xml:891 */
	{ 0x00100u, 0x00040f00u, "REG_A6XX_RBBM_CLOCK_HYST_RB_CCU0" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:268; a6xx.xml:892 */
	{ 0x00101u, 0x00040f00u, "REG_A6XX_RBBM_CLOCK_HYST_RB_CCU1" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:269; a6xx.xml:893 */
	{ 0x00102u, 0x00040f00u, "REG_A6XX_RBBM_CLOCK_HYST_RB_CCU2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:270; a6xx.xml:894 */
	{ 0x00103u, 0x00040f00u, "REG_A6XX_RBBM_CLOCK_HYST_RB_CCU3" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:271; a6xx.xml:895 */
	{ 0x00104u, 0x05022022u, "REG_A6XX_RBBM_CLOCK_CNTL_RAC" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:272; a6xx.xml:896 */
	{ 0x00105u, 0x00005555u, "REG_A6XX_RBBM_CLOCK_CNTL2_RAC" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:273; a6xx.xml:897 */
	{ 0x00106u, 0x00000011u, "REG_A6XX_RBBM_CLOCK_DELAY_RAC" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:274; a6xx.xml:898 */
	{ 0x00107u, 0x00445044u, "REG_A6XX_RBBM_CLOCK_HYST_RAC" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:275; a6xx.xml:899 */
	{ 0x00108u, 0x04222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TSE_RAS_RBBM" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:276; a6xx.xml:900 */
	{ 0x00114u, 0x00222222u, "REG_A6XX_RBBM_CLOCK_MODE_GPC" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:277; a6xx.xml:912 */
	{ 0x00111u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_MODE_VFD" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:278; a6xx.xml:909 */
	{ 0x0010au, 0x00000000u, "REG_A6XX_RBBM_CLOCK_HYST_TSE_RAS_RBBM" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:279; a6xx.xml:902 */
	{ 0x00116u, 0x04104004u, "REG_A6XX_RBBM_CLOCK_HYST_GPC" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:280; a6xx.xml:914 */
	{ 0x00113u, 0x00000000u, "REG_A6XX_RBBM_CLOCK_HYST_VFD" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:281; a6xx.xml:911 */
	{ 0x0011cu, 0x00000000u, "REG_A6XX_RBBM_CLOCK_DELAY_HLSQ" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:282; a6xx.xml:920 */
	{ 0x00109u, 0x00004000u, "REG_A6XX_RBBM_CLOCK_DELAY_TSE_RAS_RBBM" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:283; a6xx.xml:901 */
	{ 0x00115u, 0x00000200u, "REG_A6XX_RBBM_CLOCK_DELAY_GPC" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:284; a6xx.xml:913 */
	{ 0x00112u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_DELAY_VFD" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:285; a6xx.xml:910 */
	{ 0x00117u, 0x00000002u, "REG_A6XX_RBBM_CLOCK_DELAY_HLSQ_2" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:286; a6xx.xml:915 */
	{ 0x0011bu, 0x00002222u, "REG_A6XX_RBBM_CLOCK_MODE_HLSQ" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:287; a6xx.xml:919 */
	{ 0x00118u, 0x00000222u, "REG_A6XX_RBBM_CLOCK_CNTL_GMU_GX" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:288; a6xx.xml:916 */
	{ 0x00119u, 0x00000111u, "REG_A6XX_RBBM_CLOCK_DELAY_GMU_GX" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:289; a6xx.xml:917 */
	{ 0x0011au, 0x00000555u, "REG_A6XX_RBBM_CLOCK_HYST_GMU_GX" }, /* a6xx_gpu.c:708 a6xx_set_hwcg(); a6xx_catalog.c:290; a6xx.xml:918 */
	/* HWCG_COMMIT: Linux a6xx_set_hwcg:711-714; SP clock must already be re-enabled. */
	{ 0x000aeu, 0x8aa8aa02u, "REG_A6XX_RBBM_CLOCK_CNTL" }, /* a6xx_gpu.c:714 a6xx_set_hwcg(); a6xx.xml:815 */
	/* CORE: Linux hw_init:1244-1353; UBWC uses sdm845_data, not an a660 profile. */
	{ 0x00010u, 0x00000003u, "REG_A6XX_RBBM_VBIF_CLIENT_QOS_CNTL" }, /* a6xx_gpu.c:1251 hw_init(); a6xx.xml:780 */
	{ 0x0302au, 0x00000009u, "REG_A6XX_VBIF_GATE_OFF_WRREQ_EN" }, /* a6xx_gpu.c:1255 hw_init(); a6xx.xml:1236 */
	{ 0x0050bu, 0xffffffffu, "REG_A6XX_RBBM_PERFCTR_GPU_BUSY_MASKED" }, /* a6xx_gpu.c:1261 hw_init(); a6xx.xml:719 */
	{ 0x00e05u, 0xffffffc0u, "REG_A6XX_UCHE_WRITE_RANGE_MAX_LO" }, /* a6xx_gpu.c:1268 hw_init(); a6xx_gpu.c:2769 a6xx_gpu_init(); a6xx.xml:1203 */
	{ 0x00e06u, 0x0001ffffu, "REG_A6XX_UCHE_WRITE_RANGE_MAX_HI" }, /* a6xx_gpu.c:1268 hw_init(); a6xx_gpu.c:2769 a6xx_gpu_init(); a6xx.xml:1203 */
	{ 0x00e09u, 0xfffff000u, "REG_A6XX_UCHE_TRAP_BASE_LO" }, /* a6xx_gpu.c:1269 hw_init(); a6xx_gpu.c:2769 a6xx_gpu_init(); a6xx.xml:1206 */
	{ 0x00e0au, 0x0001ffffu, "REG_A6XX_UCHE_TRAP_BASE_HI" }, /* a6xx_gpu.c:1269 hw_init(); a6xx_gpu.c:2769 a6xx_gpu_init(); a6xx.xml:1206 */
	{ 0x00e07u, 0xfffff000u, "REG_A6XX_UCHE_WRITE_THRU_BASE_LO" }, /* a6xx_gpu.c:1270 hw_init(); a6xx_gpu.c:2769 a6xx_gpu_init(); a6xx.xml:1204 */
	{ 0x00e08u, 0x0001ffffu, "REG_A6XX_UCHE_WRITE_THRU_BASE_HI" }, /* a6xx_gpu.c:1270 hw_init(); a6xx_gpu.c:2769 a6xx_gpu_init(); a6xx.xml:1204 */
	{ 0x00e0bu, 0x00100000u, "REG_A6XX_UCHE_GMEM_RANGE_MIN_LO" }, /* a6xx_gpu.c:1279 hw_init(); a6xx.xml:1208 */
	{ 0x00e0cu, 0x00000000u, "REG_A6XX_UCHE_GMEM_RANGE_MIN_HI" }, /* a6xx_gpu.c:1279 hw_init(); a6xx.xml:1208 */
	{ 0x00e0du, 0x001fffffu, "REG_A6XX_UCHE_GMEM_RANGE_MAX_LO" }, /* a6xx_gpu.c:1281 hw_init(); a6xx.xml:1209 */
	{ 0x00e0eu, 0x00000000u, "REG_A6XX_UCHE_GMEM_RANGE_MAX_HI" }, /* a6xx_gpu.c:1281 hw_init(); a6xx.xml:1209 */
	{ 0x00e18u, 0x00000804u, "REG_A6XX_UCHE_FILTER_CNTL" }, /* a6xx_gpu.c:1288 hw_init(); a6xx.xml:1212 */
	{ 0x00e17u, 0x00000004u, "REG_A6XX_UCHE_CACHE_WAYS" }, /* a6xx_gpu.c:1289 hw_init(); a6xx.xml:1210 */
	{ 0x008c2u, 0x010000c0u, "REG_A6XX_CP_ROQ_THRESHOLDS_2" }, /* a6xx_gpu.c:1299 hw_init(); a6xx.xml:251 */
	{ 0x008c1u, 0x8040362cu, "REG_A6XX_CP_ROQ_THRESHOLDS_1" }, /* a6xx_gpu.c:1300 hw_init(); a6xx.xml:239 */
	{ 0x008c3u, 0x00000080u, "REG_A6XX_CP_MEM_POOL_SIZE" }, /* a6xx_gpu.c:1314 hw_init(); a6xx.xml:267 */
	{ 0x09e00u, 0x00180000u, "REG_A6XX_PC_DBG_ECO_CNTL" }, /* a6xx_gpu.c:1319 hw_init(); a6xx.xml:3428 */
	{ 0x0098du, 0x00000001u, "REG_A6XX_CP_AHB_CNTL" }, /* a6xx_gpu.c:1323 hw_init(); a6xx.xml:455 */
	{ 0x00500u, 0x00000001u, "REG_A6XX_RBBM_PERFCTR_CNTL" }, /* a6xx_gpu.c:1326 hw_init(); a6xx.xml:710 */
	{ 0x008d0u, 0x00000000u, "REG_A6XX_CP_PERFCTR_CP_SEL(0)" }, /* a6xx_gpu.c:1335 hw_init(); a6xx_perfcntrs.xml:10; a6xx.xml:325 */
	{ 0x08e08u, 0x00000004u, "REG_A6XX_RB_NC_MODE_CNTL" }, /* a6xx_gpu.c:767 a6xx_set_ubwc_config(); ubwc_config.c:128-134 sdm845_data; a6xx.xml:2862 */
	{ 0x0b604u, 0x00000004u, "REG_A6XX_TPL1_NC_MODE_CNTL" }, /* a6xx_gpu.c:774 a6xx_set_ubwc_config(); ubwc_config.c:128-134 sdm845_data; a6xx.xml:4548 */
	{ 0x0ae02u, 0x00000004u, "REG_A6XX_SP_NC_MODE_CNTL" }, /* a6xx_gpu.c:779 a6xx_set_ubwc_config(); ubwc_config.c:128-134 sdm845_data; a6xx.xml:4332 */
	{ 0x00e01u, 0x00400000u, "REG_A6XX_UCHE_MODE_CNTL" }, /* a6xx_gpu.c:796 a6xx_set_ubwc_config(); ubwc_config.c:128-134 sdm845_data; a6xx.xml:1202 */
	{ 0x00534u, 0x00000000u, "REG_A6XX_RBBM_NC_MODE_CNTL" }, /* a6xx_gpu.c:799 a6xx_set_ubwc_config(); ubwc_config.c:128-134 sdm845_data; a6xx.xml:729 */
	{ 0x0001fu, 0x401fffffu, "REG_A6XX_RBBM_INTERFACE_HANG_INT_CNTL" }, /* a6xx_gpu.c:1351 hw_init(); a6xx.xml:796 */
	{ 0x00e19u, 0x00000081u, "REG_A6XX_UCHE_CLIENT_PF" }, /* a6xx_gpu.c:1353 hw_init(); a6xx.xml:1213 */
	/* PROTECT: Linux hw_init:1368-1376; caller GMU counters precede CP protection. */
	{ 0x0084fu, 0x0000000bu, "REG_A6XX_CP_PROTECT_CNTL" }, /* a6xx_gpu.c:728 a6xx_set_cp_protect(); a6xx.xml:280 */
	{ 0x00850u, 0x13fc0000u, "REG_A6XX_CP_PROTECT(0)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:509; a6xx.xml:293 */
	{ 0x00851u, 0x00140501u, "REG_A6XX_CP_PROTECT(1)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:510; a6xx.xml:293 */
	{ 0x00852u, 0x0bd0050bu, "REG_A6XX_CP_PROTECT(2)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:511; a6xx.xml:293 */
	{ 0x00853u, 0x8000050eu, "REG_A6XX_CP_PROTECT(3)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:512; a6xx.xml:293 */
	{ 0x00854u, 0x80000510u, "REG_A6XX_CP_PROTECT(4)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:513; a6xx.xml:293 */
	{ 0x00855u, 0x80000534u, "REG_A6XX_CP_PROTECT(5)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:514; a6xx.xml:293 */
	{ 0x00856u, 0x82080800u, "REG_A6XX_CP_PROTECT(6)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:515; a6xx.xml:293 */
	{ 0x00857u, 0x802008a0u, "REG_A6XX_CP_PROTECT(7)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:516; a6xx.xml:293 */
	{ 0x00858u, 0x809008abu, "REG_A6XX_CP_PROTECT(8)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:517; a6xx.xml:293 */
	{ 0x00859u, 0x02b808deu, "REG_A6XX_CP_PROTECT(9)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:518; a6xx.xml:293 */
	{ 0x0085au, 0x81340900u, "REG_A6XX_CP_PROTECT(10)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:519; a6xx.xml:293 */
	{ 0x0085bu, 0x89c8098du, "REG_A6XX_CP_PROTECT(11)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:520; a6xx.xml:293 */
	{ 0x0085cu, 0x80040e00u, "REG_A6XX_CP_PROTECT(12)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:521; a6xx.xml:293 */
	{ 0x0085du, 0x80300e03u, "REG_A6XX_CP_PROTECT(13)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:522; a6xx.xml:293 */
	{ 0x0085eu, 0x830c3c00u, "REG_A6XX_CP_PROTECT(14)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:523; a6xx.xml:293 */
	{ 0x0085fu, 0x7ffc3cc4u, "REG_A6XX_CP_PROTECT(15)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:524; a6xx.xml:293 */
	{ 0x00860u, 0x873c8630u, "REG_A6XX_CP_PROTECT(16)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:525; a6xx.xml:293 */
	{ 0x00861u, 0x80008e00u, "REG_A6XX_CP_PROTECT(17)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:526; a6xx.xml:293 */
	{ 0x00862u, 0x80008e08u, "REG_A6XX_CP_PROTECT(18)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:527; a6xx.xml:293 */
	{ 0x00863u, 0x807c8e50u, "REG_A6XX_CP_PROTECT(19)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:528; a6xx.xml:293 */
	{ 0x00864u, 0x876c9624u, "REG_A6XX_CP_PROTECT(20)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:529; a6xx.xml:293 */
	{ 0x00865u, 0x80049e70u, "REG_A6XX_CP_PROTECT(21)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:530; a6xx.xml:293 */
	{ 0x00866u, 0x861c9e78u, "REG_A6XX_CP_PROTECT(22)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:531; a6xx.xml:293 */
	{ 0x00867u, 0x873ca630u, "REG_A6XX_CP_PROTECT(23)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:532; a6xx.xml:293 */
	{ 0x00868u, 0x8000ae02u, "REG_A6XX_CP_PROTECT(24)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:533; a6xx.xml:293 */
	{ 0x00869u, 0x8cbcae50u, "REG_A6XX_CP_PROTECT(25)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:534; a6xx.xml:293 */
	{ 0x0086au, 0x8000b604u, "REG_A6XX_CP_PROTECT(26)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:535; a6xx.xml:293 */
	{ 0x0086bu, 0x8004be02u, "REG_A6XX_CP_PROTECT(27)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:536; a6xx.xml:293 */
	{ 0x0086cu, 0xdf7cbe20u, "REG_A6XX_CP_PROTECT(28)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:537; a6xx.xml:293 */
	{ 0x0086du, 0xaffcf000u, "REG_A6XX_CP_PROTECT(29)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:538; a6xx.xml:293 */
	{ 0x0086eu, 0x7ffcfc00u, "REG_A6XX_CP_PROTECT(30)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:539; a6xx.xml:293 */
	{ 0x0086fu, 0x80011c00u, "REG_A6XX_CP_PROTECT(31)" }, /* a6xx_gpu.c:739 a6xx_set_cp_protect(); a6xx_catalog.c:540; a6xx.xml:293 */
	/* IRQ: Linux hw_init:1427-1429; caller IRQ handler/gating must be ready. */
	{ 0x00038u, 0x03d0e242u, "REG_A6XX_RBBM_INT_0_MASK" }, /* a6xx_gpu.c:1428 hw_init(); a6xx.xml:800 */
};

/* Audit only: vendor secvid-set-once policy belongs to the caller, not the static replay. */
static const struct {
	uint32_t reg;
	uint32_t value;
	const char *name;
} a630_caller_security_table[] = {
	{ 0x0f803u, 0x00000000u, "REG_A6XX_RBBM_SECVID_TSB_CNTL" }, /* a6xx_gpu.c:1204 hw_init(); a6xx.xml:777 */
	{ 0x0f800u, 0x00000000u, "REG_A6XX_RBBM_SECVID_TSB_TRUSTED_BASE_LO" }, /* a6xx_gpu.c:1214 hw_init(); a6xx.xml:775 */
	{ 0x0f801u, 0x00000000u, "REG_A6XX_RBBM_SECVID_TSB_TRUSTED_BASE_HI" }, /* a6xx_gpu.c:1214 hw_init(); a6xx.xml:775 */
	{ 0x0f802u, 0x00000000u, "REG_A6XX_RBBM_SECVID_TSB_TRUSTED_SIZE" }, /* a6xx_gpu.c:1215 hw_init(); a6xx.xml:776 */
	{ 0x0f810u, 0x00000001u, "REG_A6XX_RBBM_SECVID_TSB_ADDR_MODE_CNTL" }, /* a6xx_gpu.c:1230 hw_init(); a6xx.xml:778 */
};

/* The split prevents GMU read-modify-writes from being moved across HWCG writes. */
enum {
	A630_INIT_ADDRESS_BEGIN = 0,
	A630_INIT_ADDRESS_END = 11,
	A630_INIT_HWCG_BEGIN = 11,
	A630_INIT_HWCG_END = 116,
	A630_INIT_HWCG_COMMIT_BEGIN = 116,
	A630_INIT_HWCG_COMMIT_END = 117,
	A630_INIT_CORE_BEGIN = 117,
	A630_INIT_CORE_END = 146,
	A630_INIT_PROTECT_BEGIN = 146,
	A630_INIT_PROTECT_END = 179,
	A630_INIT_IRQ_BEGIN = 179,
	A630_INIT_IRQ_END = 180,
	A630_INIT_COUNT = 180
};

/* Catalog reglist, without its zero sentinel: zero is not a hardware write. */
static const struct {
	uint32_t reg;
	uint32_t value;
	const char *name;
} a630_hwcg_table[] = {
	{ 0x000b0u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_SP0" }, /* a6xx_catalog.c:186 a630_hwcg[]; a6xx.xml:816 */
	{ 0x000b1u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_SP1" }, /* a6xx_catalog.c:187 a630_hwcg[]; a6xx.xml:817 */
	{ 0x000b2u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_SP2" }, /* a6xx_catalog.c:188 a630_hwcg[]; a6xx.xml:818 */
	{ 0x000b3u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_SP3" }, /* a6xx_catalog.c:189 a630_hwcg[]; a6xx.xml:819 */
	{ 0x000b4u, 0x02022220u, "REG_A6XX_RBBM_CLOCK_CNTL2_SP0" }, /* a6xx_catalog.c:190 a630_hwcg[]; a6xx.xml:820 */
	{ 0x000b5u, 0x02022220u, "REG_A6XX_RBBM_CLOCK_CNTL2_SP1" }, /* a6xx_catalog.c:191 a630_hwcg[]; a6xx.xml:821 */
	{ 0x000b6u, 0x02022220u, "REG_A6XX_RBBM_CLOCK_CNTL2_SP2" }, /* a6xx_catalog.c:192 a630_hwcg[]; a6xx.xml:822 */
	{ 0x000b7u, 0x02022220u, "REG_A6XX_RBBM_CLOCK_CNTL2_SP3" }, /* a6xx_catalog.c:193 a630_hwcg[]; a6xx.xml:823 */
	{ 0x000b8u, 0x00000080u, "REG_A6XX_RBBM_CLOCK_DELAY_SP0" }, /* a6xx_catalog.c:194 a630_hwcg[]; a6xx.xml:824 */
	{ 0x000b9u, 0x00000080u, "REG_A6XX_RBBM_CLOCK_DELAY_SP1" }, /* a6xx_catalog.c:195 a630_hwcg[]; a6xx.xml:825 */
	{ 0x000bau, 0x00000080u, "REG_A6XX_RBBM_CLOCK_DELAY_SP2" }, /* a6xx_catalog.c:196 a630_hwcg[]; a6xx.xml:826 */
	{ 0x000bbu, 0x00000080u, "REG_A6XX_RBBM_CLOCK_DELAY_SP3" }, /* a6xx_catalog.c:197 a630_hwcg[]; a6xx.xml:827 */
	{ 0x000bcu, 0x0000f3cfu, "REG_A6XX_RBBM_CLOCK_HYST_SP0" }, /* a6xx_catalog.c:198 a630_hwcg[]; a6xx.xml:828 */
	{ 0x000bdu, 0x0000f3cfu, "REG_A6XX_RBBM_CLOCK_HYST_SP1" }, /* a6xx_catalog.c:199 a630_hwcg[]; a6xx.xml:829 */
	{ 0x000beu, 0x0000f3cfu, "REG_A6XX_RBBM_CLOCK_HYST_SP2" }, /* a6xx_catalog.c:200 a630_hwcg[]; a6xx.xml:830 */
	{ 0x000bfu, 0x0000f3cfu, "REG_A6XX_RBBM_CLOCK_HYST_SP3" }, /* a6xx_catalog.c:201 a630_hwcg[]; a6xx.xml:831 */
	{ 0x000c0u, 0x02222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TP0" }, /* a6xx_catalog.c:202 a630_hwcg[]; a6xx.xml:832 */
	{ 0x000c1u, 0x02222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TP1" }, /* a6xx_catalog.c:203 a630_hwcg[]; a6xx.xml:833 */
	{ 0x000c2u, 0x02222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TP2" }, /* a6xx_catalog.c:204 a630_hwcg[]; a6xx.xml:834 */
	{ 0x000c3u, 0x02222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TP3" }, /* a6xx_catalog.c:205 a630_hwcg[]; a6xx.xml:835 */
	{ 0x000c4u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_TP0" }, /* a6xx_catalog.c:206 a630_hwcg[]; a6xx.xml:836 */
	{ 0x000c5u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_TP1" }, /* a6xx_catalog.c:207 a630_hwcg[]; a6xx.xml:837 */
	{ 0x000c6u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_TP2" }, /* a6xx_catalog.c:208 a630_hwcg[]; a6xx.xml:838 */
	{ 0x000c7u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_TP3" }, /* a6xx_catalog.c:209 a630_hwcg[]; a6xx.xml:839 */
	{ 0x000c8u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_TP0" }, /* a6xx_catalog.c:210 a630_hwcg[]; a6xx.xml:840 */
	{ 0x000c9u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_TP1" }, /* a6xx_catalog.c:211 a630_hwcg[]; a6xx.xml:841 */
	{ 0x000cau, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_TP2" }, /* a6xx_catalog.c:212 a630_hwcg[]; a6xx.xml:842 */
	{ 0x000cbu, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_TP3" }, /* a6xx_catalog.c:213 a630_hwcg[]; a6xx.xml:843 */
	{ 0x000ccu, 0x00022222u, "REG_A6XX_RBBM_CLOCK_CNTL4_TP0" }, /* a6xx_catalog.c:214 a630_hwcg[]; a6xx.xml:844 */
	{ 0x000cdu, 0x00022222u, "REG_A6XX_RBBM_CLOCK_CNTL4_TP1" }, /* a6xx_catalog.c:215 a630_hwcg[]; a6xx.xml:845 */
	{ 0x000ceu, 0x00022222u, "REG_A6XX_RBBM_CLOCK_CNTL4_TP2" }, /* a6xx_catalog.c:216 a630_hwcg[]; a6xx.xml:846 */
	{ 0x000cfu, 0x00022222u, "REG_A6XX_RBBM_CLOCK_CNTL4_TP3" }, /* a6xx_catalog.c:217 a630_hwcg[]; a6xx.xml:847 */
	{ 0x000e0u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST_TP0" }, /* a6xx_catalog.c:218 a630_hwcg[]; a6xx.xml:864 */
	{ 0x000e1u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST_TP1" }, /* a6xx_catalog.c:219 a630_hwcg[]; a6xx.xml:865 */
	{ 0x000e2u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST_TP2" }, /* a6xx_catalog.c:220 a630_hwcg[]; a6xx.xml:866 */
	{ 0x000e3u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST_TP3" }, /* a6xx_catalog.c:221 a630_hwcg[]; a6xx.xml:867 */
	{ 0x000e4u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST2_TP0" }, /* a6xx_catalog.c:222 a630_hwcg[]; a6xx.xml:868 */
	{ 0x000e5u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST2_TP1" }, /* a6xx_catalog.c:223 a630_hwcg[]; a6xx.xml:869 */
	{ 0x000e6u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST2_TP2" }, /* a6xx_catalog.c:224 a630_hwcg[]; a6xx.xml:870 */
	{ 0x000e7u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST2_TP3" }, /* a6xx_catalog.c:225 a630_hwcg[]; a6xx.xml:871 */
	{ 0x000e8u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST3_TP0" }, /* a6xx_catalog.c:226 a630_hwcg[]; a6xx.xml:872 */
	{ 0x000e9u, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST3_TP1" }, /* a6xx_catalog.c:227 a630_hwcg[]; a6xx.xml:873 */
	{ 0x000eau, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST3_TP2" }, /* a6xx_catalog.c:228 a630_hwcg[]; a6xx.xml:874 */
	{ 0x000ebu, 0x77777777u, "REG_A6XX_RBBM_CLOCK_HYST3_TP3" }, /* a6xx_catalog.c:229 a630_hwcg[]; a6xx.xml:875 */
	{ 0x000ecu, 0x00077777u, "REG_A6XX_RBBM_CLOCK_HYST4_TP0" }, /* a6xx_catalog.c:230 a630_hwcg[]; a6xx.xml:876 */
	{ 0x000edu, 0x00077777u, "REG_A6XX_RBBM_CLOCK_HYST4_TP1" }, /* a6xx_catalog.c:231 a630_hwcg[]; a6xx.xml:877 */
	{ 0x000eeu, 0x00077777u, "REG_A6XX_RBBM_CLOCK_HYST4_TP2" }, /* a6xx_catalog.c:232 a630_hwcg[]; a6xx.xml:878 */
	{ 0x000efu, 0x00077777u, "REG_A6XX_RBBM_CLOCK_HYST4_TP3" }, /* a6xx_catalog.c:233 a630_hwcg[]; a6xx.xml:879 */
	{ 0x000d0u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY_TP0" }, /* a6xx_catalog.c:234 a630_hwcg[]; a6xx.xml:848 */
	{ 0x000d1u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY_TP1" }, /* a6xx_catalog.c:235 a630_hwcg[]; a6xx.xml:849 */
	{ 0x000d2u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY_TP2" }, /* a6xx_catalog.c:236 a630_hwcg[]; a6xx.xml:850 */
	{ 0x000d3u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY_TP3" }, /* a6xx_catalog.c:237 a630_hwcg[]; a6xx.xml:851 */
	{ 0x000d4u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY2_TP0" }, /* a6xx_catalog.c:238 a630_hwcg[]; a6xx.xml:852 */
	{ 0x000d5u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY2_TP1" }, /* a6xx_catalog.c:239 a630_hwcg[]; a6xx.xml:853 */
	{ 0x000d6u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY2_TP2" }, /* a6xx_catalog.c:240 a630_hwcg[]; a6xx.xml:854 */
	{ 0x000d7u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY2_TP3" }, /* a6xx_catalog.c:241 a630_hwcg[]; a6xx.xml:855 */
	{ 0x000d8u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY3_TP0" }, /* a6xx_catalog.c:242 a630_hwcg[]; a6xx.xml:856 */
	{ 0x000d9u, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY3_TP1" }, /* a6xx_catalog.c:243 a630_hwcg[]; a6xx.xml:857 */
	{ 0x000dau, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY3_TP2" }, /* a6xx_catalog.c:244 a630_hwcg[]; a6xx.xml:858 */
	{ 0x000dbu, 0x11111111u, "REG_A6XX_RBBM_CLOCK_DELAY3_TP3" }, /* a6xx_catalog.c:245 a630_hwcg[]; a6xx.xml:859 */
	{ 0x000dcu, 0x00011111u, "REG_A6XX_RBBM_CLOCK_DELAY4_TP0" }, /* a6xx_catalog.c:246 a630_hwcg[]; a6xx.xml:860 */
	{ 0x000ddu, 0x00011111u, "REG_A6XX_RBBM_CLOCK_DELAY4_TP1" }, /* a6xx_catalog.c:247 a630_hwcg[]; a6xx.xml:861 */
	{ 0x000deu, 0x00011111u, "REG_A6XX_RBBM_CLOCK_DELAY4_TP2" }, /* a6xx_catalog.c:248 a630_hwcg[]; a6xx.xml:862 */
	{ 0x000dfu, 0x00011111u, "REG_A6XX_RBBM_CLOCK_DELAY4_TP3" }, /* a6xx_catalog.c:249 a630_hwcg[]; a6xx.xml:863 */
	{ 0x0010bu, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_UCHE" }, /* a6xx_catalog.c:250 a630_hwcg[]; a6xx.xml:903 */
	{ 0x0010cu, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL2_UCHE" }, /* a6xx_catalog.c:251 a630_hwcg[]; a6xx.xml:904 */
	{ 0x0010du, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL3_UCHE" }, /* a6xx_catalog.c:252 a630_hwcg[]; a6xx.xml:905 */
	{ 0x0010eu, 0x00222222u, "REG_A6XX_RBBM_CLOCK_CNTL4_UCHE" }, /* a6xx_catalog.c:253 a630_hwcg[]; a6xx.xml:906 */
	{ 0x00110u, 0x00000004u, "REG_A6XX_RBBM_CLOCK_HYST_UCHE" }, /* a6xx_catalog.c:254 a630_hwcg[]; a6xx.xml:908 */
	{ 0x0010fu, 0x00000002u, "REG_A6XX_RBBM_CLOCK_DELAY_UCHE" }, /* a6xx_catalog.c:255 a630_hwcg[]; a6xx.xml:907 */
	{ 0x000f0u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_RB0" }, /* a6xx_catalog.c:256 a630_hwcg[]; a6xx.xml:880 */
	{ 0x000f1u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_RB1" }, /* a6xx_catalog.c:257 a630_hwcg[]; a6xx.xml:881 */
	{ 0x000f2u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_RB2" }, /* a6xx_catalog.c:258 a630_hwcg[]; a6xx.xml:882 */
	{ 0x000f3u, 0x22222222u, "REG_A6XX_RBBM_CLOCK_CNTL_RB3" }, /* a6xx_catalog.c:259 a630_hwcg[]; a6xx.xml:883 */
	{ 0x000f4u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_CNTL2_RB0" }, /* a6xx_catalog.c:260 a630_hwcg[]; a6xx.xml:884 */
	{ 0x000f5u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_CNTL2_RB1" }, /* a6xx_catalog.c:261 a630_hwcg[]; a6xx.xml:885 */
	{ 0x000f6u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_CNTL2_RB2" }, /* a6xx_catalog.c:262 a630_hwcg[]; a6xx.xml:886 */
	{ 0x000f7u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_CNTL2_RB3" }, /* a6xx_catalog.c:263 a630_hwcg[]; a6xx.xml:887 */
	{ 0x000f8u, 0x00002220u, "REG_A6XX_RBBM_CLOCK_CNTL_CCU0" }, /* a6xx_catalog.c:264 a630_hwcg[]; a6xx.xml:888 */
	{ 0x000f9u, 0x00002220u, "REG_A6XX_RBBM_CLOCK_CNTL_CCU1" }, /* a6xx_catalog.c:265 a630_hwcg[]; a6xx.xml:889 */
	{ 0x000fau, 0x00002220u, "REG_A6XX_RBBM_CLOCK_CNTL_CCU2" }, /* a6xx_catalog.c:266 a630_hwcg[]; a6xx.xml:890 */
	{ 0x000fbu, 0x00002220u, "REG_A6XX_RBBM_CLOCK_CNTL_CCU3" }, /* a6xx_catalog.c:267 a630_hwcg[]; a6xx.xml:891 */
	{ 0x00100u, 0x00040f00u, "REG_A6XX_RBBM_CLOCK_HYST_RB_CCU0" }, /* a6xx_catalog.c:268 a630_hwcg[]; a6xx.xml:892 */
	{ 0x00101u, 0x00040f00u, "REG_A6XX_RBBM_CLOCK_HYST_RB_CCU1" }, /* a6xx_catalog.c:269 a630_hwcg[]; a6xx.xml:893 */
	{ 0x00102u, 0x00040f00u, "REG_A6XX_RBBM_CLOCK_HYST_RB_CCU2" }, /* a6xx_catalog.c:270 a630_hwcg[]; a6xx.xml:894 */
	{ 0x00103u, 0x00040f00u, "REG_A6XX_RBBM_CLOCK_HYST_RB_CCU3" }, /* a6xx_catalog.c:271 a630_hwcg[]; a6xx.xml:895 */
	{ 0x00104u, 0x05022022u, "REG_A6XX_RBBM_CLOCK_CNTL_RAC" }, /* a6xx_catalog.c:272 a630_hwcg[]; a6xx.xml:896 */
	{ 0x00105u, 0x00005555u, "REG_A6XX_RBBM_CLOCK_CNTL2_RAC" }, /* a6xx_catalog.c:273 a630_hwcg[]; a6xx.xml:897 */
	{ 0x00106u, 0x00000011u, "REG_A6XX_RBBM_CLOCK_DELAY_RAC" }, /* a6xx_catalog.c:274 a630_hwcg[]; a6xx.xml:898 */
	{ 0x00107u, 0x00445044u, "REG_A6XX_RBBM_CLOCK_HYST_RAC" }, /* a6xx_catalog.c:275 a630_hwcg[]; a6xx.xml:899 */
	{ 0x00108u, 0x04222222u, "REG_A6XX_RBBM_CLOCK_CNTL_TSE_RAS_RBBM" }, /* a6xx_catalog.c:276 a630_hwcg[]; a6xx.xml:900 */
	{ 0x00114u, 0x00222222u, "REG_A6XX_RBBM_CLOCK_MODE_GPC" }, /* a6xx_catalog.c:277 a630_hwcg[]; a6xx.xml:912 */
	{ 0x00111u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_MODE_VFD" }, /* a6xx_catalog.c:278 a630_hwcg[]; a6xx.xml:909 */
	{ 0x0010au, 0x00000000u, "REG_A6XX_RBBM_CLOCK_HYST_TSE_RAS_RBBM" }, /* a6xx_catalog.c:279 a630_hwcg[]; a6xx.xml:902 */
	{ 0x00116u, 0x04104004u, "REG_A6XX_RBBM_CLOCK_HYST_GPC" }, /* a6xx_catalog.c:280 a630_hwcg[]; a6xx.xml:914 */
	{ 0x00113u, 0x00000000u, "REG_A6XX_RBBM_CLOCK_HYST_VFD" }, /* a6xx_catalog.c:281 a630_hwcg[]; a6xx.xml:911 */
	{ 0x0011cu, 0x00000000u, "REG_A6XX_RBBM_CLOCK_DELAY_HLSQ" }, /* a6xx_catalog.c:282 a630_hwcg[]; a6xx.xml:920 */
	{ 0x00109u, 0x00004000u, "REG_A6XX_RBBM_CLOCK_DELAY_TSE_RAS_RBBM" }, /* a6xx_catalog.c:283 a630_hwcg[]; a6xx.xml:901 */
	{ 0x00115u, 0x00000200u, "REG_A6XX_RBBM_CLOCK_DELAY_GPC" }, /* a6xx_catalog.c:284 a630_hwcg[]; a6xx.xml:913 */
	{ 0x00112u, 0x00002222u, "REG_A6XX_RBBM_CLOCK_DELAY_VFD" }, /* a6xx_catalog.c:285 a630_hwcg[]; a6xx.xml:910 */
	{ 0x00117u, 0x00000002u, "REG_A6XX_RBBM_CLOCK_DELAY_HLSQ_2" }, /* a6xx_catalog.c:286 a630_hwcg[]; a6xx.xml:915 */
	{ 0x0011bu, 0x00002222u, "REG_A6XX_RBBM_CLOCK_MODE_HLSQ" }, /* a6xx_catalog.c:287 a630_hwcg[]; a6xx.xml:919 */
	{ 0x00118u, 0x00000222u, "REG_A6XX_RBBM_CLOCK_CNTL_GMU_GX" }, /* a6xx_catalog.c:288 a630_hwcg[]; a6xx.xml:916 */
	{ 0x00119u, 0x00000111u, "REG_A6XX_RBBM_CLOCK_DELAY_GMU_GX" }, /* a6xx_catalog.c:289 a630_hwcg[]; a6xx.xml:917 */
	{ 0x0011au, 0x00000555u, "REG_A6XX_RBBM_CLOCK_HYST_GMU_GX" }, /* a6xx_catalog.c:290 a630_hwcg[]; a6xx.xml:918 */
};

/* Expanded from the actual protect macros so the infinite final span remains slot 31. */
static const struct {
	uint32_t reg;
	uint32_t value;
	const char *name;
} a630_cp_protect_table[] = {
	{ 0x00850u, 0x13fc0000u, "REG_A6XX_CP_PROTECT(0)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:509; a6xx.xml:293 */
	{ 0x00851u, 0x00140501u, "REG_A6XX_CP_PROTECT(1)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:510; a6xx.xml:293 */
	{ 0x00852u, 0x0bd0050bu, "REG_A6XX_CP_PROTECT(2)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:511; a6xx.xml:293 */
	{ 0x00853u, 0x8000050eu, "REG_A6XX_CP_PROTECT(3)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:512; a6xx.xml:293 */
	{ 0x00854u, 0x80000510u, "REG_A6XX_CP_PROTECT(4)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:513; a6xx.xml:293 */
	{ 0x00855u, 0x80000534u, "REG_A6XX_CP_PROTECT(5)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:514; a6xx.xml:293 */
	{ 0x00856u, 0x82080800u, "REG_A6XX_CP_PROTECT(6)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:515; a6xx.xml:293 */
	{ 0x00857u, 0x802008a0u, "REG_A6XX_CP_PROTECT(7)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:516; a6xx.xml:293 */
	{ 0x00858u, 0x809008abu, "REG_A6XX_CP_PROTECT(8)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:517; a6xx.xml:293 */
	{ 0x00859u, 0x02b808deu, "REG_A6XX_CP_PROTECT(9)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:518; a6xx.xml:293 */
	{ 0x0085au, 0x81340900u, "REG_A6XX_CP_PROTECT(10)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:519; a6xx.xml:293 */
	{ 0x0085bu, 0x89c8098du, "REG_A6XX_CP_PROTECT(11)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:520; a6xx.xml:293 */
	{ 0x0085cu, 0x80040e00u, "REG_A6XX_CP_PROTECT(12)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:521; a6xx.xml:293 */
	{ 0x0085du, 0x80300e03u, "REG_A6XX_CP_PROTECT(13)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:522; a6xx.xml:293 */
	{ 0x0085eu, 0x830c3c00u, "REG_A6XX_CP_PROTECT(14)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:523; a6xx.xml:293 */
	{ 0x0085fu, 0x7ffc3cc4u, "REG_A6XX_CP_PROTECT(15)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:524; a6xx.xml:293 */
	{ 0x00860u, 0x873c8630u, "REG_A6XX_CP_PROTECT(16)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:525; a6xx.xml:293 */
	{ 0x00861u, 0x80008e00u, "REG_A6XX_CP_PROTECT(17)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:526; a6xx.xml:293 */
	{ 0x00862u, 0x80008e08u, "REG_A6XX_CP_PROTECT(18)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:527; a6xx.xml:293 */
	{ 0x00863u, 0x807c8e50u, "REG_A6XX_CP_PROTECT(19)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:528; a6xx.xml:293 */
	{ 0x00864u, 0x876c9624u, "REG_A6XX_CP_PROTECT(20)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:529; a6xx.xml:293 */
	{ 0x00865u, 0x80049e70u, "REG_A6XX_CP_PROTECT(21)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:530; a6xx.xml:293 */
	{ 0x00866u, 0x861c9e78u, "REG_A6XX_CP_PROTECT(22)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:531; a6xx.xml:293 */
	{ 0x00867u, 0x873ca630u, "REG_A6XX_CP_PROTECT(23)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:532; a6xx.xml:293 */
	{ 0x00868u, 0x8000ae02u, "REG_A6XX_CP_PROTECT(24)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:533; a6xx.xml:293 */
	{ 0x00869u, 0x8cbcae50u, "REG_A6XX_CP_PROTECT(25)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:534; a6xx.xml:293 */
	{ 0x0086au, 0x8000b604u, "REG_A6XX_CP_PROTECT(26)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:535; a6xx.xml:293 */
	{ 0x0086bu, 0x8004be02u, "REG_A6XX_CP_PROTECT(27)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:536; a6xx.xml:293 */
	{ 0x0086cu, 0xdf7cbe20u, "REG_A6XX_CP_PROTECT(28)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:537; a6xx.xml:293 */
	{ 0x0086du, 0xaffcf000u, "REG_A6XX_CP_PROTECT(29)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:538; a6xx.xml:293 */
	{ 0x0086eu, 0x7ffcfc00u, "REG_A6XX_CP_PROTECT(30)" }, /* a6xx_gpu.c:736 a6xx_set_cp_protect(); a6xx_catalog.c:539; a6xx.xml:293 */
	{ 0x0086fu, 0x80011c00u, "REG_A6XX_CP_PROTECT(31)" }, /* a6xx_gpu.c:739 a6xx_set_cp_protect(); a6xx_catalog.c:540; a6xx.xml:293 */
};

/* Metadata is not MMIO: cached-coherent is a Linux quirk, not proof of XNU coherency. */
static const struct {
	const char *name;
	uint32_t value;
} a630_constants[] = {
	{ "chip_id", 0x06030001u }, /* a6xx_catalog.c:947-968 a630 entry */
	{ "gmem_bytes", 0x00100000u }, /* a6xx_catalog.c:947-968 a630 entry */
	{ "quirks", 0x00000050u }, /* a6xx_catalog.c:958-959 a630 entry; adreno_gpu.h:64-66 */
	{ "gmu_cgc_mode", 0x00020202u }, /* a6xx_catalog.c:947-968 a630 entry */
	{ "prim_fifo_threshold", 0x00180000u }, /* a6xx_catalog.c:947-968 a630 entry */
	{ "protect_count", 0x00000020u }, /* a6xx_catalog.c:508-542 a630_protect_regs; adreno_gpu.h:170-175 */
	{ "protect_count_max", 0x00000020u }, /* a6xx_catalog.c:508-542 a630_protect_regs; adreno_gpu.h:170-175 */
	{ "highest_bank_bit", 0x0000000fu }, /* ubwc_config.c:128-134 sdm845_data; ubwc.h:qcom_ubwc_*() */
	{ "ubwc_enc_version", 0x20000000u }, /* ubwc_config.c:128-134 sdm845_data; ubwc.h:qcom_ubwc_*() */
	{ "ubwc_dec_version", 0x20000000u }, /* ubwc_config.c:128-134 sdm845_data; ubwc.h:qcom_ubwc_*() */
	{ "ubwc_swizzle", 0x00000006u }, /* ubwc_config.c:128-134 sdm845_data; ubwc.h:qcom_ubwc_*() */
	{ "macrotile_mode", 0x00000000u }, /* ubwc_config.c:128-134 sdm845_data; ubwc.h:qcom_ubwc_*() */
	{ "min_access_length_bytes", 0x00000020u }, /* ubwc_config.c:128-134 sdm845_data; ubwc.h:qcom_ubwc_*() */
	{ "quirk_cached_coherent", 0x00000010u }, /* a6xx_catalog.c:958-959 a630 entry; adreno_gpu.h:64-66 */
	{ "quirk_4gb_va", 0x00000040u }, /* a6xx_catalog.c:958-959 a630 entry; adreno_gpu.h:64-66 */
	{ "hw_apriv", 0x00000000u }, /* a6xx_catalog.c:958-959 a630 entry; adreno_gpu.h:64-66 */
	{ "pwrup_reglist_present", 0x00000000u }, /* a6xx_catalog.c:947-968 a630 entry */
};

static bool
a630_hw_init_range(vm_offset_t gpu_base, uint32_t first, uint32_t end)
{
	/* Reject invalid software ranges before the first write; GX readiness is caller-owned. */
	if (gpu_base == 0 || (gpu_base & 3) != 0 || first > end || end > A630_INIT_COUNT) {
		return false;
	}
	for (uint32_t i = first; i < end; i++) {
		wr(gpu_base + ((vm_offset_t)a630_hw_init_table[i].reg << 2), a630_hw_init_table[i].value);
	}
	return true;
}

static bool
a630_hw_init(vm_offset_t gpu_base)
{
	/* Static replay only: caller must use ranges where the GMU/security/IRQ a630_steps interleave. */
	return a630_hw_init_range(gpu_base, 0, A630_INIT_COUNT);
}

#define GMU_AO_CGC_MODE_W       0x9309u         /* GPU_GMU_AO_GMU_CGC_MODE_CNTL 0x23b09 */
#define GMU_AO_CGC_DELAY_W      0x930au
#define GMU_AO_CGC_HYST_W       0x930bu
#define GMU_AO_BUSY_MASK_W      0x930eu         /* GPU_GMU_AO_GPU_CX_BUSY_MASK 0x23b0e */
#define GMU_GX_SPTPRAC_CLK_W    0x0080u         /* GPU_GMU_GX_SPTPRAC_CLOCK_CONTROL 0x1a880 */
#define GMU_PWR_CNT_ENABLE_W    0x5040u
#define GMU_PWR_CNT_SELECT0_W   0x5041u         /* GMU_CX_GMU_POWER_COUNTER_SELECT_0 0x1f841 */

static uint32_t gpu_writes, gpu_differs;

static void
gpu_put(uint32_t word, uint32_t value, const char *name)
{
	uint32_t back;

	if ((gpu_writes++ & 7) == 0) {
		printf("mi8gpu: 3D core write #%u %s (word %#x)\n", gpu_writes, name, word);
	}
	wr(gpu3d + 4 * word, value);
	__asm__ volatile ("dsb sy" ::: "memory");
	back = rd(gpu3d + 4 * word);
	if (back != value) {
		gpu_differs++;
		printf("mi8gpu: 3D core %s (word %#x): wrote %#010x read back %#010x\n", name, word, value, back);
	}
}

static void
gpu_range(const char *what, uint32_t first, uint32_t end)
{
	uint32_t before = gpu_differs;

	printf("mi8gpu: writing %s: entries %u..%u\n", what, first, end);
	for (uint32_t i = first; i < end; i++) {
		gpu_put(a630_hw_init_table[i].reg, a630_hw_init_table[i].value, a630_hw_init_table[i].name);
	}
	printf("mi8gpu: %s done: %u of %u read back different\n", what, gpu_differs - before, end - first);
}

static void
gpu_init(void)
{
	uint32_t clock_cntl, v;
	bool secvid_done;

	gpu_map();
	/*
	 * hw_init:1204, 1214-1215: the trusted-buffer registers are zeroed first. The phone's device tree says
	 * qcom,gpu-quirk-secvid-set-once: TrustZone lets the SECVID registers be written once, and a second write
	 * resets the phone (EXP-0110 -> EXP-0111, EXP-0114 run 2 -> 3, U-060). After the first run the 3D core is out of
	 * secure mode and keeps that across a slumber, so a core that reads SECVID_TRUST_CNTL 0 has had them set.
	 */
	secvid_done = rd(gpu3d + 4 * 0xf400) == 0;
	if (secvid_done) {
		printf("mi8gpu: SECVID_TRUST_CNTL is already 0: the SECVID registers have been set (set-once): not written again\n");
	} else {
		for (uint32_t i = 0; i < 4; i++) {
			gpu_put(a630_caller_security_table[i].reg, a630_caller_security_table[i].value, a630_caller_security_table[i].name);
		}
	}
	gpu_range("ADDRESS", A630_INIT_ADDRESS_BEGIN, A630_INIT_ADDRESS_END);
	if (!secvid_done) {
		gpu_put(a630_caller_security_table[4].reg, a630_caller_security_table[4].value, a630_caller_security_table[4].name);
	}
	/* a6xx_set_hwcg: GMU clock-gating mode/delay/hysteresis, then see whether the GPU's is already set */
	wr(gmu_base + GMU_WORD(GMU_AO_CGC_MODE_W), 0x20202);
	wr(gmu_base + GMU_WORD(GMU_AO_CGC_DELAY_W), 0x10111);
	wr(gmu_base + GMU_WORD(GMU_AO_CGC_HYST_W), 0x5555);
	printf("mi8gpu: GMU CGC mode/delay/hyst now %#x/%#x/%#x\n", rd(gmu_base + GMU_WORD(GMU_AO_CGC_MODE_W)),
	    rd(gmu_base + GMU_WORD(GMU_AO_CGC_DELAY_W)), rd(gmu_base + GMU_WORD(GMU_AO_CGC_HYST_W)));
	clock_cntl = rd(gpu3d + 4 * 0xae);
	printf("mi8gpu: RBBM_CLOCK_CNTL %#010x (the table assumes a value other than 0x8aa8aa02)\n", clock_cntl);
	if (clock_cntl == 0x8aa8aa02) {
		printf("mi8gpu: hardware clock gating is already on; HWCG and its commit are skipped as in Linux\n");
	} else {
		v = rd(gmu_base + GMU_WORD(GMU_GX_SPTPRAC_CLK_W));
		printf("mi8gpu: GX_SPTPRAC_CLOCK_CONTROL %#x: clearing bit 0\n", v);
		wr(gmu_base + GMU_WORD(GMU_GX_SPTPRAC_CLK_W), v & ~1u);
		gpu_range("HWCG", A630_INIT_HWCG_BEGIN, A630_INIT_HWCG_END);
		wr(gmu_base + GMU_WORD(GMU_GX_SPTPRAC_CLK_W), rd(gmu_base + GMU_WORD(GMU_GX_SPTPRAC_CLK_W)) | 1u);
		printf("mi8gpu: GX_SPTPRAC_CLOCK_CONTROL now %#x\n", rd(gmu_base + GMU_WORD(GMU_GX_SPTPRAC_CLK_W)));
		gpu_range("HWCG_COMMIT", A630_INIT_HWCG_COMMIT_BEGIN, A630_INIT_HWCG_COMMIT_END);
	}
	gpu_range("CORE", A630_INIT_CORE_BEGIN, A630_INIT_CORE_END);
	/* hw_init:1369-1373: GMU busy mask and power counters */
	wr(gmu_base + GMU_WORD(GMU_AO_BUSY_MASK_W), 0xff000000);
	v = rd(gmu_base + GMU_WORD(GMU_PWR_CNT_SELECT0_W));
	wr(gmu_base + GMU_WORD(GMU_PWR_CNT_SELECT0_W), (v & ~0xffu) | (1u << 5));
	wr(gmu_base + GMU_WORD(GMU_PWR_CNT_ENABLE_W), 1);
	printf("mi8gpu: GMU busy mask %#x, power counter select %#x, enable %#x\n", rd(gmu_base + GMU_WORD(GMU_AO_BUSY_MASK_W)),
	    rd(gmu_base + GMU_WORD(GMU_PWR_CNT_SELECT0_W)), rd(gmu_base + GMU_WORD(GMU_PWR_CNT_ENABLE_W)));
	gpu_range("PROTECT", A630_INIT_PROTECT_BEGIN, A630_INIT_PROTECT_END);
	printf("mi8gpu: IRQ entry %u is not written (no interrupt path); SECVID_TRUST_CNTL is not written (zap's job)\n", A630_INIT_IRQ_BEGIN);
	printf("mi8gpu: 3D core writes: %u, read back different: %u; RBBM_STATUS %#x, INT_0_STATUS %#x, SECVID_TRUST_CNTL %#x\n",
	    gpu_writes, gpu_differs, rd(gpu3d + 4 * 0x210), rd(gpu3d + 4 * 0x201), rd(gpu3d + 4 * 0xf400));
}


/* ---- step 20, second half: SQE microcode, ring, CP_SQE_CNTL=1 and the CP_ME_INIT packet (a6xx_gpu.c hw_init/cp_init) ---- */

static uint32_t
pm4_parity(uint32_t val)
{
	return (0x9669 >> (0xF & (val ^ (val >> 4) ^ (val >> 8) ^ (val >> 12) ^ (val >> 16) ^ (val >> 20) ^ (val >> 24) ^ (val >> 28)))) & 1;
}

static uint32_t
pkt7(uint32_t opcode, uint32_t cnt)
{
	return 0x70000000u | cnt | (pm4_parity(cnt) << 15) | ((opcode & 0x7f) << 16) | (pm4_parity(opcode) << 23);
}

#define CP_ME_INIT_OPCODE       0x48u
#define CP_MEM_WRITE_OPCODE    0x3du
#define CP_SET_SECURE_MODE_OPCODE 0x66u

static bool zap_authenticated;
static bool zap_load(bool keep);
static void zap_release(void);
static void gpu_fill_screen(void);
static void screen_check(const char *when);
static uint32_t cp_wptr;
static bool cp_ok;
static bool mi8_keep;           /* boot-arg gpu=1: the GPU is started and kept on for the window server */
static uint32_t gmu_old_ao, gmu_old_h2h;   /* the GMU interrupt masks found at the start */
static bool gpu_nonsecure;      /* zap authenticated and the CP has switched the 3D core out of secure mode */
static bool a630_kept;

static void
gpu_cp_start(void)
{
	static const uint32_t me_init[8] = { 0x2f, 0x3, 0x20000000, 0, 0, 0, 0, 0 };
	uint32_t *ring = (uint32_t *)g3d_regions[1].memory, wptr = 0, rptr = 0, status = 0, hang = 0;
	vm_offset_t cb = smmu_cb(G3D_CTX);
	bool done = false;

	if (!g3d_ready || gpu3d == 0) {
		printf("mi8gpu: the 3D core's address space is not ready; the CP is not started\n");
		return;
	}
	/* GX registers survive a slumber (EXP-0108: HWCG was still on): make sure the CP of an earlier run is halted first */
	printf("mi8gpu: CP_SQE_CNTL was %#x, RB_RPTR %u WPTR %u; halting it before the setup\n", rd(gpu3d + 4 * 0x0808), rd(gpu3d + 4 * 0x0806), rd(gpu3d + 4 * 0x0807));
	gpu_put(0x0808, 0, "REG_A6XX_CP_SQE_CNTL (halt)");
	wr(gpu3d + 4 * 0x0807, 0);
	/* hw_init: SQE_INSTR_BASE, RB_BASE, RB_CNTL (default size/block with NO_UPDATE: no hw_apriv on a630) */
	gpu_put(0x0830, (uint32_t)g3d_regions[0].address, "REG_A6XX_CP_SQE_INSTR_BASE_LO");
	gpu_put(0x0831, (uint32_t)(g3d_regions[0].address >> 32), "REG_A6XX_CP_SQE_INSTR_BASE_HI");
	gpu_put(0x0800, (uint32_t)g3d_regions[1].address, "REG_A6XX_CP_RB_BASE_LO");
	gpu_put(0x0801, (uint32_t)(g3d_regions[1].address >> 32), "REG_A6XX_CP_RB_BASE_HI");
	gpu_put(0x0802, (12u | (2u << 8) | (1u << 27)), "REG_A6XX_CP_RB_CNTL");
	/* a6xx_cp_init: CP_ME_INIT with 8 words */
	ring[wptr++] = pkt7(CP_ME_INIT_OPCODE, 8);
	for (uint32_t i = 0; i < 8; i++) {
		ring[wptr++] = me_init[i];
	}
	to_memory(g3d_regions[1].memory, g3d_regions[1].size);
	printf("mi8gpu: ring: %u words, first %#010x %#010x %#010x; CP_SQE_CNTL <- 1\n", wptr, ring[0], ring[1], ring[2]);
	gpu_put(0x0808, 1, "REG_A6XX_CP_SQE_CNTL");
	printf("mi8gpu: CP_RB_WPTR <- %u (a6xx_flush)\n", wptr);
	wr(gpu3d + 4 * 0x0807, wptr);
	__asm__ volatile ("dsb sy" ::: "memory");
	for (uint32_t i = 0; i < 500; i++) {
		rptr = rd(gpu3d + 4 * 0x0806);
		if (rptr == wptr) {
			done = true;
			break;
		}
		sleep_us(100);
	}
	status = rd(gpu3d + 4 * 0x0210);
	hang = rd(gpu3d + 4 * 0x0201);
	cp_wptr = wptr;
	cp_ok = done;
	printf("mi8gpu: CP %s: RB_RPTR %u WPTR %u, RBBM_STATUS %#010x INT_0_STATUS %#010x\n", done ? "CONSUMED the ring" : "did NOT consume the ring",
	    rptr, rd(gpu3d + 4 * 0x0807), status, hang);
	printf("mi8gpu: after: SQE_CNTL %#x, 3D core context bank %u FSR %#010x FSYNR0 %#010x FAR %#010x, global FSR %#010x\n",
	    rd(gpu3d + 4 * 0x0808), G3D_CTX, rd(cb + CB_FSR), rd(cb + CB_FSYNR0), rd(cb + CB_FAR_LO), rd(a630_smmu + SMMU_SGFSR));
}


/* ---- step 21: zap shader + CP_SET_SECURE_MODE(0) (a6xx hw_init:1491-1498), then a first real command ------------- */

static bool
gpu_wait_ring(uint32_t wptr, const char *what)
{
	uint32_t rptr = 0;

	to_memory(g3d_regions[1].memory, g3d_regions[1].size);
	wr(gpu3d + 4 * 0x0807, wptr);
	__asm__ volatile ("dsb sy" ::: "memory");
	for (uint32_t i = 0; i < 500; i++) {
		rptr = rd(gpu3d + 4 * 0x0806);
		if (rptr == wptr) {
			break;
		}
		sleep_us(100);
	}
	/* a6xx_idle: RBBM_STATUS without CP_AHB_BUSY_CX_MASTER (bit 0) must be 0 and no hang interrupt */
	for (uint32_t i = 0; i < 1000 && (rd(gpu3d + 4 * 0x0210) & ~0x1u); i++) {
		sleep_us(100);
	}
	printf("mi8gpu: %s: RB_RPTR %u WPTR %u, RBBM_STATUS %#010x INT_0_STATUS %#010x, CB1 FSR %#010x FSYNR0 %#x\n", what, rptr, wptr,
	    rd(gpu3d + 4 * 0x0210), rd(gpu3d + 4 * 0x0201), rd(smmu_cb(G3D_CTX) + CB_FSR), rd(smmu_cb(G3D_CTX) + CB_FSYNR0));
	return rptr == wptr && !(rd(gpu3d + 4 * 0x0210) & ~0x1u);
}

static void
gpu_zap_and_command(void)
{
	uint32_t *ring = (uint32_t *)g3d_regions[1].memory, wptr = cp_wptr;
	volatile uint32_t *memptrs = (volatile uint32_t *)g3d_regions[2].memory;

	if (!cp_ok || !g3d_ready) {
		printf("mi8gpu: the CP has not taken CP_ME_INIT; no zap\n");
		return;
	}
	printf("mi8gpu: SECVID_TRUST_CNTL before: %#x\n", rd(gpu3d + 4 * 0xf400));
	bool ok;

	if (rd(gpu3d + 4 * 0xf400) == 0) {
		/* a slumber leaves the core where it was (EXP-0114): out of secure mode, with the zap still authenticated if it was kept */
		printf("mi8gpu: the 3D core is already out of secure mode: the zap shader is not loaded again, no CP_SET_SECURE_MODE\n");
		ok = true;
	} else {
		if (!zap_load(true)) {
			printf("mi8gpu: zap not authenticated; the secure mode is left as it is\n");
			return;
		}
		ring[wptr++] = pkt7(CP_SET_SECURE_MODE_OPCODE, 1);
		ring[wptr++] = 0;
		printf("mi8gpu: CP_SET_SECURE_MODE(0) submitted\n");
		ok = gpu_wait_ring(wptr, "after CP_SET_SECURE_MODE");
	}
	printf("mi8gpu: SECVID_TRUST_CNTL after: %#x (%s); GPU idle: %s\n", rd(gpu3d + 4 * 0xf400),
	    rd(gpu3d + 4 * 0xf400) == 0 ? "NON-SECURE MODE" : "still secure", ok ? "yes" : "NO");
	gpu_nonsecure = ok && rd(gpu3d + 4 * 0xf400) == 0;
	if (!ok) {
		return;
	}
	/* the first real command: CP_MEM_WRITE of two words into the memptrs page, read back by us afterwards */
	memptrs[2] = memptrs[3] = 0;
	to_memory((vm_offset_t)memptrs, 0x1000);
	ring[wptr++] = pkt7(CP_MEM_WRITE_OPCODE, 4);
	ring[wptr++] = (uint32_t)(g3d_regions[2].address + 8);
	ring[wptr++] = (uint32_t)((g3d_regions[2].address + 8) >> 32);
	ring[wptr++] = 0xc0ffee21;
	ring[wptr++] = 0x0badf00d;
	printf("mi8gpu: CP_MEM_WRITE submitted (iova %#llx <- c0ffee21 0badf00d)\n", g3d_regions[2].address + 8);
	ok = gpu_wait_ring(wptr, "after CP_MEM_WRITE");
	cp_wptr = wptr;
	to_memory((vm_offset_t)memptrs, 0x1000);
	printf("mi8gpu: memptrs[2..3] = %#010x %#010x -> the CP's first write %s\n", memptrs[2], memptrs[3],
	    (memptrs[2] == 0xc0ffee21 && memptrs[3] == 0x0badf00d) ? "ARRIVED in memory" : "did NOT arrive");
	if (ok && gmu_last_step >= 22 && memptrs[2] == 0xc0ffee21 && memptrs[3] == 0x0badf00d) {
		uint32_t passes = 1;

		(void)passes;
		cp_wptr = wptr;
		for (uint32_t pass = 0; pass < passes && pass < 60; pass++) {
			printf("mi8gpu: painting pass %u of %u\n", pass + 1, passes);
			gpu_fill_screen();
			if (pass + 1 < passes) {
				sleep_us(700000);
				screen_check("before the next pass (what is on the screen now)");
			}
		}
	}
}


/* ---- step 22: the CP, not the CPU, writes the picture into the screen's frame buffer ------------------------ */


static uint32_t
screen_expected(uint32_t x, uint32_t y)
{
	static const uint32_t bars[8] = { 0xffffffff, 0xffffff00, 0xff00ffff, 0xff00ff00, 0xffff00ff, 0xffff0000, 0xff0000ff, 0xff000000 };

	if (y >= G3D_FB_HEIGHT - 240) {
		uint32_t v = x * 255 / (G3D_FB_WIDTH - 1);

		return 0xff000000u | (v << 16) | (v << 8) | v;
	}
	if (y < 8 || x < 8 || x >= G3D_FB_WIDTH - 8) {
		return 0xffffffff;
	}
	return bars[x * 8 / G3D_FB_WIDTH];
}

/* Read the frame buffer back through the console's mapping (write-combining: no CPU cache holds old pixels). */
static void
screen_check(const char *when)
{
	volatile uint32_t *fb = (volatile uint32_t *)vinfo.v_baseaddr;
	uint32_t same = 0, differ = 0, seed = 12345;

	if (fb == NULL || vinfo.v_rowbytes != G3D_FB_WIDTH * 4 || vinfo.v_height != G3D_FB_HEIGHT) {
		printf("mi8gpu: %s: the console's mapping is not usable for a check (base %#lx rowbytes %u height %u)\n", when, vinfo.v_baseaddr,
		    vinfo.v_rowbytes, vinfo.v_height);
		return;
	}
	for (uint32_t i = 0; i < 4000; i++) {
		uint32_t x, y;

		seed = seed * 1664525u + 1013904223u;
		x = (seed >> 8) % G3D_FB_WIDTH;
		seed = seed * 1664525u + 1013904223u;
		y = (seed >> 8) % G3D_FB_HEIGHT;
		if ((fb[y * G3D_FB_WIDTH + x] & 0xffffffu) == (screen_expected(x, y) & 0xffffffu)) {
			same++;
		} else {
			differ++;
		}
	}
	printf("mi8gpu: %s: %u of 4000 sampled pixels are the CP's pattern, %u are something else\n", when, same, differ);
}

static void
gpu_fill_screen(void)
{
	uint32_t *ring = (uint32_t *)g3d_regions[1].memory, wptr = cp_wptr & 8191u, sent = 0;
	const uint32_t total = G3D_FB_WIDTH * G3D_FB_HEIGHT, chunk = 1000, ring_words = 8192;
	/* BGRA words 0xAARRGGBB: white, yellow, cyan, green, magenta, red, blue, black */
	static const uint32_t bars[8] = { 0xffffffff, 0xffffff00, 0xff00ffff, 0xff00ff00, 0xffff00ff, 0xffff0000, 0xff0000ff, 0xff000000 };
	uint64_t t0 = mach_absolute_time(), t1;
	uint32_t batches = 0;
	bool ok = true;

	printf("mi8gpu: painting the screen: %u x %u pixels, %u dwords, from iova %#llx (phys %#llx); kernel's own screen: base %#lx rowbytes %lu %lux%lu\n",
	    G3D_FB_WIDTH, G3D_FB_HEIGHT, total, (uint64_t)G3D_FB_IOVA, (uint64_t)G3D_FB_PHYS, PE_state.video.v_baseAddr,
	    PE_state.video.v_rowBytes, PE_state.video.v_width, PE_state.video.v_height);
	while (sent < total && ok) {
		uint32_t batch_start = wptr;

		for (uint32_t c = 0; c < 6 && sent < total; c++) {
			uint32_t n = total - sent < chunk ? total - sent : chunk;
			uint64_t addr = G3D_FB_IOVA + 4ull * sent;
			uint32_t w = wptr;

			ring[w++ & (ring_words - 1)] = pkt7(CP_MEM_WRITE_OPCODE, n + 2);
			ring[w++ & (ring_words - 1)] = (uint32_t)addr;
			ring[w++ & (ring_words - 1)] = (uint32_t)(addr >> 32);
			for (uint32_t i = 0; i < n; i++) {
				uint32_t pixel = sent + i, x = pixel % G3D_FB_WIDTH, y = pixel / G3D_FB_WIDTH, v;

				if (y >= G3D_FB_HEIGHT - 240) {                 /* the bottom strip: a grey ramp, shows the row/column order */
					v = x * 255 / (G3D_FB_WIDTH - 1);
					ring[w++ & (ring_words - 1)] = 0xff000000u | (v << 16) | (v << 8) | v;
				} else if (y < 8 || x < 8 || x >= G3D_FB_WIDTH - 8) {  /* a white frame at the top and the sides */
					ring[w++ & (ring_words - 1)] = 0xffffffff;
				} else {
					ring[w++ & (ring_words - 1)] = bars[x * 8 / G3D_FB_WIDTH];
				}
			}
			wptr = w & (ring_words - 1);
			sent += n;
		}
		(void)batch_start;
		/* flush the whole ring to memory, move WPTR, wait until the CP has read it all */
		to_memory(g3d_regions[1].memory, g3d_regions[1].size);
		wr(gpu3d + 4 * 0x0807, wptr);
		__asm__ volatile ("dsb sy" ::: "memory");
		bool drained = false;
		for (uint32_t i = 0; i < 20000; i++) {
			if (rd(gpu3d + 4 * 0x0806) == wptr) {
				drained = true;
				break;
			}
			sleep_us(10);
		}
		if (!drained) {
			printf("mi8gpu: the CP stopped reading the ring: RPTR %u WPTR %u after %u dwords; RBBM_STATUS %#x INT_0 %#x CB1 FSR %#x FAR %#x\n",
			    rd(gpu3d + 4 * 0x0806), wptr, sent, rd(gpu3d + 4 * 0x0210), rd(gpu3d + 4 * 0x0201),
			    rd(smmu_cb(G3D_CTX) + CB_FSR), rd(smmu_cb(G3D_CTX) + CB_FAR_LO));
			ok = false;
		}
		batches++;
	}
	t1 = mach_absolute_time();
	cp_wptr = wptr;
	printf("mi8gpu: the CP read %u dwords in %u submissions (%s); RBBM_STATUS %#x INT_0 %#x CB1 FSR %#x; timer ticks %llu\n", sent, batches,
	    ok ? "all" : "STOPPED", rd(gpu3d + 4 * 0x0210), rd(gpu3d + 4 * 0x0201), rd(smmu_cb(G3D_CTX) + CB_FSR), t1 - t0);
	screen_check("right after the CP finished");
}


/* ---- step 23: the GPU kept on for the window server (RedwoodGPU service; bsd/sys/redwood_input.h) --------------- */

/*
 * What Mesa's freedreno (through tools/mesa/redwood-drm and iokit/Kernel/RedwoodGPU.cpp) needs of the kernel: addresses
 * for buffers (the kernel is the allocator, buffers are asked MSM_INFO_GET_IOVA once), pages mapped at them in the 3D
 * core's context (CB1), the ring, submissions with a fence the core writes into memory, and Linux's GET_PARAM answers
 * for an a630. This follows the structure of bsd/dev/redwood_adreno.c's "GPU kept on", for this phone's registers.
 */
#define KEEP_VA_START           0x40000000ull   /* above the a630_steps' own blocks, below 4 GB (a630: ADRENO_QUIRK_4GB_VA) */
#define KEEP_VA_SIZE            0xb0000000ull
#define KEEP_GRANULE            0x10000ull
#define KEEP_FENCE_AT           0x40u           /* in the memptrs page: where the core writes the finished submission */
#define KEEP_RING_WORDS         8192u
#define CP_INDIRECT_BUFFER_OP   0x3fu
#define CP_EVENT_WRITE_OP       0x46u
#define EVENT_CACHE_FLUSH_TS    0x04u
#define EVENT_PC_CCU_INV_DEPTH  0x18u
#define EVENT_PC_CCU_INV_COLOR  0x19u
#define KEEP_PTE_READ_ONLY      (1ull << 7)

static struct { uint64_t start, size; } keep_free[1024];
static unsigned keep_free_count, keep_free_most;
static uint64_t keep_used, keep_lost;
static uint32_t keep_live, keep_refused, keep_fence, keep_ring_at, keep_ring_sent;
static uint32_t keep_faults;    /* the core's resets after a hang in this run (mi8_gpu_recover) */
static bool keep_dead;          /* a recovery that did not bring the core back: no submission is taken again */
/* 2.75 GiB KEEP_VA_SIZE needs up to 1408 L3 + 3 L2 = 1411 page tables; 1536 prevents premature slot exhaustion. */
static struct { uint64_t phys; vm_offset_t virt; } keep_tables[1536];
static uint32_t keep_tables_n;
static vm_offset_t keep_pool;
static uint32_t keep_pool_used = 4;     /* of the 4 tables one page holds */

static uint64_t *
keep_table_virt(uint64_t phys)
{
	for (uint32_t i = 1; i < G3D_TABLE_POOL / 0x1000; i++) {
		if (kvtophys(g3d_tables + 0x1000 * i) == phys) {
			return (uint64_t *)(g3d_tables + 0x1000 * i);
		}
	}
	for (uint32_t i = 0; i < keep_tables_n; i++) {
		if (keep_tables[i].phys == phys) {
			return (uint64_t *)keep_tables[i].virt;
		}
	}
	return NULL;
}

/* One new (zeroed) 4 KB table of the 3D core's page tables. */
static uint64_t *
keep_table_new(uint64_t *phys)
{
	vm_offset_t v;

	if (keep_pool == 0 || keep_pool_used >= PAGE_SIZE / 0x1000) {
		if (keep_tables_n + PAGE_SIZE / 0x1000 > sizeof(keep_tables) / sizeof(keep_tables[0]) ||
		    kmem_alloc(kernel_map, &keep_pool, PAGE_SIZE, KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
			return NULL;
		}
		keep_pool_used = 0;
	}
	v = keep_pool + 0x1000 * keep_pool_used++;
	*phys = kvtophys(v);
	keep_tables[keep_tables_n].phys = *phys;
	keep_tables[keep_tables_n++].virt = v;
	to_memory(v, 0x1000);
	return (uint64_t *)v;
}

static uint64_t keep_attr_index;        /* boot-arg mi8gpu_attr=N: memory attribute index of the core's pages (0 not cached, 1 cached) */

static bool
keep_map(uint64_t va, uint64_t pa, uint64_t attributes)
{
	uint64_t *l1 = (uint64_t *)g3d_tables, *l2, *l3, phys;
	uint64_t *e1 = &l1[(va >> 30) & 0x1ff], *e2, *e3;

	if (*e1 == 0) {
		l2 = keep_table_new(&phys);
		if (l2 == NULL) {
			return false;
		}
		*e1 = phys | PTE_TABLE;
		to_memory((vm_offset_t)e1, 8);
	}
	l2 = keep_table_virt(*e1 & PTE_ADDRESS);
	if (l2 == NULL) {
		return false;
	}
	e2 = &l2[(va >> 21) & 0x1ff];
	if (*e2 == 0) {
		l3 = keep_table_new(&phys);
		if (l3 == NULL) {
			return false;
		}
		*e2 = phys | PTE_TABLE;
		to_memory((vm_offset_t)e2, 8);
	}
	l3 = keep_table_virt(*e2 & PTE_ADDRESS);
	if (l3 == NULL) {
		return false;
	}
	e3 = &l3[(va >> 12) & 0x1ff];
	*e3 = pa ? (pa | PTE_GMU | PTE_AP_UNPRIV | PTE_PAGE | (keep_attr_index << 2) | attributes) : 0;
	to_memory((vm_offset_t)e3, 8);
	return true;
}

static void
keep_tlb(void)
{
	vm_offset_t cb = smmu_cb(G3D_CTX);

	__asm__ volatile ("dsb sy" ::: "memory");
	wr(cb + CB_TLBIASID, G3D_CTX);
	wr(cb + CB_TLBSYNC, 1);
	for (int i = 0; i < 1000 && (rd(cb + CB_TLBSTATUS) & 1); i++) {
		sleep_us(1);
	}
}

static void
keep_ring(uint32_t word)
{
	((uint32_t *)g3d_regions[1].memory)[keep_ring_at] = word;
	keep_ring_at = (keep_ring_at + 1) & (KEEP_RING_WORDS - 1);
}

static void
keep_ring_cmd(uint32_t command, uint32_t words)
{
	keep_ring(pkt7(command, words));
}

static void
keep_ring_send(void)
{
	if (keep_ring_at >= keep_ring_sent) {
		to_memory(g3d_regions[1].memory + 4 * keep_ring_sent, 4 * (keep_ring_at - keep_ring_sent));
	} else {
		to_memory(g3d_regions[1].memory + 4 * keep_ring_sent, 4 * (KEEP_RING_WORDS - keep_ring_sent));
		to_memory(g3d_regions[1].memory, 4 * keep_ring_at);
	}
	keep_ring_sent = keep_ring_at;
	wr(gpu3d + 4 * 0x0807, keep_ring_at);
	__asm__ volatile ("dsb sy" ::: "memory");
}

bool
mi8_gpu_kept(void)
{
	return a630_kept;
}

/* Linux's adreno_get_param for an a630 (the numbers are msm_drm.h's). */
bool
mi8_gpu_parameter(uint32_t which, uint64_t *value)
{
	switch (which) {
	case 0x01:      /* GPU_ID */
	case 0x08:      /* PP_PGTABLE */
	case 0x0a:      /* SUSPENDS */
	case 0x11:      /* RAYTRACING */
		*value = 0;
		return true;
	case 0x09:      /* FAULTS: the resets of the core after a hang in this run (gpu_recover=1, mi8_gpu_recover) */
		*value = mi8_gpu_faults();
		return true;
	case 0x06:      /* GMEM_BASE: 1 MiB on A630 (UCHE GMEM range min is 0x100000) */
		*value = 0x100000ull;
		return true;
	case 0x02:      /* GMEM_SIZE: 1 MiB (a6xx_catalog.c, TASK-002) */
		*value = 1024 * 1024;
		return true;
	case 0x03:      /* CHIP_ID */
		*value = 0x06030001ull;
		return true;
	case 0x04:      /* MAX_FREQ */
		*value = 710000000ull;
		return true;
	case 0x05:      /* TIMESTAMP */
		*value = mach_absolute_time();
		return true;
	case 0x07:      /* PRIORITIES */
		*value = 1;
		return true;
	case 0x10:      /* HIGHEST_BANK_BIT (qcom,highest-bank-bit = 15) */
		*value = 15;
		return true;
	case 0x12:      /* UBWC_SWIZZLE (sdm845_data) */
		*value = 6;
		return true;
	case 0x13:      /* MACROTILE_MODE (sdm845_data: 0) */
		*value = 0;
		return true;
	default:
		return false;
	}
}

uint64_t
mi8_gpu_address(uint64_t size)
{
	size = (size + (KEEP_GRANULE - 1)) & ~(KEEP_GRANULE - 1);
	for (unsigned i = 0; i < keep_free_count; i++) {
		if (keep_free[i].size >= size) {
			uint64_t address = keep_free[i].start;

			keep_free[i].start += size;
			keep_free[i].size -= size;
			if (keep_free[i].size == 0) {
				memmove(&keep_free[i], &keep_free[i + 1], (--keep_free_count - i) * sizeof(keep_free[0]));
			}
			keep_used += size;
			keep_live++;
			return address;
		}
	}
	keep_refused++;
	return 0;
}

void
mi8_gpu_address_free(uint64_t address, uint64_t size)
{
	unsigned at;

	size = (size + (KEEP_GRANULE - 1)) & ~(KEEP_GRANULE - 1);
	for (at = 0; at < keep_free_count && keep_free[at].start < address; at++) {
	}
	keep_used -= size;
	keep_live--;
	if (at > 0 && keep_free[at - 1].start + keep_free[at - 1].size == address) {
		keep_free[at - 1].size += size;
		if (at < keep_free_count && address + size == keep_free[at].start) {
			keep_free[at - 1].size += keep_free[at].size;
			memmove(&keep_free[at], &keep_free[at + 1], (--keep_free_count - at) * sizeof(keep_free[0]));
		}
	} else if (at < keep_free_count && address + size == keep_free[at].start) {
		keep_free[at].start = address;
		keep_free[at].size += size;
	} else if (keep_free_count < sizeof(keep_free) / sizeof(keep_free[0])) {
		memmove(&keep_free[at + 1], &keep_free[at], (keep_free_count - at) * sizeof(keep_free[0]));
		keep_free[at].start = address;
		keep_free[at].size = size;
		keep_free_count++;
		if (keep_free_count > keep_free_most) {
			keep_free_most = keep_free_count;
		}
	} else {
		keep_lost += size;
	}
}

void
mi8_gpu_space(uint64_t *used, uint32_t *live, uint64_t *largest, unsigned *holes, unsigned *most, uint64_t *lost, uint32_t *refused)
{
	*largest = 0;
	for (unsigned i = 0; i < keep_free_count; i++) {
		if (keep_free[i].size > *largest) {
			*largest = keep_free[i].size;
		}
	}
	*used = keep_used;
	*live = keep_live;
	*holes = keep_free_count;
	*most = keep_free_most;
	*lost = keep_lost;
	*refused = keep_refused;
}

bool
mi8_gpu_map(uint64_t address, uint64_t phys, bool read_only)
{
	return keep_map(address, phys, read_only ? KEEP_PTE_READ_ONLY : 0);
}

void
mi8_gpu_mapped(void)
{
	keep_tlb();
}

static uint32_t keep_unmap_busy;

void
mi8_gpu_unmap(uint64_t address, uint64_t size)
{
	if (!mi8_gpu_done(keep_fence)) {
		keep_unmap_busy++;                      /* U-063: taken away while the core still has work */
		if (keep_unmap_busy <= 8) {
			printf("mi8gpu: unmap %#llx+%#llx while the core has done %u of %u\n", address, size,
			    *(volatile uint32_t *)(g3d_regions[2].memory + KEEP_FENCE_AT), keep_fence);
		}
	}
	for (uint64_t offset = 0; offset < size; offset += 0x1000) {
		keep_map(address + offset, 0, 0);
	}
	keep_tlb();
}

static uint64_t keep_flush_ticks, keep_flush_bytes, keep_flush_calls, keep_submit_ticks;

void
mi8_gpu_to_memory(void *start, uint64_t size)
{
	uint64_t began = mach_absolute_time();

	to_memory((vm_offset_t)start, size);
	keep_flush_ticks += mach_absolute_time() - began;
	keep_flush_bytes += size;
	keep_flush_calls++;
}

bool
mi8_gpu_done(uint32_t fence)
{
	volatile uint32_t *word = (volatile uint32_t *)(g3d_regions[2].memory + KEEP_FENCE_AT);

	to_memory((vm_offset_t)word, 4);
	return (int32_t)(*word - fence) >= 0;
}

static uint32_t
mi8_gpu_completed(void)
{
	volatile uint32_t *word = (volatile uint32_t *)(g3d_regions[2].memory + KEEP_FENCE_AT);

	to_memory((vm_offset_t)word, 4);
	return *word;
}

uint32_t
mi8_gpu_last(void)
{
	return keep_fence;
}

void
mi8_gpu_worked(uint64_t *microseconds, uint32_t *submissions, uint32_t by[7])
{
	*microseconds = 0;
	*submissions = 0;
	bzero(by, 7 * sizeof(uint32_t));
}

/* Command buffers for the core to run, in order, each an address and a count of words (Linux's a6xx_submit, as
 * redwood_adreno.c puts them): the new fence is returned; 0: the ring is full and the core is not reading it. */
static uint32_t keep_submissions, keep_ibs;
static uint64_t keep_words;

extern unsigned int ml_phys_read_word(vm_offset_t paddr);
#define KEEP_HISTORY 4096
static struct { uint64_t address; uint32_t words, submission; } keep_history[KEEP_HISTORY];

/* the word at a GPU address, by the table we built (0xdeadbeef: not mapped) */
static uint32_t
keep_peek(uint64_t va)
{
	uint64_t *l1 = (uint64_t *)g3d_tables, *l2, *l3;
	uint64_t e = l1[(va >> 30) & 0x1ff];

	if (e == 0 || (l2 = keep_table_virt(e & PTE_ADDRESS)) == NULL || (e = l2[(va >> 21) & 0x1ff]) == 0 ||
	    (l3 = keep_table_virt(e & PTE_ADDRESS)) == NULL || (e = l3[(va >> 12) & 0x1ff]) == 0) {
		return 0xdeadbeef;
	}
	return ml_phys_read_word((e & PTE_ADDRESS) + (va & 0xfff));
}

/* Opt-in A630 completion interrupt (pixel3-ios 0151, boot-arg gpu_irq=1, off by default). */
extern kern_return_t gic_v3_spi_attach_bounded(uint32_t, bool, void (*)(void *, uint32_t), void *, uint32_t);
extern kern_return_t gic_v3_spi_detach_bounded(uint32_t, void *, uint32_t);
#define A630_GPU_IRQ_INTID           (32u + 300u)
#define A630_RBBM_INT_CLEAR_CMD      GPU_WORD(0x0037)
#define A630_RBBM_INT_0_MASK         GPU_WORD(0x0038)
#define A630_RBBM_INT_CACHE_FLUSH_TS (1u << 20)
#define A630_CP_EVENT_IRQ            (1u << 31)
static volatile uint32_t gpu_irq_active;
static volatile uint32_t gpu_irq_count;
static uint64_t gpu_irq_win_t0;
static uint32_t gpu_irq_win_cnt;
static int gpu_irq_chan;

static void
a630_gpu_irq_isr(void *ctx __unused, uint32_t intid __unused)
{
	if (gpu3d == 0) {
		return;
	}
	uint32_t st = rd(gpu3d + RBBM_INT_0_STATUS);
	wr(gpu3d + A630_RBBM_INT_CLEAR_CMD, st);
	__atomic_fetch_add(&gpu_irq_count, 1u, __ATOMIC_RELEASE);
	uint64_t now = mach_absolute_time();
	uint64_t ns = 0;
	if (gpu_irq_win_t0 == 0) {
		gpu_irq_win_t0 = now;
		gpu_irq_win_cnt = 1;
	} else {
		absolutetime_to_nanoseconds(now - gpu_irq_win_t0, &ns);
		if (ns >= NSEC_PER_SEC) {
			gpu_irq_win_t0 = now;
			gpu_irq_win_cnt = 1;
		} else if (++gpu_irq_win_cnt > 20000u) {
			/* Storm guard: mask RBBM_INT_0 and fall back to polling. */
			wr(gpu3d + A630_RBBM_INT_0_MASK, 0);
			__atomic_store_n(&gpu_irq_active, 0, __ATOMIC_RELEASE);
		}
	}
	thread_wakeup(&gpu_irq_chan);
}

bool mi8_gpu_wait_irq(uint32_t fence);
bool
mi8_gpu_wait_irq(uint32_t fence)
{
	if (!__atomic_load_n(&gpu_irq_active, __ATOMIC_ACQUIRE)) {
		return false;
	}
	uint32_t seen = __atomic_load_n(&gpu_irq_count, __ATOMIC_ACQUIRE);
	if (mi8_gpu_done(fence)) {
		return true;
	}
	assert_wait_timeout(&gpu_irq_chan, THREAD_UNINT, 2, NSEC_PER_MSEC);
	if (mi8_gpu_done(fence) || __atomic_load_n(&gpu_irq_count, __ATOMIC_ACQUIRE) != seen) {
		clear_wait(current_thread(), THREAD_AWAKENED);
	} else {
		thread_block(THREAD_CONTINUE_NULL);
	}
	return true;
}

static uint32_t mi8_gpu_submit_inner(const uint64_t *addresses, const uint32_t *words, uint32_t count);

uint32_t
mi8_gpu_submit(const uint64_t *addresses, const uint32_t *words, uint32_t count)
{
	uint64_t began = mach_absolute_time();
	uint32_t fence = mi8_gpu_submit_inner(addresses, words, count);

	keep_submit_ticks += mach_absolute_time() - began;
	return fence;
}

static uint32_t
mi8_gpu_submit_inner(const uint64_t *addresses, const uint32_t *words, uint32_t count)
{
	uint32_t wanted = 16 + 4 * count, room = 0;
	uint64_t fence_iova = g3d_regions[2].address + KEEP_FENCE_AT;

	if (keep_dead) {
		return 0;               /* a recovery failed: the core is not given work again in this run */
	}

	for (int i = 0; i < 20000; i++) {
		room = (rd(gpu3d + 4 * 0x0806) + KEEP_RING_WORDS - keep_ring_at - 1) % KEEP_RING_WORDS;
		if (room >= wanted) {
			break;
		}
		sleep_us(100);
	}
	if (room < wanted) {
		return 0;
	}
	if (++keep_fence == 0) {
		keep_fence = 1;
	}
	keep_ring_cmd(CP_EVENT_WRITE_OP, 1);
	keep_ring(EVENT_PC_CCU_INV_DEPTH);
	keep_ring_cmd(CP_EVENT_WRITE_OP, 1);
	keep_ring(EVENT_PC_CCU_INV_COLOR);
	for (uint32_t i = 0; i < count; i++) {
		keep_ring_cmd(CP_INDIRECT_BUFFER_OP, 3);
		keep_ring((uint32_t)addresses[i]);
		keep_ring((uint32_t)(addresses[i] >> 32));
		keep_ring(words[i]);
	}
	keep_ring_cmd(CP_EVENT_WRITE_OP, 4);
	keep_ring(EVENT_CACHE_FLUSH_TS | (__atomic_load_n(&gpu_irq_active, __ATOMIC_ACQUIRE) ? A630_CP_EVENT_IRQ : 0u));
	keep_ring((uint32_t)fence_iova);
	keep_ring((uint32_t)(fence_iova >> 32));
	keep_ring(keep_fence);
	keep_ring_send();
	keep_submissions++;
	keep_ibs += count;
	for (uint32_t i = 0; i < count; i++) {
		keep_words += words[i];
		keep_history[(keep_ibs - count + i) % KEEP_HISTORY].address = addresses[i];
		keep_history[(keep_ibs - count + i) % KEEP_HISTORY].words = words[i];
		keep_history[(keep_ibs - count + i) % KEEP_HISTORY].submission = keep_submissions;
	}
	/* proof that the system's own frames reach the core: the first few and then every 256th */
	if (keep_submissions <= 40) {
		for (uint32_t i = 0; i < count; i++) {
			printf("mi8gpu: submission %u buffer %u: %#llx, %u words\n", keep_submissions, i, addresses[i], words[i]);
		}
	}
	if ((keep_submissions & 63) == 0) {
		uint64_t flush_ns, submit_ns;

		absolutetime_to_nanoseconds(keep_flush_ticks, &flush_ns);
		absolutetime_to_nanoseconds(keep_submit_ticks, &submit_ns);
		printf("mi8gpu: cost: %u submissions: %llu us in the ring code, %llu us flushing %llu KB in %llu calls\n", keep_submissions,
		    submit_ns / 1000, flush_ns / 1000, keep_flush_bytes >> 10, keep_flush_calls);
	}
	if (keep_submissions <= 3 || (keep_submissions & 255) == 0) {
		printf("mi8gpu: submission %u (fence %u): %u buffers, %u words in the first; ring written up to %u\n", keep_submissions,
		    keep_fence, count, count ? words[0] : 0, keep_ring_at);
	}
	return keep_fence;
}

void
mi8_gpu_report(const char *why)
{
	printf("mi8gpu: gpu: FAR %#x%08x, unmapped while busy %u times\n", rd(smmu_cb(G3D_CTX) + CB_FAR_LO + 4), rd(smmu_cb(G3D_CTX) + CB_FAR_LO),
	    keep_unmap_busy);
	{
		uint64_t ib1 = ((uint64_t)rd(gpu3d + 4 * 0x0929) << 32) | rd(gpu3d + 4 * 0x0928);
		uint32_t rem1 = rd(gpu3d + 4 * 0x092A), rem2 = rd(gpu3d + 4 * 0x092D);
		uint64_t ib2 = ((uint64_t)rd(gpu3d + 4 * 0x092C) << 32) | rd(gpu3d + 4 * 0x092B);

		printf("mi8gpu: gpu: CP IB1 %#llx remaining %u, IB2 %#llx remaining %u, SQE_STAT?\n", ib1, rem1, ib2, rem2);
		for (uint32_t i = 0; i < KEEP_HISTORY && ib1 != 0; i++) {
			uint32_t at = (keep_ibs + KEEP_HISTORY - 1 - i) % KEEP_HISTORY;

			if (keep_history[at].address == ib1 && keep_history[at].words >= rem1) {
				uint32_t pos = keep_history[at].words - rem1, from = pos > 24 ? pos - 24 : 0;

				printf("mi8gpu: gpu: IB1 is of submission %u, %u words, the core is at word %u:\n", keep_history[at].submission,
				    keep_history[at].words, pos);
				(void)from;
				for (uint32_t w = 0; w < keep_history[at].words; w += 6) {
					printf("mi8gpu: gpu:  [%u] %08x %08x %08x %08x %08x %08x\n", w, keep_peek(ib1 + 4 * w), keep_peek(ib1 + 4 * w + 4),
					    keep_peek(ib1 + 4 * w + 8), keep_peek(ib1 + 4 * w + 12), keep_peek(ib1 + 4 * w + 16), keep_peek(ib1 + 4 * w + 20));
				}
				printf("mi8gpu: gpu: IB2 words follow\n");
				for (uint32_t w = 0; ib2 != 0 && w < 3600; w += 6) {
					printf("mi8gpu: gpu: 2[%u] %08x %08x %08x %08x %08x %08x\n", w, keep_peek(ib2 + 4 * w), keep_peek(ib2 + 4 * w + 4),
					    keep_peek(ib2 + 4 * w + 8), keep_peek(ib2 + 4 * w + 12), keep_peek(ib2 + 4 * w + 16), keep_peek(ib2 + 4 * w + 20));
				}
				break;
			}
		}
	}
	printf("mi8gpu: gpu: %s: submission %u is the last, the core has done %u; ring: read up to %u, written up to %u; RBBM_STATUS %#x INT_0 %#x; "
	    "CB1 FSR %#x FSYNR0 %#x\n", why, keep_fence, *(volatile uint32_t *)(g3d_regions[2].memory + KEEP_FENCE_AT), rd(gpu3d + 4 * 0x0806),
	    keep_ring_at, rd(gpu3d + 4 * 0x0210), rd(gpu3d + 4 * 0x0201), rd(smmu_cb(G3D_CTX) + CB_FSR), rd(smmu_cb(G3D_CTX) + CB_FSYNR0));
}

/*
 * Boot-arg gpu_recover=1: a submission the 3D core does not finish is given up and the core reset, so that the run goes
 * on (hakios-metal's probe counts on it: FAULTS, GET_PARAM 9, is how many times). Linux's a6xx_recover() for an A630,
 * which has a VBIF and no GBIF (a6xx_gpu.h a6xx_has_gbif): the SQE halted (CP_SQE_CNTL 3), the VBIF's outstanding
 * transactions drained (a6xx_bus_clear_pending_transactions: XIN_HALT_CTRL0 0xf until CTRL1 says the same, then 0), the
 * core put through RBBM_SW_RESET_CMD (a6xx_gpu_sw_reset: 1, a read, at least 100 us, 0), then hw_init again. What is not
 * done here, of Linux's: the GMU's power collapse of the GX domain and its restart (the GMU and its votes stay as they are;
 * a power cycle of GX has not been tried on this phone). hw_init again is gpu_init() -- which leaves the SECVID registers
 * alone once they have been set, the phone's set-once quirk -- and gpu_cp_start(): the SQE microcode, the ring from the
 * start, CP_ME_INIT. The core must still be out of secure mode afterwards (the zap is never loaded a second time here):
 * if it is not, nothing more is submitted. Every submission up to the last is then given up as done (the fence word set
 * to it), and the ring starts again at the CP's write pointer.
 */
uint32_t
mi8_gpu_faults(void)
{
	return keep_faults;
}

bool
mi8_gpu_recover(void)
{
	uint32_t halt = 0, recover = 0;
	bool drained = false;

	if (!PE_parse_boot_argn("gpu_recover", &recover, sizeof(recover)) || recover == 0 || !a630_kept || keep_dead) {
		return false;
	}
	printf("mi8gpu: recover: submission %u hung (the core has done %u): halting the SQE, draining the VBIF, resetting the core\n",
	    keep_fence, *(volatile uint32_t *)(g3d_regions[2].memory + KEEP_FENCE_AT));
	wr(gpu3d + 4 * 0x0808, 3);                      /* REG_A6XX_CP_SQE_CNTL: halt */
	__asm__ volatile ("dsb sy" ::: "memory");
	wr(gpu3d + 4 * 0x3080, 0xf);                    /* REG_A6XX_VBIF_XIN_HALT_CTRL0: VBIF_XIN_HALT_CTRL0_MASK */
	__asm__ volatile ("dsb sy" ::: "memory");
	for (uint32_t i = 0; i < 1000; i++) {           /* spin_until: Linux's is 1 s; 100 ms here */
		halt = rd(gpu3d + 4 * 0x3081);          /* REG_A6XX_VBIF_XIN_HALT_CTRL1 */
		if ((halt & 0xf) == 0xf) {
			drained = true;
			break;
		}
		sleep_us(100);
	}
	wr(gpu3d + 4 * 0x3080, 0);
	__asm__ volatile ("dsb sy" ::: "memory");
	printf("mi8gpu: recover: VBIF %s (XIN_HALT_CTRL1 %#x)\n", drained ? "drained" : "NOT drained in 100 ms", halt);
	wr(gpu3d + 4 * 0x0043, 1);                      /* REG_A6XX_RBBM_SW_RESET_CMD */
	(void)rd(gpu3d + 4 * 0x0043);
	sleep_us(200);                                  /* asserted for at least 100 us */
	wr(gpu3d + 4 * 0x0043, 0);
	(void)rd(gpu3d + 4 * 0x0043);
	sleep_us(10);
	printf("mi8gpu: recover: after the reset: RBBM_STATUS %#x, SECVID_TRUST_CNTL %#x, CP_SQE_CNTL %#x\n", rd(gpu3d + 4 * 0x0210),
	    rd(gpu3d + 4 * 0xf400), rd(gpu3d + 4 * 0x0808));
	/*
	 * gpu_init() writes the SECVID registers when SECVID_TRUST_CNTL is not 0, and a second write of them resets the phone
	 * (the set-once quirk, gpu_init's comment). A reset that put the core back into secure mode would need the zap again
	 * as well, which is not done here: it is not recovered, and nothing is written.
	 */
	if (rd(gpu3d + 4 * 0xf400) != 0) {
		printf("mi8gpu: recover: the reset put the core back into secure mode (SECVID_TRUST_CNTL %#x): not recovered (the SECVID "
		    "registers are set once only); nothing more is submitted in this run\n", rd(gpu3d + 4 * 0xf400));
		keep_dead = true;
		return false;
	}
	gpu_init();
	gpu_cp_start();
	if (!cp_ok || rd(gpu3d + 4 * 0xf400) != 0) {
		printf("mi8gpu: recover: the core did NOT come back (CP %s, SECVID_TRUST_CNTL %#x): nothing more is submitted in this run\n",
		    cp_ok ? "took CP_ME_INIT" : "did not take CP_ME_INIT", rd(gpu3d + 4 * 0xf400));
		keep_dead = true;
		return false;
	}
	keep_ring_at = keep_ring_sent = cp_wptr & (KEEP_RING_WORDS - 1);
	*(volatile uint32_t *)(g3d_regions[2].memory + KEEP_FENCE_AT) = keep_fence;
	to_memory(g3d_regions[2].memory, 0x1000);
	keep_faults++;
	printf("mi8gpu: recover: the core is back (reset %u of this run): submissions up to %u are given up as done\n", keep_faults, keep_fence);
	return true;
}



static volatile uint64_t dcvs_input_time;
static volatile uint32_t dcvs_stop_flag;
static uint32_t dcvs_cur_idx = 7;

void mi8_gpu_input_boost(void);
void
mi8_gpu_input_boost(void)
{
	__atomic_store_n(&dcvs_input_time, mach_absolute_time(), __ATOMIC_RELEASE);
}

void
hakios_gpu_boost(void)
{
	mi8_gpu_input_boost();
}

static void
mi8_gpu_dcvs_thread(void *arg __unused, wait_result_t wr __unused)
{
	uint32_t prev_subs = keep_submissions, idle_ticks = 0, changes = 0;
	uint64_t boost_abs = 0, last_sum = mach_absolute_time();

	nanoseconds_to_absolutetime(1000ULL * NSEC_PER_MSEC, &boost_abs);
	/* Keep 710 MHz during the first 25 s of boot, then scale dynamically. */
	delay_for_interval(25000, NSEC_PER_MSEC);
	prev_subs = keep_submissions;
	last_sum = mach_absolute_time();
	printf("mi8gpu: DCVS dynamic thread active (gpu_dcvs=1, 257..710 MHz, 25ms poll, 1s 710MHz touch boost)\n");
	while (a630_kept && !__atomic_load_n(&dcvs_stop_flag, __ATOMIC_ACQUIRE)) {
		delay_for_interval(25, NSEC_PER_MSEC);
		if (!a630_kept || __atomic_load_n(&dcvs_stop_flag, __ATOMIC_ACQUIRE) || keep_dead) {
			break;
		}
		uint64_t now = mach_absolute_time();
		uint32_t subs = keep_submissions;
		uint32_t delta = subs - prev_subs;
		prev_subs = subs;

		uint64_t in_t = __atomic_load_n(&dcvs_input_time, __ATOMIC_ACQUIRE);
		bool boosted = (in_t != 0 && now >= in_t && (now - in_t) < boost_abs);
		uint32_t want = dcvs_cur_idx;
		if (delta >= 2 || boosted) {
			idle_ticks = 0;
			want = 7u;
		} else if (delta >= 1) {
			idle_ticks = 0;
			want = dcvs_cur_idx < 5u ? 5u : dcvs_cur_idx;
		} else {
			if (++idle_ticks >= 40) { /* 1 s low activity -> step down to 257 MHz */
				want = 1u;
			}
		}
		if (want != dcvs_cur_idx) {
			if (gmu_set_freq_quiet(want)) {
				dcvs_cur_idx = want;
				changes++;
			}
		}
		uint64_t ns = 0;
		absolutetime_to_nanoseconds(now - last_sum, &ns);
		if (ns >= 15ULL * NSEC_PER_SEC) {
			uint32_t mhz = dcvs_cur_idx < sizeof(gpu_perf) / sizeof(gpu_perf[0]) ? gpu_perf[dcvs_cur_idx].khz / 1000 : 0;
			printf("mi8gpu: DCVS 15s: now=%u MHz (idx=%u) changes=%u boosted=%u\n", mhz, dcvs_cur_idx, changes, boosted ? 1u : 0u);
			last_sum = now;
		}
	}
}

static void
gpu_keep_begin(void)
{
	static vm_offset_t zero_page;
	if (zero_page == 0) {
		kmem_alloc(kernel_map, &zero_page, PAGE_SIZE, KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT);
	}
	if (zero_page != 0) {
		keep_map(0, kvtophys(zero_page), 0);
		keep_tlb();
	}
	keep_free[0].start = KEEP_VA_START;
	keep_free[0].size = KEEP_VA_SIZE;
	keep_free_count = 1;
	{
		uint32_t attr = 0;

		if (0) {
			keep_attr_index = attr & 7;
			printf("mi8gpu: the pages of the system's buffers get memory attribute %u\n", attr & 7);
		}
	}
	keep_ring_at = keep_ring_sent = cp_wptr & (KEEP_RING_WORDS - 1);
	bzero((void *)(g3d_regions[2].memory + KEEP_FENCE_AT), 4);
	to_memory(g3d_regions[2].memory, 0x1000);
	a630_kept = true;
	__atomic_store_n(&dcvs_stop_flag, 0, __ATOMIC_RELEASE);
	dcvs_cur_idx = 7;
	printf("mi8gpu: THE GPU STAYS ON for the system to draw with: addresses %#llx..%#llx are the kernel's to give\n", KEEP_VA_START,
	    KEEP_VA_START + KEEP_VA_SIZE - 1);
	{
		uint32_t irq_en = 0;
		if (PE_parse_boot_argn("gpu_irq", &irq_en, sizeof(irq_en)) && irq_en != 0 && gpu3d != 0) {
			wr(gpu3d + A630_RBBM_INT_CLEAR_CMD, 0xffffffffu);
			kern_return_t kr = gic_v3_spi_attach_bounded(A630_GPU_IRQ_INTID, false, a630_gpu_irq_isr, NULL, 100000);
			if (kr == KERN_SUCCESS) {
				__atomic_store_n(&gpu_irq_active, 1, __ATOMIC_RELEASE);
				printf("mi8gpu: completion IRQ active on GIC SPI 300 (INTID %u, gpu_irq=1)\n", A630_GPU_IRQ_INTID);
			} else {
				printf("mi8gpu: gpu_irq=1 attach failed (kr=%d), staying polled\n", (int)kr);
			}
		}
	}
	{
		uint32_t dcvs = 0;
		if (PE_parse_boot_argn("gpu_dcvs", &dcvs, sizeof(dcvs)) && dcvs != 0) {
			thread_t th;
			if (kernel_thread_start(mi8_gpu_dcvs_thread, NULL, &th) == KERN_SUCCESS) {
				thread_deallocate(th);
			}
		}
	}
	{
		uint32_t rtest = 0;
		if (PE_parse_boot_argn("gpu_recover_test", &rtest, sizeof(rtest)) && rtest != 0) {
			vm_offset_t tpage = 0;
			uint64_t tva = mi8_gpu_address(PAGE_SIZE);
			bool mapped = (tva != 0 && kmem_alloc_contig(kernel_map, &tpage, PAGE_SIZE, PAGE_MASK, 0, 0, KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) == KERN_SUCCESS);
			for (uint64_t off = 0; mapped && off < PAGE_SIZE; off += 0x1000) {
				if (!mi8_gpu_map(tva + off, kvtophys(tpage) + off, false)) {
					mapped = false;
				}
			}
			if (mapped) {
				mi8_gpu_mapped();
				uint32_t *tib = (uint32_t *)tpage;
				volatile uint32_t *tdata = (volatile uint32_t *)(tpage + 0x800);
				mi8_gpu_to_memory((void *)tpage, PAGE_SIZE);
				uint32_t tn = 0;
				tib[tn++] = pkt7(CP_MEM_WRITE_OPCODE, 4);
				tib[tn++] = (uint32_t)(tva + 0x800);
				tib[tn++] = (uint32_t)((tva + 0x800) >> 32);
				tib[tn++] = 0x11223344u;
				tib[tn++] = 0x55667788u;
				mi8_gpu_to_memory(tib, 64);
				uint32_t f1 = mi8_gpu_submit(&tva, &tn, 1);
				for (int w = 0; w < 5000 && f1 && !mi8_gpu_done(f1); w++) {
					sleep_us(20);
				}
				mi8_gpu_to_memory((void *)tdata, 8);
				printf("mi8gpu: recover_test: pre-reset fence=%u done=%u data=%#x/%#x\n",
				    f1, f1 ? (unsigned)mi8_gpu_done(f1) : 0u, tdata[0], tdata[1]);
				bool rec = mi8_gpu_recover();
				printf("mi8gpu: recover_test: mi8_gpu_recover()=%s keep_faults=%u\n", rec ? "PASS" : "FAIL", keep_faults);
				if (rec) {
					tn = 0;
					tib[tn++] = pkt7(CP_MEM_WRITE_OPCODE, 4);
					tib[tn++] = (uint32_t)(tva + 0x800);
					tib[tn++] = (uint32_t)((tva + 0x800) >> 32);
					tib[tn++] = 0x55aa1234u;
					tib[tn++] = 0xdeadbeefu;
					mi8_gpu_to_memory(tib, 64);
					uint32_t f2 = mi8_gpu_submit(&tva, &tn, 1);
					for (int w = 0; w < 5000 && f2 && !mi8_gpu_done(f2); w++) {
						sleep_us(20);
					}
					mi8_gpu_to_memory((void *)tdata, 8);
					bool post_ok = f2 != 0 && mi8_gpu_done(f2) && tdata[0] == 0x55aa1234u && tdata[1] == 0xdeadbeefu;
					printf("mi8gpu: recover_test: post-reset fence=%u done=%u data=%#x/%#x result=%s\n",
					    f2, f2 ? (unsigned)mi8_gpu_done(f2) : 0u, tdata[0], tdata[1], post_ok ? "PASS" : "FAIL");
				}
				mi8_gpu_unmap(tva, PAGE_SIZE);
				kmem_free(kernel_map, tpage, PAGE_SIZE);
			} else {
				printf("mi8gpu: recover_test: buffer allocation failed\n");
			}
		}
	}
}

/* a6xx_gmu_gfx_rail_on; the OOB is cleared afterwards as a6xx_gpu.c does at the end of hw_init. */
static bool
gmu_gfx_rail_on(uint32_t gx_idx, uint32_t mx_idx, bool clear)
{
	bool ok;

	gmu_power_look("before gfx_rail_on");
	wr(gmu_base + GMU_WORD(GMU_BOOT_SLUMBER_OPT_W), 0);
	wr(gmu_base + GMU_WORD(GMU_GX_VOTE_IDX_W), gx_idx);
	wr(gmu_base + GMU_WORD(GMU_MX_VOTE_IDX_W), mx_idx);
	printf("mi8gpu: GX_VOTE_IDX %#x MX_VOTE_IDX %#x BOOT_SLUMBER_OPTION %#x\n", rd(gmu_base + GMU_WORD(GMU_GX_VOTE_IDX_W)),
	    rd(gmu_base + GMU_WORD(GMU_MX_VOTE_IDX_W)), rd(gmu_base + GMU_WORD(GMU_BOOT_SLUMBER_OPT_W)));
	ok = gmu_oob_set(OOB_BOOT_SLUMBER_SET, OOB_BOOT_SLUMBER_ACK);
	gmu_power_look(ok ? "gfx_rail_on acknowledged" : "gfx_rail_on TIMED OUT");
	if (ok) {
		gmu_sptprac_enable();
		gmu_power_look("after sptprac enable");
		if (clear) {
			gmu_oob_clear(OOB_BOOT_SLUMBER_ACK);
		}
	}
	return ok;
}

/* a6xx_gmu_notify_slumber (legacy): ask the GMU to put the GX domain to sleep and check that it did. */
static bool
gmu_slumber(void)
{
	bool ok;

	wr(gmu_base + GMU_WORD(GMU_POWER_COUNTER_EN_W), 0);
	gmu_sptprac_disable();
	wr(gmu_base + GMU_WORD(GMU_BOOT_SLUMBER_OPT_W), 1);
	ok = gmu_oob_set(OOB_BOOT_SLUMBER_SET, OOB_BOOT_SLUMBER_ACK);
	gmu_oob_clear(OOB_BOOT_SLUMBER_ACK);
	sleep_us(1000);
	gmu_power_look("after slumber request");
	if (ok && rd(gmu_base + GMU_WORD(GMU_RPMH_POWER_STATE_W)) != 0x0f) {
		printf("mi8gpu: the GMU did not go into slumber (RPMH_POWER_STATE != 0xf)\n");
		ok = false;
	}
	if (ok && (rd(a630_gpucc + GPUCC_GX_GDSCR) & (GDSC_PWR_ON | GDSCR_SW_COLLAPSE)) != GDSCR_SW_COLLAPSE) {
		printf("mi8gpu: GX power switch is not off after slumber\n");
		ok = false;
	}
	return ok;
}

static bool
gmu_run(bool rail, bool hfi)
{
	vm_offset_t rscc = gmu_base + RSCC_OFFSET, cb = smmu_cb(GMU_CTX);
	struct gmu_region *log = &gmu_regions[2];
	uint32_t tcm, mask, want, result;
	bool started, halted, rsc_ok, rail_ok = true;
	uint32_t gx_idx = 0, mx_idx = 0, level = 64;

	if (gmu_boot_written != GMU_BOOT_REGS || !rs_saved || rd(gmu_base + GMU_WORD(GMU_CM3_SYSRESET_W)) != 1 ||
	    (rd(a630_gpucc + GPUCC_GX_GDSCR) & (GDSC_PWR_ON | GDSCR_SW_COLLAPSE)) != GDSCR_SW_COLLAPSE ||
	    rd(rscc + 4 * RSCC_SEQ_BUSY_DRV0_W) != 0 || log->memory == 0 || !smmu_old.saved) {
		printf("mi8gpu: GMU start prerequisites not met (boot config, RSC/PDC tables, SMMU, reset held, GX off, RSC idle)\n");
		return false;
	}
	if (rail) {
		(void)level;
		if (!gmu_gx_votes(level, &gx_idx, &mx_idx)) {
			return false;
		}
	}
	/* a6xx_gmu_start(): the word 0xff8 after DTCM_START (a dword index, the last 32 bytes of the 16 KB) selects the check */
	tcm = rd(gmu_base + GMU_DTCM + 4 * 0xff8);
	if (tcm <= 0x20010004) {
		mask = 0xffffffff;
		want = 0xbabeface;
	} else {
		mask = 0x1ff;
		want = 0x100;
	}
	printf("mi8gpu: DTCM+0xff8 words = %#x: FW_INIT_RESULT & %#x must become %#x\n", tcm, mask, want);

	gmu_old_ao = rd(gmu_base + GMU_WORD(GMU_AO_HOST_MASK_W));
	gmu_old_h2h = rd(gmu_base + GMU_WORD(GMU_GMU2HOST_MASK_W));
	wr(gmu_base + GMU_WORD(GMU_AO_HOST_MASK_W), ~0u);
	wr(gmu_base + GMU_WORD(GMU_GMU2HOST_MASK_W), ~0u);
	printf("mi8gpu: GMU interrupts masked (were AO %#x, GMU2HOST %#x; now %#x/%#x)\n", gmu_old_ao, gmu_old_h2h,
	    rd(gmu_base + GMU_WORD(GMU_AO_HOST_MASK_W)), rd(gmu_base + GMU_WORD(GMU_GMU2HOST_MASK_W)));

	bzero((void *)log->memory, log->size);
	to_memory(log->memory, log->size);
	wr(gmu_base + GMU_WORD(GMU_PWR_COL_CP_RESP_W), 0);
	wr(gmu_base + GMU_WORD(GMU_CM3_INIT_RESULT_W), 0);
	__asm__ volatile ("dsb sy" ::: "memory");

	printf("mi8gpu: RELEASING the GMU reset now (SYSRESET 1 -> 0); the processor runs from here until it is held again\n");
	gmu_unsafe = true;
	wr(gmu_base + GMU_WORD(GMU_CM3_SYSRESET_W), 0);
	__asm__ volatile ("dsb sy" ::: "memory");
	started = false;
	for (uint32_t i = 0; i < 200; i++) {
		if (((result = rd(gmu_base + GMU_WORD(GMU_CM3_INIT_RESULT_W))) & mask) == want) {
			started = true;
			break;
		}
		sleep_us(100);
	}
	printf("mi8gpu: GMU firmware init %s: FW_INIT_RESULT %#010x CP_RESP %#010x GENERAL_7 %#x SYSRESET %#x\n",
	    started ? "DONE" : "TIMED OUT (20 ms)", rd(gmu_base + GMU_WORD(GMU_CM3_INIT_RESULT_W)),
	    rd(gmu_base + GMU_WORD(GMU_PWR_COL_CP_RESP_W)), rd(gmu_base + GMU_WORD(GMU_GENERAL_7_W)),
	    rd(gmu_base + GMU_WORD(GMU_CM3_SYSRESET_W)));
	printf("mi8gpu: while running: RSC_STATUS0_DRV0 %#010x SEQ_BUSY %#010x; SMMU context %u FSR %#010x FSYNR0 %#010x; fence status %#x\n",
	    rd(rscc + 4 * RSCC_STATUS0_DRV0_W), rd(rscc + 4 * RSCC_SEQ_BUSY_DRV0_W), GMU_CTX, rd(cb + CB_FSR),
	    rd(cb + CB_FSYNR0), rd(gmu_base + GMU_WORD(GMU_FENCE_STATUS_W)));

	if (rail && started) {
		rail_ok = gmu_gfx_rail_on(gx_idx, mx_idx, !hfi);
		if (rail_ok && hfi) {
			bool hfi_ok = gmu_hfi_start();

			printf("mi8gpu: HFI start %s\n", hfi_ok ? "COMPLETE (INIT, FW_VERSION, PERF_TABLE, BW_TABLE, TEST acknowledged)" : "FAILED");
			gmu_power_look("after HFI");
			rail_ok = hfi_ok;
			if (hfi_ok) {
				/* a6xx_hw_init(): set_oob(GPU_SET) first; at its end clear GPU_SET, then clear BOOT_SLUMBER
				 * ("take the GMU out of its special boot mode"). Nothing touches the GPU in between here. */
				bool gpu_set = gmu_oob_set(OOB_GPU_SET, OOB_GPU_SET_ACK);

				gmu_power_look(gpu_set ? "GPU_SET acknowledged" : "GPU_SET NOT acknowledged");
				if (gpu_set && gmu_last_step >= 18) {
					gpu_look();
				}
				if (gpu_set && gmu_last_step >= 19) {
					gpu_init();
				}
				if (gpu_set && gmu_last_step >= 20) {
					gpu_cp_start();
				}
				if (gpu_set && gmu_last_step >= 21) {
					gpu_zap_and_command();
				}
				gmu_oob_clear(OOB_GPU_SET_ACK);
				gmu_oob_clear(OOB_BOOT_SLUMBER_ACK);
				sleep_us(1000);
				gmu_power_look("after GPU_SET and BOOT_SLUMBER cleared");
				rail_ok = gpu_set;
				if (mi8_keep && gpu_set && cp_ok && gpu_nonsecure) {
					/* nothing is stopped: the system draws with this GPU from here (gmu_unsafe stays set so that no
					 * teardown frees what the core uses) */
					uint32_t perf = 7;      /* the highest of the table; mi8gpu_perf=N another, 0 none (EXP-0116: 17 times the fill rate of the boot level) */

					PE_parse_boot_argn("adreno_speed", &perf, sizeof(perf));
					if (perf != 0) {
						gmu_set_freq(perf);
					}
					gpu_keep_begin();
					return true;
				}
			} else {
				gmu_oob_clear(OOB_BOOT_SLUMBER_ACK);
			}
		}
		if (rail_ok || hfi) {
			bool slumber_ok = gmu_slumber();

			rail_ok = rail_ok && slumber_ok;
		}
	}
	if (rail && !rail_ok) {
		printf("mi8gpu: fault look: AO_HOST_INTERRUPT_STATUS %#x AHB_FENCE_STATUS %#x CM3_FW_BUSY %#x INIT_RESULT %#x CP_RESP %#x CP_MSG %#x\n",
		    rd(gmu_base + GMU_WORD(0x9305)), rd(gmu_base + GMU_WORD(GMU_FENCE_STATUS_W)), rd(gmu_base + GMU_WORD(0x501a)),
		    rd(gmu_base + GMU_WORD(GMU_CM3_INIT_RESULT_W)), rd(gmu_base + GMU_WORD(GMU_PWR_COL_CP_RESP_W)),
		    rd(gmu_base + GMU_WORD(0x5100)));
		for (uint32_t i = 0; i < 16; i += 4) {
			printf("mi8gpu: DTCM tail[%u] = %#010x %#010x %#010x %#010x\n", i, rd(gmu_base + GMU_DTCM + 4 * (0xfe0 + i)),
			    rd(gmu_base + GMU_DTCM + 4 * (0xfe0 + i + 1)), rd(gmu_base + GMU_DTCM + 4 * (0xfe0 + i + 2)),
			    rd(gmu_base + GMU_DTCM + 4 * (0xfe0 + i + 3)));
		}
	}
	/* Stop at once, in a6xx_gmu_force_off()'s order (no HFI, no SPTPRAC, no GX were started). */
	gmu_rpmh_idle_look(rscc);
	wr(gmu_base + GMU_WORD(GMU_FENCE_CLR_W), 7);
	wr(gmu_base + GMU_WORD(GMU_AO_FENCE_CTRL_W), 0);
	__asm__ volatile ("dsb sy" ::: "memory");
	wr(gmu_base + GMU_WORD(GMU_CM3_SYSRESET_W), 1);
	__asm__ volatile ("dsb sy" ::: "memory");
	halted = rd(gmu_base + GMU_WORD(GMU_CM3_SYSRESET_W)) == 1;
	printf("mi8gpu: GMU processor %s (SYSRESET %#x)\n", halted ? "HELD in reset again" : "NOT HALTED",
	    rd(gmu_base + GMU_WORD(GMU_CM3_SYSRESET_W)));
	if (!halted) {
		return false;
	}
	rsc_ok = gmu_rsc_sleep_wake(rscc);

	/* Whatever the firmware wrote into the log region is in DRAM, not in our cache. */
	to_memory(log->memory, log->size);
	for (uint32_t i = 0; i < 8; i++) {
		printf("mi8gpu: log[%u] = %#010x %#010x %#010x %#010x\n", i, ((uint32_t *)log->memory)[4 * i],
		    ((uint32_t *)log->memory)[4 * i + 1], ((uint32_t *)log->memory)[4 * i + 2], ((uint32_t *)log->memory)[4 * i + 3]);
	}
	printf("mi8gpu: after stop: SMMU context %u FSR %#010x; RSC_STATUS0_DRV0 %#010x SEQ_BUSY %#010x; GX %#010x\n", GMU_CTX,
	    rd(cb + CB_FSR), rd(rscc + 4 * RSCC_STATUS0_DRV0_W), rd(rscc + 4 * RSCC_SEQ_BUSY_DRV0_W), rd(a630_gpucc + GPUCC_GX_GDSCR));

	wr(gmu_base + GMU_WORD(GMU_AO_HOST_MASK_W), gmu_old_ao);
	wr(gmu_base + GMU_WORD(GMU_GMU2HOST_MASK_W), gmu_old_h2h);
	if (rail && !rail_ok &&
	    (rsc_ok && (rd(a630_gpucc + GPUCC_GX_GDSCR) & (GDSC_PWR_ON | GDSCR_SW_COLLAPSE)) == GDSCR_SW_COLLAPSE)) {
		/* The slumber request faulted the GMU, but GX is verified off, the processor is held and the RSC is awake. */
		printf("mi8gpu: slumber failed, but GX is off, CM3 held and RSC awake: the restoration may proceed\n");
		gmu_unsafe = false;
	} else if (rail && !rail_ok) {
		printf("mi8gpu: the GX domain may still be powered; resources are retained\n");
	} else if (rsc_ok) {
		gmu_unsafe = false;
	} else {
		printf("mi8gpu: RSC sleep/wake did not complete; resources are retained\n");
	}
	return started && rsc_ok && rail_ok;
}

static bool
a630_step_gmu_start(void)
{
	if (gmu_last_step >= 16) {
		printf("mi8gpu: step 15 is carried out inside a later step (one start per run; a second start would be a warm boot)\n");
		return true;
	}
	return gmu_run(false, false);
}

static bool
step_gmu_rail(void)
{
	if (gmu_last_step >= 17) {
		printf("mi8gpu: step 16 is carried out inside a later step\n");
		return true;
	}
	return gmu_run(true, false);
}

static bool
step_gmu_hfi(void)
{
	if (gmu_last_step >= 18) {
		printf("mi8gpu: step 17 is carried out inside a later step\n");
		return true;
	}
	return gmu_run(true, true);
}

static bool
step_gpu_look(void)
{
	if (gmu_last_step >= 19) {
		printf("mi8gpu: step 18 is carried out inside step 19\n");
		return true;
	}
	return gmu_run(true, true);
}

static bool
step_gpu_init(void)
{
	if (gmu_last_step >= 20) {
		printf("mi8gpu: step 19 is carried out inside step 20\n");
		return true;
	}
	return gmu_run(true, true);
}

static bool
step_gpu_cp(void)
{
	if (gmu_last_step >= 21) {
		printf("mi8gpu: step 20 is carried out inside step 21\n");
		return true;
	}
	return gmu_run(true, true);
}

static bool
step_gpu_zap(void)
{
	if (gmu_last_step >= 22) {
		printf("mi8gpu: step 21 is carried out inside step 22\n");
		return true;
	}
	return gmu_run(true, true);
}

static bool
step_gpu_paint(void)
{
	return gmu_run(true, true);
}

/* The way back, in reverse: what the a630_steps switched on is switched off. */
static void
teardown(void)
{
	if (gmu_unsafe) {
		printf("mi8gpu: the GMU or RSC may not be stopped; retaining clocks, CX, tables and SMMU memory\n");
		return;
	}
	if (!gmu_boot_restore()) {
		printf("mi8gpu: boot config restoration failed; retaining clocks, CX and SMMU memory\n");
		return;
	}
	if (!gmu_clock_restore()) {
		printf("mi8gpu: clock restoration failed; retaining clocks, CX and SMMU memory\n");
		return;
	}
	if (!rsc_pdc_restore()) {
		printf("mi8gpu: RSC/PDC restoration failed; retaining clocks, CX and SMMU memory\n");
		return;
	}
	g3d_smmu_restore();
	gmu_smmu_restore();
	if (gmu_clk_on) {
		branch_disable(a630_gpucc, GPUCC_CX_GMU_CBCR, "gpu_cc_cx_gmu_clk");
		gmu_clk_on = false;
	}
	if (cxo_on) {
		branch_disable(a630_gpucc, GPUCC_CXO_CBCR, "gpu_cc_cxo_clk");
		cxo_on = false;
	}
	if (rcg_on) {
		wr(a630_gpucc + GPUCC_GMU_RCG_CMD, rd(a630_gpucc + GPUCC_GMU_RCG_CMD) & ~RCG_CMD_ROOT_EN);
		sleep_us(10);
		printf("mi8gpu: GMU clock source CMD %#010x (root released)\n", rd(a630_gpucc + GPUCC_GMU_RCG_CMD));
		rcg_on = false;
	}
	if (gcc_snoc_on) {
		branch_disable(a630_gcc, GCC_GPU_SNOC_DVM_GFX, "gcc_gpu_snoc_dvm_gfx_clk");
		gcc_snoc_on = false;
	}
	if (gcc_memnoc_on) {
		branch_disable(a630_gcc, GCC_GPU_MEMNOC_GFX, "gcc_gpu_memnoc_gfx_clk");
		gcc_memnoc_on = false;
	}
	if (cx_on) {
		wr(a630_gpucc + GPUCC_CX_GDSCR, rd(a630_gpucc + GPUCC_CX_GDSCR) | GDSCR_SW_COLLAPSE);
		sleep_us(500);
		printf("mi8gpu: CX switched off again: GDSCR %#010x, hardware control %#010x (%s)\n", rd(a630_gpucc + GPUCC_CX_GDSCR),
		    rd(a630_gpucc + GPUCC_CX_GDSC_HWCTRL), cx_wait(false) ? "off" : "STILL ON");
		cx_on = false;
	}
}

/*
 * What an earlier run may have left on. The GPU block is not reset when the loader takes the machine back, and a run
 * that did not end in order (EXP-0083: a thread that never came back from a read) never switched its clocks and its
 * CX switch off again: the next one found the CX switch on at step 4. So every run starts by putting the block back to
 * what the phone's own start leaves (EXP-0077): the branches of this file off, the GMU's clock source released, the CX
 * switch collapsed. Only what step 3 can read safely is looked at: with the register bus off, nothing is touched.
 */
static void
a630_stale_stop(void)
{
	vm_offset_t g = ml_io_map(GCC_PHYS, GCC_SIZE), cc;
	uint32_t gdscr;

	if (rd(g + GCC_GPU_CFG_AHB) & CBCR_OFF) {
		return;
	}
	cc = ml_io_map(GPUCC_PHYS, GPUCC_SIZE);
	gdscr = rd(cc + 0x106c);
	if (!(gdscr & GDSC_PWR_ON)) {
		return;
	}
	printf("mi8gpu: an earlier run left the CX switch on (GDSCR %#010x, hw control %#010x, cx_gmu_clk %#010x): switching it off\n",
	    gdscr, rd(cc + 0x1540), rd(cc + 0x1098));
	wr(cc + 0x1098, rd(cc + 0x1098) & ~1u);
	wr(cc + 0x109c, rd(cc + 0x109c) & ~1u);
	wr(cc + 0x1120, rd(cc + 0x1120) & ~2u);
	wr(g + 0x71018, rd(g + 0x71018) & ~1u);
	wr(g + 0x7100c, rd(g + 0x7100c) & ~1u);
	sleep_us(100);
	wr(cc + 0x106c, rd(cc + 0x106c) | 1u);
	sleep_us(500);
	printf("mi8gpu: after it: CX GDSCR %#010x, hw control %#010x, cx_gmu_clk %#010x, memnoc %#010x\n", rd(cc + 0x106c),
	    rd(cc + 0x1540), rd(cc + 0x1098), rd(g + 0x7100c));
}


/* ---- zap shader authentication probe (boot-arg mi8gpu_zap=1; independent of the GMU) -------------------------- */

/*
 * Linux adreno_gpu.c zap_shader_load_mdt() -> qcom_mdt_load() -> qcom_scm_pas_*():
 *   PAS_INIT_IMAGE(13, metadata = the .mdt: ELF header + program headers + hash segment, physically contiguous, 4 KB
 *                  aligned; TrustZone protects it while it looks at it)
 *   PAS_MEM_SETUP(13, region, size of the loadable segments)
 *   the loadable segment(s) (a630_zap.b02) copied into the reserved region (phone's gpu_region@0x8c415000, 8 KB)
 *   PAS_AUTH_AND_RESET(13)
 * Here we add PAS_SHUTDOWN(13) at the end so nothing stays authenticated. SCM ids: svc 2 cmd 1/2/5/6; arginfo
 * QCOM_SCM_ARGS(2, VAL, RW) = 0x82, ARGS(3) = 3, ARGS(1) = 1; standard (not atomic) SMC64, owner SIP (as EXP-0093).
 */
#define ZAP_PAS_ID              13u
#define ZAP_REGION_PHYS         0x8c415000ul
#define ZAP_REGION_SIZE         0x2000ul

static int64_t
mi8_scm_call(uint64_t function, uint64_t arginfo, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t res[3])
{
	uint64_t session = 0;

	for (unsigned i = 0; i < 100; i++) {
		register uint64_t x0 __asm__("x0") = i ? 1 : function;
		register uint64_t x1 __asm__("x1") = arginfo;
		register uint64_t x2 __asm__("x2") = a0;
		register uint64_t x3 __asm__("x3") = a1;
		register uint64_t x4 __asm__("x4") = a2;
		register uint64_t x5 __asm__("x5") = 0;
		register uint64_t x6 __asm__("x6") = session;
		register uint64_t x7 __asm__("x7") = 0;
		__asm__ volatile ("smc #0" : "+r" (x0), "+r" (x1), "+r" (x2), "+r" (x3), "+r" (x4),
		    "+r" (x5), "+r" (x6), "+r" (x7) : : "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15",
		    "x16", "x17", "memory", "cc");
		session = x6;
		if (x0 != 1) {
			res[0] = x1;
			res[1] = x2;
			res[2] = x3;
			return (int32_t)x0;
		}
	}
	return -1000;
}

static bool
zap_load(bool keep)
{
	const uint64_t how = MI8_SCM_64 | MI8_SCM_SIP;
	uint64_t mdt_size = 0, seg_size = 0, mbn_size = 0, res[3], metadata_phys = 0;
	const uint8_t *mbn = image_file("fw", "a630_zap.mbn", &mbn_size);
	const uint8_t *mdt = NULL, *seg = NULL;
	vm_offset_t meta = 0, region;
	int64_t rc;
	bool shutdown_needed = false;

	zap_authenticated = false;

	printf("mi8gpu: zap probe: this talks to TrustZone with memory (PAS id %u)\n", ZAP_PAS_ID);
	if (mbn != NULL && mbn_size >= 0x37b0 && memcmp(mbn, "\177ELF\1", 5) == 0) {
		mdt_size = 0x94 + 0x1988;
		seg = mbn + 0x3000;
		seg_size = 0x7b0;
	} else {
		mdt = image_file("fw", "a630_zap.mdt", &mdt_size);
		seg = image_file("fw", "a630_zap.b02", &seg_size);
		if (mdt == NULL || seg == NULL || mdt_size != 6684 || seg_size != 0x7b0) {
			printf("mi8gpu: zap files missing or not the expected size (mbn %llu, mdt %llu, b02 %llu)\n", mbn_size, mdt_size, seg_size);
			return false;
		}
	}
	rc = mi8_scm_call(how | MI8_SCM_SUPPORTED, 1, ZAP_PAS_ID, 0, 0, res);
	printf("mi8gpu: PAS_SUPPORTED(13): rc %lld result %#llx\n", rc, res[0]);

	/* Physically contiguous and page aligned, as dma_alloc_coherent gives Linux's; it is never given back. */
	if (kmem_alloc_contig(kernel_map, &meta, round_page(mdt_size), PAGE_MASK, 0, 0, KMA_KOBJECT | KMA_ZERO | KMA_DATA,
	    VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
		printf("mi8gpu: no physically contiguous metadata buffer\n");
		return false;
	}
	metadata_phys = kvtophys(meta);
	if ((metadata_phys & 0xfff) != 0 || kvtophys(meta + round_page(mdt_size) - 1) != metadata_phys + round_page(mdt_size) - 1) {
		printf("mi8gpu: metadata buffer %#llx is not 4 KB aligned/contiguous (page size %lu)\n", metadata_phys, (unsigned long)PAGE_SIZE);
		return false;
	}
	if (mbn != NULL && mdt == NULL) {
		memcpy((void *)meta, mbn, 0x94);
		memcpy((void *)(meta + 0x94), mbn + 0x1000, 0x1988);
	} else {
		memcpy((void *)meta, mdt, mdt_size);
	}
	to_memory(meta, round_page(mdt_size));
	region = ml_io_map(ZAP_REGION_PHYS, ZAP_REGION_SIZE);

	printf("mi8gpu: PAS_INIT_IMAGE(13): metadata %llu bytes at %#llx (buffer is never touched or freed after this)\n",
	    mdt_size, metadata_phys);
	rc = mi8_scm_call(how | 0x201, 0x82, ZAP_PAS_ID, metadata_phys, 0, res);
	printf("mi8gpu: PAS_INIT_IMAGE: rc %lld result %#llx %#llx %#llx\n", rc, res[0], res[1], res[2]);
	if (rc != 0 || res[0] != 0) {
		return false;
	}
	shutdown_needed = true;
	printf("mi8gpu: PAS_MEM_SETUP(13, %#lx, %#x)\n", ZAP_REGION_PHYS, 0x1000);
	rc = mi8_scm_call(how | 0x202, 3, ZAP_PAS_ID, ZAP_REGION_PHYS, 0x1000, res);
	printf("mi8gpu: PAS_MEM_SETUP: rc %lld result %#llx\n", rc, res[0]);
	if (rc != 0 || res[0] != 0) {
		goto out;
	}
	for (uint32_t i = 0; i < 0x7b0 / 4; i++) {
		wr(region + 4 * i, ((const uint32_t *)seg)[i]);
	}
	__asm__ volatile ("dsb sy" ::: "memory");
	uint32_t wrong = 0;
	for (uint32_t i = 0; i < 0x7b0 / 4; i++) {
		wrong += rd(region + 4 * i) != ((const uint32_t *)seg)[i];
	}
	printf("mi8gpu: zap segment (%#x bytes) written to the reserved region; %u words read back wrong\n", 0x7b0, wrong);
	if (wrong) {
		goto out;
	}
	printf("mi8gpu: PAS_AUTH_AND_RESET(13)\n");
	rc = mi8_scm_call(how | 0x205, 1, ZAP_PAS_ID, 0, 0, res);
	printf("mi8gpu: PAS_AUTH_AND_RESET: rc %lld result %#llx %#llx %#llx -- %s\n", rc, res[0], res[1], res[2],
	    (rc == 0 && res[0] == 0) ? "ZAP AUTHENTICATED" : "authentication refused");
	zap_authenticated = rc == 0 && res[0] == 0;
out:
	if (shutdown_needed && !(keep && zap_authenticated)) {
		rc = mi8_scm_call(how | 0x206, 1, ZAP_PAS_ID, 0, 0, res);
		printf("mi8gpu: PAS_SHUTDOWN(13): rc %lld result %#llx\n", rc, res[0]);
		zap_authenticated = false;
	}
	return zap_authenticated;
}

static void
zap_release(void)
{
	uint64_t res[3];
	uint32_t keep_zap = 0;

	if (zap_authenticated && 0 && keep_zap) {
		printf("mi8gpu: the zap shader stays authenticated (mi8gpu_zap_keep): Linux does not shut it down at a slumber either\n");
		zap_authenticated = false;
		return;
	}
	if (zap_authenticated) {
		int64_t rc = mi8_scm_call(MI8_SCM_64 | MI8_SCM_SIP | 0x206, 1, ZAP_PAS_ID, 0, 0, res);

		printf("mi8gpu: PAS_SHUTDOWN(13): rc %lld result %#llx\n", rc, res[0]);
		zap_authenticated = false;
	}
}

static bool (*const a630_steps[])(void) = { step_gcc, step_rpmh, a630_step_gpucc, step_cx_on, a630_step_clocks, step_gmu_registers, step_smmu_global, step_smmu_contexts, step_gmu_tcm_test, a630_step_gmu_firmware, step_rsc_pdc, step_gmu_smmu, a630_step_trustzone, step_gmu_prepare, a630_step_gmu_start, step_gmu_rail, step_gmu_hfi, step_gpu_look, step_gpu_init, step_gpu_cp, step_gpu_zap, step_gpu_paint };
#define STEPS ((uint32_t)(sizeof(a630_steps) / sizeof(a630_steps[0])))

static void
mi8_adreno_thread(void *parameter, __unused wait_result_t result)
{
	uint32_t last = (uint32_t)(uintptr_t)parameter;

	gmu_last_step = last;

	{
		uint32_t delay_s = 0;

		if (0 && delay_s) {
			printf("mi8gpu: waiting %u s for the system to come up\n", delay_s);
			for (uint32_t i = 0; i < delay_s; i++) {
				sleep_us(1000000);
			}
		}
	}
	a630_stale_stop();
	{
		uint32_t zap = 0;

		if (0 && zap) {
			(void)zap_load(false);
		}
	}
	for (uint32_t step = 1; step <= last && step <= STEPS; step++) {
		printf("mi8gpu: step %u\n", step);
		if (!a630_steps[step - 1]()) {
			printf("mi8gpu: step %u: stopped; the a630_steps after it are not attempted\n", step);
			break;
		}
		printf("mi8gpu: step %u: done\n", step);
	}
	teardown();
	zap_release();
	printf("mi8gpu: over (mi8gpu=%u)\n", last);
	thread_terminate(current_thread());
}


/* What Mesa will do through the service, done here with the same calls: an address, pages mapped at it, a command buffer
 * the core runs from there (CP_MEM_WRITE into the same buffer), a fence waited for, the address given back. */
static void
mi8_gpu_selftest(void)
{
	vm_offset_t page = 0;
	uint64_t va, t0, t1;
	volatile uint32_t *data;
	uint32_t *ib, n, fence = 0, good = 0, bad = 0;

	if (kmem_alloc_contig(kernel_map, &page, PAGE_SIZE, PAGE_MASK, 0, 0, KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
		printf("mi8gpu: selftest: no memory\n");
		return;
	}
	va = mi8_gpu_address(PAGE_SIZE);
	printf("mi8gpu: selftest: address %#llx for %lu bytes at physical %#llx\n", va, (unsigned long)PAGE_SIZE, kvtophys(page));
	for (uint64_t off = 0; off < PAGE_SIZE; off += 0x1000) {
		if (!mi8_gpu_map(va + off, kvtophys(page) + off, false)) {
			printf("mi8gpu: selftest: map failed\n");
			return;
		}
	}
	mi8_gpu_mapped();
	ib = (uint32_t *)page;
	data = (volatile uint32_t *)(page + 0x800);
	mi8_gpu_to_memory((void *)page, PAGE_SIZE);    /* the page was just zeroed: its dirty lines must not be written back over the core's data later */
	t0 = mach_absolute_time();
	for (uint32_t i = 1; i <= 200; i++) {
		n = 0;
		ib[n++] = pkt7(CP_MEM_WRITE_OPCODE, 4);
		ib[n++] = (uint32_t)(va + 0x800);
		ib[n++] = (uint32_t)((va + 0x800) >> 32);
		ib[n++] = 0xabcd0000u | i;
		ib[n++] = i * 3;
		mi8_gpu_to_memory(ib, 64);
		fence = mi8_gpu_submit(&va, &n, 1);
		if (fence == 0) {
			printf("mi8gpu: selftest: ring full at %u\n", i);
			break;
		}
		for (int w = 0; w < 5000 && !mi8_gpu_done(fence); w++) {
			sleep_us(20);
		}
		mi8_gpu_to_memory((void *)data, 8);
		if (data[0] == (0xabcd0000u | i) && data[1] == i * 3) {
			good++;
		} else {
			bad++;
			if (bad <= 3) {
				printf("mi8gpu: selftest: #%u fence %u: memory has %#x %#x, wanted %#x %#x\n", i, fence, data[0], data[1], 0xabcd0000u | i, i * 3);
				mi8_gpu_report("selftest");
			}
		}
	}
	t1 = mach_absolute_time();
	printf("mi8gpu: selftest: %u submissions through the ring, %u results right, %u wrong; %llu timer ticks; fence %u, last %u\n", good + bad, good, bad,
	    t1 - t0, fence, mi8_gpu_last());
	mi8_gpu_report("after the selftest");
	mi8_gpu_unmap(va, PAGE_SIZE);
	mi8_gpu_address_free(va, PAGE_SIZE);
}


/* The run is ending in order (redwood_adreno_stop() -> HakiosGPUStop() -> redwood_gpu_stop()): what the core was given it
 * finishes, then the GMU is told to slumber (GX off), its processor held, the RSC put to sleep and woken, and the a630_steps'
 * own restoration run -- so that the next kernel finds the GPU block as the phone's start leaves it (EXP-0104..0111). */
void
mi8_gpu_stop(void)
{
	vm_offset_t rscc = gmu_base + RSCC_OFFSET;
	uint32_t waited = 0;
	bool slumber_ok, halted, rsc_ok;

	if (!a630_kept) {
		return;
	}
	__atomic_store_n(&dcvs_stop_flag, 1, __ATOMIC_RELEASE);
	if (__atomic_exchange_n(&gpu_irq_active, 0, __ATOMIC_ACQ_REL) != 0) {
		if (gpu3d != 0) {
			wr(gpu3d + A630_RBBM_INT_0_MASK, 0);
			wr(gpu3d + A630_RBBM_INT_CLEAR_CMD, 0xffffffffu);
		}
		(void)gic_v3_spi_detach_bounded(A630_GPU_IRQ_INTID, NULL, 100000);
		printf("mi8gpu: completion IRQ detached (count=%u)\n", __atomic_load_n(&gpu_irq_count, __ATOMIC_RELAXED));
	}
	a630_kept = false;
	while (!mi8_gpu_done(keep_fence) && waited < 5000) {
		sleep_us(100);
		waited++;
	}
	printf("mi8gpu: in all %u submissions, %u command buffers, %llu words were given to the core\n", keep_submissions, keep_ibs,
	    keep_words);
	printf("mi8gpu: the run is about to end: the GPU is given back (%s after %u us)\n",
	    mi8_gpu_done(keep_fence) ? "it had finished what it was given" : "STILL AT WORK", 100 * waited);
	slumber_ok = gmu_slumber();
	gmu_rpmh_idle_look(rscc);
	wr(gmu_base + GMU_WORD(GMU_FENCE_CLR_W), 7);
	wr(gmu_base + GMU_WORD(GMU_AO_FENCE_CTRL_W), 0);
	__asm__ volatile ("dsb sy" ::: "memory");
	wr(gmu_base + GMU_WORD(GMU_CM3_SYSRESET_W), 1);
	__asm__ volatile ("dsb sy" ::: "memory");
	halted = rd(gmu_base + GMU_WORD(GMU_CM3_SYSRESET_W)) == 1;
	printf("mi8gpu: GMU processor %s\n", halted ? "HELD in reset again" : "NOT HALTED");
	if (!halted) {
		return;
	}
	rsc_ok = gmu_rsc_sleep_wake(rscc);
	wr(gmu_base + GMU_WORD(GMU_AO_HOST_MASK_W), gmu_old_ao);
	wr(gmu_base + GMU_WORD(GMU_GMU2HOST_MASK_W), gmu_old_h2h);
	if (rsc_ok && (rd(a630_gpucc + GPUCC_GX_GDSCR) & (GDSC_PWR_ON | GDSCR_SW_COLLAPSE)) == GDSCR_SW_COLLAPSE) {
		printf("mi8gpu: slumber %s; GX is off, CM3 held, RSC awake: the restoration runs\n", slumber_ok ? "answered" : "was not answered");
		gmu_unsafe = false;
		teardown();
		zap_release();
		mi8_keep = false;
	} else {
		printf("mi8gpu: the GPU is NOT back in its starting state (GX %#x, RSC %s): resources are retained\n", rd(a630_gpucc + GPUCC_GX_GDSCR),
		    rsc_ok ? "awake" : "not awake");
	}
}

extern void HakiosGPUStart(void);

/* Boot-arg gpu=1 on this phone: the a630_steps to the 3D core's first commands, then nothing is stopped and the service starts. */
static void
mi8_gpu_start_by_itself(void)
{
	mi8_keep = true;
	gmu_last_step = 21;
	a630_stale_stop();
	for (uint32_t step = 1; step <= 21 && step <= STEPS; step++) {
		if (!a630_steps[step - 1]()) {
			printf("mi8gpu: step %u: stopped; the a630_steps after it are not attempted\n", step);
			break;
		}
	}
	if (a630_kept) {
		uint32_t test = 0;

		if (1) {
			mi8_gpu_selftest();
		}
		HakiosGPUStart();
		return;
	}
	teardown();
	zap_release();
	mi8_keep = false;
	printf("mi8gpu: THE GPU IS NOT STARTED; the system draws with its software renderer\n");
}

void
mi8_adreno_init(void)
{
	uint32_t last = 0, only = 0;
	thread_t thread;

	if (!PE_parse_boot_argn("adreno", &last, sizeof(last)) || last == 0) {
		if (PE_parse_boot_argn("gpu", &only, sizeof(only)) && only) {
			mi8_gpu_start_by_itself();
		}
		return;
	}
	if (kernel_thread_start(mi8_adreno_thread, (void *)(uintptr_t)last, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	}
}

