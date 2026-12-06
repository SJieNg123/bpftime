// SPDX-License-Identifier: GPL-2.0
/*
 * A1 trace loader - step 6.8: --mode, --sample, --probes, histogram CSV.
 *
 *   kernel uprobe : sudo ./a1_trace --qemu <qemu> [--mode rb|hist] [--sample N]
 *                   [--probes kick,pop,submit,done,push,notify] [--out hist.csv]
 *   bpftime       : sudo bpftime -i ~/.bpftime load ./a1_trace --qemu <qemu> ...
 *
 * rb   : eBPF sends every event through a ringbuf, histogram built here.
 * hist : eBPF fills the hist map itself; read once at the end.
 * --sample N : trace only 1 of every N requests (and 1 of N notifies).
 * --probes   : attach only these hooks (default: all six); a stage is
 *              recorded only when both of its ends are attached.
 * CSV columns (same for both modes): stage,bucket,lo_ns,count
 * (only non-empty buckets)
 */
#include <errno.h>
#include <getopt.h>
#include <limits.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <bpf/libbpf.h>
#include <bpf/bpf.h>
#include "a1_trace.h"
#include "a1_trace.skel.h"

/* must match a1_trace.bpf.c */
enum {
    S_PUSH, S_POP, S_KICK, S_NOTIFY, S_MATCHED, S_PARTIAL, S_BAD,
    S_SUM_K2P, S_SUM_P2S, S_SUM_S2D, S_SUM_D2P, S_SUM_TOTAL, S_MAX_TOTAL,
    S_P2N_N, S_SUM_P2N, S_MAX_P2N, S_RB_DROP, S_NR
};

static const char *stage_name[A1_NSTAGE] = { "k2p", "p2s", "s2d", "d2p", "p2n" };

static volatile sig_atomic_t exiting;

/* rb mode: filled by the ringbuf callback; hist mode: copied from the map */
static unsigned long long hist[A1_NSTAGE][A1_NBUCKET];
static unsigned long long ev_req, ev_notify, ev_bad;

static void on_signal(int sig)
{
    (void)sig;
    exiting = 1;
}

static int libbpf_print_fn(enum libbpf_print_level level, const char *fmt,
                           va_list args)
{
    if (level == LIBBPF_DEBUG)
        return 0;
    return vfprintf(stderr, fmt, args);
}

static void usage(const char *prog)
{
    fprintf(stderr,
            "usage: %s --qemu <path to qemu-system-x86_64> [--mode rb|hist]\n"
            "          [--sample N] [--probes LIST] [--duration SEC] [--out FILE.csv]\n"
            "  --mode     rb (default) or hist\n"
            "  --sample   1 (default) = every request; N = 1 of every N\n"
            "  --probes   comma list of kick,pop,submit,done,push,notify (default: all)\n"
            "  --duration 0 (default) = run until Ctrl+C\n",
            prog);
}

static int handle_event(void *ctx, void *data, size_t len)
{
    const struct a1_event *e = data;
    (void)ctx;

    if (len < sizeof(*e))
        return 0;
    if (e->type == EV_REQ) {
        const unsigned long long *t = e->t;   /* kick pop submit done push */
        if (a1_out_of_order(t[0], t[1], t[2], t[3], t[4])) {
            ev_bad++;
            return 0;
        }
        for (int st = ST_K2P; st <= ST_D2P; st++)   /* 0 = hook not attached */
            if (t[st] && t[st + 1])
                hist[st][a1_bucket(t[st + 1] - t[st])]++;
        ev_req++;
    } else if (e->type == EV_NOTIFY) {
        if (e->t[1] < e->t[0]) {
            ev_bad++;
            return 0;
        }
        hist[ST_P2N][a1_bucket(e->t[1] - e->t[0])]++;
        ev_notify++;
    }
    return 0;
}

static void read_stats(struct a1_trace_bpf *skel, unsigned long long *s)
{
    int fd = bpf_map__fd(skel->maps.stats);
    for (unsigned int k = 0; k < S_NR; k++) {
        s[k] = 0;
        bpf_map_lookup_elem(fd, &k, &s[k]);
    }
}

/* hist mode: copy the eBPF histogram into hist[][] */
static void read_hist(struct a1_trace_bpf *skel)
{
    int fd = bpf_map__fd(skel->maps.hist);
    for (unsigned int st = 0; st < A1_NSTAGE; st++)
        for (unsigned int b = 0; b < A1_NBUCKET; b++) {
            unsigned int k = st * A1_NBUCKET + b;
            unsigned long long v = 0;
            bpf_map_lookup_elem(fd, &k, &v);
            hist[st][b] = v;
        }
}

