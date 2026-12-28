/*
 * eidolon-composer: an android.hardware.graphics.composer3 service for the
 * small Android (eidolon-android-mini) that draws into Wayland windows on the
 * Arch side instead of the panel. The vendor composer takes DRM, which the
 * Arch compositor owns.
 *
 * Every layer is composed by SurfaceFlinger on the GPU (CLIENT); the
 * composed frame (a gralloc buffer, dma-buf) goes with its handle over a
 * unix socket to eidolon-android-window, which shows it in a window. One
 * Android display is one window.
 *
 *   eidolon-composer WIDTHxHEIGHT@DPI            serve one display of this size
 *   eidolon-composer --stride WIDTHxHEIGHT@DPI   ask the image's own gralloc how
 *       long a row of such a buffer is, and leave the answer in the property
 *       eidolon.stride (a step of its own, before the service starts: a gralloc
 *       that aborts then costs the answer and not the display)
 *
 * Socket: /mnt/eidolon/sock/display.
 */
#include <aidl/android/hardware/graphics/composer3/BnComposer.h>
#include <aidl/android/hardware/graphics/composer3/BnComposerClient.h>
#include <aidl/android/hardware/graphics/composer3/IComposerCallback.h>
#include <android/binder_ibinder.h>
#include <android/hardware_buffer.h>
#include <android/log.h>
#include <dlfcn.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/system_properties.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace c3 = aidl::android::hardware::graphics::composer3;
namespace gc = aidl::android::hardware::graphics::common;
using aidl::android::hardware::common::NativeHandle;
using ndk::ScopedAStatus;

#define LOG(...) __android_log_print(ANDROID_LOG_INFO, "eidolon-composer", __VA_ARGS__)
#define ERR(...) __android_log_print(ANDROID_LOG_ERROR, "eidolon-composer", __VA_ARGS__)

#include "property_watch.h"
#include "window_link.h"

static const char* kSock = "/mnt/eidolon/sock/display";
static constexpr int32_t kConfig = 0;

static ScopedAStatus err(int32_t code) { return ScopedAStatus::fromServiceSpecificError(code); }
static ScopedAStatus unsupported() { return err(c3::IComposerClient::EX_UNSUPPORTED); }

static NativeHandle dup_handle(const NativeHandle& h) {
    NativeHandle out;
    for (auto& fd : h.fds) out.fds.emplace_back(fd.dup());
    out.ints = h.ints;
    return out;
}

// Asks gralloc by allocating a buffer like SurfaceFlinger's (same size,
// format and use): public NDK calls only, whatever the vendor's gralloc is.
static int print_stride(int w, int h) {
    void* lib = dlopen("libnativewindow.so", RTLD_NOW);
    auto alloc = lib ? (int (*)(const AHardwareBuffer_Desc*, AHardwareBuffer**))dlsym(lib, "AHardwareBuffer_allocate") : nullptr;
    auto describe = lib ? (void (*)(const AHardwareBuffer*, AHardwareBuffer_Desc*))dlsym(lib, "AHardwareBuffer_describe") : nullptr;
    if (!alloc || !describe) { printf("no AHardwareBuffer calls\n"); return 1; }
    AHardwareBuffer_Desc d{};
    d.width = w;
    d.height = h;
    d.layers = 1;
    d.format = AHARDWAREBUFFER_FORMAT_R8G8B8A8_UNORM;
    d.usage = AHARDWAREBUFFER_USAGE_GPU_FRAMEBUFFER | AHARDWAREBUFFER_USAGE_COMPOSER_OVERLAY;
    AHardwareBuffer* b = nullptr;
    int st = alloc(&d, &b);
    if (st != 0 || !b) { printf("gralloc gave no %dx%d buffer (%d)\n", w, h, st); return 1; }
    AHardwareBuffer_Desc got{};
    describe(b, &got);
    if (got.stride < uint32_t(w)) { printf("gralloc names a stride of %u for width %d\n", got.stride, w); return 1; }
    std::string v = std::to_string(w) + "x" + std::to_string(h) + ":" + std::to_string(got.stride);
    if (__system_property_set("eidolon.stride", v.c_str()) != 0) { printf("cannot set eidolon.stride\n"); return 1; }
    printf("%s\n", v.c_str());
    return 0;
}

