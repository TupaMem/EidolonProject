/*
 * eidolon-rmnet-ipa: the two calls to Qualcomm's downstream IPA driver that
 * eidolon-rmnet cannot make from a shell (docs/MOBILE_DATA.md).
 *
 *   eidolon-rmnet-ipa endpoints IFACE
 *       prints tx_endpoint_id= and rx_endpoint_id=, the pipes of the data
 *       interface seen from the phone's side, as the upstream driver names them
 *   eidolon-rmnet-ipa open IFACE RX_CHECKSUM RX_BUFFER RX_AGGREGATE
 *       brings IFACE up if it is down and opens its two pipes, the work that
 *       Android's netmgrd does. The driver has no way to close them again.
 *
 * Exit status: 0 done, 1 failed, 2 usage, 3 the modem is restarting: try later.
 *
 * Only the V2 calls will do. With "qcom,wan-use-skb-page" in the device tree
 * the driver takes the size of its receive buffers from buff_size, which the
 * older SET_INGRESS_DATA_FORMAT leaves at 0 (ipa_dp.c, ipa3_set_aggr_limit).
 */
#include <errno.h>
#include <net/if.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

#include "msm_rmnet.h"

_Static_assert(sizeof(struct rmnet_egress_param) == 32, "kernel ABI");
_Static_assert(sizeof(struct rmnet_ingress_param) == 40, "kernel ABI");
_Static_assert(sizeof(struct egress_format_v2) == 16, "kernel ABI");
_Static_assert(sizeof(struct ingress_format_v2) == 16, "kernel ABI");
_Static_assert(sizeof(struct rmnet_ioctl_extended_s_v2) == 16, "kernel ABI");
_Static_assert(sizeof(struct rmnet_ioctl_extended_s) == 24, "kernel ABI");

/* The driver's own defaults for its interrupt moderation (ipa_dp.c,
 * IPA_GSI_EVT_RING_INT_MODT and _MODC): 0.5 ms, or 20 packets. */
#define INT_MODT 16
#define INT_MODC 20
/* How long the chip may hold back an aggregate that is not full yet, in us. */
#define AGG_TIME_LIMIT 500

enum { DONE = 0, FAILED = 1, USAGE = 2, RETRY = 3 };

static int usage(void)
{
	fputs("usage: eidolon-rmnet-ipa endpoints IFACE\n"
	      "       eidolon-rmnet-ipa open IFACE RX_CHECKSUM RX_BUFFER RX_AGGREGATE\n", stderr);
	return USAGE;
}

static int fail(const char *what)
{
	fprintf(stderr, "eidolon-rmnet-ipa: %s: %s\n", what, strerror(errno));
	return FAILED;
}

static int device_ioctl(int fd, const char *iface, unsigned long request, void *data)
{
	struct ifreq ifr;

	memset(&ifr, 0, sizeof(ifr));
	strcpy(ifr.ifr_name, iface); /* main() checked the length */
	ifr.ifr_data = data;
	return ioctl(fd, request, &ifr);
}

static int endpoints(int fd, const char *iface)
{
	struct rmnet_ioctl_extended_s ext;

	memset(&ext, 0, sizeof(ext));
	ext.extended_ioctl = RMNET_IOCTL_GET_EP_PAIR;
	if (device_ioctl(fd, iface, RMNET_IOCTL_EXTENDED, &ext) < 0)
		return fail("no endpoint numbers from the driver");
	/* The driver names a pipe after what the chip does with it. */
	printf("tx_endpoint_id=%u\nrx_endpoint_id=%u\n",
	       ext.u.ipa_ep_pair.consumer_pipe_num, ext.u.ipa_ep_pair.producer_pipe_num);
	return DONE;
}

static int bring_up(int fd, const char *iface)
{
	struct ifreq ifr;

	memset(&ifr, 0, sizeof(ifr));
	strcpy(ifr.ifr_name, iface);
	if (ioctl(fd, SIOCGIFFLAGS, &ifr) < 0)
		return fail(iface);
	if (ifr.ifr_flags & IFF_UP)
		return DONE;
	ifr.ifr_flags |= IFF_UP;
	if (ioctl(fd, SIOCSIFFLAGS, &ifr) < 0)
		return fail("could not bring the interface up");
	return DONE;
}

/* What the driver answered. It returns 0 when it did not open a pipe because
 * the modem is restarting, and on a second call for the receive pipe it returns
 * an error although the pipe is there, so the pipe's own status decides. */
