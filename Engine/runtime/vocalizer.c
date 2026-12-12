/* ClassicVocalizer public API: drives the recompiled VE ("Vocalizer Embedded") API
 * the same way VoiceServices' VSVocalizer.c did in iOS 4. */
#include "ClassicVocalizer.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>

#include "vm.h"

#define VE_MSG_OUTBUFREQ  0x08u
#define VE_MSG_OUTBUFDONE 0x10u
#define VE_PARAM_SIZE     0x84u
#define VE_LANGINFO_SIZE  0x106u
#define VE_VOICEINFO_SIZE 0x282u
#define VE_MARKINFO_SIZE  0x24u
#define VE_ERR_STOPPED    0x80000807u   /* voiced treats this as success */

#define PCM_CAP   0x2000u
#define MRK_CAP   64u

struct CVEngine {
    VM *vm;
    const GuestImage *image;
    uint32_t hspeech[2];
    uint32_t hinst[2];
    uint32_t pcm_buf, mrk_buf, outdev;
    char voice[128];
    char language[128];
    char error[512];
    int sample_rate;
    /* active speak call */
    CVAudioCallback audio;
    CVMarkerCallback markers;
    void *ctx;
    uint64_t samples_out;
    int stop_requested;
    int stopped;
    int rules_status;   /* 0 none, 1 loaded, -1 failed */
    char langcode[8];   /* Nuance language code from broker.hdr, e.g. "ENU" */
};

/* Calls one of the engine's VE entry points; which address that is depends on the
 * generation of voiced this VM was made from (see rt.h's GuestImage). */
#define VE(name, n, ...) \
    vm_guest_call(vm, vm->image->api.name, n, (const uint32_t[]){__VA_ARGS__})

/* ------------------------------------------------------------------ helpers */

static char *read_file(const char *path, size_t *len) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    char *buf = malloc((size_t)n + 1);
    if (buf && fread(buf, 1, (size_t)n, f) != (size_t)n) { free(buf); buf = NULL; }
    fclose(f);
    if (buf) { buf[n] = 0; *len = (size_t)n; }
    return buf;
}

static uint32_t guest_blob(VM *vm, const void *data, size_t len) {
    uint32_t a = vm_malloc(vm, (uint32_t)len + 1);
    memcpy(gptr(vm, a), data, len);
    st8(vm->mem, a + (uint32_t)len, 0);
    return a;
}

/* ------------------------------------------------------------ out device */

static CVEngine *engine_of(CPU *c) { return (CVEngine *)c->vm->user; }

static void out_notify(CPU *c) {
    CVEngine *e = engine_of(c);
    uint8_t *m = c->mem;
    uint32_t msg = c->r[3];
    uint32_t ev = ld32(m, msg);
    uint32_t od = ld32(m, msg + 8);
    c->r[0] = 0;
    if (ev == VE_MSG_OUTBUFREQ && od) {
        st32(m, od + 4, PCM_CAP);
        st32(m, od + 8, e->pcm_buf);
        st32(m, od + 0xc, MRK_CAP * VE_MARKINFO_SIZE);
        st32(m, od + 0x10, e->mrk_buf);
    } else if (ev == VE_MSG_OUTBUFDONE && od) {
        uint32_t bytes = ld32(m, od + 4);
        uint32_t nmrk = ld32(m, od + 0xc);
        if (bytes > PCM_CAP) bytes = PCM_CAP;
        if (nmrk > MRK_CAP) nmrk = MRK_CAP;
        if (e->markers && !e->stopped) {
            for (uint32_t k = 0; k < nmrk; k++) {
                uint32_t r = e->mrk_buf + k * VE_MARKINFO_SIZE;
                uint32_t type = ld32(m, r + 4);
                if (type != CVMarkerSentence && type != CVMarkerWord && type != CVMarkerPhoneme) continue;
                CVMarker mk = {(CVMarkerType)type, ld32(m, r + 8) / 2, ld32(m, r + 12) / 2, ld32(m, r + 16)};
                e->markers(e->ctx, &mk);
            }
        }
        if (bytes && e->audio && !e->stopped) {
            int16_t tmp[PCM_CAP / 2];
            memcpy(tmp, m + e->pcm_buf, bytes);
            if (e->audio(e->ctx, tmp, bytes / 2)) e->stop_requested = 1;
            e->samples_out += bytes / 2;
        }
        if (e->stop_requested && !e->stopped) {
            e->stopped = 1;
            VM *vm = c->vm;
            VE(stop, 2, e->hinst[0], e->hinst[1]);
        }
    }
}

