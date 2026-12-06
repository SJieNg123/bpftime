/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Shared by a1_trace.bpf.c (eBPF) and a1_trace.c (loader), so both sides
 * use exactly the same event layout and histogram buckets.
 * Only plain C types here: no vmlinux.h / stdint.h dependency.
 */
#ifndef A1_TRACE_H
#define A1_TRACE_H

#ifndef __always_inline
#define __always_inline inline __attribute__((always_inline))
#endif

/* five stages */
#define ST_K2P      0   /* kick   -> pop    */
#define ST_P2S      1   /* pop    -> submit */
#define ST_S2D      2   /* submit -> done   */
#define ST_D2P      3   /* done   -> push   */
#define ST_P2N      4   /* push   -> notify */
#define A1_NSTAGE   5

/*
 * log-linear histogram: values 0..3 get their own bucket; every power of
 * two [2^e, 2^(e+1)) above that is split into 4 equal sub-buckets.
 * 128 buckets cover 0 ns .. ~8.6 s; anything larger goes to the last one.
 */
#define A1_NBUCKET  128

/* --probes: which hooks are attached (bit mask) */
#define P_KICK      (1u << 0)   /* virtio_queue_host_notifier_read */
#define P_POP       (1u << 1)   /* virtqueue_pop (uretprobe) */
#define P_SUBMIT    (1u << 2)   /* blk_aio_preadv + blk_aio_pwritev */
#define P_DONE      (1u << 3)   /* virtio_blk_rw_complete */
#define P_PUSH      (1u << 4)   /* virtqueue_push */
#define P_NOTIFY    (1u << 5)   /* virtio_notify_irqfd_deferred_fn */
#define P_ALL       0x3fu

/* ringbuf event */
#define EV_REQ      0   /* t[0..4] = kick, pop, submit, done, push */
#define EV_NOTIFY   1   /* t[0] = last push, t[1] = notify */

struct a1_event {
    unsigned int type;
    unsigned int pad;
    unsigned long long t[5];
};

/* floor(log2(v)) for v >= 1, no loops (eBPF-friendly) */
static __always_inline unsigned int a1_log2(unsigned long long v)
{
    unsigned int r = 0;
    if (v >= (1ULL << 32)) { v >>= 32; r += 32; }
    if (v >= (1ULL << 16)) { v >>= 16; r += 16; }
    if (v >= (1ULL << 8))  { v >>= 8;  r += 8; }
    if (v >= (1ULL << 4))  { v >>= 4;  r += 4; }
    if (v >= (1ULL << 2))  { v >>= 2;  r += 2; }
    if (v >= (1ULL << 1))  { r += 1; }
    return r;
}

static __always_inline unsigned int a1_bucket(unsigned long long ns)
{
    if (ns < 4)
        return (unsigned int)ns;
    unsigned int e = a1_log2(ns);                     /* e >= 2 */
    unsigned int idx = 4 * (e - 1) + (unsigned int)((ns >> (e - 2)) & 3);
    return idx < A1_NBUCKET ? idx : A1_NBUCKET - 1;
}

/*
 * Timestamps of hooks that are not attached stay 0.  Check that the
 * non-zero ones (kick, pop, submit, done, push) never go backwards.
 */
static __always_inline int a1_out_of_order(unsigned long long a,
                                           unsigned long long b,
                                           unsigned long long c,
                                           unsigned long long d,
                                           unsigned long long e)
{
    unsigned long long prev = 0;
    if (a) { prev = a; }
    if (b) { if (b < prev) return 1; prev = b; }
    if (c) { if (c < prev) return 1; prev = c; }
    if (d) { if (d < prev) return 1; prev = d; }
    if (e) { if (e < prev) return 1; }
    return 0;
}

/* smallest value that falls into bucket i (userspace only) */
static inline unsigned long long a1_bucket_lo(unsigned int i)
{
    if (i < 4)
        return i;
    unsigned int e = i / 4 + 1, sub = i % 4;
    return (1ULL << e) + (unsigned long long)sub * (1ULL << (e - 2));
}

#endif /* A1_TRACE_H */
