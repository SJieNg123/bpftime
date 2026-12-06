// SPDX-License-Identifier: GPL-2.0
/*
 * A1 trace - step 6.8: ringbuf / histogram mode, sampling, probe selection.
 *   kick->pop, pop->submit, submit->done, done->push  (per request)
 *   push->notify  (per interrupt: notify - most recent push)
 * mode 0 (ringbuf): every matched request / notify is sent to userspace,
 *                   which computes the deltas and builds the histogram.
 * mode 1 (hist)   : the deltas are bucketed here, directly in the hist map.
 * Both modes use a1_bucket() from a1_trace.h, so the CSVs are comparable.
 * sample_n > 1: only every N-th popped request (and every N-th notify) is
 * traced; the others are skipped right at pop, so later probes find nothing
 * in inflight and return early.
 * probe_mask: hooks that are not attached leave their timestamp at 0; a
 * stage is recorded only when both of its ends are attached.
 */
#include <vmlinux.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include "a1_trace.h"

/* stats[] indices (must match a1_trace.c) */
#define S_PUSH        0   /* virtqueue_push calls */
#define S_POP         1   /* virtqueue_pop returned non-NULL */
#define S_KICK        2   /* virtio_queue_host_notifier_read calls */
#define S_NOTIFY      3   /* virtio_notify_irqfd_deferred_fn calls */
#define S_MATCHED     4   /* push with kick/pop/submit/done all present, in order */
#define S_PARTIAL     5   /* push found pop but some timestamp missing */
#define S_BAD         6   /* timestamps out of order (negative delta) */
#define S_SUM_K2P     7   /* sum kick->pop (ns), matched only */
#define S_SUM_P2S     8   /* sum pop->submit */
#define S_SUM_S2D     9   /* sum submit->done */
#define S_SUM_D2P    10   /* sum done->push */
#define S_SUM_TOTAL  11   /* sum kick->push */
#define S_MAX_TOTAL  12   /* max kick->push */
#define S_P2N_N      13   /* notifies that had a new push since the last one */
#define S_SUM_P2N    14   /* sum of (notify - most recent push) */
#define S_MAX_P2N    15   /* max of (notify - most recent push) */
#define S_RB_DROP    16   /* events lost because the ringbuf was full */
#define S_NR         17

/* set by the loader before load (lives in .rodata) */
const volatile __u32 mode = 0;          /* 0 = ringbuf, 1 = hist */
const volatile __u32 sample_n = 1;      /* trace 1 of every N requests */
const volatile __u32 probe_mask = P_ALL; /* P_* bits of attached hooks */

/* g[] indices: global state shared by the probes */
#define G_LAST_KICK   0   /* time of the most recent kick */
#define G_LAST_PUSH   1   /* most recent push not yet notified, 0 = none */
#define G_POP_CNT     2   /* non-NULL pops seen (for sampling) */
#define G_NOTIFY_CNT  3   /* notifies with a pending push seen (for sampling) */
#define G_NR          4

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

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, G_NR);
    __type(key, u32);
    __type(value, u64);
} g SEC(".maps");

/* hist[stage * A1_NBUCKET + bucket] = count  (mode 1 only) */
struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, A1_NSTAGE * A1_NBUCKET);
    __type(key, u32);
    __type(value, u64);
} hist SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_RINGBUF);
    __uint(max_entries, 1 << 22);   /* 4 MiB */
} events SEC(".maps");

/* all probes run in the single iothread, so plain (non-atomic) updates */
static __always_inline u64 *slot(void *map, u32 idx)
{
    return bpf_map_lookup_elem(map, &idx);
}

/* 1 = trace this one; bumps the counter in g[idx] */
static __always_inline int sampled(u32 idx)
{
    u64 *c = slot(&g, idx);
    if (!c)
        return 1;
    u64 n = *c;
    *c = n + 1;
    return sample_n <= 1 || (n % sample_n) == 0;
}

static __always_inline void stat_add(u32 idx, u64 d)
{
    u64 *v = slot(&stats, idx);
    if (v)
        *v += d;
}

static __always_inline void stat_max(u32 idx, u64 d)
{
    u64 *v = slot(&stats, idx);
    if (v && d > *v)
        *v = d;
}

static __always_inline void record(u32 stage, u64 delta)
{
    u64 *v = slot(&hist, stage * A1_NBUCKET + a1_bucket(delta));
    if (v)
        *v += 1;
}

static __always_inline void send_event(u32 type, u64 t0, u64 t1, u64 t2,
                                       u64 t3, u64 t4)
{
    struct a1_event *ev = bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
    if (!ev) {
        stat_add(S_RB_DROP, 1);
        return;
    }
    ev->type = type;
    ev->pad = 0;
    ev->t[0] = t0;
    ev->t[1] = t1;
    ev->t[2] = t2;
    ev->t[3] = t3;
    ev->t[4] = t4;
    bpf_ringbuf_submit(ev, 0);
}

