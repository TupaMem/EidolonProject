/* eidolon-sensord: runs iio-sensor-proxy for as long as the sensor DSP answers.
 *
 *   eidolon-sensord PROXY [ARG...]
 *
 * iio-sensor-proxy looks each sensor up once, when it starts, and never notices
 * that the DSP has restarted. So this waits for the DSP's sensor service on the
 * QRTR bus, then until the DSP has published the sensors (it does so one by one
 * in the seconds after its start), starts the proxy, and ends it when the
 * service goes away. All of it on events: nothing here runs while nothing
 * changes, and no sensor is on until a program claims it from the proxy.
 *
 * Environment (eidolon-sensors sets the first from the profile):
 *   EIDOLON_SENSORS_LIGHT    data types to look for the light in, the first one
 *                            there wins: "TYPE:PLACE ..." (ambient_light:0)
 *   EIDOLON_SENSORS_WAIT     s to wait for all sensors (60)
 *   EIDOLON_SENSORS_PROBE    the program that tries one sensor (ssccli)
 *   EIDOLON_SENSORS_QRTR     for the tests: a UNIX datagram socket as the bus
 */
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#ifndef AF_QIPCRTR
#define AF_QIPCRTR 42
#endif
/* linux/qrtr.h, spelt out so that this builds and tests anywhere */
struct qrtr_address { unsigned short family; uint32_t node, port; };
enum { PORT_CTRL = 0xfffffffe, NEW_SERVER = 4, DEL_SERVER = 5, NEW_LOOKUP = 10 };
#define SENSOR_SERVICE 400   /* QMI: Snapdragon Sensor Core */

enum { PROBE_LIMIT = 10, END_LIMIT = 3, RETRY_MIN = 5, RETRY_MAX = 300, TYPES = 8 };

static int bus = -1, signals = -1;
static uint32_t server[2];            /* node and port of the service */
static int up;
static pid_t child;
static int quit;

static double now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

static void say(const char *text, const char *more)
{
    printf("%s%s\n", text, more ? more : "");
    fflush(stdout);
}

