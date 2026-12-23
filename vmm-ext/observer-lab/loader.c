// SPDX-License-Identifier: GPL-2.0
/* Keep the libbpf flow of A1. Control files live in the private per-run cwd.
 * Acknowledgements are renamed into place only after the data is complete. */
#define _GNU_SOURCE
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include <errno.h>
#include <inttypes.h>
#include <limits.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include "common.h"

#define STRING_ITEM(x) #x,
static const char *keys[C_NR]={COUNTERS(STRING_ITEM)};
static const struct point { const char *fn, *symbol; bool ret; } points[]={
    {"on_kick","virtio_queue_host_notifier_read",false},
    {"on_pop_in","virtqueue_pop",false}, /* MQ only */
    {"on_pop_ret","virtqueue_pop",true},
    {"on_submit_r","blk_aio_preadv",false},
    {"on_submit_w","blk_aio_pwritev",false},
    {"on_done","virtio_blk_rw_complete",false},
    {"on_push","virtqueue_push",false},
    {"on_notify","virtio_notify_irqfd_deferred_fn",false}
};
#define LEN(a) (sizeof(a)/sizeof((a)[0]))
static struct bpf_link *links[LEN(points)];
static struct bpf_object *obj;
static struct ring_buffer *rb;
static FILE *raw;
static word bins[OE_STAGES][OE_NBUCKET];
static word nreq,nnotify,ninvalid,written,limit;
static int stats_fd,hist_fd,in_fd,g_fd,ring_mode,capture,micro;
static volatile sig_atomic_t stop;

