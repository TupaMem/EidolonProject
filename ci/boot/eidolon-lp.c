/*
 * eidolon-lp: read the logical-partition table in Android's super partition.
 *
 *   eidolon-lp list  SUPER SLOT          name, size in bytes and extents of every partition
 *   eidolon-lp table SUPER SLOT NAME     device-mapper table (dm-linear) for NAME
 *   eidolon-lp range SUPER SLOT NAME     "OFFSET SIZE" in bytes, only if NAME is one extent
 *
 * SLOT is the metadata slot: 0 for the _a slot, 1 for _b. NAME is the full
 * partition name (eidolon_seed_a). Read-only: the file is opened O_RDONLY.
 *
 * Written from the format description in AOSP's liblp (metadata_format.h,
 * Apache-2.0); no code is copied. Header and table checksums are not
 * verified; magics, versions and every offset and count are bounds-checked.
 * Only extents on block device 0 (super itself) are accepted.
 */
#define _FILE_OFFSET_BITS 64
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define RESERVED_BYTES 4096u
#define GEOMETRY_SIZE 4096u
#define GEOMETRY_MAGIC 0x616c4467u
#define HEADER_MAGIC 0x414c5030u
#define SECTOR 512u
#define TARGET_LINEAR 0u

static uint32_t le32(const unsigned char *p) {
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}
static uint64_t le64(const unsigned char *p) { return le32(p) | (uint64_t)le32(p + 4) << 32; }

static void die(const char *msg) {
    fprintf(stderr, "eidolon-lp: %s\n", msg);
    exit(2);
}

static void read_at(int fd, void *buf, size_t len, uint64_t off) {
    size_t done = 0;
    while (done < len) {
        ssize_t n = pread(fd, (char *)buf + done, len - done, (off_t)(off + done));
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) die("cannot read the super metadata");
        done += (size_t)n;
    }
}

struct table { uint32_t off, num, size; };

static struct table get_table(const unsigned char *h, size_t at, uint32_t tables_size, uint32_t min_entry) {
    struct table t = { le32(h + at), le32(h + at + 4), le32(h + at + 8) };
    if (t.num && t.size < min_entry) die("table entry too small");
    if ((uint64_t)t.off + (uint64_t)t.num * t.size > tables_size) die("table out of bounds");
    return t;
}

int main(int argc, char **argv) {
    if (argc < 4) die("usage: eidolon-lp list|table|range SUPER SLOT [NAME]");
    const char *cmd = argv[1];
    int want_name = strcmp(cmd, "list") != 0;
    if (want_name && argc != 5) die("table and range need a partition name");
    if (!want_name && argc != 4) die("list takes no name");
    if (strcmp(cmd, "list") && strcmp(cmd, "table") && strcmp(cmd, "range")) die("unknown command");
    char *end;
    unsigned long slot = strtoul(argv[3], &end, 10);
    if (*end || slot > 15) die("bad slot number");

    int fd = open(argv[2], O_RDONLY | O_CLOEXEC);
    if (fd < 0) die("cannot open super");

    unsigned char geo[GEOMETRY_SIZE];
    read_at(fd, geo, sizeof geo, RESERVED_BYTES);
    if (le32(geo) != GEOMETRY_MAGIC) die("no liblp geometry (not a super partition?)");
    uint32_t max_size = le32(geo + 40), slots = le32(geo + 44);
    if (max_size < 128 || max_size > (64u << 20) || max_size % SECTOR) die("bad metadata size");
    if (slot >= slots) die("metadata slot out of range");

    unsigned char *meta = malloc(max_size);
    if (!meta) die("out of memory");
    uint64_t meta_off = RESERVED_BYTES + 2ull * GEOMETRY_SIZE + (uint64_t)slot * max_size;
    read_at(fd, meta, max_size, meta_off);
    if (le32(meta) != HEADER_MAGIC) die("no metadata header in this slot");
    uint32_t major = le32(meta + 4) & 0xffff, header_size = le32(meta + 8);
    if (major != 10) die("unsupported metadata major version");
    if (header_size < 128 || header_size > max_size) die("bad header size");
    uint32_t tables_size = le32(meta + 44);
    if ((uint64_t)header_size + tables_size > max_size) die("tables out of bounds");
    const unsigned char *tab = meta + header_size;
    /* Descriptors follow header checksum (12..43), tables_size (44), tables checksum (48..79). */
    struct table parts = get_table(meta, 80, tables_size, 52);
    struct table exts = get_table(meta, 92, tables_size, 24);

    const char *name = want_name ? argv[4] : NULL;
    int found = 0;
    for (uint32_t i = 0; i < parts.num; i++) {
        const unsigned char *p = tab + parts.off + (size_t)i * parts.size;
        char pname[37];
        memcpy(pname, p, 36);
        pname[36] = 0;
        uint32_t first = le32(p + 40), count = le32(p + 44);
        if ((uint64_t)first + count > exts.num) die("extent index out of bounds");
        if (name && strcmp(name, pname)) continue;
        found = 1;
        uint64_t sectors = 0, logical = 0;
        for (uint32_t e = 0; e < count; e++) {
            const unsigned char *x = tab + exts.off + (size_t)(first + e) * exts.size;
            uint64_t n = le64(x), target = le64(x + 12);
            uint32_t type = le32(x + 8), source = le32(x + 20);
            if (type == TARGET_LINEAR && source != 0) die("extent on another block device");
            if (!strcmp(cmd, "table")) {
                if (type == TARGET_LINEAR)
                    printf("%" PRIu64 " %" PRIu64 " linear %s %" PRIu64 "\n", logical, n, argv[2], target);
                else
                    printf("%" PRIu64 " %" PRIu64 " zero\n", logical, n);
            }
            logical += n;
            sectors += n;
        }
        if (!strcmp(cmd, "list")) {
            printf("%s %" PRIu64 " %" PRIu32 "\n", pname, sectors * SECTOR, count);
        } else if (!strcmp(cmd, "range")) {
            if (count != 1) die("partition is not a single extent");
            const unsigned char *x = tab + exts.off + (size_t)first * exts.size;
            if (le32(x + 8) != TARGET_LINEAR) die("partition is not linear");
            printf("%" PRIu64 " %" PRIu64 "\n", le64(x + 12) * SECTOR, sectors * SECTOR);
        }
        if (name) break;
    }
    if (name && !found) die("no such partition");
    return 0;
}