/* ------------------------------------------------------------------- create */

typedef struct {
    CVEngine *e;
    /* the two directories the broker is given: the voice's own files, and the shared
     * components every voice of that generation uses */
    const char *voice_dir, *common_dir;
    const char *label;                 /* for error messages, e.g. "en-US" */
    const char *extra_rules;
    int result;
} CreateArgs;

/* Appends `extra` (rettt rules, '#' comment lines dropped) to a voice's own rules, or wraps it in a
 * header for voices that shipped none. Returns a malloc'd string (caller frees) or NULL. */
static char *merge_rules(const char *own, const char *extra, const char *langcode, size_t *out_len) {
    size_t cap = (own ? strlen(own) : 0) + (extra ? strlen(extra) : 0) + 128;
    char *buf = malloc(cap);
    size_t n = 0;
    if (own) {
        n += (size_t)snprintf(buf, cap, "%s\n", own);
    } else if (extra && langcode[0]) {
        n += (size_t)snprintf(buf, cap, "[header]\nlanguage = %s\n\n[data]\n", langcode);
    } else {
        free(buf);
        return NULL;
    }
    for (const char *line = extra; line && *line;) {
        const char *end = strchr(line, '\n');
        size_t len = end ? (size_t)(end - line) : strlen(line);
        const char *p = line;
        while (p < line + len && (*p == ' ' || *p == '\t')) p++;
        if (p < line + len && *p != '#') {
            memcpy(buf + n, line, len);
            n += len;
            buf[n++] = '\n';
        }
        line = end ? end + 1 : NULL;
    }
    buf[n] = 0;
    *out_len = n;
    return buf;
}

static void set_error(CVEngine *e, const char *fmt, const char *a, uint32_t code) {
    snprintf(e->error, sizeof e->error, fmt, a, code);
}

