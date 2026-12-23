// SPDX-License-Identifier: GPL-2.0
/* Deterministic fixture for attach, order and sampling tests. No VM needed.
 * Batches of four complete in reverse order. Two queues alternate by batch. */
#include "common.h"
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <stdint.h>
#define SITE __attribute__((noinline,used))
static volatile unsigned long keep;
static unsigned long reqs[4],q[2];
SITE void virtio_queue_host_notifier_read(void *n) { keep+=(uintptr_t)n; }
SITE void *virtqueue_pop(void *vq,size_t i) { keep+=(uintptr_t)vq; return i<4 ? &reqs[i] : NULL; }
SITE void blk_aio_preadv(void *a,long b,void *c,int d,void *e,void *p) { keep+=(uintptr_t)p; }
SITE void blk_aio_pwritev(void *a,long b,void *c,int d,void *e,void *p) { keep+=(uintptr_t)p; }
SITE void virtio_blk_rw_complete(void *p,int ret) { keep+=(uintptr_t)p; }
SITE void virtqueue_push(void *vq,void *p,unsigned len) { keep+=(uintptr_t)p; }
SITE void virtio_notify_irqfd_deferred_fn(void *vq) { keep+=(uintptr_t)vq; }
static int check_order(const char *name) {
    uint64_t r[7];
    FILE *f=fopen(name,"rb");
    if (!f) return 1;
    for (unsigned i=0;i<128;i++) {
        for (int j=3;j>=0;j--) {
            if (fread(r,1,sizeof(r),f)!=sizeof(r) || r[0]!=EV_REQ || r[1]!=i*4+j ||
                !r[2] || r[2]>r[3] || r[3]>r[4] || r[4]>r[5] || r[5]>r[6]) { fprintf(stderr,"unexpected request in batch %u at index %d\n",i,j); return 1; }
        }
        if (fread(r,1,sizeof(r),f)!=sizeof(r) || r[0]!=EV_NOTIFY || r[1]!=i ||
            !r[2] || r[2]>r[3]) { fprintf(stderr,"unexpected notify in batch %u\n",i); return 1; }
    }
    if (fgetc(f)!=EOF || ferror(f) || fclose(f)) return 1;
    puts("PASS capture: 512 reverse-order requests + 128 notifications");
    return 0;
}
int main(int argc,char **argv) {
    if (argc==3 && !strcmp(argv[1],"--check")) return check_order(argv[2]);
    for (int i=0;i<128;i++) {
        void *v=&q[i%2], *a[4];
        virtio_queue_host_notifier_read(v);
        for (int j=0;j<4;j++) {
            a[j]=virtqueue_pop(v,j);
            if (i&1) blk_aio_preadv(NULL,0,NULL,0,NULL,a[j]);
            else blk_aio_pwritev(NULL,0,NULL,0,NULL,a[j]);
        }
        if (virtqueue_pop(v,4)!=NULL) return 2;
        for (int j=3;j>=0;j--) {
            virtio_blk_rw_complete(a[j],0);
            virtqueue_push(v,a[j],0);
        }
        virtio_notify_irqfd_deferred_fn(v);
    }
    return 0;
}
