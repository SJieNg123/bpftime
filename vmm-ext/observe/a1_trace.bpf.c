// SPDX-License-Identifier: GPL-2.0
/*
 * A1 trace - step 6.1: count virtqueue_push only.
 * Purpose: verify Makefile / skeleton / loader / bpftime end to end.
 */
#include <vmlinux.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>

/* [0] = number of virtqueue_push calls */
struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, u32);
    __type(value, u64);
} cnt SEC(".maps");

/* void virtqueue_push(VirtQueue *vq, const VirtQueueElement *elem, unsigned int len) */
SEC("uprobe")
int BPF_KPROBE(on_push, void *vq, void *elem, unsigned int len)
{
    u32 k = 0;
    u64 *v = bpf_map_lookup_elem(&cnt, &k);
    if (v)
        (*v)++;   /* only the iothread calls push, so no atomic needed */
    return 0;
}

char LICENSE[] SEC("license") = "GPL";
