// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * fdt-setmem: copy a memory map into a device tree blob.
 *
 *   fdt-setmem <in.dtb> <reg-file> <out.dtb>
 *
 * Sets the "reg" property of the one top-level memory node (memory or
 * memory@...) in <in.dtb> to the raw bytes of <reg-file>, and writes
 * <out.dtb>. Stage 1 runs it with /proc/device-tree/memory/reg, the map
 * the bootloader filled in for this boot, because kexec does not fill it.
 * Built static against the kernel tree's scripts/dtc/libfdt.
 */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "libfdt.h"

#define MAX_DTB (8 * 1024 * 1024)
#define MAX_REG 4096

static void *slurp(const char *path, size_t max, size_t *len)
{
	FILE *f = fopen(path, "rb");
	unsigned char *buf;
	size_t n;

	if (!f) {
		fprintf(stderr, "fdt-setmem: %s: %s\n", path, strerror(errno));
		exit(1);
	}
	buf = malloc(max + 1);
	if (!buf)
		exit(1);
	n = fread(buf, 1, max + 1, f);
	fclose(f);
	if (n == 0 || n > max) {
		fprintf(stderr, "fdt-setmem: %s: empty or larger than %zu bytes\n", path, max);
		exit(1);
	}
	*len = n;
	return buf;
}

int main(int argc, char **argv)
{
	size_t dtb_len, reg_len, cells;
	void *in, *reg, *fdt;
	int node, mem = -1, count = 0, err, ac, sc;
	FILE *out;

	if (argc != 4) {
		fprintf(stderr, "usage: fdt-setmem <in.dtb> <reg-file> <out.dtb>\n");
		return 2;
	}
	in = slurp(argv[1], MAX_DTB, &dtb_len);
	reg = slurp(argv[2], MAX_REG, &reg_len);
	if (fdt_check_header(in) || fdt_totalsize(in) > dtb_len) {
		fprintf(stderr, "fdt-setmem: %s is not a valid DTB\n", argv[1]);
		return 1;
	}
	ac = fdt_address_cells(in, 0);
	sc = fdt_size_cells(in, 0);
	if (ac < 1 || sc < 1) {
		fprintf(stderr, "fdt-setmem: bad #address-cells/#size-cells at the root\n");
		return 1;
	}
	cells = (size_t)(ac + sc) * 4;
	if (reg_len % cells) {
		fprintf(stderr, "fdt-setmem: %zu bytes of reg is not a whole number of %zu-byte entries\n",
			reg_len, cells);
		return 1;
	}
	fdt = malloc(dtb_len + MAX_REG + 4096);
	if (!fdt)
		return 1;
	err = fdt_open_into(in, fdt, (int)(dtb_len + MAX_REG + 4096));
	if (err) {
		fprintf(stderr, "fdt-setmem: fdt_open_into: %s\n", fdt_strerror(err));
		return 1;
	}
	fdt_for_each_subnode(node, fdt, 0) {
		const char *name = fdt_get_name(fdt, node, NULL);

		if (name && (!strcmp(name, "memory") || !strncmp(name, "memory@", 7))) {
			mem = node;
			count++;
		}
	}
	if (count != 1) {
		fprintf(stderr, "fdt-setmem: expected one top-level memory node, found %d\n", count);
		return 1;
	}
	err = fdt_setprop(fdt, mem, "reg", reg, (int)reg_len);
	if (!err)
		err = fdt_pack(fdt);
	if (err) {
		fprintf(stderr, "fdt-setmem: %s\n", fdt_strerror(err));
		return 1;
	}
	out = fopen(argv[3], "wb");
	if (!out || fwrite(fdt, 1, fdt_totalsize(fdt), out) != fdt_totalsize(fdt) || fclose(out)) {
		fprintf(stderr, "fdt-setmem: cannot write %s\n", argv[3]);
		return 1;
	}
	return 0;
}
