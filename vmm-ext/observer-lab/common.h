// SPDX-License-Identifier: GPL-2.0
#ifndef OE_COMMON
#define OE_COMMON
#include "a1_trace.h"

/* Python reads these two A1 event tags as little-endian u64. */
_Static_assert(EV_REQ == 0 && EV_NOTIFY == 1, "A1 event types changed; update Python decoder");
/* No runtime dispatch on the hot path. See profiles.tsv and build.sh. */
#define EMPTY 0
#define CLOCK_ONLY 1
#define HIT 2
#define MISS 3
#define COUNT 4
#define RING 5
#define HIST 6
#define CAPTURE 7
#define MQ 8
#define COUNT_CLOCK 9
#define COUNT_HIT 10
#define COUNT_MISS 11

#define COUNTERS(X) \
 X(kick) X(pop_calls) X(pop) X(sub_r) X(sub_w) X(done) X(push) X(notify) \
 X(eligible) X(matched) X(nsample) X(partial) X(bad) X(drop) X(insert_err) \
 X(delete_err) X(stale) X(q0pop) X(q1pop) X(q0push) X(q1push) X(wrong_q)
#define ENUM_ITEM(x) C_##x,
enum oe_counter { COUNTERS(ENUM_ITEM) C_NR };
#undef ENUM_ITEM
/* A1's log-linear layout with 16 instead of 4 sub-buckets per power of two. The
 * relative bucket width drops from 14-25% to 3-6%. The range is still 0 ns .. ~8.6 s
 * and the hot path has the same steps. Must match SUB and NBUCKET in study.py. */
#define OE_SUB 16
#define OE_NBUCKET 480
static __always_inline unsigned int oe_bucket(unsigned long long ns) {
    if (ns<OE_SUB) return (unsigned int)ns;
    unsigned int e=a1_log2(ns); /* e >= 4 */
    unsigned int i=OE_SUB*(e-3)+(unsigned int)((ns>>(e-4))&(OE_SUB-1));
    return i<OE_NBUCKET ? i : OE_NBUCKET-1;
}
enum { LAST_KICK, LAST_PUSH, NEXT_POP, NEXT_NOTIFY, Q_FIRST, Q_SECOND, Q_CURRENT, G_NR };
enum oe_stage { OE_TOTAL=A1_NSTAGE, OE_STAGES };
/* seq is the zero-based successful-pop (or eligible-notify) ordinal, NOT
 * completion order. All words are little-endian on the target x86-64 host. */
typedef unsigned long long word;
struct rec {
    word kind, seq, t[5];
};
struct oe_req {
    word k,p,s,d,seq;
};
#endif