static uint32_t known_stride(int w, int h) {
    char v[PROP_VALUE_MAX] = {};
    int pw = 0, ph = 0;
    unsigned st = 0;
    __system_property_get("eidolon.stride", v);
    if (sscanf(v, "%dx%d:%u", &pw, &ph, &st) == 3 && pw == w && ph == h) return st;
    return 0;
}

// --- displays ----------------------------------------------------------------
struct Display {
    int32_t width, height, dpi;
    uint32_t stride;
    std::map<int64_t, c3::Composition> layers;  // requested composition
    std::map<int32_t, NativeHandle> targets;    // client target slots
    int32_t target_slot = -1;
    ndk::ScopedFileDescriptor target_fence;
    bool vsync = false;
};

class Client : public c3::BnComposerClient {
  public:
    Client(int32_t w, int32_t h, int32_t dpi) {
        displays_[0] = Display{w, h, dpi, known_stride(w, h), {}, {}, -1, {}, false};
        vsync_ = std::thread([this] { vsyncLoop(); });
    }
    ~Client() override {
        {
            std::lock_guard<std::mutex> l(mu_);
            stop_ = true;
        }
        wake_.notify_one();
        if (vsync_.joinable()) vsync_.join();
    }

    // A window may have come or gone: the thread that sends the ticks looks at
    // eidolon.displays again.
    void look() {
        {
            std::lock_guard<std::mutex> l(mu_);
            look_ = true;
        }
        wake_.notify_one();
    }

    ScopedAStatus registerCallback(const std::shared_ptr<c3::IComposerCallback>& cb) override {
        {
            std::lock_guard<std::mutex> l(mu_);
            cb_ = cb;
        }
        int32_t v = 1;
        cb->getInterfaceVersion(&v);
        LOG("callback registered (version %d); primary display connected", v);
        // SurfaceFlinger checks for a connected display as soon as
        // registerCallback returns, so send the hotplug before returning.
        if (v >= 3) cb->onHotplugEvent(0, gc::DisplayHotplugEvent::CONNECTED);
        else cb->onHotplug(0, true);
        look();
        return ScopedAStatus::ok();
    }

    ScopedAStatus createLayer(int64_t d, int32_t, int64_t* out) override {
        std::lock_guard<std::mutex> l(mu_);
        auto* dp = find(d);
        if (!dp) return err(EX_BAD_DISPLAY);
        *out = ++next_layer_;
        dp->layers[*out] = c3::Composition::CLIENT;
        return ScopedAStatus::ok();
    }
    ScopedAStatus destroyLayer(int64_t d, int64_t layer) override {
        std::lock_guard<std::mutex> l(mu_);
        auto* dp = find(d);
        if (!dp) return err(EX_BAD_DISPLAY);
        dp->layers.erase(layer);
        return ScopedAStatus::ok();
    }
    ScopedAStatus createVirtualDisplay(int32_t, int32_t, gc::PixelFormat, int32_t, c3::VirtualDisplay*) override {
        return err(EX_NO_RESOURCES);
    }
    ScopedAStatus destroyVirtualDisplay(int64_t) override { return err(EX_BAD_DISPLAY); }
    ScopedAStatus getMaxVirtualDisplayCount(int32_t* out) override { *out = 0; return ScopedAStatus::ok(); }

    ScopedAStatus executeCommands(const std::vector<c3::DisplayCommand>& cmds,
                                  std::vector<c3::CommandResultPayload>* out) override {
        for (size_t i = 0; i < cmds.size(); i++) run(int32_t(i), cmds[i], out);
        return ScopedAStatus::ok();
    }