static void do_create(VM *vm, void *p) {
    CreateArgs *a = p;
    CVEngine *e = a->e;
    char path[2048];
    const char *ldir = a->voice_dir, *cdir = a->common_dir;
    snprintf(path, sizeof path, "%s/broker.hdr", ldir);
    size_t len;
    char *hdr = read_file(path, &len);
    if (!hdr) { set_error(e, "missing %s (%u)", path, 0); a->result = -1; return; }

    /* broker object, as built by VoiceServices (FUN_00012a68):
     * { hdr, hdr_base, defaultvoice, fd, size, npaths, paths } */
    char *body = hdr;
    char defvoice[128] = "";
    if (strncmp(hdr, "defaultvoice:", 13) == 0) {
        char *nl = strchr(hdr, '\n');
        if (nl) {
            size_t n = (size_t)(nl - hdr - 13);
            if (n >= sizeof defvoice) n = sizeof defvoice - 1;
            memcpy(defvoice, hdr + 13, n);
            defvoice[n] = 0;
            body = nl + 1;
        }
    }
    const char *lc = strstr(body, "<langcode>");
    if (lc) {
        lc += 10;
        size_t k = 0;
        while (lc[k] && lc[k] != '<' && k < sizeof e->langcode - 1) { e->langcode[k] = lc[k]; k++; }
        e->langcode[k] = 0;
    }
    uint32_t g_hdr = guest_blob(vm, body, strlen(body));
    uint32_t g_dv = defvoice[0] ? vm_strdup(vm, defvoice) : 0;
    uint32_t g_ldir = vm_strdup(vm, ldir), g_cdir = vm_strdup(vm, cdir);
    const GuestImage *gi = vm->image;
    uint32_t broker = vm_malloc(vm, gi->broker_size);
    memset(gptr(vm, broker), 0, gi->broker_size);
    st32(vm->mem, broker + 0x00, g_hdr);                       /* header text */
    st32(vm->mem, broker + 0x04, g_hdr);                       /* cursor into it */
    st32(vm->mem, broker + 0x08, g_dv);                        /* default voice */
    st32(vm->mem, broker + 0x0c, 0xffffffffu);                 /* no file descriptor */
    st32(vm->mem, broker + 0x10, (uint32_t)strlen(body));
    st32(vm->mem, broker + 0x14, 2);                           /* two resource directories */
    if (gi->broker_inline_paths) {
        st32(vm->mem, broker + 0x18, g_ldir);
        st32(vm->mem, broker + 0x1c, g_cdir);
    } else {
        uint32_t paths = vm_malloc(vm, 8);
        st32(vm->mem, paths, g_ldir);
        st32(vm->mem, paths + 4, g_cdir);
        st32(vm->mem, broker + 0x18, paths);
    }
    free(hdr);

    /* VE_INSTALL */
    uint32_t inst = vm_malloc(vm, 0x2c);
    memset(gptr(vm, inst), 0, 0x2c);
    st16(vm->mem, inst, 0x520);
    st32(vm->mem, inst + 0x04, g_hdr);
    st32(vm->mem, inst + 0x08, vm->image->iface.heap);
    st32(vm->mem, inst + 0x10, vm->image->iface.crit);
    st32(vm->mem, inst + 0x18, vm->image->iface.stream);
    st32(vm->mem, inst + 0x1c, vm->image->iface.map);
    st32(vm->mem, inst + 0x20, broker);
    uint32_t hs = vm_malloc(vm, 8);
    uint32_t r = VE(initialize, 2, inst, hs);
    if (r) { set_error(e, "ve_ttsInitialize failed for %s (0x%08x)", a->label, r); a->result = -1; return; }
    e->hspeech[0] = ld32(vm->mem, hs);
    e->hspeech[1] = ld32(vm->mem, hs + 4);

    /* language + voice names */
    uint32_t cnt = vm_malloc(vm, 4);
    st32(vm->mem, cnt, 0);
    VE(get_language_list, 4, e->hspeech[0], e->hspeech[1], 0, cnt);
    uint32_t nl = ld16(vm->mem, cnt);
    if (!nl) { set_error(e, "no language in %s (%u)", a->label, 0); a->result = -1; return; }
    uint32_t langs = vm_malloc(vm, VE_LANGINFO_SIZE * nl);
    VE(get_language_list, 4, e->hspeech[0], e->hspeech[1], langs, cnt);
    strlcpy(e->language, (char *)gptr(vm, langs), sizeof e->language);
    st32(vm->mem, cnt, 0);
    VE(get_voice_list, 6, e->hspeech[0], e->hspeech[1], langs, 0, 0, cnt);
    uint32_t nv = ld16(vm->mem, cnt);
    if (nv) {
        uint32_t voices = vm_malloc(vm, VE_VOICEINFO_SIZE * nv);
        VE(get_voice_list, 6, e->hspeech[0], e->hspeech[1], langs, 0, voices, cnt);
        strlcpy(e->voice, (char *)gptr(vm, voices + 0x100), sizeof e->voice);
    }
    if (defvoice[0]) strlcpy(e->voice, defvoice, sizeof e->voice);

    /* instance */
    uint32_t ph = vm_malloc(vm, 8);
    r = VE(open, 6, e->hspeech[0], e->hspeech[1], 0, 0, ph, 0);
    if (r) { set_error(e, "ve_ttsOpen failed for %s (0x%08x)", a->label, r); a->result = -1; return; }
    e->hinst[0] = ld32(vm->mem, ph);
    e->hinst[1] = ld32(vm->mem, ph + 4);

    /* The 2010 voices run at 16 kHz; the iOS 5 and later ones are 22.05 kHz and reject
     * any other rate, so the engine is asked for each in turn and reports what it got. */
    static const struct { uint16_t param; int hz; } RATES[] = {{16, 16000}, {22, 22050}, {11, 11025}, {8, 8000}};
    uint32_t params = vm_malloc(vm, VE_PARAM_SIZE * 4);
    r = 0x80000000u;
    for (unsigned k = 0; k < sizeof RATES / sizeof *RATES; k++) {
        memset(gptr(vm, params), 0, VE_PARAM_SIZE * 4);
        st32(vm->mem, params, 7);                                  /* language */
        strlcpy((char *)gptr(vm, params + 4), e->language, 128);
        st32(vm->mem, params + VE_PARAM_SIZE, 8);                  /* voice */
        strlcpy((char *)gptr(vm, params + VE_PARAM_SIZE + 4), e->voice, 128);
        st32(vm->mem, params + 2 * VE_PARAM_SIZE, 1);              /* frequency */
        st16(vm->mem, params + 2 * VE_PARAM_SIZE + 4, RATES[k].param);
        st32(vm->mem, params + 3 * VE_PARAM_SIZE, 0xc);            /* type of char: UTF-16 */
        st16(vm->mem, params + 3 * VE_PARAM_SIZE + 4, 1);
        r = VE(set_param_list, 4, e->hinst[0], e->hinst[1], params, 4);
        if (!r) { e->sample_rate = RATES[k].hz; break; }
    }
    if (r) { set_error(e, "ve_ttsSetParamList failed for %s (0x%08x)", a->label, r); a->result = -1; return; }

    /* VoiceServices' text rewrite rules, plus Classic Vocalizer's additions */
    snprintf(path, sizeof path, "%s/user_rules.txt", ldir);
    char *own_rules = read_file(path, &len);
    char *rules = merge_rules(own_rules, a->extra_rules, e->langcode, &len);
    free(own_rules);
    if (rules) {
        uint32_t g_rules = guest_blob(vm, rules, len);
        uint32_t mime = vm_strdup(vm, "application/x-vocalizer-rettt+text");
        uint32_t hres = vm_malloc(vm, 8);
        uint32_t rr = VE(resource_load, 6, e->hinst[0], e->hinst[1], mime, (uint32_t)len, g_rules, hres);
        e->rules_status = rr ? -1 : 1;
        free(rules);
    }

    e->pcm_buf = vm_malloc(vm, PCM_CAP);
    e->mrk_buf = vm_malloc(vm, MRK_CAP * VE_MARKINFO_SIZE);
    e->outdev = vm_malloc(vm, 8);
    st32(vm->mem, e->outdev, 0);
    st32(vm->mem, e->outdev + 4, vm_register_callback(vm, out_notify, e));
    r = VE(set_out_device, 3, e->hinst[0], e->hinst[1], e->outdev);
    if (r) { set_error(e, "ve_ttsSetOutDevice failed for %s (0x%08x)", a->label, r); a->result = -1; return; }
    a->result = 0;
}

