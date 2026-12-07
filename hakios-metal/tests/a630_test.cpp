// The Adreno 630 (OnePlus 6T, SDM845) through the same encoders as the A635: a6xx::kChipA630's facts, each from Mesa
// 25.0.7's freedreno_devices.py GPUId(630), in the streams the driver writes, and the fake GPU answering as the 6T's
// kernel does (hakios.adreno.c mi8_gpu_parameter). Each test sets the chip itself and puts back what was there, so
// these run under HAKIOS_METAL_TEST_CHIP=a630 as well.
#include <cstring>
#include <memory>
#include <string>

#include "hakios-metal/a6xx.hpp"
#include "hakios-metal/command.hpp"
#include "hakios-metal/compute.hpp"
#include "hakios-metal/fake_gpu.hpp"
#include "hakios-metal/gpu.hpp"
#include "hakios-metal/hakios_metal.h"
#include "hakios-metal/render.hpp"
#include "hakios-metal/texture.hpp"
#include "fixtures/end_only.hpp"
#include "fixtures/fill_id.hpp"
#include "fixtures/tri_flat_fs_air.hpp"
#include "fixtures/tri_flat_vs_air.hpp"
#include "test.hpp"

using namespace hakios::metal;
namespace kernels = hakios::metal::kernels;

namespace {
// the chip for the life of the scope (the fake made inside it takes its GMEM size from it)
struct ChipScope {
    explicit ChipScope(const a6xx::Chip& c) : was(&a6xx::activeChip()) { a6xx::setActiveChip(c); }
    ~ChipScope() { a6xx::setActiveChip(*was); }
    const a6xx::Chip* was;
};

struct Rig {
    Rig() {
        auto f = std::make_unique<FakeGpu>();
        fake = f.get();
        gpu = std::make_unique<Gpu>(std::move(f));
        std::string why;
        queue = CommandQueue::make(*gpu, &why);
    }
    FakeGpu* fake;
    std::unique_ptr<Gpu> gpu;
    std::unique_ptr<CommandQueue> queue;
};

// the value word of the last type-4 write of REG in WORDS, or NONE; and whether a type-7 OPCODE is there
constexpr uint32_t kNone = 0xdeadbeef;
uint32_t lastReg(const std::vector<uint32_t>& w, uint32_t reg) {
    uint32_t v = kNone;
    for (size_t i = 0; i < w.size();) {
        pm4::Header h = pm4::decode(w[i]);
        if (h.kind == pm4::Header::kRegisters && reg >= h.reg && reg < h.reg + h.count) v = w[i + 1 + (reg - h.reg)];
        i += 1 + h.count;
    }
    return v;
}

std::shared_ptr<Buffer> words(Rig& r, uint64_t n, uint32_t fill) {
    std::string why;
    auto b = newBuffer(*r.gpu, n, &why);
    CHECK(b != nullptr);
    auto* w = static_cast<uint32_t*>(b->contents());
    for (uint64_t i = 0; i < n / 4; i++) w[i] = fill;
    return b;
}
const uint32_t kGroups16[3] = {16, 1, 1};
}  // namespace

// the kernel's chip ids find their tables as Mesa's table matches them: the A635 exactly, the A630 at any patch level
TEST(the_a630s_chip_ids_find_its_table_and_others_find_none) {
    using namespace a6xx;
    CHECK(chipFor(0x06030500) == &kChipA635);
    CHECK(chipFor(0x06030001) == &kChipA630);   // what the 6T's kernel answers
    CHECK(chipFor(0x06030000) == &kChipA630);
    CHECK(chipFor(0x060300ff) == &kChipA630);
    CHECK(chipFor(0x06030501) == nullptr);      // an A635 patch level Mesa has no row for
    CHECK(chipFor(0x06040000) == nullptr);      // the A640
    CHECK(chipFor(0x07030001) == nullptr);
    CHECK(hakios_metal_chip_known(0x06030001));
    CHECK(hakios_metal_chip_known(0));
    CHECK(!hakios_metal_chip_known(0x06060001));
    // the numbers as Mesa's GPUId(630) row has them (a6xx_gen1 and its magic_regs)
    CHECK_EQ(kChipA630.instrCacheSize, 64u);
    CHECK_EQ(kChipA630.fibersPerSp, 2048u);
    CHECK(!kChipA630.hasLpac && kChipA630.hasCpRegWrite && !kChipA630.hasTexFilterCubic && kChipA630.indirectDrawWfmQuirk);
    CHECK_EQ(kChipA630.magicTpl1DbgEcoCntl, 0x00108000u);
    CHECK_EQ(kChipA630.magicRbDbgEcoCntlBlit, 0x05100000u);
    CHECK_EQ(kChipA630.magicUcheUnknown0E12, 0x10000001u);
    CHECK_EQ(chipStaticValue(kChipA630, REG_A6XX_SP_CHICKEN_BITS, kMagicSpChickenBits), 0x00001430u);
    CHECK_EQ(chipStaticValue(kChipA630, REG_A6XX_HLSQ_DBG_ECO_CNTL, kMagicHlsqDbgEcoCntl), 0x00080000u);
    CHECK_EQ(chipStaticValue(kChipA630, REG_A6XX_SP_FLOAT_CNTL, 8), 8u);   // not a magic register: the table's own
}

