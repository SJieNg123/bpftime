// SPDX-License-Identifier: GPL-2.0
/*
 * A1 trace - step 6.2: pop (uretprobe) + push (uprobe).
 * Link pop and push of the same request through the inflight map and
 * measure the total pop->push time.
 */
#include <vmlinux.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>

/* stats[] indices (must match a1_trace.c) */
#define S_PUSH     0   /* virtqueue_push calls */
#define S_POP      1   /* virtqueue_pop returned non-NULL */
#define S_MATCHED  2   /* push found its pop in inflight */
#define S_SUM_NS   3   /* sum of pop->push (ns) */
#define S_BAD      4   /* pop ts == 0 or negative delta */
#define S_MAX_NS   5   /* max pop->push (ns) */
#define S_NR       6

/* per-request timestamps; kick/submit/done are filled in later steps */
struct req_ts {
    u64 kick, pop, submit, done;
};

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 8192);
    __type(key, u64);
    __type(value, struct req_ts);
} inflight SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, S_NR);
    __type(key, u32);
    __type(value, u64);
} stats SEC(".maps");

/* only the iothread runs these probes, so plain (non-atomic) updates */
static __always_inline void stat_add(u32 idx, u64 d)
{
    u64 *v = bpf_map_lookup_elem(&stats, &idx);
    if (v)
        *v += d;
}

static __always_inline void stat_max(u32 idx, u64 d)
{
    u64 *v = bpf_map_lookup_elem(&stats, &idx);
    if (v && d > *v)
        *v = d;
}

/* void *virtqueue_pop(VirtQueue *vq, size_t sz)  -> VirtIOBlockReq* */
SEC("uretprobe")
int BPF_KRETPROBE(on_pop_ret, void *req)
{
    if (!req)
        return 0;               /* queue empty */
    struct req_ts ts = {};
    u64 key = (u64)req;

    ts.pop = bpf_ktime_get_ns();
    bpf_map_update_elem(&inflight, &key, &ts, BPF_ANY);
    stat_add(S_POP, 1);
    return 0;
}

/* void virtqueue_push(VirtQueue *vq, const VirtQueueElement *elem, unsigned int len) */
SEC("uprobe")
int BPF_KPROBE(on_push, void *vq, void *elem, unsigned int len)
{
    u64 now = bpf_ktime_get_ns();
    u64 key = (u64)elem;        /* elem is the first member of VirtIOBlockReq */
    struct req_ts *ts;

    stat_add(S_PUSH, 1);
    ts = bpf_map_lookup_elem(&inflight, &key);
    if (!ts)
        return 0;
    if (ts->pop == 0 || now < ts->pop) {
        stat_add(S_BAD, 1);
    } else {
        u64 d = now - ts->pop;
        stat_add(S_MATCHED, 1);
        stat_add(S_SUM_NS, d);
        stat_max(S_MAX_NS, d);
    }
    bpf_map_delete_elem(&inflight, &key);
    return 0;
}

char LICENSE[] SEC("license") = "GPL";
