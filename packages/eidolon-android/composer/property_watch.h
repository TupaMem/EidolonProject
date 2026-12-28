// Calls CHANGED whenever the system property NAME has changed, without a poll,
// for as long as the process lives. Once a minute it calls it anyway, should a
// change ever go unnoticed. eidolon-composer includes this; tests/test_android_window.py
// runs it with a stand-in for the properties.
#pragma once
#include <sys/system_properties.h>
#include <time.h>
#include <unistd.h>

template <class F> [[noreturn]] void watch_property(const char* name, F changed) {
    const prop_info* pi = nullptr;
    uint32_t serial = 0;
    for (;;) {
        // Until it is set for the first time, a change of any property wakes this.
        // No property has the serial 0: the first wait for it returns at once.
        if (!pi && (pi = __system_property_find(name))) serial = 0;
        const timespec minute{60, 0};
        timespec a, b;
        clock_gettime(CLOCK_MONOTONIC, &a);
        bool ok = __system_property_wait(pi, serial, &serial, &minute);
        clock_gettime(CLOCK_MONOTONIC, &b);
        if (!ok && b.tv_sec - a.tv_sec < 2) sleep(1);  // it cannot wait: never spin
        changed();
    }
}
