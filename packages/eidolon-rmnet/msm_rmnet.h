/* SPDX-License-Identifier: GPL-2.0-only WITH Linux-syscall-note */
/*
 * The part of include/uapi/linux/msm_rmnet.h that eidolon-rmnet-ipa needs,
 * copied from LineageOS android_kernel_oneplus_sm8750 at 2d6daf0b, because no
 * Arch package has this header. It is kernel ABI: change nothing here.
 */
#ifndef EIDOLON_MSM_RMNET_H
#define EIDOLON_MSM_RMNET_H

#include <linux/types.h>

#define RMNET_IOCTL_EXTENDED         0x000089FD /* Extended IOCTLs */
#define RMNET_IOCTL_EXTENDED_V2      0x000089FE /* Extended V2 IOCTLs */

#define RMNET_IOCTL_GET_EP_PAIR      0x0010 /* Endpoint pair */

#define RMNET_IOCTL_SET_EGRESS_DATA_FORMAT_V2	0x0000
#define RMNET_IOCTL_SET_INGRESS_DATA_FORMAT_V2	0x0001

enum rmnet_egress_ep_type {
	RMNET_EGRESS_DEFAULT = 0x0000,
};

enum rmnet_ingress_ep_type {
	RMNET_INGRESS_COALS = 0x0000,
	RMNET_INGRESS_DEFAULT = 0x0001,
};

enum rmnet_egress_ingress_pipe_setup_status {
	IPA_PIPE_SETUP_SUCCESS = 0x0000,
	IPA_PIPE_SETUP_FAILURE = 0x0001,
	IPA_PIPE_SETUP_EXISTS = 0x0002,
};

struct rmnet_egress_param {
	__u32 egress_ep_type;
	__u32 pipe_setup_status;
	__u32 cs_offload_en;
	__u32 aggr_en;
	__u32 ulso_en;
	__u32 ipid_min_max_idx;
	__u32 int_modt;
	__u32 int_modc;
};

struct rmnet_ingress_param {
	__u32 ingress_ep_type;
	__u32 pipe_setup_status;
	__u32 cs_offload_en;
	__u32 buff_size;
	__u32 agg_byte_limit;
	__u32 agg_time_limit;
	__u32 agg_pkt_limit;
	__u32 int_modt;
	__u32 int_modc;
	__u32 padding;
};

struct ingress_format_v2 {
	__u64 ingress_param_ptr;
	__u32 ingress_param_size;
	__u32 number_of_eps;
};

struct egress_format_v2 {
	__u64 egress_param_ptr;
	__u32 egress_param_size;
	__u32 number_of_eps;
};

struct rmnet_ioctl_extended_s_v2 {
	__u64 ioctl_ptr;
	__u32 ioctl_data_size;
	__u32 extended_v2_ioctl_type;
};

/* The kernel's union has more members; size keeps it as large as theirs,
 * since the driver copies the whole structure in and out. */
struct rmnet_ioctl_extended_s {
	__u32 extended_ioctl;
	union {
		__u32 data;
		struct {
			__u32 consumer_pipe_num;
			__u32 producer_pipe_num;
		} ipa_ep_pair;
		__u32 size[5];
	} u;
};

#endif
