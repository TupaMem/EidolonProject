/*
 * eidolon-binder-stub: registers stand-ins for Android framework services the
 * small Android has no framework for (system_server is not run). Native
 * services wait for some of them by name before they start; audioserver
 * waits for "activity" before it registers media.audio_flinger. Every call
 * to a stand-in fails with UNKNOWN_TRANSACTION, which callers treat like a
 * framework that is not ready.
 *
 *   eidolon-binder-stub NAME=DESCRIPTOR...
 *   e.g. eidolon-binder-stub activity=android.app.IActivityManager
 *
 * NOT TESTED ON A PHONE YET (2026-12-19). The service manager and thread
 * pool calls are not in the NDK headers, so they are looked up in the
 * system's libbinder_ndk at run time.
 */
#include <android/binder_ibinder.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void *on_create(void *args) { return args; }
static void on_destroy(void *data) { (void)data; }
static binder_status_t on_transact(AIBinder *b, transaction_code_t code,
                                   const AParcel *in, AParcel *out)
{
    (void)b; (void)code; (void)in; (void)out;
    return STATUS_UNKNOWN_TRANSACTION;
}

int main(int argc, char **argv)
{
    void *ndk = dlopen("libbinder_ndk.so", RTLD_NOW);
    if (!ndk) { fprintf(stderr, "eidolon-binder-stub: %s\n", dlerror()); return 1; }
    binder_status_t (*add)(AIBinder *, const char *) =
        (binder_status_t (*)(AIBinder *, const char *))dlsym(ndk, "AServiceManager_addService");
    void (*start_pool)(void) = (void (*)(void))dlsym(ndk, "ABinderProcess_startThreadPool");
    void (*join_pool)(void) = (void (*)(void))dlsym(ndk, "ABinderProcess_joinThreadPool");
    if (!add || !join_pool) { fprintf(stderr, "eidolon-binder-stub: no service manager calls\n"); return 1; }

    int added = 0;
    for (int i = 1; i < argc; i++) {
        char *name = strdup(argv[i]);
        char *desc = strchr(name, '=');
        if (!desc) { fprintf(stderr, "eidolon-binder-stub: %s: want NAME=DESCRIPTOR\n", argv[i]); continue; }
        *desc++ = '\0';
        const AIBinder_Class *cls = AIBinder_Class_define(desc, on_create, on_destroy, on_transact);
        AIBinder *b = AIBinder_new(cls, NULL);
        binder_status_t st = add(b, name);
        fprintf(stderr, "eidolon-binder-stub: %s (%s): %s\n", name, desc, st == STATUS_OK ? "added" : "refused");
        if (st == STATUS_OK) added++;
    }
    if (!added) return 1;
    if (start_pool) start_pool();
    join_pool();
    return 0;
}
