/* A stand-in for Android's AAudio on a PC (tests/test_android_services.py): a
 * sound card with a clock of its own. What it plays goes to the file OUT, what
 * happens to stderr. Time runs SPEED times as fast; PPM is how wrong its clock is.
 * Like Android's mixer it takes STEP frames at a time. */
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

typedef int32_t aaudio_result_t;
typedef struct { double start; int64_t taken, underruns, sleeps; int capacity, size; } AAudioStream;
typedef int AAudioStreamBuilder;
enum { AAUDIO_OK = 0, AAUDIO_ERROR_DISCONNECTED = -899, AAUDIO_ERROR_UNAVAILABLE = -889, AAUDIO_ERROR_TIMEOUT = -885 };
enum { AAUDIO_DIRECTION_OUTPUT, AAUDIO_DIRECTION_INPUT, AAUDIO_FORMAT_PCM_I16, AAUDIO_SHARING_MODE_SHARED, AAUDIO_PERFORMANCE_MODE_NONE,
       AAUDIO_USAGE_MEDIA, AAUDIO_CONTENT_TYPE_MUSIC };
#define AAudioStreamBuilder_setDirection(b, v) ((void)(b), (void)(v))
#define AAudioStreamBuilder_setFormat AAudioStreamBuilder_setDirection
#define AAudioStreamBuilder_setChannelCount AAudioStreamBuilder_setDirection
#define AAudioStreamBuilder_setSampleRate AAudioStreamBuilder_setDirection
#define AAudioStreamBuilder_setSharingMode AAudioStreamBuilder_setDirection
#define AAudioStreamBuilder_setPerformanceMode AAudioStreamBuilder_setDirection
#define AAudioStreamBuilder_setUsage AAudioStreamBuilder_setDirection
#define AAudioStreamBuilder_setContentType AAudioStreamBuilder_setDirection
#define BUFFER 3840   /* 80 ms, if nobody asks for more */

static AAudioStream fake;
static FILE *fake_out;
static double fake_env(const char *n, double d) { return getenv(n) ? atof(getenv(n)) : d; }
static double fake_now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (double)t.tv_sec + t.tv_nsec / 1e9; }
static const char *AAudio_convertResultToText(aaudio_result_t r) { return r == AAUDIO_ERROR_DISCONNECTED ? "DISCONNECTED" : r == AAUDIO_ERROR_UNAVAILABLE ? "UNAVAILABLE" : "TIMEOUT"; }
static aaudio_result_t AAudio_createStreamBuilder(AAudioStreamBuilder **b) { static int x; x = BUFFER; *b = &x; return AAUDIO_OK; }
static void AAudioStreamBuilder_setBufferCapacityInFrames(AAudioStreamBuilder *b, int32_t n) { *b = n; }
static void AAudioStreamBuilder_delete(AAudioStreamBuilder *b) { (void)b; }
static aaudio_result_t AAudioStreamBuilder_openStream(AAudioStreamBuilder *b, AAudioStream **s)
{
    static int tries;
    if (tries++ < (int)fake_env("OPEN_FAILS", 0)) return AAUDIO_ERROR_UNAVAILABLE;
    if (!fake_out) fake_out = fopen(getenv("OUT"), "w");
    if (fake_env("NO_ROOM", 0)) *b = BUFFER;
    fake = (AAudioStream){ .capacity = *b, .size = *b };
    *s = &fake;
    return AAUDIO_OK;
}
static aaudio_result_t AAudioStream_requestStart(AAudioStream *s)
{
    (void)s;
    usleep((useconds_t)(fake_env("OPEN_MS", 200) * 1000 / fake_env("SPEED", 1)));   /* the amplifiers */
    return AAUDIO_OK;
}
static aaudio_result_t AAudioStream_requestStop(AAudioStream *s) { (void)s; return AAUDIO_OK; }
static aaudio_result_t AAudioStream_close(AAudioStream *s)
{
    if (!s->taken) return AAUDIO_OK;   /* only asked for its size */
    fprintf(stderr, "fake: closed, underruns %lld, sleeps %lld\n", (long long)s->underruns, (long long)s->sleeps);
    fflush(fake_out);
    return AAUDIO_OK;
}
static int AAudioStream_getSampleRate(AAudioStream *s) { (void)s; return 48000; }
static int AAudioStream_getChannelCount(AAudioStream *s) { (void)s; return 2; }
static int AAudioStream_getBufferCapacityInFrames(AAudioStream *s) { return s->capacity; }
static int AAudioStream_getBufferSizeInFrames(AAudioStream *s) { return s->size; }
static int AAudioStream_setBufferSizeInFrames(AAudioStream *s, int32_t n) { return s->size = n < s->capacity ? n : s->capacity; }
static double fake_rate(void) { return 48000 * fake_env("SPEED", 1) * (1 + fake_env("PPM", 0) / 1e6); }
static int64_t fake_played(AAudioStream *s)   /* notes it when it ran dry */
{
    int64_t step = (int64_t)fake_env("STEP", 1), n;
    if (!s->start) return 0;
    n = ((int64_t)((fake_now() - s->start) * fake_rate()) / step + 1) * step;
    if (n > s->taken + step - 1) { s->underruns++; s->start += (double)(n - s->taken) / fake_rate(); n = s->taken; }
    return n < s->taken ? n : s->taken;
}
static int64_t AAudioStream_getFramesWritten(AAudioStream *s) { return s->taken; }
static int64_t AAudioStream_getFramesRead(AAudioStream *s) { return fake_env("NO_POSITION", 0) ? 0 : fake_played(s); }
static aaudio_result_t AAudioStream_write(AAudioStream *s, const void *buf, int32_t frames, int64_t timeout)
{
    static int64_t all;
    (void)timeout;
    if (all < (int64_t)fake_env("DIE_AT", 0) && all + frames >= (int64_t)fake_env("DIE_AT", 0)) { all += frames; return AAUDIO_ERROR_DISCONNECTED; }
    fwrite(buf, 4, (size_t)frames, fake_out);
    all += frames;
    for (int32_t left = frames; left > 0;) {   /* as AudioTrack: what fits, then it waits */
        int64_t n = s->size - (s->taken - fake_played(s));
        if (n > left) n = left;
        if (n > 0) { s->taken += n; left -= (int32_t)n; }
        if (!s->start && s->taken >= s->size) s->start = fake_now();   /* plays once it is full */
        if (left > 0) { s->sleeps++; usleep(200); while (s->size - (s->taken - fake_played(s)) <= 0) usleep(200); }
    }
    return frames;
}
static aaudio_result_t AAudioStream_read(AAudioStream *s, void *buf, int32_t frames, int64_t timeout)
{
    int16_t *out = buf;   /* a microphone that hears 1000 all the time */
    (void)s; (void)timeout;
    for (int i = 0; i < frames; i++) out[i] = 1000;
    usleep((useconds_t)frames * 1000000 / 48000);
    return frames;
}