// a dispatch on the A630: no SP copies of the id registers (gen1 has no LPAC), private memory sized by its fibers, and
// the fake (as the A630) taking it
TEST(an_a630_dispatch_writes_no_lpac_copies_and_sizes_private_memory_by_its_fibers) {
    using namespace a6xx;
    ChipScope chip(kChipA630);
    Rig r;
    auto out = words(r, 4096, 0);
    pm4::Stream s;
    std::string why;
    auto program = newBuffer(*r.gpu, 4ull * kernels::fill_id.numWords, &why);
    auto table = newBuffer(*r.gpu, compute::kTableBytes, &why);
    memcpy(program->contents(), kernels::fill_id.words, 4ull * kernels::fill_id.numWords);
    const uint32_t local[3] = {64, 1, 1};
    CHECK(compute::encode(s, kernels::fill_id, kGroups16, local, {Binding{out.get(), 0}}, nullptr, program->gpuAddress(), table->gpuAddress(),
                          static_cast<uint8_t*>(table->contents()), &why));
    CHECK_EQ(lastReg(s.words(), REG_A6XX_SP_CS_CNTL_0), kNone);
    CHECK_EQ(lastReg(s.words(), REG_A6XX_SP_CS_CNTL_1), kNone);
    CHECK_EQ(lastReg(s.words(), REG_A6XX_HLSQ_CS_CTRL_REG1), kNone);
    CHECK(lastReg(s.words(), REG_A6XX_HLSQ_CS_CNTL_0) != kNone);
    PrivateMemory pm;
    CHECK(r.queue->privateMemory(64, false, &pm, &why) != nullptr);
    CHECK_EQ(pm.perSp, 512u * 2048u);   // 512 bytes a fiber, 128 * 16 fibers an SP
    auto cb = r.queue->commandBuffer();
    uint32_t c[4] = {0x5678, 0, 0, 0};
    CHECK(cb->dispatch(kernels::fill_id, kGroups16, nullptr, {Binding{out.get(), 0}}, c));
    cb->commit();
    cb->waitUntilCompleted();
    CHECK(cb->status() == CommandBuffer::kCompleted);
    CHECK_EQ(r.fake->stats().faults, 0u);
    CHECK_EQ(r.fake->stats().dispatches, 1u);
}

namespace {
std::shared_ptr<Texture> target630(Rig& r, uint32_t w, uint32_t h) {
    TextureDesc d;
    d.format = PixelFormat::kRGBA8Unorm;
    d.width = w;
    d.height = h;
    d.usage = kTextureUsageRenderTarget | kTextureUsageRead;
    std::string why;
    auto t = Texture::make(*r.gpu, d, &why);
    CHECK(t != nullptr);
    return t;
}
Program flat() { return Program{kernels::tri_flat_vs_air, kernels::tri_flat_fs_air, Linkage{}, "tri_flat"}; }
Draw whole(uint32_t w, uint32_t h) {
    Draw d;
    d.vertexCount = 3;
    d.viewport = Viewport{0, 0, double(w), double(h), 0, 1};
    return d;
}
// the stream render::encode writes for one draw in sysmem
std::vector<uint32_t> encodeOne(Rig& r, const RenderPass& pass, const Draw& d, bool* ok) {
    std::string why;
    const Program p = flat();
    auto vs = newBuffer(*r.gpu, 4ull * p.vs.k.numWords, &why), fs = newBuffer(*r.gpu, 4ull * p.fs.k.numWords, &why);
    auto table = newBuffer(*r.gpu, render::kTableBytes, &why);
    pm4::Stream s;
    *ok = render::encode(s, p, pass, d, Bindings{}, Bindings{}, vs->gpuAddress(), fs->gpuAddress(), table->gpuAddress(),
                         static_cast<uint8_t*>(table->contents()), &why);
    return s.words();
}
size_t findOp(const std::vector<uint32_t>& w, uint32_t opcode, size_t from = 0) {
    for (size_t i = from; i < w.size();) {
        pm4::Header h = pm4::decode(w[i]);
        if (h.kind == pm4::Header::kCommand && h.opcode == opcode) return i;
        i += 1 + h.count;
    }
    return size_t(-1);
}
}  // namespace

