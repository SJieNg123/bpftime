// SPDX-License-Identifier: GPL-2.0
/*
 * A1 trace - step 6.5: ringbuf mode.
 *   kick->pop, pop->submit, submit->done, done->push  (per request)
 *   push->notify  (per interrupt: notify - most recent push)
 * Every matched request / notify is sent to userspace through a ringbuf;
 * userspace computes the deltas and builds the histogram.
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

/* g[] indices: global state shared by the probes */
#define G_LAST_KICK   0   /* time of the most recent kick */
#define G_LAST_PUSH   1   /* most recent push not yet notified, 0 = none */
#define G_NR          2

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

struct {
    __uint(type, BPF_MAP_TYPE_RINGBUF);
    __uint(max_entries, 1 << 22);   /* 4 MiB */
} events SEC(".maps");

/* all probes run in the single iothread, so plain (non-atomic) updates */
static __always_inline u64 *slot(void *map, u32 idx)
{
    return bpf_map_lookup_elem(map, &idx);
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
    struct req_ts ts = {};
    u64 key = (u64)req;
    u64 *lk = slot(&g, G_LAST_KICK);

    ts.pop = bpf_ktime_get_ns();
    if (lk)
        ts.kick = *lk;          /* the kick whose handler is popping now */
    bpf_map_update_elem(&inflight, &key, &ts, BPF_ANY);
    stat_add(S_POP, 1);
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
    if (kick == 0 || pop == 0 || sub == 0 || done == 0) {
        stat_add(S_PARTIAL, 1);         /* e.g. GET_ID: no block I/O */
    } else if (pop < kick || sub < pop || done < sub || now < done) {
        stat_add(S_BAD, 1);
    } else {
        stat_add(S_MATCHED, 1);
        stat_add(S_SUM_K2P, pop - kick);
        stat_add(S_SUM_P2S, sub - pop);
        stat_add(S_SUM_S2D, done - sub);
        stat_add(S_SUM_D2P, now - done);
        stat_add(S_SUM_TOTAL, now - kick);
        stat_max(S_MAX_TOTAL, now - kick);

        struct a1_event *ev = bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
        if (ev) {
            ev->type = EV_REQ;
            ev->pad = 0;
            ev->t[0] = kick;
            ev->t[1] = pop;
            ev->t[2] = sub;
            ev->t[3] = done;
            ev->t[4] = now;
            bpf_ringbuf_submit(ev, 0);
        } else {
            stat_add(S_RB_DROP, 1);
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
    stat_add(S_P2N_N, 1);
    stat_add(S_SUM_P2N, now - *lp);
    stat_max(S_MAX_P2N, now - *lp);

    struct a1_event *ev = bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
    if (ev) {
        ev->type = EV_NOTIFY;
        ev->pad = 0;
        ev->t[0] = *lp;
        ev->t[1] = now;
        ev->t[2] = 0;
        ev->t[3] = 0;
        ev->t[4] = 0;
        bpf_ringbuf_submit(ev, 0);
    } else {
        stat_add(S_RB_DROP, 1);
    }
    *lp = 0;
    return 0;
}

char LICENSE[] SEC("license") = "GPL";
