// SPDX-License-Identifier: GPL-2.0
/* Adapted from vmm-ext/observe/a1_trace.bpf.c (SJieNg123/bpftime, fcfdde74).
 * One test virtio-blk device, one IOThread. See README for the MQ guard. */
#include <vmlinux.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include "common.h"
#if !defined(OE_PROFILE) || !defined(OE_SAMPLE) || !defined(OE_EXTRA) || OE_SAMPLE < 1
#error use build.sh
#endif
#define ARRAY(name, size) struct { __uint(type, BPF_MAP_TYPE_ARRAY); \
    __uint(max_entries, size); __type(key,u32); __type(value,u64); } name SEC(".maps")
ARRAY(stats, C_NR);
ARRAY(g, G_NR);
ARRAY(hist, OE_STAGES * OE_NBUCKET);
struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries,8192);
    __type(key,u64);
    __type(value,struct oe_req);
} inflight SEC(".maps");
struct {
    __uint(type,BPF_MAP_TYPE_RINGBUF);
    __uint(max_entries,1 << 22);
} events SEC(".maps");

static __always_inline u64 *slot(void *m, u32 id) {
    return bpf_map_lookup_elem(m, &id);
}
static __always_inline void inc(u32 id) {
    u64 *v = slot(&stats,id);
    if (v) (*v)++;
}
static __always_inline void sub_call(u32 id) {
    /* AHCI can issue block-layer calls from another thread. */
    u64 *v = slot(&stats,id);
    if (v) __sync_fetch_and_add(v,1);
}
static __always_inline u64 ordinal(u32 id) {
    u64 *v = slot(&g,id);
    if (!v) { inc(C_bad); return 0; }
    return (*v)++;
}
static __always_inline void extra_work(void) {
#if OE_EXTRA > 0
    /* A dose in helper calls, not an assumed number of nanoseconds. */
#pragma unroll
    for (int i=0; i<OE_EXTRA; ++i) (void)bpf_ktime_get_ns();
#endif
}
static __always_inline void bucket(u32 st,u64 delta) {
    u64 *v = slot(&hist,st*OE_NBUCKET+oe_bucket(delta));
    if (v) (*v)++;
}
static __always_inline void emit(u64 kind, u64 seq, u64 k, u64 p, u64 s, u64 d, u64 u) {
    struct rec *r=bpf_ringbuf_reserve(&events,sizeof(*r),0);
    if (!r) { inc(C_drop); return; }
    r->kind=kind; r->seq=seq; r->t[0]=k; r->t[1]=p;
    r->t[2]=s; r->t[3]=d; r->t[4]=u;
    bpf_ringbuf_submit(r,0);
}
static __always_inline void remove_req(u64 key) {
    if (bpf_map_delete_elem(&inflight,&key)) inc(C_delete_err);
}

#define COUNT_ONLY (OE_PROFILE == COUNT || OE_PROFILE >= COUNT_CLOCK)
/* Companions keep the exact micro variants free of accounting. Validate that
 * the seeded key really hits/misses in the application, then count the site. */
static __always_inline void companion(void) {
#if OE_PROFILE >= COUNT_CLOCK
    (void)bpf_ktime_get_ns();
#endif
#if OE_PROFILE == COUNT_HIT || OE_PROFILE == COUNT_MISS
    u64 key=(OE_PROFILE==COUNT_HIT ? 1 : 2);
    struct oe_req *r=bpf_map_lookup_elem(&inflight,&key);
    if ((r!=0)!=(OE_PROFILE==COUNT_HIT)) inc(C_bad);
#endif
}

#if OE_PROFILE < COUNT
/* A true empty return, or exactly one clock read / one constant-key lookup.
 * Identical loaded map contents in all four variants. No telemetry here. */
static __always_inline int micro(void) {
#if OE_PROFILE >= CLOCK_ONLY
    (void)bpf_ktime_get_ns();
#endif
#if OE_PROFILE == HIT || OE_PROFILE == MISS
    u64 key=(OE_PROFILE == HIT ? 1 : 2);
    (void)bpf_map_lookup_elem(&inflight,&key);
#endif
    return 0;
}
#define MICRO(sec, fn) SEC(sec) int fn(struct pt_regs *ctx) { return micro(); }
MICRO("uprobe",on_kick)
MICRO("uretprobe",on_pop_ret)
MICRO("uprobe",on_submit_r)
MICRO("uprobe",on_submit_w)
MICRO("uprobe",on_done)
MICRO("uprobe",on_push)
MICRO("uprobe",on_notify)
#elif OE_PROFILE == MQ
/* Validation only. Capture queue pointer at entry, match the successful return
 * to its push, and verify queue identity. Both queues share one IOThread. */