const char *cv_generation_at(unsigned index) {
    const GuestImage *gi = cv_guest_image_at(index);
    return gi ? gi->name : NULL;
}

const char *cv_generation_release(const char *generation) {
    const GuestImage *gi = cv_guest_image(generation);
    return gi ? gi->release : NULL;
}

const char *cv_engine_generation(const CVEngine *e) { return e->image->name; }

CVEngine *cv_engine_create(const char *voiced_path, const char *resources_dir, const char *locale,
                           char *error, size_t error_len) {
    return cv_engine_create_ex(voiced_path, resources_dir, locale, NULL, error, error_len);
}

CVEngine *cv_engine_create_ex(const char *voiced_path, const char *resources_dir, const char *locale,
                              const char *extra_rules, char *error, size_t error_len) {
    return cv_engine_create_gen(CV_GENERATION_IOS4, voiced_path, resources_dir, locale,
                                extra_rules, error, error_len);
}

CVEngine *cv_engine_create_gen(const char *generation, const char *voiced_path,
                               const char *resources_dir, const char *locale,
                               const char *extra_rules, char *error, size_t error_len) {
    char voice_dir[2048], common_dir[2048];
    snprintf(voice_dir, sizeof voice_dir, "%s/%s", resources_dir, locale);
    snprintf(common_dir, sizeof common_dir, "%s/common", resources_dir);
    return cv_engine_create_dirs(generation, voiced_path, voice_dir, common_dir, locale,
                                 extra_rules, error, error_len);
}

