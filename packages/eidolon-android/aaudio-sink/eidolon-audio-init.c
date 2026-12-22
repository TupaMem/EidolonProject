/*
 * eidolon-audio-init: what Android's framework AudioService does for the
 * media volume at boot, for the small Android, which has no framework: gives
 * AUDIO_STREAM_MUSIC its range and sets the speaker's index. Without it
 * AudioPolicy leaves every range at -1 and the output muted.
 *
 *   eidolon-audio-init [INDEX [MAX]]   (default 12 of 15)
 *
 * The calls go through the image's own libaudioclient, found by their C++
 * names. Those names carry the argument types, so an Android version that
 * changes a call makes this fail by name; a raw binder transaction number
 * would silently reach another call.
 */
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>

#define MUSIC 3       /* AUDIO_STREAM_MUSIC */
#define SPEAKER 2u    /* AUDIO_DEVICE_OUT_SPEAKER */
#define SYM(rest) "_ZN7android11AudioSystem" rest

typedef int (*init_fn)(int stream, int min, int max);
typedef int (*set_fn)(int stream, int index, unsigned device);               /* up to Android 15 */
typedef int (*set_muted_fn)(int stream, int index, _Bool muted, unsigned device); /* Android 16 on */
typedef int (*get_fn)(int stream, int *index, unsigned device);

static int fail(const char *what, int code)
{
    printf("eidolon-audio-init: %s (%d)\n", what, code);
    return 1;
}

int main(int argc, char **argv)
{
    int index = argc > 1 ? atoi(argv[1]) : 12, max = argc > 2 ? atoi(argv[2]) : 15, got = -1, st;
    void *lib = dlopen("libaudioclient.so", RTLD_NOW);
    if (!lib) { printf("eidolon-audio-init: %s\n", dlerror()); return 1; }
    init_fn init = (init_fn)dlsym(lib, SYM("16initStreamVolumeE19audio_stream_type_tii"));
    set_muted_fn set_muted = (set_muted_fn)dlsym(lib, SYM("20setStreamVolumeIndexE19audio_stream_type_tib15audio_devices_t"));
    set_fn set = (set_fn)dlsym(lib, SYM("20setStreamVolumeIndexE19audio_stream_type_ti15audio_devices_t"));
    get_fn get = (get_fn)dlsym(lib, SYM("20getStreamVolumeIndexE19audio_stream_type_tPi15audio_devices_t"));
    if (!init || !get || (!set && !set_muted)) return fail("this Android's libaudioclient has other volume calls", 0);
    if ((st = init(MUSIC, 0, max)) != 0) return fail("initStreamVolume", st);
    st = set_muted ? set_muted(MUSIC, index, 0, SPEAKER) : set(MUSIC, index, SPEAKER);
    if (st != 0) return fail("setStreamVolumeIndex", st);
    if ((st = get(MUSIC, &got, SPEAKER)) != 0 || got != index) return fail("the index did not stick", st ? st : got);
    printf("eidolon-audio-init: speaker %d of %d\n", got, max);
    return 0;
}
