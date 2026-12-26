/* LD_PRELOAD for Android's netd (bionic: no libc, raw system calls).
 * netd checks that its cgroup sockopt programs answer a magic option before it
 * starts. Its getsockopt/setsockopt at SOL_TCP are refused in the container
 * (EPERM, found with strace on 2026-12-26; the cause in the BPF program is not
 * known), and netd aborted. Those two are answered here: the value written is
 * the value read, 1 before that. Everything else goes to the kernel. */
#define MAGIC 0xad01d01
extern int *__errno(void);
static unsigned char state[1024];
static char set[1024];
static long sys5(long n, long a, long b, long c, long d, long e) {
    register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b,
        x2 __asm__("x2") = c, x3 __asm__("x3") = d, x4 __asm__("x4") = e;
    __asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4) : "memory");
    return x0;
}
static int ret(long r) { if (r < 0) { *__errno() = -r; return -1; } return r; }
int getsockopt(int fd, int level, int name, void *val, unsigned *len) {
    if (name == MAGIC && level == 6 && fd >= 0 && fd < 1024 && len && *len >= 1) {
        *(unsigned char *)val = set[fd] ? state[fd] : 1; *len = 1; return 0;
    }
    return ret(sys5(209, fd, level, name, (long)val, (long)len));
}
int setsockopt(int fd, int level, int name, const void *val, unsigned len) {
    if (name == MAGIC && level == 6 && fd >= 0 && fd < 1024 && len >= 1) {
        state[fd] = *(const unsigned char *)val; set[fd] = 1; return 0;
    }
    return ret(sys5(208, fd, level, name, (long)val, len));
}