static int lookup(void)
{
    uint32_t ask[5] = { NEW_LOOKUP, SENSOR_SERVICE };   /* little endian, as the machine */
    const char *test = getenv("EIDOLON_SENSORS_QRTR");

    if (test) {
        struct sockaddr_un here = { .sun_family = AF_UNIX }, there = here;
        bus = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
        snprintf(there.sun_path, sizeof there.sun_path, "%s", test);
        return bus < 0 || bind(bus, (void *)&here, sizeof(sa_family_t)) ||
               sendto(bus, ask, sizeof ask, 0, (void *)&there, sizeof there) < 0;
    }
    struct qrtr_address a = { 0 };
    socklen_t len = sizeof a;
    bus = socket(AF_QIPCRTR, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (bus < 0 || getsockname(bus, (void *)&a, &len))
        return 1;
    a.port = PORT_CTRL;
    return sendto(bus, ask, sizeof ask, 0, (void *)&a, sizeof a) < 0;
}

/* What the bus has to say. True if the service came, went or changed. */
static int hear(void)
{
    uint32_t p[5];
    int changed = 0;
    ssize_t n;

    while ((n = recv(bus, p, sizeof p, 0)) >= 0) {
        if (n < (ssize_t)sizeof p || p[1] != SENSOR_SERVICE)
            continue;   /* also the empty answer that ends the list */
        if (p[0] == NEW_SERVER && !(up && server[0] == p[3] && server[1] == p[4])) {
            server[0] = p[3];
            server[1] = p[4];
            up = changed = 1;
        } else if (p[0] == DEL_SERVER && up && server[0] == p[3] && server[1] == p[4]) {
            up = 0;
            changed = 1;
        }
    }
    if (errno != EAGAIN && errno != EINTR) {
        perror("eidolon-sensord: the QRTR bus");
        quit = 2;   /* its name service started over: so does this, by systemd */
    }
    return changed;
}

static void start(char *const argv[], const char *type, const char *place)
{
    child = fork();
    if (child)
        return;
    sigset_t none;
    sigemptyset(&none);
    sigprocmask(SIG_SETMASK, &none, NULL);
    if (type) {
        setenv("SSC_LIGHT_DATA_TYPE", type, 1);
        setenv("SSC_LIGHT_PLACE", place, 1);
    }
    execvp(argv[0], argv);
    perror(argv[0]);
    _exit(127);
}

/* Until something happens or `until` (0: no limit). Returns 1 when the service
 * changed or this has to end, 0 when the time is over, and with `status` 2 when
 * the child has ended. */
static int wait_for(double until, int *status)
{
    for (;;) {
        struct pollfd p[2] = { { bus, POLLIN, 0 }, { signals, POLLIN, 0 } };
        double left = until ? until - now() : -1;

        if (quit)
            return 1;
        if (until && left <= 0)
            return 0;
        poll(p, 2, until ? (int)(left * 1000) + 1 : -1);
        struct signalfd_siginfo s;
        while (read(signals, &s, sizeof s) == sizeof s)
            if (s.ssi_signo != SIGCHLD)
                quit = 1;
        int st;
        if (child > 0 && waitpid(child, &st, WNOHANG) == child) {
            child = 0;
            if (status) {
                *status = st;
                return 2;
            }
        }
        if (hear() || quit)
            return 1;
    }
}

static void end(void)
{
    if (child <= 0)
        return;
    kill(child, SIGTERM);
    for (int i = 0; i < END_LIMIT * 20; i++) {
        if (waitpid(child, NULL, WNOHANG) == child) {
            child = 0;
            return;
        }
        usleep(50000);
    }
    kill(child, SIGKILL);
    waitpid(child, NULL, 0);
    child = 0;
}

/* 1: the sensor is there, 0: it is not, -1: the service changed meanwhile */
static int probe(const char *sensor, const char *type, const char *place)
{
    const char *prog = getenv("EIDOLON_SENSORS_PROBE");
    char *const argv[] = { (char *)(prog ? prog : "ssccli"), "--sensor", (char *)sensor, "--timeout", "1", NULL };
    int status = 0;

    start(argv, type, place);
    int r = wait_for(now() + PROBE_LIMIT, &status);
    end();
    return r == 1 ? -1 : r == 2 && WIFEXITED(status) && !WEXITSTATUS(status);
}

int main(int argc, char **argv)
{
    static const char *const sensors[] = { "accelerometer", "proximity", "light" };
    enum { LIGHT = 2, SENSORS = 3 };
    char list[256], *types[TYPES], *places[TYPES];
    const char *env = getenv("EIDOLON_SENSORS_LIGHT"), *limit = getenv("EIDOLON_SENSORS_WAIT");
    double all_by = limit ? atof(limit) : 60, retry = RETRY_MIN;
    int n = 0;

    if (argc < 2) {
        fprintf(stderr, "usage: eidolon-sensord PROXY [ARG...]\n");
        return 2;
    }
    snprintf(list, sizeof list, "%s", env && *env ? env : "ambient_light:0");
    for (char *t = strtok(list, " "); t && n < TYPES; t = strtok(NULL, " ")) {
        char *colon = strchr(t, ':');
        if (colon)
            *colon = 0;
        types[n] = t;
        places[n++] = colon ? colon + 1 : "0";
    }

    sigset_t set;
    sigemptyset(&set);
    sigaddset(&set, SIGCHLD);
    sigaddset(&set, SIGTERM);
    sigaddset(&set, SIGINT);
    sigprocmask(SIG_BLOCK, &set, NULL);
    signals = signalfd(-1, &set, SFD_CLOEXEC | SFD_NONBLOCK);
    if (signals < 0 || lookup()) {
        perror("eidolon-sensord: no QRTR bus");
        return 1;
    }
    say("waiting for the sensor service of the DSP", NULL);

    while (!quit) {
        if (!up) {
            wait_for(0, NULL);
            continue;
        }
        int have[SENSORS] = { 0 }, light = 0, found = 0, r = 0;
        double until = now() + all_by;
        while (r >= 0 && found < SENSORS) {
            for (int i = 0; i < SENSORS && r >= 0; i++) {
                if (have[i])
                    continue;
                for (int t = 0; t < (i == LIGHT ? n : 1); t++) {
                    r = probe(sensors[i], i == LIGHT ? types[t] : NULL, i == LIGHT ? places[t] : NULL);
                    if (r <= 0) {
                        if (r < 0)
                            break;
                        continue;
                    }
                    have[i] = 1;
                    found++;
                    light = i == LIGHT ? t : light;
                    break;
                }
            }
            if (r < 0 || found == SENSORS || now() >= until)
                break;
            if (wait_for(now() + 2, NULL) == 1)
                r = -1;
        }
        if (r < 0)
            continue;   /* the DSP went or started over */
        for (int i = 0; i < SENSORS; i++)
            if (!have[i])
                say("the DSP has no ", sensors[i]);
        if (!found) {   /* it was started without its files: a restart brings them */
            say("no sensors; waiting for a restart of the DSP", NULL);
            wait_for(0, NULL);
            continue;
        }
        if (have[LIGHT])
            say("light from ", types[light]);
        while (up && !quit) {
            double began = now();
            int status = 0;
            start(argv + 1, types[light], places[light]);
            say("started ", argv[1]);
            r = wait_for(0, &status);
            end();
            if (r == 1)
                break;
            retry = now() - began > RETRY_MAX ? RETRY_MIN : retry;
            say("ended by itself: ", argv[1]);
            r = wait_for(now() + retry, NULL);
            retry = retry * 2 > RETRY_MAX ? RETRY_MAX : retry * 2;
            if (r == 1)
                break;
        }
        if (!quit)
            say("the sensor service went away", NULL);
    }
    end();
    return quit == 2 ? 1 : 0;
}
