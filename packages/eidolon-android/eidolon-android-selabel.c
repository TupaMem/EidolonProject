// Preloaded into Android's zygote (bionic, no libc needed here). The kernel's
// bpffs holds no security.selinux attribute, and system_server aborts unless
// its BPF pins carry Android's labels: answer with the one genfs_contexts
// would give. Every other call goes to the kernel as it is.
#ifdef __aarch64__

long lgetxattr(const char *path, const char *name, void *value, unsigned long size);
long getxattr(const char *path, const char *name, void *value, unsigned long size);
extern int *__errno(void) __attribute__((weak));

static const char *after(const char *s, const char *prefix) {
    while (*prefix)
        if (*s++ != *prefix++) return 0;
    return s;
}

static long give(const char *label, long len, void *value, unsigned long size) {
    if (!size) return len;
    if (size < (unsigned long)len) return -34;  // ERANGE
    for (long i = 0; i < len; i++) ((volatile char *)value)[i] = label[i];
    return len;
}

static long xattr_call(long nr, const char *path, const char *name, void *value, unsigned long size) {
    register long x8 __asm__("x8") = nr;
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
        return give(label, len + 1, value, size);  // the kernel counts the NUL
    }
    return x0;
}

static long libc_result(long x0) {
    if (x0 < 0 && x0 > -4096) {
        if (__errno) *__errno() = -x0;
        return -1;
    }
    return x0;
}

long lgetxattr(const char *path, const char *name, void *value, unsigned long size) {
    return libc_result(xattr_call(9, path, name, value, size));  // __NR_lgetxattr
}

// A child zygote (WebView) reads the labels of /data folders and aborts on a
// tmpfs that has none.
long getxattr(const char *path, const char *name, void *value, unsigned long size) {
    long r = xattr_call(8, path, name, value, size);  // __NR_getxattr
    const char *n = after(name, "security.selinux");
    if (r == -61 /* ENODATA */ && after(path, "/data/") && n && !*n) {
        static const char label[] = "u:object_r:system_data_file:s0";
        r = give(label, sizeof(label), value, size);
    }
    return libc_result(r);
}
#endif
