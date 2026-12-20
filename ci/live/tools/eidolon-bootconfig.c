// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * eidolon-bootconfig: append a bootconfig block to an initrd, in the format the
 * Linux kernel reads (see Documentation/admin-guide/bootconfig.rst):
 *
 *   [data, NUL-terminated, zero-padded][u32 size LE][u32 checksum LE]["#BOOTCONFIG\n"]
 *
 * size counts the data with its padding, the checksum is the byte sum of the
 * data up to and including its NUL, and the whole initrd ends 4-byte aligned.
 *
 *   eidolon-bootconfig <initrd> <bootconfig-text-file>
 *
 * The initrd must not already end with a bootconfig block.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define MAGIC "#BOOTCONFIG\n"
#define MAGIC_LEN 12
#define FOOTER_LEN (8 + MAGIC_LEN)
#define MAX_DATA (32 * 1024) /* the kernel's XBC_DATA_MAX */

static void put_le32(unsigned char *p, uint32_t v)
{
	p[0] = v & 0xff;
	p[1] = (v >> 8) & 0xff;
	p[2] = (v >> 16) & 0xff;
	p[3] = (v >> 24) & 0xff;
}

static int write_all(int fd, const unsigned char *p, size_t n)
{
	while (n) {
		ssize_t w = write(fd, p, n);
		if (w < 0) {
			if (errno == EINTR)
				continue;
			return -1;
		}
		p += w;
		n -= (size_t)w;
	}
	return 0;
}

int main(int argc, char **argv)
{
	if (argc != 3) {
		fprintf(stderr, "usage: %s <initrd> <bootconfig-text-file>\n", argv[0]);
		return 2;
	}

	FILE *in = fopen(argv[2], "rb");
	if (!in) {
		perror(argv[2]);
		return 1;
	}
	unsigned char *data = calloc(1, MAX_DATA + 8 + FOOTER_LEN);
	if (!data) {
		fclose(in);
		return 1;
	}
	size_t len = fread(data, 1, MAX_DATA, in);
	int too_big = fgetc(in) != EOF;
	fclose(in);
	if (too_big || len + 1 > MAX_DATA) {
		fprintf(stderr, "bootconfig text is over %d bytes\n", MAX_DATA);
		return 1;
	}
	if (memchr(data, '\0', len)) {
		fprintf(stderr, "bootconfig text contains a NUL byte\n");
		return 1;
	}
	size_t size = len + 1; /* keep the terminating NUL */
	uint32_t csum = 0;
	for (size_t i = 0; i < size; i++)
		csum += data[i];

	int fd = open(argv[1], O_RDWR);
	if (fd < 0) {
		perror(argv[1]);
		return 1;
	}
	struct stat st;
	if (fstat(fd, &st) < 0) {
		perror("fstat");
		return 1;
	}
	if (st.st_size >= MAGIC_LEN) {
		char tail[MAGIC_LEN];
		if (pread(fd, tail, MAGIC_LEN, st.st_size - MAGIC_LEN) != MAGIC_LEN) {
			perror("pread");
			return 1;
		}
		if (!memcmp(tail, MAGIC, MAGIC_LEN)) {
			fprintf(stderr, "%s already ends with a bootconfig block\n", argv[1]);
			return 1;
		}
	}

	uint64_t total = (uint64_t)st.st_size + size + FOOTER_LEN;
	size_t pad = (size_t)(((total + 3) & ~(uint64_t)3) - total);
	size += pad; /* padding bytes are already zero */

	put_le32(data + size, (uint32_t)size);
	put_le32(data + size + 4, csum);
	memcpy(data + size + 8, MAGIC, MAGIC_LEN);

	if (lseek(fd, 0, SEEK_END) < 0 || write_all(fd, data, size + FOOTER_LEN) < 0 ||
	    fsync(fd) < 0) {
		perror("write");
		return 1;
	}
	if (close(fd) < 0) {
		perror("close");
		return 1;
	}
	free(data);
	return 0;
}
