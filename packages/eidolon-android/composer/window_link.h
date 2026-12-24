/*
 * The composer's end of the socket to eidolon-android-window: composed frames
 * out, one answer per frame back. No Android headers here, so that
 * tests/test_android_window.py builds and runs it on any Linux.
 * LOG and ERR are the including file's.
 */
#pragma once
#include <errno.h>
#include <poll.h>
#include <stdint.h>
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
#include <utility>
#include <vector>

static inline int64_t now_ns() {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return int64_t(ts.tv_sec) * 1000000000 + ts.tv_nsec;
}

// eidolon-android-window.c has the same struct: change both, and WIRE_VERSION.
struct WireFrame {        // followed by `nints` int32, fds by SCM_RIGHTS
    uint32_t magic;       // 'E','I','D','W'
    uint32_t version;     // WIRE_VERSION
    uint32_t seq;         // the window answers with it once it has the frame
    uint32_t display;
    uint32_t width, height;
    uint32_t stride;      // pixels per row, as gralloc says; 0 = not known
    int32_t format;       // PixelFormat of the client target
    uint32_t nfds, nints;
};
static constexpr uint32_t kMagic = 0x57444945, kWireVersion = 2;

// The window's answer. An older window sends only `seq`; an older composer
// reads only `seq` of the longer datagram: no new WIRE_VERSION.
struct WireAck {
    uint32_t seq;
    uint32_t refresh_ns;  // the panel's frame time, 0 = not known
    uint64_t present_ns;  // when the panel last started a frame, CLOCK_MONOTONIC
};

// The vsync after `prev`: `nominal` later, moved onto the panel's own vsync
// (`at` + k * `panel`) when one is that close.
static inline int64_t next_vsync(int64_t prev, int64_t nominal, int64_t at, int64_t panel, int64_t now) {
    int64_t t = prev + nominal;
    if (t < now) t = now;  // fell behind: no burst of late ticks
    if (panel <= 0) return t;
    int64_t off = (t - at) % panel;
    if (off < 0) off += panel;
    int64_t grid = t - off + (off > panel / 2 ? panel : 0);
    int64_t far = grid > t ? grid - t : t - grid;
    return far < nominal / 2 && grid > prev ? grid : t;
}

struct Frame {  // owns its fds: the gralloc buffer's
    uint32_t w = 0, h = 0, stride = 0;
    std::vector<int> fds;
    std::vector<int32_t> ints;
    Frame() = default;
    Frame(uint32_t w, uint32_t h, uint32_t stride, std::vector<int> fds, std::vector<int32_t> ints)
        : w(w), h(h), stride(stride), fds(std::move(fds)), ints(std::move(ints)) {}
    Frame(Frame&& o) noexcept { *this = std::move(o); }
    Frame& operator=(Frame&& o) noexcept {
        std::swap(w, o.w);
        std::swap(h, o.h);
        std::swap(stride, o.stride);
        std::swap(fds, o.fds);
        std::swap(ints, o.ints);
        return *this;
    }
    ~Frame() { for (int fd : fds) close(fd); }
};

class Window {  // lives as long as the process
  public:
    explicit Window(std::string sock) : sock_(std::move(sock)) {
        std::thread([this] { connectLoop(); }).detach();
    }

    // The panel's timing as the window last reported it.
    void panel(int64_t* at, int64_t* period) const {
        *period = panel_ns_;
        *at = present_ns_;
    }

    // Sends one composed frame and waits (briefly) until the window has
    // copied it, so SurfaceFlinger does not draw into it meanwhile.
    void send(uint32_t display, Frame f) {
        std::lock_guard<std::mutex> l(mu_);
        last_[display] = std::move(f);
        if (fd_ >= 0) send_(display, last_[display]);
    }

    // A display is gone: a frame of no size tells the window to close its window.
    void forget(uint32_t display) {
        std::lock_guard<std::mutex> l(mu_);
        last_.erase(display);
        if (fd_ >= 0) send_(display, Frame{});
    }

  private:
    // SurfaceFlinger sends a frame only when something changes, so a window
    // that opens later must get the last one, or it stays empty.
    void connectLoop() {
        for (;;) {
            {
                std::lock_guard<std::mutex> l(mu_);
                if (fd_ < 0 && connect_())
                    for (auto& [d, f] : last_) {
                        if (fd_ < 0) break;
                        send_(d, f);
                    }
            }
            usleep(100000);
        }
    }
    void send_(uint32_t display, const Frame& buf) {
        WireFrame f{kMagic, kWireVersion, ++seq_, display, buf.w, buf.h, buf.stride, 1 /* RGBA_8888 */,
                    uint32_t(buf.fds.size()), uint32_t(buf.ints.size())};
        std::vector<char> body(sizeof f + buf.ints.size() * 4);
        memcpy(body.data(), &f, sizeof f);
        memcpy(body.data() + sizeof f, buf.ints.data(), buf.ints.size() * 4);
        iovec iov{body.data(), body.size()};
        alignas(cmsghdr) char cbuf[CMSG_SPACE(sizeof(int) * 8)] = {};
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
            for (size_t i = 0; i < n; i++) ((int*)CMSG_DATA(c))[i] = buf.fds[i];
        }
        if (sendmsg(fd_, &m, MSG_NOSIGNAL) < 0) { drop_(); return; }
        // Answers to earlier frames that came too late are read and passed over.
        int64_t end = now_ns() + 200000000;
        for (;;) {
            int left = int((end - now_ns()) / 1000000);
            pollfd p{fd_, POLLIN, 0};
            if (left <= 0 || poll(&p, 1, left) != 1) {
                ERR("the window took no frame %u in 200 ms", seq_);
                return;
            }
            WireAck ack{};
            ssize_t got = read(fd_, &ack, sizeof ack);
            if (got < ssize_t(sizeof ack.seq)) { drop_(); return; }
            if (got == sizeof ack && ack.refresh_ns) {
                present_ns_ = int64_t(ack.present_ns);
                panel_ns_ = ack.refresh_ns;
            }
            if (ack.seq == seq_) return;
        }
    }
    bool connect_() {
        int s = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
        sockaddr_un a{};
        a.sun_family = AF_UNIX;
        strncpy(a.sun_path, sock_.c_str(), sizeof a.sun_path - 1);
        if (connect(s, (sockaddr*)&a, sizeof a) < 0) {
            close(s);
            if (!warned_) LOG("no window side at %s yet (%s)", sock_.c_str(), strerror(errno));
            warned_ = true;
            return false;
        }
        LOG("window side connected");
        warned_ = false;
        fd_ = s;
        return true;
    }
    void drop_() {
        LOG("window side gone");
        close(fd_);
        fd_ = -1;
    }
    const std::string sock_;
    std::mutex mu_;
    std::map<uint32_t, Frame> last_;
    int fd_ = -1;
    uint32_t seq_ = 0;
    std::atomic<int64_t> present_ns_{0}, panel_ns_{0};
    bool warned_ = false;
};