CVEngine *cv_engine_create_dirs(const char *generation, const char *voiced_path,
                                const char *voice_dir, const char *common_dir, const char *label,
                                const char *extra_rules, char *error, size_t error_len) {
    const GuestImage *image = cv_guest_image(generation);
    if (!image) {
        snprintf(error, error_len, "no recompiled engine for generation %s", generation);
        return NULL;
    }
    CVEngine *e = calloc(1, sizeof *e);
    if (!e) return NULL;
    e->image = image;
    e->vm = vm_create(image, voiced_path, error, error_len);
    if (!e->vm) { free(e); return NULL; }
    e->vm->user = e;
    e->vm->log_enabled = getenv("CV_ENGINE_LOG") != NULL;
    CreateArgs a = {e, voice_dir, common_dir, label ? label : voice_dir, extra_rules, -1};
    if (vm_run(e->vm, do_create, &a) != 0 || a.result != 0) {
        snprintf(error, error_len, "%s", e->error[0] ? e->error : e->vm->error);
        cv_engine_destroy(e);
        return NULL;
    }
    return e;
}

static void do_destroy(VM *vm, void *p) {
    CVEngine *e = p;
    if (e->hinst[0] || e->hinst[1]) VE(close, 2, e->hinst[0], e->hinst[1]);
    if (e->hspeech[0] || e->hspeech[1]) VE(uninitialize, 2, e->hspeech[0], e->hspeech[1]);
}

void cv_engine_destroy(CVEngine *e) {
    if (!e) return;
    if (e->vm && !e->vm->dead) vm_run(e->vm, do_destroy, e);
    vm_destroy(e->vm);
    free(e);
}

const char *cv_engine_voice_name(const CVEngine *e) { return e->voice; }
int cv_engine_sample_rate(const CVEngine *e) { return e->sample_rate; }
const char *cv_engine_language_name(const CVEngine *e) { return e->language; }
int cv_engine_rules_status(const CVEngine *e) { return e->rules_status; }
const char *cv_engine_last_error(const CVEngine *e) { return e->error[0] ? e->error : e->vm->error; }

/* ----------------------------------------------------------------- params */

typedef struct { CVEngine *e; uint32_t ids[4]; uint32_t values[4]; int n; uint32_t result; } ParamArgs;

static void do_params(VM *vm, void *p) {
    ParamArgs *a = p;
    uint32_t params = vm_malloc(vm, VE_PARAM_SIZE * (uint32_t)a->n);
    memset(gptr(vm, params), 0, VE_PARAM_SIZE * (uint32_t)a->n);
    for (int i = 0; i < a->n; i++) {
        st32(vm->mem, params + VE_PARAM_SIZE * (uint32_t)i, a->ids[i]);
        st16(vm->mem, params + VE_PARAM_SIZE * (uint32_t)i + 4, a->values[i]);
    }
    a->result = VE(set_param_list, 4, a->e->hinst[0], a->e->hinst[1], params, (uint32_t)a->n);
    vm_free(vm, params);
}

int cv_engine_set_param(CVEngine *e, uint32_t id, uint32_t value);
int cv_engine_set_param(CVEngine *e, uint32_t id, uint32_t value) {
    ParamArgs a = {e, {id}, {value}, 1, 0};
    if (vm_run(e->vm, do_params, &a) != 0) return -1;
    return a.result ? -1 : 0;
}

#define VE_PARAM_VOLUME 2
#define VE_PARAM_SPEECHRATE 3
#define VE_PARAM_PITCH 4

