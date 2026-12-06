// SPDX-License-Identifier: GPL-2.0
/*
 * A1 trace loader - step 6.2: pop + push, total pop->push time.
 *
 *   kernel uprobe : sudo ./a1_trace --qemu <qemu-system-x86_64>
 *   bpftime       : sudo bpftime -i ~/.bpftime load ./a1_trace --qemu <...>
 */
#include <errno.h>
#include <getopt.h>
#include <limits.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <bpf/libbpf.h>
#include <bpf/bpf.h>
#include "a1_trace.skel.h"

/* must match a1_trace.bpf.c */
enum { S_PUSH, S_POP, S_MATCHED, S_SUM_NS, S_BAD, S_MAX_NS, S_NR };

static volatile sig_atomic_t exiting;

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
            "usage: %s --qemu <path to qemu-system-x86_64> [--duration SEC]\n"
            "  --duration 0 (default) = run until Ctrl+C\n",
            prog);
}

static void read_stats(struct a1_trace_bpf *skel, unsigned long long *s)
{
    int fd = bpf_map__fd(skel->maps.stats);
    for (unsigned int k = 0; k < S_NR; k++) {
        s[k] = 0;
        bpf_map_lookup_elem(fd, &k, &s[k]);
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

int main(int argc, char **argv)
{
    static const struct option opts[] = {
        { "qemu", required_argument, NULL, 'q' },
        { "duration", required_argument, NULL, 'd' },
        { "help", no_argument, NULL, 'h' },
        { 0 }
    };
    const char *qemu = NULL;
    char qemu_abs[PATH_MAX];
    int duration = 0, c, err = 0;
    struct a1_trace_bpf *skel = NULL;
    struct bpf_link *links[8] = { 0 };
    int nlinks = 0;

    while ((c = getopt_long(argc, argv, "q:d:h", opts, NULL)) != -1) {
        switch (c) {
        case 'q': qemu = optarg; break;
        case 'd': duration = atoi(optarg); break;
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

    skel = a1_trace_bpf__open_and_load();
    if (!skel) {
        fprintf(stderr, "failed to open/load BPF skeleton\n");
        return 1;
    }

    struct {
        struct bpf_program *prog;
        const char *func;
        bool ret;
    } probes[] = {
        { skel->progs.on_pop_ret, "virtqueue_pop", true },
        { skel->progs.on_push, "virtqueue_push", false },
    };
    for (size_t i = 0; i < sizeof(probes) / sizeof(probes[0]); i++) {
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
        printf("attached: %-16s %s\n", probes[i].func,
               probes[i].ret ? "(uretprobe)" : "(uprobe)");
    }
    printf("qemu: %s\n", qemu_abs);
    printf("waiting for I/O ... (Ctrl+C to stop)\n");
    fflush(stdout);

    unsigned long long s[S_NR], p[S_NR] = { 0 };
    for (int sec = 1; !exiting; sec++) {
        sleep(1);
        read_stats(skel, s);
        unsigned long long dm = s[S_MATCHED] - p[S_MATCHED];
        unsigned long long avg = dm ? (s[S_SUM_NS] - p[S_SUM_NS]) / dm : 0;
        printf("t=%4ds  push=%llu  pop=%llu  matched=%llu  bad=%llu  "
               "avg_pop2push=%lluns (+%llu/s)\n",
               sec, s[S_PUSH], s[S_POP], s[S_MATCHED], s[S_BAD], avg, dm);
        fflush(stdout);
        memcpy(p, s, sizeof(s));
        if (duration > 0 && sec >= duration)
            break;
    }

    read_stats(skel, s);
    printf("FINAL push=%llu pop=%llu matched=%llu bad=%llu inflight_left=%llu\n",
           s[S_PUSH], s[S_POP], s[S_MATCHED], s[S_BAD], count_inflight(skel));
    printf("FINAL pop2push avg=%lluns max=%lluns\n",
           s[S_MATCHED] ? s[S_SUM_NS] / s[S_MATCHED] : 0, s[S_MAX_NS]);

out:
    for (int i = 0; i < nlinks; i++)
        bpf_link__destroy(links[i]);
    a1_trace_bpf__destroy(skel);
    return err ? 1 : 0;
}
