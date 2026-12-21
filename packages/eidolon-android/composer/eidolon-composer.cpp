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
 *   eidolon-composer [WIDTHxHEIGHT[@DPI]]   (default 1080x2400@420)
 *
 * NOT TESTED ON A PHONE YET (2026-12-20). Socket: /mnt/eidolon/sock/display.
 */
#include <aidl/android/hardware/graphics/composer3/BnComposer.h>
#include <aidl/android/hardware/graphics/composer3/BnComposerClient.h>
#include <aidl/android/hardware/graphics/composer3/IComposerCallback.h>
#include <android/binder_ibinder.h>
#include <android/log.h>
#include <dlfcn.h>
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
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

static const char* kSock = "/mnt/eidolon/sock/display";
static constexpr int32_t kConfig = 0;

static ScopedAStatus err(int32_t code) { return ScopedAStatus::fromServiceSpecificError(code); }
static ScopedAStatus unsupported() { return err(c3::IComposerClient::EX_UNSUPPORTED); }

static int64_t now_ns() {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return int64_t(ts.tv_sec) * 1000000000 + ts.tv_nsec;
}

static NativeHandle dup_handle(const NativeHandle& h) {
    NativeHandle out;
    for (auto& fd : h.fds) out.fds.emplace_back(fd.dup());
    out.ints = h.ints;
    return out;
}

// --- the window side (eidolon-android-window), over a unix socket -----------
struct WireFrame {        // followed by `nints` int32, fds by SCM_RIGHTS
    uint32_t magic;       // 'O','P','1','3'
    uint32_t type;        // 1 = frame
    uint32_t display;
    uint32_t width, height;
    int32_t format;       // PixelFormat of the client target
    uint32_t nfds, nints;
};

class Window {
  public:
    // Sends one composed frame and waits (briefly) until the window has
    // copied it, so SurfaceFlinger does not draw into it meanwhile.
    void send(uint32_t display, uint32_t w, uint32_t h, const NativeHandle& buf) {
        std::lock_guard<std::mutex> l(mu_);
        if (fd_ < 0 && !connect_()) return;
        WireFrame f{0x3331504f, 1, display, w, h, 1 /* RGBA_8888 */,
                    uint32_t(buf.fds.size()), uint32_t(buf.ints.size())};
        std::vector<char> body(sizeof f + buf.ints.size() * 4);
        memcpy(body.data(), &f, sizeof f);
        memcpy(body.data() + sizeof f, buf.ints.data(), buf.ints.size() * 4);
        iovec iov{body.data(), body.size()};
        char cbuf[CMSG_SPACE(sizeof(int) * 8)] = {};
        msghdr m{};
        m.msg_iov = &iov;
        m.msg_iovlen = 1;
        size_t n = std::min<size_t>(buf.fds.size(), 8);
        if (n) {
            m.msg_control = cbuf;
            m.msg_controllen = CMSG_SPACE(sizeof(int) * n);
            cmsghdr* c = CMSG_FIRSTHDR(&m);
            c->cmsg_level = SOL_SOCKET;
            c->cmsg_type = SCM_RIGHTS;
            c->cmsg_len = CMSG_LEN(sizeof(int) * n);
            for (size_t i = 0; i < n; i++) ((int*)CMSG_DATA(c))[i] = buf.fds[i].get();
        }
        if (sendmsg(fd_, &m, MSG_NOSIGNAL) < 0) { drop_(); return; }
        pollfd p{fd_, POLLIN, 0};
        char ack;
        if (poll(&p, 1, 200) == 1 && read(fd_, &ack, 1) != 1) drop_();
    }

  private:
    bool connect_() {
        int s = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
        sockaddr_un a{};
        a.sun_family = AF_UNIX;
        strncpy(a.sun_path, kSock, sizeof a.sun_path - 1);
        if (connect(s, (sockaddr*)&a, sizeof a) < 0) {
            close(s);
            if (!warned_) ERR("no window side at %s yet (%s)", kSock, strerror(errno));
            warned_ = true;
            return false;
        }
        LOG("window side connected");
        warned_ = false;
        fd_ = s;
        return true;
    }
    void drop_() { close(fd_); fd_ = -1; }
    std::mutex mu_;
    int fd_ = -1;
    bool warned_ = false;
};

// --- displays ----------------------------------------------------------------
struct Display {
    int32_t width, height, dpi;
    std::map<int64_t, c3::Composition> layers;  // requested composition
    std::map<int32_t, NativeHandle> targets;    // client target slots
    int32_t target_slot = -1;
    ndk::ScopedFileDescriptor target_fence;
    bool vsync = false;
};

class Client : public c3::BnComposerClient {
  public:
    Client(int32_t w, int32_t h, int32_t dpi) {
        displays_[0] = Display{w, h, dpi, {}, {}, -1, {}, false};
        vsync_ = std::thread([this] { vsyncLoop(); });
    }
    ~Client() override {
        stop_ = true;
        if (vsync_.joinable()) vsync_.join();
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
    ScopedAStatus getDisplayIdentificationData(int64_t, c3::DisplayIdentification*) override { return unsupported(); }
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
    ScopedAStatus setVsyncEnabled(int64_t d, bool on) override { return withDisplay(d, [&](Display& dp) { dp.vsync = on; }); }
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
    static constexpr int32_t kVsync = 16666666;  // 60 Hz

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
            uint32_t w = dp->width, hgt = dp->height, id = uint32_t(c.display);
            l.unlock();
            if (fence.get() >= 0) {  // the GPU's work on the frame
                pollfd p{fence.get(), POLLIN, 0};
                poll(&p, 1, 1000);
            }
            window_.send(id, w, hgt, h);
        }
    }

    void vsyncLoop() {
        int64_t next = now_ns();
        while (!stop_) {
            next += kVsync;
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

    std::mutex mu_;
    std::map<int64_t, Display> displays_;
    std::shared_ptr<c3::IComposerCallback> cb_;
    std::thread vsync_;
    std::atomic<bool> stop_{false};
    int64_t next_layer_ = 0;
    Window window_;
};

class Composer : public c3::BnComposer {
  public:
    Composer(int32_t w, int32_t h, int32_t dpi) : w_(w), h_(h), dpi_(dpi) {}
    ScopedAStatus createClient(std::shared_ptr<c3::IComposerClient>* out) override {
        std::lock_guard<std::mutex> l(mu_);
        auto c = client_.lock();
        if (c) return err(c3::IComposer::EX_NO_RESOURCES);  // one client: SurfaceFlinger
        auto made = ndk::SharedRefBase::make<Client>(w_, h_, dpi_);
        client_ = made;
        *out = made;
        LOG("client created, primary display %dx%d @%d dpi", w_, h_, dpi_);
        return ScopedAStatus::ok();
    }
    ScopedAStatus getCapabilities(std::vector<c3::Capability>* out) override {
        out->clear();
        return ScopedAStatus::ok();
    }

  private:
    int32_t w_, h_, dpi_;
    std::mutex mu_;
    std::weak_ptr<c3::IComposerClient> client_;
};

int main(int argc, char** argv) {
    int w = 1080, h = 2400, dpi = 420;
    if (argc > 1) sscanf(argv[1], "%dx%d@%d", &w, &h, &dpi);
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
