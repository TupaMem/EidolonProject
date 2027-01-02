/*
 * eidolon-aaudio-sink: Arch's sound into Android. PipeWire's pipe-tunnel sink
 * writes s16le stereo 48 kHz into a FIFO (eidolon-sound.service, docs/SOUND.md);
 * this plays it through AAudio inside the small Android, whose audioserver
 * drives the vendor's audio HAL.
 *
 *   eidolon-aaudio-sink [PATH]      play PATH (default: stdin) until EOF
 *   eidolon-aaudio-sink --sine [S]  a 440 Hz test tone for S seconds (3)
 *   eidolon-aaudio-sink --record    the microphone, s16le mono 48 kHz, into the
 *                                   FIFO on stdout (PipeWire source "Phone mic")
 *
 * The stream is open only while there is sound: open, it keeps the DSP and the
 * amplifiers on and counts as playing for eidolon-power. When Android's sound
 * server restarts or the output changes, the stream is opened again.
 *
 * The clock that fills the FIFO is not the one that plays it. How full the FIFO
 * is shows the difference, and blocks come out a frame longer or shorter for it.
 *
 * While the screen is dark, PipeWire sends big blocks rarely (eidolon-sound-rest). Then each
 * goes into the stream whole as it comes, and this sleeps until the next one: the stream has
 * room for it, and how full the stream is takes the place of how full the FIFO is.
 *
 * Built with the Android NDK (ci/android/build_tools.sh), linked against libaaudio.
 */
#define _GNU_SOURCE
#include <aaudio/AAudio.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#define RATE 48000
#define CHANNELS 2
#define FRAME ((int)(CHANNELS * sizeof(int16_t)))
#define FRAMES 480                 /* a block, 10 ms */
#ifndef IDLE_MS
#define IDLE_MS 3000               /* no data for so long: the stream closes */
#endif
#define PIPE_BYTES (256 * 1024)    /* 1.4 s: what comes while the stream opens is kept */
/* Frames waiting in the FIFO, on average: outside of LOW to HIGH back to MIDDLE. */
#define LOW 480
#define MIDDLE 2400                /* 50 ms */
#define HIGH 4800
#define FAR 7200                   /* above it five frames a block (1 %), else one (0.2 %) */
#define BIG 2048                   /* PipeWire sends more at once only in the dark */
#define ROOM 24576                 /* frames the stream can hold, for the big blocks */

static AAudioStream *stream;
static int normal;   /* frames that Android itself would let wait in the stream */

static int say(const char *what, aaudio_result_t r)
{
    fprintf(stderr, "eidolon-aaudio-sink: %s: %s\n", what, AAudio_convertResultToText(r));
    return -1;
}

static aaudio_result_t output(AAudioStream **s, int room)   /* 0: as much as Android likes */
{
    AAudioStreamBuilder *b;
    aaudio_result_t r = AAudio_createStreamBuilder(&b);
    *s = NULL;
    if (r != AAUDIO_OK) return r;
    AAudioStreamBuilder_setDirection(b, AAUDIO_DIRECTION_OUTPUT);
    AAudioStreamBuilder_setFormat(b, AAUDIO_FORMAT_PCM_I16);
    AAudioStreamBuilder_setChannelCount(b, CHANNELS);
    AAudioStreamBuilder_setSampleRate(b, RATE);
    AAudioStreamBuilder_setSharingMode(b, AAUDIO_SHARING_MODE_SHARED);
    AAudioStreamBuilder_setPerformanceMode(b, AAUDIO_PERFORMANCE_MODE_NONE);
    AAudioStreamBuilder_setUsage(b, AAUDIO_USAGE_MEDIA);
    AAudioStreamBuilder_setContentType(b, AAUDIO_CONTENT_TYPE_MUSIC);
    if (room) AAudioStreamBuilder_setBufferCapacityInFrames(b, room);
    r = AAudioStreamBuilder_openStream(b, s);
    AAudioStreamBuilder_delete(b);
    if (r != AAUDIO_OK) *s = NULL;
    return r;
}

static int stream_open(int quiet)
{
    aaudio_result_t r = AAUDIO_OK;
    if (!normal && (r = output(&stream, 0)) == AAUDIO_OK) {   /* never started, only asked */
        normal = AAudioStream_getBufferSizeInFrames(stream);
        AAudioStream_close(stream);
        stream = NULL;
    }
    if (r == AAUDIO_OK && output(&stream, ROOM) != AAUDIO_OK) r = output(&stream, 0);
    if (r == AAUDIO_OK) {
        AAudioStream_setBufferSizeInFrames(stream, normal);   /* the room is not for every day: it is delay */
        if ((r = AAudioStream_requestStart(stream)) != AAUDIO_OK) {
            AAudioStream_close(stream);
            stream = NULL;
        }
    }
    if (r != AAUDIO_OK) return quiet ? -1 : say("open", r);
    fprintf(stderr, "eidolon-aaudio-sink: stream %d Hz, %d ch, %d frames wait, room for %d\n",
            AAudioStream_getSampleRate(stream), AAudioStream_getChannelCount(stream),
            normal, AAudioStream_getBufferCapacityInFrames(stream));
    return 0;
}