// a draw's batch start and pass on the A630: the magic registers at Mesa's GPUId(630) values, RB_RENDER_CNTL through
// CP_REG_WRITE, no legacy shading-rate registers (gen4's alone); the A635's stream as before, for the contrast
TEST(an_a630_draw_writes_its_magic_values_and_render_cntl_through_cp_reg_write) {
    using namespace a6xx;
    for (const Chip* c : {&kChipA635, &kChipA630}) {
        ChipScope chip(*c);
        Rig r;
        auto t = target630(r, 64, 64);
        RenderPass pass;
        pass.color0 = t.get();
        bool ok = false;
        const std::vector<uint32_t> w = encodeOne(r, pass, whole(64, 64), &ok);
        CHECK(ok);
        CHECK_EQ(lastReg(w, REG_A6XX_TPL1_DBG_ECO_CNTL), c->magicTpl1DbgEcoCntl);
        CHECK_EQ(lastReg(w, REG_A6XX_SP_CHICKEN_BITS), c->magicSpChickenBits);
        CHECK_EQ(lastReg(w, REG_A6XX_UCHE_UNKNOWN_0E12), c->magicUcheUnknown0E12);
        CHECK_EQ(lastReg(w, REG_A6XX_UCHE_CLIENT_PF), c->magicUcheClientPf);
        CHECK_EQ(lastReg(w, REG_A6XX_GRAS_DBG_ECO_CNTL), c->magicGrasDbgEcoCntl);
        CHECK_EQ(lastReg(w, REG_A6XX_HLSQ_DBG_ECO_CNTL), c->magicHlsqDbgEcoCntl);
        CHECK_EQ(lastReg(w, REG_A6XX_RB_UNKNOWN_8E01), c->magicRbUnknown8E01);
        CHECK_EQ(lastReg(w, REG_A6XX_VPC_DBG_ECO_CNTL), c->magicVpcDbgEcoCntl);
        const size_t rw = findOp(w, CP_REG_WRITE);
        if (c->hasCpRegWrite) {
            CHECK(rw != size_t(-1));
            CHECK_EQ(lastReg(w, REG_A6XX_RB_RENDER_CNTL), kNone);
            if (rw != size_t(-1)) {
                CHECK_EQ(w[rw + 1], uint32_t(TRACK_RENDER_CNTL));
                CHECK_EQ(w[rw + 2], REG_A6XX_RB_RENDER_CNTL);
                CHECK_EQ(w[rw + 3], rbRenderCntlSysmem());
            }
            CHECK_EQ(lastReg(w, REG_A6XX_RB_UNKNOWN_8A00), kNone);
        } else {
            CHECK_EQ(rw, size_t(-1));
            CHECK_EQ(lastReg(w, REG_A6XX_RB_RENDER_CNTL), rbRenderCntlSysmem());
            CHECK_EQ(lastReg(w, REG_A6XX_RB_UNKNOWN_8A00), 0u);
        }
        // and through the command buffer the fake (as the chip) takes the whole draw
        render::Options sysmem;
        sysmem.gmem = false;
        auto cb = r.queue->commandBuffer();
        CHECK(cb->draw(flat(), pass, whole(64, 64), Bindings{}, Bindings{}, sysmem));
        cb->commit();
        cb->waitUntilCompleted();
        CHECK(cb->status() == CommandBuffer::kCompleted);
        CHECK_EQ(r.fake->stats().faults, 0u);
        CHECK_EQ(r.fake->stats().draws, 1u);
    }
}