    ScopedAStatus getActiveConfig(int64_t d, int32_t* out) override { return withDisplay(d, [&](Display&) { *out = kConfig; }); }
    ScopedAStatus getDisplayConfigs(int64_t d, std::vector<int32_t>* out) override { return withDisplay(d, [&](Display&) { *out = {kConfig}; }); }
    ScopedAStatus getDisplayConfigurations(int64_t d, int32_t, std::vector<c3::DisplayConfiguration>* out) override {
        return withDisplay(d, [&](Display& dp) {
            c3::DisplayConfiguration c;
            c.configId = kConfig;
            c.width = dp.width;
            c.height = dp.height;
            c.dpi = c3::DisplayConfiguration::Dpi{float(dp.dpi), float(dp.dpi)};
            c.configGroup = 0;
            c.vsyncPeriod = kVsync;
            *out = {c};
        });
    }
    ScopedAStatus getDisplayAttribute(int64_t d, int32_t, c3::DisplayAttribute a, int32_t* out) override {
        return withDisplay(d, [&](Display& dp) {
            switch (a) {
                case c3::DisplayAttribute::WIDTH: *out = dp.width; break;
                case c3::DisplayAttribute::HEIGHT: *out = dp.height; break;
                case c3::DisplayAttribute::VSYNC_PERIOD: *out = kVsync; break;
                case c3::DisplayAttribute::DPI_X:
                case c3::DisplayAttribute::DPI_Y: *out = dp.dpi * 1000; break;
                default: *out = 0;
            }
        });
    }
    ScopedAStatus setActiveConfig(int64_t d, int32_t) override { return withDisplay(d, [](Display&) {}); }
    ScopedAStatus setActiveConfigWithConstraints(int64_t d, int32_t, const c3::VsyncPeriodChangeConstraints&,
                                                 c3::VsyncPeriodChangeTimeline* out) override {
        return withDisplay(d, [&](Display&) {
            out->newVsyncAppliedTimeNanos = now_ns();
            out->refreshRequired = false;
            out->refreshTimeNanos = 0;
        });
    }
    ScopedAStatus getDisplayVsyncPeriod(int64_t d, int32_t* out) override { return withDisplay(d, [&](Display&) { *out = kVsync; }); }
    ScopedAStatus getDisplayName(int64_t d, std::string* out) override { return withDisplay(d, [&](Display&) { *out = "eidolon window " + std::to_string(d); }); }
    ScopedAStatus getDisplayConnectionType(int64_t d, c3::DisplayConnectionType* out) override {
        return withDisplay(d, [&](Display&) { *out = d == 0 ? c3::DisplayConnectionType::INTERNAL : c3::DisplayConnectionType::EXTERNAL; });
    }
    ScopedAStatus getDisplayPhysicalOrientation(int64_t d, gc::Transform* out) override { return withDisplay(d, [&](Display&) { *out = gc::Transform::NONE; }); }
    ScopedAStatus getDisplayCapabilities(int64_t d, std::vector<c3::DisplayCapability>* out) override { return withDisplay(d, [&](Display&) { out->clear(); }); }
    ScopedAStatus getColorModes(int64_t d, std::vector<c3::ColorMode>* out) override { return withDisplay(d, [&](Display&) { *out = {c3::ColorMode::NATIVE}; }); }
    ScopedAStatus getRenderIntents(int64_t d, c3::ColorMode, std::vector<c3::RenderIntent>* out) override {
        return withDisplay(d, [&](Display&) { *out = {c3::RenderIntent::COLORIMETRIC}; });
    }
    ScopedAStatus setColorMode(int64_t d, c3::ColorMode, c3::RenderIntent) override { return withDisplay(d, [](Display&) {}); }
    ScopedAStatus getDataspaceSaturationMatrix(gc::Dataspace, std::vector<float>* out) override {
        *out = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
        return ScopedAStatus::ok();
    }
    ScopedAStatus getHdrCapabilities(int64_t d, c3::HdrCapabilities* out) override { return withDisplay(d, [&](Display&) { *out = {}; }); }
    ScopedAStatus getPerFrameMetadataKeys(int64_t, std::vector<c3::PerFrameMetadataKey>*) override { return unsupported(); }
    // SurfaceFlinger takes more than one external display only when each can be
    // told apart: an EDID of our own, the display's number in it.
    ScopedAStatus getDisplayIdentificationData(int64_t d, c3::DisplayIdentification* out) override {
        return withDisplay(d, [&](Display&) {
            std::vector<uint8_t> e(128, 0);
            static const uint8_t head[] = {0, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0, 0x15, 0x24};  // "EID"
            std::copy(head, head + sizeof head, e.begin());
            e[10] = e[12] = uint8_t(d + 1);
            e[16] = 1;
            e[17] = 36;  // 2026
            e[18] = 1;
            e[19] = 4;
            std::string name = "eidolon " + std::to_string(d) + "\n";
            name.resize(13, ' ');
            e[57] = 0xfc;
            std::copy(name.begin(), name.end(), e.begin() + 59);
            uint8_t sum = 0;
            for (auto b : e) sum += b;
            e[127] = uint8_t(-sum);
            out->port = int8_t(d);
            out->data = std::move(e);
        });
    }
    ScopedAStatus getDisplayedContentSample(int64_t, int64_t, int64_t, c3::DisplayContentSample*) override { return unsupported(); }
    ScopedAStatus getDisplayedContentSamplingAttributes(int64_t, c3::DisplayContentSamplingAttributes*) override { return unsupported(); }
    ScopedAStatus setDisplayedContentSamplingEnabled(int64_t, bool, c3::FormatColorComponent, int64_t) override { return unsupported(); }
    ScopedAStatus getReadbackBufferAttributes(int64_t, c3::ReadbackBufferAttributes*) override { return unsupported(); }
    ScopedAStatus getReadbackBufferFence(int64_t, ndk::ScopedFileDescriptor*) override { return unsupported(); }
    ScopedAStatus setReadbackBuffer(int64_t, const NativeHandle&, const ndk::ScopedFileDescriptor&) override { return unsupported(); }
    ScopedAStatus getSupportedContentTypes(int64_t d, std::vector<c3::ContentType>* out) override { return withDisplay(d, [&](Display&) { out->clear(); }); }
    ScopedAStatus setContentType(int64_t, c3::ContentType) override { return unsupported(); }
    ScopedAStatus getDisplayDecorationSupport(int64_t, std::optional<gc::DisplayDecorationSupport>* out) override { out->reset(); return ScopedAStatus::ok(); }
    ScopedAStatus setBootDisplayConfig(int64_t, int32_t) override { return unsupported(); }
    ScopedAStatus clearBootDisplayConfig(int64_t) override { return unsupported(); }
    ScopedAStatus getPreferredBootDisplayConfig(int64_t, int32_t*) override { return unsupported(); }
    ScopedAStatus setAutoLowLatencyMode(int64_t, bool) override { return unsupported(); }
    ScopedAStatus setClientTargetSlotCount(int64_t d, int32_t) override { return withDisplay(d, [](Display&) {}); }
    ScopedAStatus setPowerMode(int64_t d, c3::PowerMode m) override {
        return withDisplay(d, [&](Display&) { LOG("display %lld power %d", (long long)d, int(m)); });
    }
    ScopedAStatus setVsyncEnabled(int64_t d, bool on) override { return withDisplay(d, [&](Display& dp) { dp.vsync = on; if (on) wake_.notify_one(); }); }
    ScopedAStatus setIdleTimerEnabled(int64_t, int32_t) override { return unsupported(); }
    ScopedAStatus getOverlaySupport(c3::OverlayProperties* out) override { *out = {}; return ScopedAStatus::ok(); }
    ScopedAStatus getHdrConversionCapabilities(std::vector<gc::HdrConversionCapability>* out) override { out->clear(); return ScopedAStatus::ok(); }
    ScopedAStatus setHdrConversionStrategy(const gc::HdrConversionStrategy&, gc::Hdr*) override { return unsupported(); }
    ScopedAStatus setRefreshRateChangedCallbackDebugEnabled(int64_t, bool) override { return unsupported(); }
    ScopedAStatus notifyExpectedPresent(int64_t, const c3::ClockMonotonicTimestamp&, int32_t) override { return ScopedAStatus::ok(); }
    ScopedAStatus getMaxLayerPictureProfiles(int64_t, int32_t* out) override { *out = 0; return ScopedAStatus::ok(); }
    ScopedAStatus startHdcpNegotiation(int64_t, const aidl::android::hardware::drm::HdcpLevels&) override { return unsupported(); }
    ScopedAStatus getLuts(int64_t, const std::vector<c3::Buffer>&, std::vector<c3::Luts>*) override { return unsupported(); }