static void stream_close(void)
{
    if (!stream) return;
    AAudioStream_requestStop(stream);
    AAudioStream_close(stream);
    stream = NULL;
}

/* -1: the stream is gone (closed here), what it had not taken is lost. */
static int play(const int16_t *buf, int32_t frames)
{
    while (frames > 0) {
        aaudio_result_t n = AAudioStream_write(stream, buf, frames, 1000000000LL);
        if (n <= 0) {   /* 0: it took nothing for a second */
            say("write", n ? n : AAUDIO_ERROR_TIMEOUT);
            stream_close();
            return -1;
        }
        buf += (size_t)n * CHANNELS;
        frames -= n;
    }
    return 0;
}

static int waiting(int fd)   /* frames in the FIFO */
{
    int n = 0;
    return ioctl(fd, FIONREAD, &n) == 0 ? n / FRAME : 0;
}

static void drain(int fd)   /* whole frames, all that is there now */
{
    char old[4096];
    for (int n = waiting(fd) * FRAME; n > 0;) {
        ssize_t r = read(fd, old, n < (int)sizeof(old) ? (size_t)n : sizeof(old));
        if (r <= 0) return;
        n -= (int)r;
    }
}

/* IN's frames as OUT_FRAMES, by straight lines between them. */
static void stretch(const int16_t *in, int in_frames, int16_t *out, int out_frames)
{
    for (int f = 0; f < out_frames; f++) {
        int64_t at = ((int64_t)f * (in_frames - 1) << 16) / (out_frames - 1);
        int i = (int)(at >> 16), part = (int)(at & 0xffff);
        for (int c = 0; c < CHANNELS; c++) {
            int a = in[i * CHANNELS + c], b = i + 1 < in_frames ? in[(i + 1) * CHANNELS + c] : a;
            out[f * CHANNELS + c] = (int16_t)(a + (int)((int64_t)(b - a) * part >> 16));
        }
    }
}

static int silent(const int16_t *buf, int frames)
{
    for (int i = 0; i < frames * CHANNELS; i++)
        if (buf[i]) return 0;
    return 1;
}

static int held(void)   /* frames in the stream */
{
    int64_t n = AAudioStream_getFramesWritten(stream) - AAudioStream_getFramesRead(stream);
    return n < 0 ? 0 : n > ROOM ? ROOM : (int)n;
}

static int play_fifo(int fd)
{
    static int16_t buf[ROOM * CHANNELS], out[(ROOM + ROOM / FRAMES) * CHANNELS];
    static const int16_t quiet[ROOM / 4 * CHANNELS];
    int adjust = 0, failed = 0;
    size_t have = 0;
    double level = MIDDLE;
    int left = 0;                 /* frames in the FIFO after the last look */
    int big = 0, rest = 0;        /* big blocks in a row; the stream takes them whole */
    int stuck = 0;                /* looks in a row at which the stream had played nothing */
    int64_t played = 0;
    int low = LOW, middle = MIDDLE, high = HIGH, far = FAR;

    if (fcntl(fd, F_SETPIPE_SZ, PIPE_BYTES) >= 0) drain(fd);   /* from before this ran */
    for (;;) {
        struct pollfd p = { .fd = fd, .events = POLLIN };
        int n = poll(&p, 1, stream ? IDLE_MS : -1);
        if (n < 0 && errno != EINTR) return 1;
        if (n == 0) stream_close();
        if (n <= 0) continue;
        int came = waiting(fd) - left, before = left;
        ssize_t r = read(fd, (char *)buf + have, (rest ? sizeof(buf) : FRAMES * FRAME) - have);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) break;
        have += (size_t)r;
        int frames = (int)(have / FRAME);
        if (!frames) continue;
        if (!stream) {
            if (stream_open(failed)) {   /* said once, tried on */
                failed = 1;
                sleep(1);
                drain(fd);
                have = 0;
                left = 0;
                continue;
            }
            failed = big = stuck = 0;
            rest = -1;   /* neither: set below */
        }
        if (came > 0) big = came > BIG ? big + 1 : 0;   /* a single one: the system was late */
        /* A stream that does not say what it has played cannot be kept at a level. */
        int now = big > 1 && stuck < 5 && normal <= ROOM / 4 && AAudioStream_getBufferCapacityInFrames(stream) >= ROOM;
        if (now != rest) {
            if (now || rest > 0) fprintf(stderr, "eidolon-aaudio-sink: %s blocks\n", now ? "big" : "small");
            rest = now;
            AAudioStream_setBufferSizeInFrames(stream, rest ? ROOM : normal);
            /* What Android wants to have waiting is two steps of its mixer or more. Half of it, on
             * average, is there when a block comes, whatever step the mixer is at. */
            low = rest ? normal / 2 : LOW;
            middle = rest ? normal * 3 / 4 : MIDDLE;
            high = rest ? normal * 5 / 4 : HIGH;
            far = rest ? normal * 2 : FAR;
            adjust = 0;
            level = rest ? held() + before : MIDDLE;
            played = -1;
        } else if (rest && came > 0) {
            int64_t at = AAudioStream_getFramesRead(stream);
            stuck = at == played ? stuck + 1 : 0;
            played = at;
            int there = held() + before;
            if (there < FRAMES / 15) {   /* it ran dry: once silence, not a crack at each block */
                AAudioStream_setBufferSizeInFrames(stream, normal);   /* it starts again when that is full */
                play(quiet, middle);
                big = 1;
                rest = -1;
            }
            level += (there - level) * came / (64 * FRAMES);
        }
        left = waiting(fd);
        if (!rest) level += (left - level) / 64;
        if (level > high) adjust = -1;
        else if (level < low) adjust = 1;
        else if (adjust < 0 ? level <= middle : level >= middle) adjust = 0;
        const int16_t *from = buf;
        int count = frames;
        if (adjust < 0 && silent(buf, frames) && level - frames > low) {   /* nobody hears it go */
            count = 0;
            level -= frames;
        } else if (adjust && frames >= FRAMES) {
            count += frames / FRAMES * (adjust < 0 && level > far ? -5 : adjust);
            stretch(buf, frames, out, count);
            from = out;
        }
        if (count && stream) play(from, count);
        have -= (size_t)frames * FRAME;
        memmove(buf, buf + frames * CHANNELS, have);
    }
    stream_close();
    return 0;
}