// a Clear's fill on the A630: RB_DBG_ECO_CNTL at its blit value around the CP_BLIT, each change after a WFI, as r2d_run
// does where the two values differ; the fill comes out the same as on the A635
TEST(an_a630_clear_switches_rb_dbg_eco_cntl_around_its_blit) {
    using namespace a6xx;
    ChipScope chip(kChipA630);
    Rig r;
    auto t = target630(r, 64, 64);
    RenderPass pass;
    pass.color0 = t.get();
    pass.load = LoadAction::kClear;
    pass.clearColor[0] = 1.0;
    pass.clearColor[3] = 1.0;
    bool ok = false;
    const std::vector<uint32_t> w = encodeOne(r, pass, whole(64, 64), &ok);
    CHECK(ok);
    const size_t blit = findOp(w, CP_BLIT);
    CHECK(blit != size_t(-1));
    // the last RB_DBG_ECO_CNTL write before the blit is the blit value, the first after it the plain one again
    uint32_t before = kNone, after = kNone;
    for (size_t i = 0; i < w.size();) {
        pm4::Header h = pm4::decode(w[i]);
        if (h.kind == pm4::Header::kRegisters && h.reg == REG_A6XX_RB_DBG_ECO_CNTL) {
            if (i < blit) before = w[i + 1];
            else if (after == kNone) after = w[i + 1];
        }
        i += 1 + h.count;
    }
    CHECK_EQ(before, 0x05100000u);
    CHECK_EQ(after, 0x04100000u);
    render::Options sysmem;
    sysmem.gmem = false;
    auto cb = r.queue->commandBuffer();
    CHECK(cb->draw(flat(), pass, whole(64, 64), Bindings{}, Bindings{}, sysmem));
    cb->commit();
    cb->waitUntilCompleted();
    CHECK(cb->status() == CommandBuffer::kCompleted);
    CHECK_EQ(r.fake->stats().faults, 0u);
    CHECK_EQ(r.fake->stats().fills, 1u);
    const uint8_t* p = static_cast<const uint8_t*>(t->contents());
    CHECK(p[0] == 255 && p[1] == 0 && p[2] == 0 && p[3] == 255);
}

// GMEM on the A630: the colour cache at the end of its 1 MiB (0xf8000, RB_CCU_CNTL 0x7c400000), bins sized to that, and a
// tiled pass on the fake (1 MiB of GMEM) that comes out as the sysmem one does
TEST(an_a630_gmem_pass_lays_its_tiles_in_one_mebibyte) {
    using namespace a6xx;
    ChipScope chip(kChipA630);
    std::vector<uint8_t> got[2];
    for (int gm = 0; gm < 2; gm++) {
        Rig r;
        auto t = target630(r, 1080, 600);
        auto* px = static_cast<uint32_t*>(t->contents());
        for (uint64_t i = 0; i < t->buffer()->length() / 4; i++) px[i] = uint32_t(i * 2654435761u);
        RenderPass pass;
        pass.color0 = t.get();
        pass.load = LoadAction::kClear;
        pass.clearColor[1] = 0.5;
        pass.clearColor[3] = 1.0;
        if (gm) {
            render::GmemPlan plan;
            std::string why;
            CHECK(render::gmemPlan(pass, &plan, &why));
            CHECK(uint64_t(plan.binW) * plan.binH * 4 <= 0xf8000u);
            CHECK(plan.tiles() >= 1);
        }
        render::Options o;
        o.gmem = gm != 0;
        auto cb = r.queue->commandBuffer();
        CHECK(cb->draw(flat(), pass, whole(1080, 600), Bindings{}, Bindings{}, o));
        cb->commit();
        cb->waitUntilCompleted();
        CHECK(cb->status() == CommandBuffer::kCompleted);
        CHECK_EQ(r.fake->stats().faults, 0u);
        if (gm) CHECK(r.fake->stats().tiles >= 1);
        const uint8_t* p = static_cast<const uint8_t*>(t->contents());
        for (uint32_t y = 0; y < 600; y++) got[gm].insert(got[gm].end(), p + y * t->bytesPerRow(), p + y * t->bytesPerRow() + 1080 * 4);
    }
    CHECK(got[0] == got[1]);
    CHECK_EQ(rbCcuCntlGmem(gmemCcuColorOffset(kChipA630.gmemBytes)), 0x7c400000u);
}

// the fake answers as the 6T's kernel when the A630 is the chip, and the open path's checks hold for it
TEST(the_fake_answers_as_the_a630s_kernel) {
    using namespace a6xx;
    ChipScope chip(kChipA630);
    Rig r;
    uint64_t v = 0;
    CHECK_EQ(r.gpu->chipId(), 0x06030001u);
    CHECK(chipFor(r.gpu->chipId()) == &kChipA630);
    CHECK(r.gpu->param(kParamGmemSize, &v) == 0 && v == kChipA630.gmemBytes);
    CHECK(r.gpu->param(kParamGmemBase, &v) == 0 && v == kChipA630.gmemBase);
}

// a bicubic sampler is the A635's cubic filter; the A630 has none and the sampler is refused by name
TEST(an_a630_refuses_a_bicubic_sampler) {
    using namespace a6xx;
    SamplerDesc d;
    d.minFilter = 2;
    Sampler s;
    std::string why;
    {
        ChipScope chip(kChipA635);
        CHECK(makeSampler(d, &s, &why));
    }
    ChipScope chip(kChipA630);
    CHECK(!makeSampler(d, &s, &why));
    CHECK(why.find("no cubic filter") != std::string::npos);
    d.minFilter = 1;
    CHECK(makeSampler(d, &s, &why));
}
