// SPDX-License-Identifier: GPL-2.0
/*
 * A1 trace loader - step 6.1: attach virtqueue_push and print the count.
 *
 *   kernel uprobe : sudo ./a1_trace --qemu <qemu-system-x86_64>
 *   bpftime       : sudo bpftime -i ~/.bpftime load ./a1_trace --qemu <...>
 */
#include <errno.h>
#include <getopt.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <bpf/libbpf.h>
#include <bpf/bpf.h>
#include "a1_trace.skel.h"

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

static unsigned long long read_count(struct a1_trace_bpf *skel)
{
    unsigned int k = 0;
    unsigned long long v = 0;
    bpf_map_lookup_elem(bpf_map__fd(skel->maps.cnt), &k, &v);
    return v;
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
    struct bpf_link *link = NULL;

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

    LIBBPF_OPTS(bpf_uprobe_opts, uo, .func_name = "virtqueue_push",
                .retprobe = false);
    link = bpf_program__attach_uprobe_opts(skel->progs.on_push, -1,
                                           qemu_abs, 0, &uo);
    if (!link) {
        err = -errno;
        fprintf(stderr, "attach virtqueue_push failed: %s\n", strerror(errno));
        goto out;
    }
    printf("attached: virtqueue_push @ %s\n", qemu_abs);
    printf("waiting for I/O ... (Ctrl+C to stop)\n");
    fflush(stdout);

    unsigned long long prev = 0, now;
    for (int sec = 1; !exiting; sec++) {
        sleep(1);
        now = read_count(skel);
        printf("t=%4ds  push_total=%llu  (+%llu/s)\n", sec, now, now - prev);
        fflush(stdout);
        prev = now;
        if (duration > 0 && sec >= duration)
            break;
    }
    printf("FINAL push_total=%llu\n", read_count(skel));

out:
    bpf_link__destroy(link);
    a1_trace_bpf__destroy(skel);
    return err ? 1 : 0;
}
