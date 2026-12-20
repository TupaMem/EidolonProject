// Stand-in for the platform's binder_stability.h, which the NDK lacks.
// The generated composer3 code marks its binders VINTF-stable (the vendor
// manifest declares IComposer/default); the real call is looked up in the
// system's libbinder_ndk at run time.
#pragma once
#include <android/binder_ibinder.h>
#include <dlfcn.h>
#include <stdlib.h>

static inline void AIBinder_markVintfStability(AIBinder* binder) {
    static void (*fn)(AIBinder*) = (void (*)(AIBinder*))dlsym(
        dlopen("libbinder_ndk.so", RTLD_NOW), "AIBinder_markVintfStability");
    if (!fn) abort();
    fn(binder);
}