static AAudioStream *mic_open(void)
{
    AAudioStreamBuilder *b;
    AAudioStream *s = NULL;
    aaudio_result_t r = AAudio_createStreamBuilder(&b);
    if (r == AAUDIO_OK) {
        AAudioStreamBuilder_setDirection(b, AAUDIO_DIRECTION_INPUT);
        AAudioStreamBuilder_setFormat(b, AAUDIO_FORMAT_PCM_I16);
        AAudioStreamBuilder_setChannelCount(b, 1);
        AAudioStreamBuilder_setSampleRate(b, RATE);
        r = AAudioStreamBuilder_openStream(b, &s);
        AAudioStreamBuilder_delete(b);
        if (r == AAUDIO_OK && (r = AAudioStream_requestStart(s)) != AAUDIO_OK) AAudioStream_close(s);
    }
    if (r == AAUDIO_OK) {
        fprintf(stderr, "eidolon-aaudio-sink: microphone on\n");
        return s;
    }
    say("record", r);
    return NULL;
}

/* The microphone is open only while the FIFO is being read: kept full of
 * silence, it has room again only when somebody records. */
static int record_fifo(int fd)
{
    static const int16_t quiet[FRAMES];
    int16_t buf[FRAMES];
    AAudioStream *mic = NULL;
    signal(SIGPIPE, SIG_IGN);
    fcntl(fd, F_SETPIPE_SZ, 8192);   /* 85 ms */
    if (fcntl(fd, F_SETFL, O_NONBLOCK) < 0) return 1;
    for (;;) {
        struct pollfd p = { .fd = fd, .events = POLLOUT };
        if (!mic) while (write(fd, quiet, sizeof(quiet)) > 0) ;
        int n = poll(&p, 1, mic ? IDLE_MS : -1);
        if (n < 0 && errno != EINTR) return 1;
        if (n > 0 && (p.revents & (POLLERR | POLLNVAL))) return 1;
        if (n == 0) {   /* nobody reads any more */
            AAudioStream_close(mic);
            mic = NULL;
            fprintf(stderr, "eidolon-aaudio-sink: microphone off\n");
        }
        if (n <= 0) continue;
        if (!mic && !(mic = mic_open())) {
            sleep(2);
            continue;
        }
        aaudio_result_t got = AAudioStream_read(mic, buf, FRAMES, 1000000000LL);
        if (got <= 0) {
            say("read", got ? got : AAUDIO_ERROR_TIMEOUT);
            AAudioStream_close(mic);
            mic = NULL;
            if (got != AAUDIO_ERROR_DISCONNECTED) sleep(1);   /* else a headset came or went: on with its microphone */
            continue;
        }
        if (write(fd, buf, (size_t)got * sizeof(int16_t)) < 0 && errno != EAGAIN) return 1;
    }
}

int main(int argc, char **argv)
{
    if (argc > 1 && strcmp(argv[1], "--record") == 0) return record_fifo(1);
    if (argc > 1 && strcmp(argv[1], "--sine") == 0) {
        int secs = argc > 2 ? atoi(argv[2]) : 3;
        int16_t buf[FRAMES * CHANNELS];
        double ph = 0;
        if (stream_open(0)) return 1;
        for (int i = 0; i < secs * RATE / FRAMES; i++) {
            for (int f = 0; f < FRAMES; f++, ph += 2 * M_PI * 440 / RATE)
                buf[2 * f] = buf[2 * f + 1] = (int16_t)(sin(ph) * 8000);
            if (play(buf, FRAMES)) return 1;
        }
        stream_close();
        return 0;
    }
    int fd = 0;
    if (argc > 1 && (fd = open(argv[1], O_RDONLY)) < 0) {
        fprintf(stderr, "eidolon-aaudio-sink: %s: %s\n", argv[1], strerror(errno));
        return 1;
    }
    return play_fifo(fd);
}