  private:
    static constexpr int32_t kVsync = 8333333;  // 120 Hz, the panel's fastest

    Display* find(int64_t d) {
        auto it = displays_.find(d);
        return it == displays_.end() ? nullptr : &it->second;
    }
    template <class F> ScopedAStatus withDisplay(int64_t d, F f) {
        std::lock_guard<std::mutex> l(mu_);
        auto* dp = find(d);
        if (!dp) return err(EX_BAD_DISPLAY);
        f(*dp);
        return ScopedAStatus::ok();
    }

    void run(int32_t index, const c3::DisplayCommand& c, std::vector<c3::CommandResultPayload>* out) {
        std::unique_lock<std::mutex> l(mu_);
        auto* dp = find(c.display);
        if (!dp) {
            out->push_back(c3::CommandResultPayload::make<c3::CommandResultPayload::error>(
                c3::CommandError{index, EX_BAD_DISPLAY}));
            return;
        }
        for (auto& lc : c.layers)
            if (lc.composition) dp->layers[lc.layer] = lc.composition->composition;
        if (c.clientTarget) {
            auto& b = c.clientTarget->buffer;
            if (b.handle) dp->targets[b.slot] = dup_handle(*b.handle);
            dp->target_slot = b.slot;
            dp->target_fence = b.fence.get() >= 0 ? b.fence.dup() : ndk::ScopedFileDescriptor();
        }
        if (c.validateDisplay || c.presentOrValidateDisplay) {
            // Everything is composed by SurfaceFlinger (CLIENT).
            c3::ChangedCompositionTypes ch;
            ch.display = c.display;
            for (auto& [id, comp] : dp->layers)
                if (comp != c3::Composition::CLIENT) {
                    ch.layers.push_back(c3::ChangedCompositionLayer{id, c3::Composition::CLIENT});
                    comp = c3::Composition::CLIENT;
                }
            if (c.presentOrValidateDisplay)
                out->push_back(c3::CommandResultPayload::make<c3::CommandResultPayload::presentOrValidateResult>(
                    c3::PresentOrValidate{c.display, c3::PresentOrValidate::Result::Validated}));
            if (!ch.layers.empty())
                out->push_back(c3::CommandResultPayload::make<c3::CommandResultPayload::changedCompositionTypes>(std::move(ch)));
        }
        if (c.presentDisplay) {
            auto it = dp->targets.find(dp->target_slot);
            if (it == dp->targets.end()) return;
            NativeHandle h = dup_handle(it->second);
            ndk::ScopedFileDescriptor fence = std::move(dp->target_fence);
            uint32_t w = dp->width, hgt = dp->height, stride = dp->stride, id = uint32_t(c.display);
            l.unlock();
            if (!id) return;  // the first display has no window: every app has its own
            if (fence.get() >= 0) {  // the GPU's work on the frame
                pollfd p{fence.get(), POLLIN, 0};
                poll(&p, 1, 1000);
            }
            Frame f{w, hgt, stride, {}, h.ints};
            for (auto& fd : h.fds) f.fds.push_back(fd.release());
            window_.send(id, std::move(f));
        }
    }