static int clampi(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }

/* Speech rate as a multiplier of normal, in the percent the engines take (50..400). */
static int rate_value(double multiplier) {
    long v = lround(100.0 * (multiplier > 0 ? multiplier : 1.0));
    return (int)clampi((int)v, 50, 400);
}

/* Pitch as a multiplier of the voice's own pitch. iOS 7 takes that as a percentage
 * directly; the earlier engines take a 1..100 setting whose effect was measured in
 * octaves (1 is 1.22 octaves down, 100 is 0.69 octaves up, 50 is the voice's own). */
static int pitch_value(const GuestImage *image, double multiplier) {
    double m = multiplier > 0.01 ? multiplier : 0.01;
    double v;
    if (image->pitch.normal == 100) {
        v = 100.0 * m;
    } else {
        double octaves = log2(m);
        v = octaves < 0 ? 50 + 50 * octaves : 50 + 50 * octaves / 0.68;
    }
    return clampi((int)lround(v), image->pitch.min, image->pitch.max);
}

int cv_engine_set_prosody_scaled(CVEngine *e, double rate, double pitch, int volume) {
    return cv_engine_set_prosody(e, rate_value(rate), pitch_value(e->image, pitch), volume);
}

int cv_engine_pitch_normal(const CVEngine *e) { return e->image->pitch.normal; }

int cv_engine_set_prosody(CVEngine *e, int rate, int pitch, int volume) {
    ParamArgs a = {e, {VE_PARAM_SPEECHRATE, VE_PARAM_PITCH, VE_PARAM_VOLUME},
                   {(uint32_t)clampi(rate, 50, 400),
                    (uint32_t)clampi(pitch, e->image->pitch.min, e->image->pitch.max),
                    (uint32_t)clampi(volume, 1, 100)},
                   3, 0};
    if (vm_run(e->vm, do_params, &a) != 0) return -1;
    return a.result ? -1 : 0;
}

/* ------------------------------------------------------------------ speak */

typedef struct { CVEngine *e; const uint16_t *text; size_t len; uint32_t result; } SpeakArgs;

static void do_speak(VM *vm, void *p) {
    SpeakArgs *a = p;
    uint32_t bytes = (uint32_t)(a->len * 2);
    uint32_t g_text = vm_malloc(vm, bytes + 2);
    uint16_t *t = gptr(vm, g_text);
    for (size_t i = 0; i < a->len; i++) {
        /* the 2010 engine rejects surrogate pairs (emoji etc.): blank them, keeping offsets */
        uint16_t u = a->text[i];
        t[i] = (u >= 0xd800 && u <= 0xdfff) ? 0x20 : u;
    }
    st16(vm->mem, g_text + bytes, 0);
    uint32_t intext = vm_malloc(vm, 12);
    st32(vm->mem, intext, 0);          /* plain text */
    st32(vm->mem, intext + 4, bytes);
    st32(vm->mem, intext + 8, g_text);
    a->result = VE(process, 3, a->e->hinst[0], a->e->hinst[1], intext);
    vm_free(vm, intext);
    vm_free(vm, g_text);
}

int cv_engine_speak(CVEngine *e, const uint16_t *text, size_t length,
                    CVAudioCallback audio, CVMarkerCallback markers, void *ctx) {
    if (!length) return 0;
    e->audio = audio;
    e->markers = markers;
    e->ctx = ctx;
    e->samples_out = 0;
    e->stop_requested = 0;
    e->stopped = 0;
    SpeakArgs a = {e, text, length, 0};
    int r = vm_run(e->vm, do_speak, &a);
    e->audio = NULL;
    e->markers = NULL;
    e->ctx = NULL;
    if (r != 0) return -1;
    if (a.result && a.result != VE_ERR_STOPPED && !e->stopped) {
        snprintf(e->error, sizeof e->error, "ve_ttsProcessText2Speech failed (0x%08x)", a.result);
        return -1;
    }
    return 0;
}