static void sig(int x) { (void)x; stop=1; }
static int fail(const char *s) { fprintf(stderr,"loader: %s (%s)\n",s,strerror(errno)); return -1; }
static word now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC,&t);
    return (word)t.tv_sec*1000000000ULL+t.tv_nsec;
}
static int event(void *ctx, void *data, size_t n) {
    (void)ctx;
    const struct rec *e=data;
    if (n!=sizeof(*e)) { ninvalid++; return 0; }
    const word *t=e->t;
    if (e->kind==EV_REQ && !a1_out_of_order(t[0],t[1],t[2],t[3],t[4])) {
        nreq++;
        for (int i=0;i<4;i++) bins[i][oe_bucket(t[i+1]-t[i])]++;
        bins[OE_TOTAL][oe_bucket(t[4]-t[0])]++;
    } else if (e->kind==EV_NOTIFY && t[1]>=t[0]) {
        nnotify++;
        bins[ST_P2N][oe_bucket(t[1]-t[0])]++;
    } else { ninvalid++; return 0; }
    if (raw) {
        if (written>=limit) { errno=EFBIG; return fail("capture record cap reached"); }
        if (fwrite(e,sizeof(*e),1,raw)!=1) return fail("window.bin write");
        written++;
    }
    return 0;
}
static int read_array(int fd,word *buf,unsigned count) {
    for (unsigned k=0;k<count;k++)
        if (bpf_map_lookup_elem(fd,&k,&buf[k])) return fail("array lookup");
    return 0;
}
static int ack(const char *path) {
    FILE *f=fopen("ack.tmp","w");
    if (!f || fprintf(f,"%llu\n",now())<0 || fclose(f) || rename("ack.tmp",path))
        return fail("acknowledgement");
    return 0;
}
static int snapshot(const char *path,int edge) {
    word s[C_NR],again[C_NR],h[OE_STAGES][OE_NBUCKET]={0};
    word begin=now(),key=0;
    if (rb && ring_buffer__consume(rb)<0) return fail("drain");
    if (read_array(stats_fd,s,C_NR)) return -1;
    if (ring_mode) memcpy(h,bins,sizeof(h));
    else if (read_array(hist_fd,&h[0][0],OE_STAGES*OE_NBUCKET)) return -1;
    if (edge && !micro) {
        errno=0;
        if (bpf_map_get_next_key(in_fd,NULL,&key)==0) {
            fprintf(stderr,"in-flight request at %s\n",path);
            return -1;
        }
        if (errno!=ENOENT && errno!=0) return fail("checking inflight");
    }
    if (rb && ring_buffer__consume(rb)<0) return fail("second drain");
    if (read_array(stats_fd,again,C_NR)) return -1;
    /* AHCI may be busy, but there must be no test disk work at the cut. */
    for (int i=0;i<C_NR;i++)
        if (i!=C_sub_r && i!=C_sub_w && again[i]!=s[i]) {
            fprintf(stderr,"non-quiescent boundary %s: %s\n",path,keys[i]); return -1;
        }
    if (rb && (nreq!=s[C_matched] && !s[C_drop])) return fail("request drain mismatch");
    if (rb && !s[C_drop] && nnotify!=s[C_nsample]) return fail("notify drain mismatch");
    FILE *f=fopen("snapshot.tmp","w");
    if (!f) return fail("snapshot");
    fprintf(f,"begin_ns %llu\nend_ns %llu\n",begin,now());
    for (int i=0;i<C_NR;i++) fprintf(f,"%s %llu\n",keys[i],s[i]);
    fprintf(f,"ev_req %llu\nev_notify %llu\nev_bad %llu\nwritten %llu\n",
            nreq,nnotify,ninvalid,written);
    for (int st=0;st<OE_STAGES;st++)
        for (int b=0;b<OE_NBUCKET;b++)
            if (h[st][b]) fprintf(f,"h%d_%d %llu\n",st,b,h[st][b]);
    if (ferror(f) || fclose(f) || rename("snapshot.tmp",path)) return fail("snapshot finish");
    return 0;
}
static int wait_for(const char *file) {
    while (!stop && access(file,F_OK)) {
        if (errno!=ENOENT) return fail("control file");
        if (rb) {
            int r=ring_buffer__poll(rb,20);
            if (r<0 && r!=-EINTR) return fail("ring poll");
        } else usleep(20000);
    }
    return stop ? -1 : 0;
}
static int run(char **a) {
    const char *mode=a[3];
    bool agent=!strcmp(mode,"agent"),mq=!strcmp(mode,"mq");
    ring_mode=!strcmp(mode,"ring");
    capture=!strcmp(mode,"capture");
    micro=agent || !strcmp(mode,"empty") || !strcmp(mode,"clock") ||
          !strcmp(mode,"hit") || !strcmp(mode,"miss");
    /* Only micro programs and counted companions can contain the seeded key. */
    micro |= !strcmp(mode,"counthit") || !strcmp(mode,"countmiss");
    limit=strtoull(a[4],NULL,10);
    char qemu[PATH_MAX];
    if (!realpath(a[2],qemu)) return fail("QEMU binary");
    obj=bpf_object__open_file(a[1],NULL);
    if (!obj || libbpf_get_error(obj)) { obj=NULL; return fail("open BPF object"); }
    if (bpf_object__load(obj)) return fail("load BPF object");
    stats_fd=bpf_object__find_map_fd_by_name(obj,"stats");
    hist_fd=bpf_object__find_map_fd_by_name(obj,"hist");
    in_fd=bpf_object__find_map_fd_by_name(obj,"inflight");
    g_fd=bpf_object__find_map_fd_by_name(obj,"g");
    if (stats_fd<0 || hist_fd<0 || in_fd<0 || g_fd<0) return fail("map FDs");
    if (micro) {
        word k=1;
        struct oe_req seed={.seq=23},readback={0};
        if (bpf_map_update_elem(in_fd,&k,&seed,BPF_ANY) ||
            bpf_map_lookup_elem(in_fd,&k,&readback) || readback.seq!=23)
            return fail("seed hash hit");
        k=2;
        if (!bpf_map_lookup_elem(in_fd,&k,&readback)) return fail("seed hash miss");
    }
    if (ring_mode || capture) {
        int fd=bpf_object__find_map_fd_by_name(obj,"events");
        rb=ring_buffer__new(fd,event,NULL,NULL);
        if (!rb) return fail("ring buffer");
    }
    size_t nl=0;
    for (size_t i=0;i<LEN(points) && !agent;i++) {
        const struct point *p=points+i;
        if (mq ? (strcmp(p->fn,"on_pop_in") && strcmp(p->fn,"on_pop_ret") &&
                  strcmp(p->fn,"on_push")) : !strcmp(p->fn,"on_pop_in")) continue;
        struct bpf_program *prog=bpf_object__find_program_by_name(obj,p->fn);
        if (!prog) return fail(p->fn);
        LIBBPF_OPTS(bpf_uprobe_opts, opt, .func_name=p->symbol,.retprobe=p->ret);
        struct bpf_link *l=bpf_program__attach_uprobe_opts(prog,-1,qemu,0,&opt);
        if (!l || libbpf_get_error(l)) return fail(p->symbol);
        links[nl++]=l;
        fprintf(stderr,"attached %s %s\n",p->fn,p->symbol);
    }
    if (nl!=(agent ? 0u : mq ? 3u : 7u)) return fail("link count");
    fprintf(stderr,"ready mode=%s links=%zu\n",mode,nl);
    if (ack("ready") || wait_for("begin.req") || snapshot("before.txt",1)) return -1;
    /* Remove any unmatched warm-up notification and kick before the next fio.
     * Sequence counters deliberately continue, so the online phase is known. */
    if (!micro && !mq) {
        word zero=0;
        for (unsigned k=LAST_KICK;k<=LAST_PUSH;k++)
            if (bpf_map_update_elem(g_fd,&k,&zero,BPF_ANY)) return fail("clear boundary");
    }
    if (capture) {
        raw=fopen("window.bin","wb");
        if (!raw) return fail("create capture");
        setvbuf(raw,NULL,_IOFBF,1024*1024);
    }
    if (ack("begin.ok") || wait_for("end.req") || snapshot("after.txt",1)) return -1;
    if (raw) {
        int err=fclose(raw); raw=NULL;
        if (err) return fail("close capture");
    }
    if (ack("end.ok") || wait_for("finish.req") || snapshot("whole.txt",0)) return -1;
    return ack("finish.ok");
}
int main(int argc,char **argv) {
    if (argc!=5) {
        fputs("usage: loader object qemu mode max_records\n",stderr); return 2;
    }
    signal(SIGINT,sig); signal(SIGTERM,sig);
    int rc=run(argv);
    if (raw) fclose(raw);
    if (rb) ring_buffer__free(rb);
    for (size_t i=0;i<LEN(links);i++) if (links[i]) bpf_link__destroy(links[i]);
    if (obj) bpf_object__close(obj);
    return rc ? 1 : 0;
}