static int verdict(const char *pipe, int rc, uint32_t status)
{
	int err = errno;

	if (status == IPA_PIPE_SETUP_EXISTS) {
		printf("%s=exists\n", pipe);
		return DONE;
	}
	if (rc == 0 && status == IPA_PIPE_SETUP_SUCCESS) {
		printf("%s=opened\n", pipe);
		return DONE;
	}
	if (rc == 0) {
		fprintf(stderr, "eidolon-rmnet-ipa: the driver did not open the %s pipe\n", pipe);
		return RETRY;
	}
	fprintf(stderr, "eidolon-rmnet-ipa: %s pipe: %s\n", pipe, strerror(err));
	return FAILED;
}

static int set_format_v2(int fd, const char *iface, uint32_t type, void *format, uint32_t size)
{
	struct rmnet_ioctl_extended_s_v2 ext = {
		.ioctl_ptr = (uintptr_t)format,
		.ioctl_data_size = size,
		.extended_v2_ioctl_type = type,
	};

	return device_ioctl(fd, iface, RMNET_IOCTL_EXTENDED_V2, &ext);
}

static int open_pipes(int fd, const char *iface, uint32_t checksum, uint32_t buffer, uint32_t aggregate)
{
	/* Uplink: several packets to a transfer, and no checksum work for the
	 * chip. That would need a header which libqmi cannot ask this kernel's
	 * rmnet driver to write (docs/MOBILE_DATA.md, "Uplink checksums"). */
	struct rmnet_egress_param tx = {
		.egress_ep_type = RMNET_EGRESS_DEFAULT,
		.pipe_setup_status = IPA_PIPE_SETUP_FAILURE,
		.aggr_en = 1,
		.int_modt = INT_MODT,
		.int_modc = INT_MODC,
	};
	struct egress_format_v2 egress = {
		.egress_param_ptr = (uintptr_t)&tx,
		.egress_param_size = sizeof(tx),
		.number_of_eps = 1,
	};
	/* Downlink: one ordinary pipe, no coalescing and no low-latency ones. */
	struct rmnet_ingress_param rx = {
		.ingress_ep_type = RMNET_INGRESS_DEFAULT,
		.pipe_setup_status = IPA_PIPE_SETUP_FAILURE,
		.cs_offload_en = checksum,
		.buff_size = buffer,
		.agg_byte_limit = aggregate,
		.agg_time_limit = AGG_TIME_LIMIT,
		.int_modt = INT_MODT,
		.int_modc = INT_MODC,
	};
	struct ingress_format_v2 ingress = {
		.ingress_param_ptr = (uintptr_t)&rx,
		.ingress_param_size = sizeof(rx),
		.number_of_eps = 1,
	};
	int rc, ret;

	ret = bring_up(fd, iface);
	if (ret != DONE)
		return ret;
	rc = set_format_v2(fd, iface, RMNET_IOCTL_SET_EGRESS_DATA_FORMAT_V2, &egress, sizeof(egress));
	ret = verdict("tx", rc, tx.pipe_setup_status);
	if (ret != DONE)
		return ret;
	rc = set_format_v2(fd, iface, RMNET_IOCTL_SET_INGRESS_DATA_FORMAT_V2, &ingress, sizeof(ingress));
	return verdict("rx", rc, rx.pipe_setup_status);
}

static int number(const char *text, uint32_t max, uint32_t *value)
{
	char *end;
	unsigned long n;

	if (text[0] < '0' || text[0] > '9')
		return 0;
	errno = 0;
	n = strtoul(text, &end, 10);
	if (errno || *end || n > max)
		return 0;
	*value = n;
	return 1;
}

int main(int argc, char **argv)
{
	uint32_t checksum, buffer, aggregate;
	int fd, ret;

	if (argc < 3 || !argv[2][0] || strlen(argv[2]) >= IFNAMSIZ)
		return usage();
	fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if (fd < 0)
		return fail("socket");

	if (!strcmp(argv[1], "endpoints") && argc == 3) {
		ret = endpoints(fd, argv[2]);
	} else if (!strcmp(argv[1], "open") && argc == 6 && number(argv[3], 1, &checksum) &&
		   number(argv[4], 32768, &buffer) && number(argv[5], 32768, &aggregate)) {
		/* The driver allocates whole pages, and lets an aggregate run over
		 * its limit by one packet. */
		if (buffer < 4096 || (buffer & (buffer - 1)) || !aggregate || aggregate + 2048 > buffer) {
			fputs("eidolon-rmnet-ipa: the receive buffer must be a power of two from 4096 to 32768,\n"
			      "and at least 2048 larger than an aggregate\n", stderr);
			ret = USAGE;
		} else {
			ret = open_pipes(fd, argv[2], checksum, buffer, aggregate);
		}
	} else {
		ret = usage();
	}
	close(fd);
	return ret;
}