    void vsyncLoop() {
        int64_t next = now_ns();
        while (!stop_) {
            // Nobody asks for ticks (a still or dark screen): sleep until somebody
            // does, or until a window comes or goes.
            {
                std::unique_lock<std::mutex> l(mu_);
                auto ticking = [this] {
                    for (auto& [id, dp] : displays_)
                        if (dp.vsync) return true;
                    return false;
                };
                wake_.wait(l, [&] { return stop_ || look_ || ticking(); });
                if (stop_) return;
                if (look_ && cb_) {
                    look_ = false;
                    auto cb = cb_;
                    l.unlock();
                    plug(cb);
                    continue;
                }
                look_ = false;  // no callback yet: registerCallback asks again
                if (!ticking()) continue;
            }
            int64_t at, panel;
            window_.panel(&at, &panel);
            next = next_vsync(next, kVsync, at, panel, now_ns());
            timespec ts{time_t(next / 1000000000), long(next % 1000000000)};
            clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, nullptr);
            std::shared_ptr<c3::IComposerCallback> cb;
            std::vector<int64_t> on;
            {
                std::lock_guard<std::mutex> l(mu_);
                cb = cb_;
                for (auto& [id, dp] : displays_)
                    if (dp.vsync) on.push_back(id);
            }
            if (cb)
                for (auto id : on) cb->onVsync(id, next, kVsync);
        }
    }

    // The property eidolon.displays is a bit mask of the displays beyond the
    // first that are plugged in, one for each app window (bit 1: display 1).
    void plug(const std::shared_ptr<c3::IComposerCallback>& cb) {
        char v[PROP_VALUE_MAX] = {};
        __system_property_get("eidolon.displays", v);
        unsigned want = unsigned(atoi(v));
        for (int64_t d = 1; d < kDisplays; d++) {
            bool on = want >> d & 1;
            {
                std::lock_guard<std::mutex> l(mu_);
                if (on == (find(d) != nullptr)) continue;
                if (on) {
                    const Display& p = displays_[0];
                    displays_[d] = Display{p.width, p.height, p.dpi, p.stride, {}, {}, -1, {}, false};
                } else {
                    displays_.erase(d);
                }
            }
            LOG("display %lld %s", (long long)d, on ? "plugged" : "unplugged");
            cb->onHotplugEvent(d, on ? gc::DisplayHotplugEvent::CONNECTED : gc::DisplayHotplugEvent::DISCONNECTED);
            if (!on) window_.forget(uint32_t(d));
        }
    }

    static constexpr int kDisplays = 8;  // eidolon-android-window has as many windows
    std::mutex mu_;
    std::condition_variable wake_;
    std::map<int64_t, Display> displays_;
    std::shared_ptr<c3::IComposerCallback> cb_;
    std::thread vsync_;
    bool look_ = false;  // look() was called
    std::atomic<bool> stop_{false};
    int64_t next_layer_ = 0;
    Window window_{kSock};
};