static unsigned long long count_inflight(struct a1_trace_bpf *skel)
{
    int fd = bpf_map__fd(skel->maps.inflight);
    unsigned long long key, next, n = 0;
    void *prev = NULL;

    while (bpf_map_get_next_key(fd, prev, &next) == 0) {
        n++;
        key = next;
        prev = &key;
    }
    return n;
}

/* lower bound of the bucket that holds the q-quantile */
static unsigned long long hist_quantile(int st, double q)
{
    unsigned long long total = 0, acc = 0;
    for (int b = 0; b < A1_NBUCKET; b++)
        total += hist[st][b];
    if (!total)
        return 0;
    for (int b = 0; b < A1_NBUCKET; b++) {
        acc += hist[st][b];
        if (acc >= q * total)
            return a1_bucket_lo(b);
    }
    return a1_bucket_lo(A1_NBUCKET - 1);
}

static int write_csv(const char *path)
{
    FILE *f = fopen(path, "w");
    if (!f) {
        fprintf(stderr, "cannot write %s: %s\n", path, strerror(errno));
        return -1;
    }
    fprintf(f, "stage,bucket,lo_ns,count\n");
    for (int st = 0; st < A1_NSTAGE; st++)
        for (int b = 0; b < A1_NBUCKET; b++)
            if (hist[st][b])
                fprintf(f, "%s,%d,%llu,%llu\n", stage_name[st], b,
                        a1_bucket_lo(b), hist[st][b]);
    fclose(f);
    return 0;
}

/* "kick,pop,push" -> P_* mask; 0 on error */
static unsigned int parse_probes(const char *list)
{
    static const struct { const char *name; unsigned int bit; } tab[] = {
        { "kick", P_KICK }, { "pop", P_POP }, { "submit", P_SUBMIT },
        { "done", P_DONE }, { "push", P_PUSH }, { "notify", P_NOTIFY },
    };
    char buf[256], *save = NULL;
    unsigned int mask = 0;

    snprintf(buf, sizeof(buf), "%s", list);
    for (char *tok = strtok_r(buf, ",", &save); tok;
         tok = strtok_r(NULL, ",", &save)) {
        size_t i;
        for (i = 0; i < sizeof(tab) / sizeof(tab[0]); i++)
            if (!strcmp(tok, tab[i].name))
                break;
        if (i == sizeof(tab) / sizeof(tab[0])) {
            fprintf(stderr, "unknown probe '%s'\n", tok);
            return 0;
        }
        mask |= tab[i].bit;
    }
    return mask;
}

