/*
 * Single-producer / single-consumer float ring buffer used to stream synthesized
 * audio from the engine thread to an Audio Unit render block without locks.
 */
#pragma once

#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    float *data;
    size_t capacity;              /* power of two */
    _Atomic size_t head;          /* total frames written */
    _Atomic size_t tail;          /* total frames read */
    _Atomic int finished;         /* producer is done */
} CVAudioRing;

static inline CVAudioRing *cv_ring_create(size_t min_capacity) {
    CVAudioRing *r = (CVAudioRing *)calloc(1, sizeof *r);
    size_t cap = 1;
    while (cap < min_capacity) cap <<= 1;
    r->data = (float *)calloc(cap, sizeof(float));
    r->capacity = cap;
    return r;
}

static inline void cv_ring_destroy(CVAudioRing *r) {
    if (!r) return;
    free(r->data);
    free(r);
}

static inline size_t cv_ring_space(CVAudioRing *r) {
    return r->capacity - (atomic_load_explicit(&r->head, memory_order_relaxed) -
                          atomic_load_explicit(&r->tail, memory_order_acquire));
}

static inline size_t cv_ring_available(CVAudioRing *r) {
    return atomic_load_explicit(&r->head, memory_order_acquire) - atomic_load_explicit(&r->tail, memory_order_relaxed);
}

/* producer: writes up to n frames, returns frames written */
static inline size_t cv_ring_write(CVAudioRing *r, const float *src, size_t n) {
    size_t space = cv_ring_space(r);
    if (n > space) n = space;
    size_t h = atomic_load_explicit(&r->head, memory_order_relaxed);
    for (size_t i = 0; i < n; i++) r->data[(h + i) & (r->capacity - 1)] = src[i];
    atomic_store_explicit(&r->head, h + n, memory_order_release);
    return n;
}

/* consumer: reads up to n frames, returns frames read */
static inline size_t cv_ring_read(CVAudioRing *r, float *dst, size_t n) {
    size_t avail = cv_ring_available(r);
    if (n > avail) n = avail;
    size_t t = atomic_load_explicit(&r->tail, memory_order_relaxed);
    for (size_t i = 0; i < n; i++) dst[i] = r->data[(t + i) & (r->capacity - 1)];
    atomic_store_explicit(&r->tail, t + n, memory_order_release);
    return n;
}

static inline void cv_ring_finish(CVAudioRing *r) { atomic_store_explicit(&r->finished, 1, memory_order_release); }
static inline int cv_ring_is_finished(CVAudioRing *r) { return atomic_load_explicit(&r->finished, memory_order_acquire); }