class Composer : public c3::BnComposer {
  public:
    Composer(int32_t w, int32_t h, int32_t dpi) : w_(w), h_(h), dpi_(dpi) {
        // It lives as long as the process does.
        std::thread([this] {
            watch_property("eidolon.displays", [this] {
                mu_.lock();
                auto c = client_.lock();
                mu_.unlock();
                if (c) c->look();
            });
        }).detach();
    }
    ScopedAStatus createClient(std::shared_ptr<c3::IComposerClient>* out) override {
        std::lock_guard<std::mutex> l(mu_);
        auto c = client_.lock();
        if (c) return err(c3::IComposer::EX_NO_RESOURCES);  // one client: SurfaceFlinger
        auto made = ndk::SharedRefBase::make<Client>(w_, h_, dpi_);
        client_ = made;
        *out = made;
        LOG("client created, primary display %dx%d @%d dpi, stride %u", w_, h_, dpi_, known_stride(w_, h_));
        return ScopedAStatus::ok();
    }
    ScopedAStatus getCapabilities(std::vector<c3::Capability>* out) override {
        out->clear();
        return ScopedAStatus::ok();
    }

  private:
    int32_t w_, h_, dpi_;
    std::mutex mu_;
    std::weak_ptr<Client> client_;
};

int main(int argc, char** argv) {
    int w = 0, h = 0, dpi = 0;
    bool ask = argc == 3 && !strcmp(argv[1], "--stride");
    if (argc < 2 || sscanf(argv[argc - 1], "%dx%d@%d", &w, &h, &dpi) != 3 || w < 1 || h < 1 || dpi < 1) {
        fprintf(stderr, "usage: eidolon-composer [--stride] WIDTHxHEIGHT@DPI\n");
        return 2;
    }
    if (ask) return print_stride(w, h);
    void* ndk = dlopen("libbinder_ndk.so", RTLD_NOW);
    auto add = (binder_status_t (*)(AIBinder*, const char*))dlsym(ndk, "AServiceManager_addService");
    auto max_threads = (bool (*)(uint32_t))dlsym(ndk, "ABinderProcess_setThreadPoolMaxThreadCount");
    auto start_pool = (void (*)())dlsym(ndk, "ABinderProcess_startThreadPool");
    auto join_pool = (void (*)())dlsym(ndk, "ABinderProcess_joinThreadPool");
    if (!add || !join_pool) {
        ERR("libbinder_ndk lacks the service manager calls");
        return 1;
    }
    if (max_threads) max_threads(4);
    if (start_pool) start_pool();
    auto composer = ndk::SharedRefBase::make<Composer>(w, h, dpi);
    std::string name = std::string(c3::IComposer::descriptor) + "/default";
    binder_status_t st = add(composer->asBinder().get(), name.c_str());
    if (st != STATUS_OK) {
        ERR("cannot register %s: %d", name.c_str(), st);
        return 1;
    }
    LOG("registered %s", name.c_str());
    join_pool();
    return 0;
}