/* void virtio_queue_host_notifier_read(EventNotifier *n) */
SEC("uprobe")
int BPF_KPROBE(on_kick, void *n)
{
    u64 *lk = slot(&g, G_LAST_KICK);
    if (lk)
        *lk = bpf_ktime_get_ns();
    stat_add(S_KICK, 1);
    return 0;
}

/* void *virtqueue_pop(VirtQueue *vq, size_t sz)  -> VirtIOBlockReq* */
SEC("uretprobe")
int BPF_KRETPROBE(on_pop_ret, void *req)
{
    if (!req)
        return 0;               /* queue empty */
    stat_add(S_POP, 1);
    if (!sampled(G_POP_CNT))
        return 0;               /* not sampled: never enters inflight */
    struct req_ts ts = {};
    u64 key = (u64)req;
    u64 *lk = slot(&g, G_LAST_KICK);

    ts.pop = bpf_ktime_get_ns();
    if (lk)
        ts.kick = *lk;          /* the kick whose handler is popping now */
    bpf_map_update_elem(&inflight, &key, &ts, BPF_ANY);
    return 0;
}

/*
 * BlockAIOCB *blk_aio_preadv/pwritev(BlockBackend *blk, int64_t offset,
 *     QEMUIOVector *qiov, BdrvRequestFlags flags,
 *     BlockCompletionFunc *cb, void *opaque)
 * opaque is the 6th argument = r9 on x86-64.
 * The AHCI system disk also calls these; its opaque is not in inflight.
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

    /* every push (also partial ones) can trigger the next notify */
    u64 *lp = slot(&g, G_LAST_PUSH);
    if (lp)
        *lp = now;

    ts = bpf_map_lookup_elem(&inflight, &key);
    if (!ts)
        return 0;

    u64 kick = ts->kick, pop = ts->pop, sub = ts->submit, done = ts->done;
    /* a timestamp is required only if its hook is attached */
    int missing = ((probe_mask & P_KICK) && !kick) ||
                  ((probe_mask & P_POP) && !pop) ||
                  ((probe_mask & P_SUBMIT) && !sub) ||
                  ((probe_mask & P_DONE) && !done);
    if (missing) {
        stat_add(S_PARTIAL, 1);         /* e.g. GET_ID: no block I/O */
    } else if (a1_out_of_order(kick, pop, sub, done, now)) {
        stat_add(S_BAD, 1);
    } else {
        stat_add(S_MATCHED, 1);
        if (kick && pop)
            stat_add(S_SUM_K2P, pop - kick);
        if (pop && sub)
            stat_add(S_SUM_P2S, sub - pop);
        if (sub && done)
            stat_add(S_SUM_S2D, done - sub);
        if (done)
            stat_add(S_SUM_D2P, now - done);
        if (kick && pop && sub && done) {
            stat_add(S_SUM_TOTAL, now - kick);
            stat_max(S_MAX_TOTAL, now - kick);
        }

        if (mode == 1) {
            if (kick && pop)
                record(ST_K2P, pop - kick);
            if (pop && sub)
                record(ST_P2S, sub - pop);
            if (sub && done)
                record(ST_S2D, done - sub);
            if (done)
                record(ST_D2P, now - done);
        } else {
            send_event(EV_REQ, kick, pop, sub, done, now);
        }
    }
    bpf_map_delete_elem(&inflight, &key);
    return 0;
}

/*
 * static void virtio_notify_irqfd_deferred_fn(void *opaque)
 * One interrupt may cover several pushes.  Pushes whose notification the
 * guest suppressed (event idx) can wait for a much later interrupt, or be
 * reaped by the guest with no interrupt at all, so only the most recent
 * push is settled here (one sample per interrupt).
 */
SEC("uprobe")
int BPF_KPROBE(on_notify, void *opaque)
{
    u64 now = bpf_ktime_get_ns();
    u64 *lp = slot(&g, G_LAST_PUSH);

    stat_add(S_NOTIFY, 1);
    if (!lp || *lp == 0 || now < *lp)
        return 0;
    if (!sampled(G_NOTIFY_CNT)) {
        *lp = 0;
        return 0;
    }
    stat_add(S_P2N_N, 1);
    stat_add(S_SUM_P2N, now - *lp);
    stat_max(S_MAX_P2N, now - *lp);

    if (mode == 1)
        record(ST_P2N, now - *lp);
    else
        send_event(EV_NOTIFY, *lp, now, 0, 0, 0);
    *lp = 0;
    return 0;
}

char LICENSE[] SEC("license") = "GPL";
