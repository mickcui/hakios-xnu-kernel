// White-box transport test; compiled INSTEAD OF src/c_api.cpp by
// tests/submission-barrier.sh. No test hooks in the shipped ABI/transport.
#include "../src/c_api.cpp"
#include "test.hpp"
#include <chrono>
#include <future>
#include <cerrno>

namespace {
class SubmissionGpu : public FakeGpu {
public:
    std::mutex mutex;
    std::condition_variable changed;
    bool entered = false, releaseSubmit = false, releaseWait = false, reject = false;
    std::atomic<unsigned> fence{0};
    int call(uint32_t request, void* data, size_t size) override {
        if (request == kGemSubmit) {
            std::unique_lock<std::mutex> g(mutex);
            entered = true;
            changed.notify_all();
            changed.wait(g, [&] { return releaseSubmit; });
            if (reject) return EIO;
            int result = FakeGpu::call(request, data, size);
            fence = static_cast<MsmGemSubmit*>(data)->fence;
            return result;
        }
        if (request == kWaitFence) {
            std::unique_lock<std::mutex> g(mutex);
            changed.wait(g, [&] { return releaseWait; });
        }
        return FakeGpu::call(request, data, size);
    }
    void allow(bool completion) {
        std::lock_guard<std::mutex> g(mutex);
        releaseSubmit = true;
        if (completion) releaseWait = true;
        changed.notify_all();
    }
};
struct Order {
    SubmissionGpu* gpu;
    std::atomic<int> ready{0}, completed{0}, wrong{0};
};
void ready(hakios_metal_cb* cb, void* p) {
    auto& o = *static_cast<Order*>(p);
    if (!o.gpu->reject && o.gpu->fence.load() == 0) o.wrong++;
    if (hakios_metal_cb_status(cb) < HAKIOS_METAL_SCHEDULED) o.wrong++;
    o.ready++;
}
void completed(hakios_metal_cb* cb, void* p) {
    auto& o = *static_cast<Order*>(p);
    if (o.ready.load() != 1) o.wrong++;
    hakios_metal_cb_wait(cb); // reentrant completion, including synchronous failure
    o.completed++;
}
}

TEST(submission_barrier_waits_for_submit_not_gpu) {
    using namespace std::chrono_literals;
    for (bool deferred : {false, true}) {
        for (bool reject : {false, true}) {
            auto transport = std::make_unique<SubmissionGpu>();
            auto* gpu = transport.get();
            gpu->reject = reject;
            auto* d = deviceOn(std::move(transport));
            auto* q = hakios_metal_queue_new(d);
            hakios_metal_queue_set_deferred(q, deferred);
            auto* cb = hakios_metal_cb_new(q);
            // A posted encoder operation must retire ahead of the submit.
            hakios_metal_cb_set_threadgroup_length(cb, 128);
            Order order{gpu};
            auto task = std::async(std::launch::async, [&] {
                hakios_metal_cb_commit_scheduled(cb, ready, completed, &order);
            });
            {
                std::unique_lock<std::mutex> g(gpu->mutex);
                CHECK(gpu->changed.wait_for(g, 2s, [&] { return gpu->entered; }));
            }
            CHECK(task.wait_for(20ms) == std::future_status::timeout);
            CHECK_EQ(order.ready.load(), 0);
            CHECK_EQ(order.completed.load(), 0);
            gpu->allow(false);
            // Deliberately hold the GPU fence wait forever until the API returns.
            // Timeout is a failed check, then release it to avoid hanging the suite.
            CHECK(task.wait_for(2s) == std::future_status::ready);
            if (!reject) CHECK_EQ(order.completed.load(), 0);
            gpu->allow(true);
            task.get();
            CHECK_EQ(order.ready.load(), 1);
            CHECK_EQ(cb->threadgroupLength, 128u);
            hakios_metal_cb_wait(cb);
            CHECK_EQ(order.completed.load(), 1);
            CHECK_EQ(order.wrong.load(), 0);
            CHECK_EQ(hakios_metal_cb_status(cb), reject ? HAKIOS_METAL_ERROR : HAKIOS_METAL_COMPLETED);
            hakios_metal_cb_free(cb);
            hakios_metal_queue_free(q);
            hakios_metal_close(d);
        }
    }
}

TEST(submission_barrier_preserves_legacy_deferred_return) {
    using namespace std::chrono_literals;
    auto transport = std::make_unique<SubmissionGpu>();
    auto* gpu = transport.get();
    auto* d = deviceOn(std::move(transport));
    auto* q = hakios_metal_queue_new(d);
    hakios_metal_queue_set_deferred(q, 1);
    auto* cb = hakios_metal_cb_new(q);
    auto task = std::async(std::launch::async, [&] { hakios_metal_cb_commit(cb, nullptr, nullptr); });
    CHECK(task.wait_for(2s) == std::future_status::ready);
    gpu->allow(true);
    task.get();
    hakios_metal_cb_wait(cb);
    hakios_metal_cb_free(cb);
    hakios_metal_queue_free(q);
    hakios_metal_close(d);
}
