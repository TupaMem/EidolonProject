// Preloaded into Android's zygote (bionic, no libc needed here). The kernel's
// bpffs holds no security.selinux attribute, and system_server aborts unless
// its BPF pins carry Android's labels: answer with the one genfs_contexts
// would give. Every other call goes to the kernel as it is.
#ifdef __aarch64__

long lgetxattr(const char *path, const char *name, void *value, unsigned long size);
extern int *__errno(void) __attribute__((weak));

static const char *after(const char *s, const char *prefix) {
    while (*prefix)
        if (*s++ != *prefix++) return 0;
    return s;
}

long lgetxattr(const char *path, const char *name, void *value, unsigned long size) {
    register long x8 __asm__("x8") = 9;  // __NR_lgetxattr
    register long x0 __asm__("x0") = (long)path;
    register long x1 __asm__("x1") = (long)name;
    register long x2 __asm__("x2") = (long)value;
    register long x3 __asm__("x3") = (long)size;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory");

    const char *rest = after(path, "/sys/fs/bpf");
    const char *n = after(name, "security.selinux");
    if (x0 == -95 /* EOPNOTSUPP */ && rest && (!*rest || *rest == '/') && n && !*n) {
        char label[96] = "u:object_r:fs_bpf";
        unsigned long len = 17;
        // A first component with something below it, or a known directory.
        if (*rest == '/') {
            const char *c = rest + 1, *end = c;
            while (*end && *end != '/') end++;
            const char *shared = after(c, "net_shared"), *priv = after(c, "net_private");
            const char *netd = after(c, "netd_shared"), *ro = after(c, "netd_readonly");
            const char *teth = after(c, "tethering"), *vendor = after(c, "vendor");
            if (shared == end || priv == end || netd == end || ro == end || teth == end || vendor == end) {
                label[len++] = '_';
                while (c < end) label[len++] = *c++;
            }
        }
        for (const char *t = ":s0"; (label[len] = *t); t++) len++;
        len++;  // the kernel counts the NUL
        if (!size) return len;
        if (size >= len) {
            for (unsigned long i = 0; i < len; i++) ((volatile char *)value)[i] = label[i];
            return len;
        }
        x0 = -34;  // ERANGE
    }
    if (x0 < 0 && x0 > -4096) {
        if (__errno) *__errno() = -x0;
        return -1;
    }
    return x0;
}
#endif
