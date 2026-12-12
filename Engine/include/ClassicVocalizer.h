/*
 * ClassicVocalizer: the Nuance Vocalizer engines from iOS 4, iOS 5, iOS 6 and
 * iOS 7, statically recompiled to native code, behind a small C API.
 *
 * One CVEngine hosts one language/voice from one of those TTSResources directories.
 * Engines are independent (each has its own guest address space) and are not
 * thread-safe individually: use one engine from one thread at a time.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct CVEngine CVEngine;

/* iOS 4's voices are 16 kHz; the iOS 5, 6 and 7 voices are 22.05 kHz.
 * cv_engine_sample_rate() reports what a particular engine produces. */
#define CV_SAMPLE_RATE 16000
#define CV_SAMPLE_RATE_MAX 22050

typedef enum {
    CVMarkerSentence = 1,
    CVMarkerWord = 2,
    CVMarkerPhoneme = 4,
} CVMarkerType;

typedef struct {
    CVMarkerType type;
    uint32_t text_offset;   /* UTF-16 code units into the text passed to cv_speak */
    uint32_t text_length;   /* UTF-16 code units */
    uint64_t sample_offset; /* samples since the start of this cv_speak call */
} CVMarker;

/* Return non-zero from the audio callback to stop synthesis early. */
typedef int (*CVAudioCallback)(void *ctx, const int16_t *samples, size_t count);
typedef void (*CVMarkerCallback)(void *ctx, const CVMarker *marker);

/* The recompiled engines, by generation. Every voice belongs to exactly one of them,
 * because each release changed the voice-data format (iOS 4 = 2, iOS 5 = 3, 6 = 4, 7 = 5). */
#define CV_GENERATION_IOS3 "ios3"
#define CV_GENERATION_IOS4 "ios4"
#define CV_GENERATION_IOS5 "ios5"
#define CV_GENERATION_IOS6 "ios6"
#define CV_GENERATION_IOS7 "ios7"

/* Names of the generations linked into this build, oldest first; NULL past the end. */
const char *cv_generation_at(unsigned index);
/* Human-readable release for a generation, e.g. "iOS 4.0" ("ios4"). */
const char *cv_generation_release(const char *generation);

/*
 * generation:     one of CV_GENERATION_*; the `voiced` binary must be that release's
 * voiced_path:    the `voiced` binary (VoiceServices.framework/Support/voiced)
 * resources_dir:  the TTSResources directory (contains `common` and per-locale folders)
 * locale:         a TTSResources folder name, e.g. "en-US"
 */
CVEngine *cv_engine_create_gen(const char *generation, const char *voiced_path,
                               const char *resources_dir, const char *locale,
                               const char *extra_rules, char *error, size_t error_len);
/* Same, for a voice whose files do not sit inside a TTSResources directory — a downloaded
 * enhanced voice, say. voice_dir holds its broker.hdr and data; common_dir is the `common`
 * folder of that generation's TTSResources. label only appears in error messages. */
CVEngine *cv_engine_create_dirs(const char *generation, const char *voiced_path,
                                const char *voice_dir, const char *common_dir, const char *label,
                                const char *extra_rules, char *error, size_t error_len);
/* The iOS 4 engine (kept for callers written before the later engines were added). */
CVEngine *cv_engine_create(const char *voiced_path, const char *resources_dir, const char *locale,
                           char *error, size_t error_len);
/* Same, with supplemental rewrite rules (user_rules.txt syntax, '#' comments allowed) that are
 * appended to the voice's own rules; see Engine/rules/classic_rules.txt. */
CVEngine *cv_engine_create_ex(const char *voiced_path, const char *resources_dir, const char *locale,
                              const char *extra_rules, char *error, size_t error_len);

/* The generation an engine was made from, e.g. "ios5". */
const char *cv_engine_generation(const CVEngine *engine);
void cv_engine_destroy(CVEngine *engine);

const char *cv_engine_voice_name(const CVEngine *engine);     /* e.g. "Samantha" */
int cv_engine_sample_rate(const CVEngine *engine);            /* 16000 or 22050 */
const char *cv_engine_language_name(const CVEngine *engine);  /* e.g. "American English" */
const char *cv_engine_last_error(const CVEngine *engine);

/* VoiceServices' rewrite rules (TTSResources/<locale>/user_rules.txt):
 * 1 = loaded, 0 = this locale has none, -1 = rejected by the engine.
 * The pronunciation dictionary (userdct_*.dat) is loaded by the engine itself via broker.hdr. */
int cv_engine_rules_status(const CVEngine *engine);

/* Prosody as multipliers of the voice's own speed and pitch (1.0 = unchanged), mapped to
 * whatever scale that engine's generation uses; volume stays 0..100. This is what callers
 * should use, because the pitch scale differs between releases. */
#define CV_DEFAULT_VOLUME 80
int cv_engine_set_prosody_scaled(CVEngine *engine, double rate, double pitch, int volume);

/* Native Vocalizer prosody controls:
 *   rate:   50..400  (percent of normal speed, default 100)
 *   pitch:  iOS 4 to iOS 6: 1..100, the voice's own pitch at 50
 *           iOS 7: 50..200, a percentage of the voice's own pitch
 *   volume: 1..100   (default 80) */
#define CV_DEFAULT_RATE 100
#define CV_DEFAULT_PITCH 50
int cv_engine_set_prosody(CVEngine *engine, int rate, int pitch, int volume);
/* The pitch setting that leaves a voice at its own pitch (50, or 100 on iOS 7). */
int cv_engine_pitch_normal(const CVEngine *engine);

/* Synthesizes UTF-16 text; blocks until done or stopped. Returns 0 on success. */
int cv_engine_speak(CVEngine *engine, const uint16_t *text, size_t length,
                    CVAudioCallback audio, CVMarkerCallback markers, void *ctx);

#ifdef __cplusplus
}
#endif
