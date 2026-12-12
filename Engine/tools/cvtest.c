/* cvtest: robustness checks for the recompiled engine (stop, reuse, determinism). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "ClassicVocalizer.h"

typedef struct { int16_t *buf; size_t n, cap, stop_after; } Cap;

static int on_audio(void *ctx, const int16_t *s, size_t n) {
    Cap *c = ctx;
    if (c->n + n > c->cap) { c->cap = (c->n + n) * 2; c->buf = realloc(c->buf, c->cap * 2); }
    memcpy(c->buf + c->n, s, n * 2);
    c->n += n;
    return c->stop_after && c->n >= c->stop_after;
}

static size_t to16(const char *s, uint16_t *u) { size_t k = 0; while (*s) u[k++] = (unsigned char)*s++; return k; }

static Cap speak(CVEngine *e, const char *text, size_t stop_after) {
    uint16_t u[4096];
    size_t n = to16(text, u);
    Cap c = {0};
    c.stop_after = stop_after;
    if (cv_engine_speak(e, u, n, on_audio, NULL, &c) != 0) {
        fprintf(stderr, "speak failed: %s\n", cv_engine_last_error(e));
        exit(1);
    }
    return c;
}

int main(int argc, char **argv) {
    char err[512];
    CVEngine *e = cv_engine_create(argv[1], argv[2], argv[3], err, sizeof err);
    if (!e) { fprintf(stderr, "%s\n", err); return 1; }
    const char *longtext = "This is a long sentence that keeps going so that we can interrupt it in the middle. "
                           "It has several clauses, some numbers like 42 and 1999, and a second sentence too. "
                           "Finally a third sentence ends the paragraph.";
    Cap ref = speak(e, "Short sentence number one.", 0);
    Cap full = speak(e, longtext, 0);
    printf("full: %.2fs\n", full.n / 16000.0);
    clock_t t0 = clock();
    Cap stopped = speak(e, longtext, 16000);
    printf("stopped after %.2fs of audio (callback asked at 1.00s) in %.3fs cpu\n", stopped.n / 16000.0,
           (double)(clock() - t0) / CLOCKS_PER_SEC);
    int prefix_ok = memcmp(stopped.buf, full.buf, 16000 * 2) == 0;
    printf("stopped output is prefix of full output: %s\n", prefix_ok ? "yes" : "NO");
    Cap again = speak(e, "Short sentence number one.", 0);
    int same = again.n == ref.n && memcmp(again.buf, ref.buf, ref.n * 2) == 0;
    printf("speak after stop identical to earlier output: %s\n", same ? "yes" : "NO");
    int fails = !prefix_ok || !same;
    t0 = clock();
    for (int i = 0; i < 300; i++) {
        Cap x = speak(e, (i % 3) ? "Short sentence number one." : longtext, (i % 5 == 0) ? 8000 : 0);
        if ((i % 3) && (i % 5) && (x.n != ref.n || memcmp(x.buf, ref.buf, ref.n * 2))) { printf("iteration %d differs\n", i); fails++; }
        free(x.buf);
    }
    printf("300 utterances (some interrupted) in %.2fs cpu, %s\n", (double)(clock() - t0) / CLOCKS_PER_SEC,
           fails ? "FAILURES" : "all consistent");
    CVEngine *e2 = cv_engine_create(argv[1], argv[2], "ja-JP", err, sizeof err);
    Cap j = speak(e2, "Hello", 0);
    Cap after = speak(e, "Short sentence number one.", 0);
    printf("two engines side by side: %s\n", (e2 && j.n && after.n == ref.n) ? "ok" : "FAIL");
    cv_engine_destroy(e2);
    cv_engine_destroy(e);
    return fails ? 1 : 0;
}
