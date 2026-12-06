// SPDX-License-Identifier: GPL-2.0
/*
 * A1 trace - step 6.3: pop, submit, done, push.
 * Split pop->push into pop->submit, submit->done, done->push.
 */
#include <vmlinux.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>

/* stats[] indices (must match a1_trace.c) */
#define S_PUSH       0   /* virtqueue_push calls */
#define S_POP        1   /* virtqueue_pop returned non-NULL */
#define S_MATCHED    2   /* push with pop/submit/done all present, in order */
#define S_PARTIAL    3   /* push found pop but submit or done missing */
#define S_BAD        4   /* timestamps out of order (negative delta) */
#define S_SUM_TOTAL  5   /* sum pop->push (ns), matched only */
#define S_SUM_P2S    6   /* sum pop->submit */
#define S_SUM_S2D    7   /* sum submit->done */
#define S_SUM_D2P    8   /* sum done->push */
#define S_MAX_TOTAL  9   /* max pop->push */
#define S_NR        10

/* per-request timestamps; kick is filled in a later step */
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

/*
 * BlockAIOCB *blk_aio_preadv/pwritev(BlockBackend *blk, int64_t offset,
 *     QEMUIOVector *qiov, BdrvRequestFlags flags,
 *     BlockCompletionFunc *cb, void *opaque)
 * opaque is the 6th argument = r9 on x86-64.
 * The AHCI system disk also calls these; its opaque is not in inflight,
 * so the lookup simply fails and we skip it.
 */
static __always_inline int mark_submit(struct pt_regs *ctx)
{
    u64 key = (u64)ctx->r9;
    struct req_ts *ts = bpf_map_lookup_elem(&inflight, &key);
    if (ts)
        ts->submit = bpf_ktime_get_ns();
    return 0;
}

SEC("uprobe")
int on_submit_r(struct pt_regs *ctx)
{
    return mark_submit(ctx);
}

SEC("uprobe")
int on_submit_w(struct pt_regs *ctx)
{
    return mark_submit(ctx);
}

/* static void virtio_blk_rw_complete(void *opaque, int ret) */
SEC("uprobe")
int BPF_KPROBE(on_done, void *opaque, int ret)
{
    u64 key = (u64)opaque;
    struct req_ts *ts = bpf_map_lookup_elem(&inflight, &key);
    if (ts)
        ts->done = bpf_ktime_get_ns();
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

    u64 pop = ts->pop, sub = ts->submit, done = ts->done;
    if (pop == 0 || sub == 0 || done == 0) {
        stat_add(S_PARTIAL, 1);         /* e.g. GET_ID: no block I/O */
    } else if (sub < pop || done < sub || now < done) {
        stat_add(S_BAD, 1);
    } else {
        stat_add(S_MATCHED, 1);
        stat_add(S_SUM_TOTAL, now - pop);
        stat_add(S_SUM_P2S, sub - pop);
        stat_add(S_SUM_S2D, done - sub);
        stat_add(S_SUM_D2P, now - done);
        stat_max(S_MAX_TOTAL, now - pop);
    }
    bpf_map_delete_elem(&inflight, &key);
    return 0;
}

char LICENSE[] SEC("license") = "GPL";
