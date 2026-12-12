/* cvsay: command-line test driver for the recompiled engines.
 * usage: cvsay <voiced> <TTSResources> <locale> <text> <out.wav> [rate pitch volume]
 *        rate and pitch are multipliers of normal (1 = unchanged), volume is 0..100
 * The generation (ios4 ... ios7) is taken from $CVSAY_GEN, default ios4. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "ClassicVocalizer.h"

typedef struct { FILE *f; size_t samples; int markers; } Out;

static int on_audio(void *ctx, const int16_t *s, size_t n) {
    Out *o = ctx;
    fwrite(s, 2, n, o->f);
    o->samples += n;
    return 0;
}

static void on_marker(void *ctx, const CVMarker *m) {
    Out *o = ctx;
    if (m->type == CVMarkerWord && getenv("CVSAY_MARKERS"))
        fprintf(stderr, "word @%u+%u sample %llu\n", m->text_offset, m->text_length, (unsigned long long)m->sample_offset);
    o->markers++;
}

static void put32(unsigned char *p, unsigned v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }

int main(int argc, char **argv) {
    if (argc < 6) {
        fprintf(stderr, "usage: %s <voiced> <TTSResources> <locale> <text> <out.wav> [rate pitch volume]\n", argv[0]);
        return 2;
    }
    char err[512];
    clock_t t0 = clock();
    char *extra = NULL;
    if (getenv("CVSAY_RULES")) {
        FILE *rf = fopen(getenv("CVSAY_RULES"), "rb");
        if (rf) {
            fseek(rf, 0, SEEK_END); long rn = ftell(rf); fseek(rf, 0, SEEK_SET);
            extra = calloc(1, (size_t)rn + 1);
            if (fread(extra, 1, (size_t)rn, rf) != (size_t)rn) { free(extra); extra = NULL; }
            fclose(rf);
        }
    }
    const char *gen = getenv("CVSAY_GEN") ? getenv("CVSAY_GEN") : CV_GENERATION_IOS4;
    CVEngine *e;
    if (getenv("CVSAY_VOICE_DIR")) {
        /* a voice outside a TTSResources tree: $CVSAY_VOICE_DIR plus <TTSResources>/common */
        char common[2048];
        snprintf(common, sizeof common, "%s/common", argv[2]);
        e = cv_engine_create_dirs(gen, argv[1], getenv("CVSAY_VOICE_DIR"), common, argv[3],
                                  extra, err, sizeof err);
    } else {
        e = cv_engine_create_gen(gen, argv[1], argv[2], argv[3], extra, err, sizeof err);
    }
    if (!e) { fprintf(stderr, "create failed: %s\n", err); return 1; }
    double tinit = (double)(clock() - t0) / CLOCKS_PER_SEC;
    if (argc >= 9) {
        /* rate and pitch as multipliers of normal (1 = unchanged), volume 0..100 */
        cv_engine_set_prosody_scaled(e, atof(argv[6]), atof(argv[7]), atoi(argv[8]));
    }
    extern int cv_engine_set_param(CVEngine *, uint32_t, uint32_t);
#ifdef CV_TRACE
    void cv_trace_dump(unsigned count);
    void cv_trace_reset(void);
#endif
    if (getenv("CVSAY_PARAM")) {
        unsigned id, val;
        if (sscanf(getenv("CVSAY_PARAM"), "%u=%u", &id, &val) == 2)
            fprintf(stderr, "set param %u=%u -> %d\n", id, val, cv_engine_set_param(e, id, val));
    }

#ifdef CV_TRACE
    cv_trace_reset();
#endif
    /* UTF-8 -> UTF-16 */
    const unsigned char *s = (const unsigned char *)argv[4];
    size_t n = strlen(argv[4]);
    uint16_t *u = malloc((n + 1) * 2 * sizeof *u);
    size_t k = 0;
    for (size_t i = 0; i < n;) {
        unsigned cp = s[i];
        int len = cp < 0x80 ? 1 : cp < 0xe0 ? 2 : cp < 0xf0 ? 3 : 4;
        if (len > 1) cp &= (1u << (7 - len)) - 1;
        for (int j = 1; j < len && i + j < n; j++) cp = (cp << 6) | (s[i + j] & 0x3f);
        i += len;
        if (cp >= 0x10000) { cp -= 0x10000; u[k++] = 0xd800 | (cp >> 10); u[k++] = 0xdc00 | (cp & 0x3ff); }
        else u[k++] = cp;
    }

    Out o = {fopen(argv[5], "wb"), 0, 0};
    unsigned char hdr[44] = "RIFF\0\0\0\0WAVEfmt \x10\0\0\0\x01\0\x01\0\0\0\0\0\0\0\0\0\x02\0\x10\0data\0\0\0\0";
    fwrite(hdr, 1, 44, o.f);
    t0 = clock();
    int r = cv_engine_speak(e, u, k, on_audio, on_marker, &o);
#ifdef CV_TRACE
    cv_trace_dump(getenv("CVSAY_TRACE") ? (unsigned)atoi(getenv("CVSAY_TRACE")) : 200);
#endif
    double tsp = (double)(clock() - t0) / CLOCKS_PER_SEC;
    put32(hdr + 4, 36 + o.samples * 2);
    put32(hdr + 24, (unsigned)cv_engine_sample_rate(e));
    put32(hdr + 28, (unsigned)cv_engine_sample_rate(e) * 2);
    put32(hdr + 40, o.samples * 2);
    fseek(o.f, 0, SEEK_SET);
    fwrite(hdr, 1, 44, o.f);
    fclose(o.f);
    fprintf(stderr, "%s (%s): %s, %.2fs audio, %d markers, init %.3fs, synth %.3fs (%.0fx realtime)\n",
            cv_engine_voice_name(e), cv_engine_language_name(e), r ? cv_engine_last_error(e) : "ok",
            o.samples / 16000.0, o.markers, tinit, tsp, tsp > 0 ? (o.samples / 16000.0) / tsp : 0);
    cv_engine_destroy(e);
    return r ? 1 : 0;
}
