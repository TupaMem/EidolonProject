/*
 * eidolon-aaudio-sink: plays raw PCM from a file or FIFO through Android's
 * AAudio, inside the small Android (eidolon-android-mini). The Arch side
 * (PipeWire's pipe sink) writes s16le stereo 48 kHz into the FIFO; this
 * hands it to audioserver, which drives the vendor audio HAL.
 *
 *   eidolon-aaudio-sink [PATH]      play PATH (default: stdin) until EOF
 *   eidolon-aaudio-sink --sine [S]  a 440 Hz test tone for S seconds (3)
 *
 * NOT TESTED ON A PHONE YET (2026-12-19). Built with the Android NDK
 * (scripts/host/eidolon-build-aaudio-sink.sh), linked against libaaudio.
 */
#include <aaudio/AAudio.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define RATE 48000
#define CHANNELS 2
#define FRAMES 480 /* 10 ms */

static int fail(const char *what, aaudio_result_t r)
{
    fprintf(stderr, "eidolon-aaudio-sink: %s: %s\n", what, AAudio_convertResultToText(r));
    return 1;
}

static aaudio_result_t open_stream(AAudioStream **out)
{
    AAudioStreamBuilder *b;
    aaudio_result_t r = AAudio_createStreamBuilder(&b);
    if (r != AAUDIO_OK) return r;
    AAudioStreamBuilder_setDirection(b, AAUDIO_DIRECTION_OUTPUT);
    AAudioStreamBuilder_setFormat(b, AAUDIO_FORMAT_PCM_I16);
    AAudioStreamBuilder_setChannelCount(b, CHANNELS);
    AAudioStreamBuilder_setSampleRate(b, RATE);
    AAudioStreamBuilder_setSharingMode(b, AAUDIO_SHARING_MODE_SHARED);
    AAudioStreamBuilder_setPerformanceMode(b, AAUDIO_PERFORMANCE_MODE_NONE);
    AAudioStreamBuilder_setUsage(b, AAUDIO_USAGE_MEDIA);
    AAudioStreamBuilder_setContentType(b, AAUDIO_CONTENT_TYPE_MUSIC);
    r = AAudioStreamBuilder_openStream(b, out);
    AAudioStreamBuilder_delete(b);
    return r;
}

static int play(AAudioStream *s, const int16_t *buf, int32_t frames)
{
    while (frames > 0) {
        aaudio_result_t n = AAudioStream_write(s, buf, frames, 1000000000LL);
        if (n < 0) return fail("write", n);
        buf += (size_t)n * CHANNELS;
        frames -= n;
    }
    return 0;
}

int main(int argc, char **argv)
{
    int sine = argc > 1 && strcmp(argv[1], "--sine") == 0;
    int fd = 0;
    if (!sine && argc > 1 && (fd = open(argv[1], O_RDONLY)) < 0) {
        fprintf(stderr, "eidolon-aaudio-sink: %s: %s\n", argv[1], strerror(errno));
        return 1;
    }
    AAudioStream *s;
    aaudio_result_t r = open_stream(&s);
    if (r != AAUDIO_OK) return fail("open", r);
    fprintf(stderr, "eidolon-aaudio-sink: stream %d Hz, %d ch, burst %d frames\n",
            AAudioStream_getSampleRate(s), AAudioStream_getChannelCount(s),
            AAudioStream_getFramesPerBurst(s));
    if ((r = AAudioStream_requestStart(s)) != AAUDIO_OK) return fail("start", r);

    int16_t buf[FRAMES * CHANNELS];
    int rc = 0;
    if (sine) {
        int secs = argc > 2 ? atoi(argv[2]) : 3;
        double ph = 0;
        for (int i = 0; i < secs * RATE / FRAMES && rc == 0; i++) {
            for (int f = 0; f < FRAMES; f++, ph += 2 * M_PI * 440 / RATE)
                buf[2 * f] = buf[2 * f + 1] = (int16_t)(sin(ph) * 8000);
            rc = play(s, buf, FRAMES);
        }
    } else {
        size_t have = 0;
        for (;;) {
            ssize_t n = read(fd, (char *)buf + have, sizeof(buf) - have);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) break;
            have += (size_t)n;
            size_t frame = CHANNELS * sizeof(int16_t);
            if (have >= frame) {
                int32_t frames = (int32_t)(have / frame);
                if ((rc = play(s, buf, frames)) != 0) break;
                size_t used = (size_t)frames * frame;
                memmove(buf, (char *)buf + used, have - used);
                have -= used;
            }
        }
    }
    AAudioStream_requestStop(s);
    AAudioStream_close(s);
    return rc;
}
