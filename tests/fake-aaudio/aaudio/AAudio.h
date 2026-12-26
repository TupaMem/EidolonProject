/* A stand-in for Android's AAudio on a PC (tests/test_android_services.py): a
 * sound card with a clock of its own. What it plays goes to the file OUT, what
 * happens to stderr. Time runs SPEED times as fast; PPM is how wrong its clock is. */
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

typedef int32_t aaudio_result_t;
typedef struct { double start; int64_t taken, gone, underruns; } AAudioStream;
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
#define BUFFER 3840   /* 80 ms */

static AAudioStream fake;
static FILE *fake_out;
static double fake_env(const char *n, double d) { return getenv(n) ? atof(getenv(n)) : d; }
static double fake_now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (double)t.tv_sec + t.tv_nsec / 1e9; }
static const char *AAudio_convertResultToText(aaudio_result_t r) { return r == AAUDIO_ERROR_DISCONNECTED ? "DISCONNECTED" : r == AAUDIO_ERROR_UNAVAILABLE ? "UNAVAILABLE" : "TIMEOUT"; }
static aaudio_result_t AAudio_createStreamBuilder(AAudioStreamBuilder **b) { static int x; *b = &x; return AAUDIO_OK; }
static void AAudioStreamBuilder_delete(AAudioStreamBuilder *b) { (void)b; }
static aaudio_result_t AAudioStreamBuilder_openStream(AAudioStreamBuilder *b, AAudioStream **s)
{
    static int tries;
    (void)b;
    if (tries++ < (int)fake_env("OPEN_FAILS", 0)) return AAUDIO_ERROR_UNAVAILABLE;
    if (!fake_out) fake_out = fopen(getenv("OUT"), "w");
    usleep((useconds_t)(fake_env("OPEN_MS", 200) * 1000 / fake_env("SPEED", 1)));
    fake = (AAudioStream){ 0 };
    *s = &fake;
    return AAUDIO_OK;
}
static aaudio_result_t AAudioStream_requestStart(AAudioStream *s) { (void)s; return AAUDIO_OK; }
static aaudio_result_t AAudioStream_requestStop(AAudioStream *s) { (void)s; return AAUDIO_OK; }
static aaudio_result_t AAudioStream_close(AAudioStream *s)
{
    fprintf(stderr, "fake: closed, underruns %lld\n", (long long)s->underruns);
    fflush(fake_out);
    return AAUDIO_OK;
}
static int AAudioStream_getSampleRate(AAudioStream *s) { (void)s; return 48000; }
static int AAudioStream_getChannelCount(AAudioStream *s) { (void)s; return 2; }
static int AAudioStream_getFramesPerBurst(AAudioStream *s) { (void)s; return 192; }
static aaudio_result_t AAudioStream_write(AAudioStream *s, const void *buf, int32_t frames, int64_t timeout)
{
    static int64_t all;
    double rate = 48000 * fake_env("SPEED", 1) * (1 + fake_env("PPM", 0) / 1e6);
    (void)timeout;
    if (all < (int64_t)fake_env("DIE_AT", 0) && all + frames >= (int64_t)fake_env("DIE_AT", 0)) { all += frames; return AAUDIO_ERROR_DISCONNECTED; }
    if (!s->start && s->taken + frames >= BUFFER) s->start = fake_now();   /* plays once it is full */
    if (s->start) {
        int64_t played = (int64_t)((fake_now() - s->start) * rate);
        if (played > s->taken) { s->underruns++; s->start += (double)(played - s->taken) / rate; played = s->taken; }
        if (s->taken + frames - played > BUFFER) usleep((useconds_t)((double)(s->taken + frames - played - BUFFER) / rate * 1e6));
    }
    fwrite(buf, 4, (size_t)frames, fake_out);
    s->taken += frames;
    all += frames;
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