static double now_sec(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

int main(int argc, char **argv)
{
    static const struct option opts[] = {
        { "qemu", required_argument, NULL, 'q' },
        { "duration", required_argument, NULL, 'd' },
        { "out", required_argument, NULL, 'o' },
        { "mode", required_argument, NULL, 'm' },
        { "sample", required_argument, NULL, 's' },
        { "probes", required_argument, NULL, 'p' },
        { "help", no_argument, NULL, 'h' },
        { 0 }
    };
    const char *qemu = NULL, *out = NULL;
    char qemu_abs[PATH_MAX];
    int duration = 0, c, err = 0, mode = 0, sample_n = 1;
    unsigned int probe_mask = P_ALL;
    struct a1_trace_bpf *skel = NULL;
    struct ring_buffer *rb = NULL;
    struct bpf_link *links[8] = { 0 };
    int nlinks = 0;

    while ((c = getopt_long(argc, argv, "q:d:o:m:s:p:h", opts, NULL)) != -1) {
        switch (c) {
        case 'q': qemu = optarg; break;
        case 'd': duration = atoi(optarg); break;
        case 'o': out = optarg; break;
        case 'm':
            if (!strcmp(optarg, "rb"))
                mode = 0;
            else if (!strcmp(optarg, "hist"))
                mode = 1;
            else {
                fprintf(stderr, "--mode must be rb or hist\n");
                return 1;
            }
            break;
        case 's':
            sample_n = atoi(optarg);
            if (sample_n < 1) {
                fprintf(stderr, "--sample must be >= 1\n");
                return 1;
            }
            break;
        case 'p':
            probe_mask = parse_probes(optarg);
            if (!probe_mask)
                return 1;
            break;
        case 'h': usage(argv[0]); return 0;
        default: usage(argv[0]); return 1;
        }
    }
    if (!qemu) {
        usage(argv[0]);
        return 1;
    }
    /* the uprobe path must be the exact file QEMU is started from */
    if (!realpath(qemu, qemu_abs)) {
        fprintf(stderr, "cannot resolve %s: %s\n", qemu, strerror(errno));
        return 1;
    }

    libbpf_set_print(libbpf_print_fn);
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    skel = a1_trace_bpf__open();
    if (!skel) {
        fprintf(stderr, "failed to open BPF skeleton\n");
        return 1;
    }
    skel->rodata->mode = mode;          /* must be set before load */
    skel->rodata->sample_n = sample_n;
    skel->rodata->probe_mask = probe_mask;

    struct {
        struct bpf_program *prog;
        const char *func;
        bool ret;
        unsigned int bit;
    } probes[] = {
        { skel->progs.on_kick, "virtio_queue_host_notifier_read", false, P_KICK },
        { skel->progs.on_pop_ret, "virtqueue_pop", true, P_POP },
        { skel->progs.on_submit_r, "blk_aio_preadv", false, P_SUBMIT },
        { skel->progs.on_submit_w, "blk_aio_pwritev", false, P_SUBMIT },
        { skel->progs.on_done, "virtio_blk_rw_complete", false, P_DONE },
        { skel->progs.on_push, "virtqueue_push", false, P_PUSH },
        { skel->progs.on_notify, "virtio_notify_irqfd_deferred_fn", false, P_NOTIFY },
    };
    const size_t nprobes = sizeof(probes) / sizeof(probes[0]);
    /* hooks not selected are neither loaded nor attached */
    for (size_t i = 0; i < nprobes; i++)
        if (!(probe_mask & probes[i].bit))
            bpf_program__set_autoload(probes[i].prog, false);

    err = a1_trace_bpf__load(skel);
    if (err) {
        fprintf(stderr, "failed to load BPF skeleton: %d\n", err);
        goto out;
    }

    if (mode == 0) {
        rb = ring_buffer__new(bpf_map__fd(skel->maps.events), handle_event,
                              NULL, NULL);
        if (!rb) {
            err = -errno;
            fprintf(stderr, "failed to create ring buffer: %s\n",
                    strerror(errno));
            goto out;
        }
    }

    for (size_t i = 0; i < nprobes; i++) {
        if (!(probe_mask & probes[i].bit))
            continue;
        LIBBPF_OPTS(bpf_uprobe_opts, uo, .func_name = probes[i].func,
                    .retprobe = probes[i].ret);
        struct bpf_link *l = bpf_program__attach_uprobe_opts(
            probes[i].prog, -1, qemu_abs, 0, &uo);
        if (!l) {
            err = -errno;
            fprintf(stderr, "attach %s failed: %s\n", probes[i].func,
                    strerror(errno));
            goto out;
        }
        links[nlinks++] = l;
        printf("attached: %-32s %s\n", probes[i].func,
               probes[i].ret ? "(uretprobe)" : "(uprobe)");
    }
    printf("qemu: %s\n", qemu_abs);
    printf("mode: %s   sample: 1/%d   probes: %d   out: %s\n",
           mode ? "hist" : "ringbuf", sample_n, __builtin_popcount(probe_mask),
           out ? out : "(none)");
    printf("waiting for I/O ... (Ctrl+C to stop)\n");
    fflush(stdout);

    unsigned long long s[S_NR], p[S_NR] = { 0 };
    double t0 = now_sec();
    int sec = 0;
    while (!exiting) {
        if (rb) {
            int r = ring_buffer__poll(rb, 100 /* ms */);
            if (r < 0 && r != -EINTR) {
                fprintf(stderr, "ring_buffer__poll failed: %d\n", r);
                err = r;
                break;
            }
        } else {
            usleep(100 * 1000);
        }
        if (now_sec() - t0 < sec + 1)
            continue;
        sec++;
        read_stats(skel, s);
        unsigned long long dm = s[S_MATCHED] - p[S_MATCHED];
        unsigned long long dn = s[S_P2N_N] - p[S_P2N_N];
#define D(i) (s[i] - p[i])
        printf("t=%4ds push=%llu matched=%llu ev=%llu drop=%llu | avg ns: "
               "k2p=%llu p2s=%llu s2d=%llu d2p=%llu p2n=%llu (+%llu/s)\n",
               sec, s[S_PUSH], s[S_MATCHED], ev_req, s[S_RB_DROP],
               dm ? D(S_SUM_K2P) / dm : 0, dm ? D(S_SUM_P2S) / dm : 0,
               dm ? D(S_SUM_S2D) / dm : 0, dm ? D(S_SUM_D2P) / dm : 0,
               dn ? D(S_SUM_P2N) / dn : 0, dm);
#undef D
        fflush(stdout);
        memcpy(p, s, sizeof(s));
        if (duration > 0 && sec >= duration)
            break;
    }
    if (rb)
        ring_buffer__consume(rb);   /* drain what is left */
    else
        read_hist(skel);

    read_stats(skel, s);
    unsigned long long m = s[S_MATCHED] ? s[S_MATCHED] : 1;
    unsigned long long n = s[S_P2N_N] ? s[S_P2N_N] : 1;
    unsigned long long sum4 = s[S_SUM_K2P] + s[S_SUM_P2S] + s[S_SUM_S2D] +
                              s[S_SUM_D2P];
    unsigned long long mean[A1_NSTAGE] = {
        s[S_SUM_K2P] / m, s[S_SUM_P2S] / m, s[S_SUM_S2D] / m,
        s[S_SUM_D2P] / m, s[S_SUM_P2N] / n,
    };
    double pops = s[S_POP] ? (double)s[S_POP] : 1.0;

    printf("FINAL push=%llu pop=%llu matched=%llu partial=%llu bad=%llu "
           "inflight_left=%llu\n",
           s[S_PUSH], s[S_POP], s[S_MATCHED], s[S_PARTIAL], s[S_BAD],
           count_inflight(skel));
    printf("FINAL kick=%llu (%.3f/req) notify=%llu (%.3f/req) "
           "p2n_samples=%llu\n",
           s[S_KICK], s[S_KICK] / pops, s[S_NOTIFY], s[S_NOTIFY] / pops,
           s[S_P2N_N]);
    if (mode == 0) {
        printf("FINAL ringbuf: req_events=%llu (matched=%llu) notify_events=%llu "
               "(p2n_samples=%llu) drop=%llu bad_events=%llu\n",
               ev_req, s[S_MATCHED], ev_notify, s[S_P2N_N], s[S_RB_DROP],
               ev_bad);
    } else {
        unsigned long long hk = 0, hn = 0;
        for (int st = ST_K2P; st <= ST_D2P; st++) {   /* largest req stage */
            unsigned long long c2 = 0;
            for (int b = 0; b < A1_NBUCKET; b++)
                c2 += hist[st][b];
            if (c2 > hk)
                hk = c2;
        }
        for (int b = 0; b < A1_NBUCKET; b++)
            hn += hist[ST_P2N][b];
        printf("FINAL hist: req_samples=%llu (matched=%llu) notify_samples=%llu "
               "(p2n_samples=%llu)\n", hk, s[S_MATCHED], hn, s[S_P2N_N]);
    }
    printf("FINAL sample 1/%d: matched/pop = %.4f (expect ~%.4f)\n",
           sample_n, s[S_MATCHED] / pops, 1.0 / sample_n);
    if ((probe_mask & (P_KICK | P_POP | P_SUBMIT | P_DONE | P_PUSH)) ==
        (P_KICK | P_POP | P_SUBMIT | P_DONE | P_PUSH))
        printf("FINAL check: sum(k2p..d2p)-total = %lld ns\n",
               (long long)(sum4 - s[S_SUM_TOTAL]));
    else
        printf("FINAL check: n/a (not all request hooks attached)\n");
    printf("FINAL %-4s %10s %12s %12s %12s\n", "stg", "count", "mean_ns",
           "p50_lo_ns", "p99_lo_ns");
    for (int st = 0; st < A1_NSTAGE; st++) {
        unsigned long long cnt = 0;
        for (int b = 0; b < A1_NBUCKET; b++)
            cnt += hist[st][b];
        printf("FINAL %-4s %10llu %12llu %12llu %12llu\n", stage_name[st],
               cnt, mean[st], hist_quantile(st, 0.50), hist_quantile(st, 0.99));
    }
    if (out) {
        if (write_csv(out) == 0)
            printf("FINAL wrote %s\n", out);
        else
            err = -1;
    }

out:
    ring_buffer__free(rb);
    for (int i = 0; i < nlinks; i++)
        bpf_link__destroy(links[i]);
    a1_trace_bpf__destroy(skel);
    return err ? 1 : 0;
}