SEC("uprobe")
int BPF_KPROBE(on_pop_in,void *vq) {
    u64 *q=slot(&g,Q_CURRENT);
    if (q) *q=(u64)vq;
    return 0;
}
SEC("uretprobe")
int BPF_KRETPROBE(on_pop_ret,void *elem) {
    if (!elem) return 0;
    u64 *q=slot(&g,Q_CURRENT), *a=slot(&g,Q_FIRST), *b=slot(&g,Q_SECOND);
    if (!q || !a || !b || !*q) { inc(C_wrong_q); return 0; }
    u64 v=*q, key=(u64)elem;
    if (!*a) *a=v;
    if (v!=*a && !*b) *b=v;
    if (v!=*a && v!=*b) { inc(C_wrong_q); return 0; }
    struct oe_req t={.k=v,.seq=(v==*a?0:1)};
    inc(C_pop); inc(t.seq ? C_q1pop : C_q0pop);
    if (bpf_map_update_elem(&inflight,&key,&t,BPF_ANY)) inc(C_insert_err);
    return 0;
}
SEC("uprobe")
int BPF_KPROBE(on_push,void *vq,void *elem,unsigned int len) {
    u64 key=(u64)elem;
    inc(C_push);
    struct oe_req *t=bpf_map_lookup_elem(&inflight,&key);
    if (!t) { inc(C_wrong_q); return 0; }
    if (t->k!=(u64)vq) inc(C_wrong_q);
    else { inc(t->seq ? C_q1push : C_q0push); inc(C_matched); }
    remove_req(key);
    return 0;
}
#else
SEC("uprobe")
int on_kick(struct pt_regs *ctx) {
    companion();
#if !COUNT_ONLY
    u64 *k=slot(&g,LAST_KICK);
    if (k) *k=bpf_ktime_get_ns();
#endif
    inc(C_kick);
    return 0;
}
SEC("uretprobe")
int BPF_KRETPROBE(on_pop_ret,void *elem) {
    companion();
    inc(C_pop_calls);
    if (!elem) return 0;
    inc(C_pop);
#if COUNT_ONLY
    extra_work();
#else
    u64 seq=ordinal(NEXT_POP);
    if (seq % OE_SAMPLE) return 0;
    u64 key=(u64)elem;
    u64 *k=slot(&g,LAST_KICK);
    struct oe_req t={.seq=seq};
    t.p=bpf_ktime_get_ns();
    if (k) t.k=*k;
    extra_work();  /* added work is inside pop-to-submit */
    if (bpf_map_update_elem(&inflight,&key,&t,BPF_ANY)) inc(C_insert_err);
#endif
    return 0;
}
static __always_inline int submit(struct pt_regs *ctx,u32 id) {
    companion();
    sub_call(id);
#if !COUNT_ONLY
    /* x86-64 SysV: 6th argument of blk_aio_preadv/pwritev */
    u64 key=ctx->r9;
    struct oe_req *t=bpf_map_lookup_elem(&inflight,&key);
    if (t) t->s=bpf_ktime_get_ns();
#endif
    return 0;
}
SEC("uprobe")
int on_submit_r(struct pt_regs *ctx) { return submit(ctx,C_sub_r); }
SEC("uprobe")
int on_submit_w(struct pt_regs *ctx) { return submit(ctx,C_sub_w); }
SEC("uprobe")
int BPF_KPROBE(on_done,void *opaque,int ret) {
    companion();
    inc(C_done);
#if !COUNT_ONLY
    u64 key=(u64)opaque;
    struct oe_req *t=bpf_map_lookup_elem(&inflight,&key);
    if (t) t->d=bpf_ktime_get_ns();
#endif
    return 0;
}
SEC("uprobe")
int BPF_KPROBE(on_push,void *vq,void *elem,unsigned int len) {
    companion();
#if COUNT_ONLY
    inc(C_push);
#else
    u64 u=bpf_ktime_get_ns();
    inc(C_push);
    u64 *lp=slot(&g,LAST_PUSH);
    if (lp) *lp=u;
    u64 key=(u64)elem;
    struct oe_req *t=bpf_map_lookup_elem(&inflight,&key);
    if (!t) return 0;
    u64 k=t->k,p=t->p,s=t->s,d=t->d,seq=t->seq;
    if (!k || !p || !s || !d) inc(C_partial);
    else if (a1_out_of_order(k,p,s,d,u)) inc(C_bad);
    else {
        inc(C_matched);
#if OE_PROFILE == HIST || OE_PROFILE == CAPTURE
        bucket(ST_K2P,p-k); bucket(ST_P2S,s-p);
        bucket(ST_S2D,d-s); bucket(ST_D2P,u-d);
        bucket(OE_TOTAL,u-k);
#endif
#if OE_PROFILE == RING || OE_PROFILE == CAPTURE
        emit(EV_REQ,seq,k,p,s,d,u);
#endif
    }
    remove_req(key);
#endif
    return 0;
}
SEC("uprobe")
int on_notify(struct pt_regs *ctx) {
    companion();
#if COUNT_ONLY
    inc(C_notify);
#else
    u64 n=bpf_ktime_get_ns();
    inc(C_notify);
    u64 *lp=slot(&g,LAST_PUSH);
    if (!lp || !*lp) return 0;
    u64 u=*lp; *lp=0;
    if (n<u) { inc(C_bad); return 0; }
    inc(C_eligible);
    u64 seq=ordinal(NEXT_NOTIFY);
    if (seq % OE_SAMPLE) return 0;
    inc(C_nsample);
#if OE_PROFILE == HIST || OE_PROFILE == CAPTURE
    bucket(ST_P2N,n-u);
#endif
#if OE_PROFILE == RING || OE_PROFILE == CAPTURE
    emit(EV_NOTIFY,seq,u,n,0,0,0);
#endif
#endif
    return 0;
}
#endif
char LICENSE[] SEC("license")="GPL";

