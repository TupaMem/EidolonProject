/*
 * The window's end of the socket to eidolon-input.apk, the keyboard of the small
 * Android (android_input.h has the messages). It is "input" beside the socket
 * of eidolon-composer, in a folder that every process can reach, so only the
 * app's own user is listened to: eidolon-android-mini writes its number into
 * the file "ime" there. Nothing blocks: what Android does not take yet waits here.
 */
#pragma once
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>
#include "android_input.h"

static int ime_ls = -1, ime_fd = -1;
static char ime_dir[80];
static struct bytes { uint8_t *p; size_t n, room; } ime_out, ime_in;

static int bytes_add(struct bytes *b, const void *p, size_t n)
{
    if (b->n + n > b->room) {
        size_t room = (b->n + n) * 2;
        uint8_t *q = realloc(b->p, room);
        if (!q) return 0;
        b->p = q;
        b->room = room;
    }
    if (n) memcpy(b->p + b->n, p, n);
    b->n += n;
    return 1;
}
static void bytes_drop(struct bytes *b, size_t n) /* the first n */
{
    memmove(b->p, b->p + n, b->n - n);
    b->n -= n;
}

static void ime_listen(const char *beside)
{
    const char *end = strrchr(beside, '/');
    struct sockaddr_un a = {.sun_family = AF_UNIX};
    snprintf(ime_dir, sizeof ime_dir, "%.*s", end ? (int)(end - beside) : 1, end ? beside : ".");
    snprintf(a.sun_path, sizeof a.sun_path, "%s/input", ime_dir);
    unlink(a.sun_path);
    ime_ls = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (bind(ime_ls, (struct sockaddr *)&a, sizeof a) < 0 || listen(ime_ls, 1) < 0) {
        fprintf(stderr, "eidolon-android-window: no typing: %s: %s\n", a.sun_path, strerror(errno));
        close(ime_ls);
        ime_ls = -1;
        return;
    }
    chmod(a.sun_path, 0666); /* an app's user connects; who it is, is asked below */
}

/* The user of eidolon-input.apk, from a file that only root (or we) can have written. */
static int ime_user(uid_t *uid)
{
    char path[96], text[16] = "";
    struct stat st;
    snprintf(path, sizeof path, "%s/ime", ime_dir);
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC), ok = 0;
    if (fd < 0) return 0;
    if (!fstat(fd, &st) && S_ISREG(st.st_mode) && (st.st_uid == 0 || st.st_uid == getuid()) && read(fd, text, sizeof text - 1) > 0) {
        char *end;
        unsigned long n = strtoul(text, &end, 10);
        ok = end != text && (*end == '\n' || !*end);
        *uid = n;
    }
    close(fd);
    return ok;
}

static void ime_close(void)
{
    if (ime_fd >= 0) close(ime_fd);
    ime_fd = -1;
    ime_out.n = ime_in.n = 0;
}

/* 1: Android's keyboard is there, in the place of one before. */
static int ime_accept(void)
{
    struct ucred who;
    socklen_t n = sizeof who;
    uid_t uid;
    int fd = accept4(ime_ls, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
    if (fd < 0) return 0;
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &who, &n) < 0 || !ime_user(&uid) || who.uid != uid) {
        fprintf(stderr, "eidolon-android-window: typing: not Android's keyboard, refused\n");
        close(fd);
        return 0;
    }
    ime_close();
    ime_fd = fd;
    fprintf(stderr, "eidolon-android-window: Android's keyboard connected\n");
    return 1;
}

static void ime_flush(void)
{
    while (ime_fd >= 0 && ime_out.n) {
        ssize_t n = send(ime_fd, ime_out.p, ime_out.n, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (n > 0) bytes_drop(&ime_out, n);
        else if (n < 0 && errno == EINTR) continue;
        else {
            if (n < 0 && errno != EAGAIN) ime_close();
            return;
        }
    }
}

/* One message; slot: the window it was typed in, -1 for those without. */
static void ime_send(char what, int slot, const void *body, size_t n)
{
    uint8_t head[INPUT_HEAD + 1] = {what};
    if (ime_fd < 0) return;
    be(head + 1, n + (slot >= 0), 4);
    head[INPUT_HEAD] = slot;
    /* Android takes nothing for a long time: what piles up is not wanted later. */
    if (ime_out.n > 4 * CLIP_MAX || !bytes_add(&ime_out, head, INPUT_HEAD + (slot >= 0)) || !bytes_add(&ime_out, body, n)) {
        ime_close();
        return;
    }
    ime_flush();
}

/* Gives every whole message that came to take(); 0: the other end went away. */
static int ime_read(void (*take)(char what, const uint8_t *body, size_t n))
{
    uint8_t part[4096];
    for (;;) {
        ssize_t n = recv(ime_fd, part, sizeof part, MSG_DONTWAIT);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && errno == EAGAIN) break;
        if (n <= 0 || !bytes_add(&ime_in, part, n)) { ime_close(); return 0; }
        if (ime_in.n > 2 * CLIP_MAX) break; /* the rest at the next turn */
    }
    size_t at = 0;
    while (ime_fd >= 0 && ime_in.n - at >= INPUT_HEAD) {
        size_t n = rd32(ime_in.p + at + 1);
        if (n > CLIP_MAX + 16) { ime_close(); return 0; }
        if (ime_in.n - at - INPUT_HEAD < n) break;
        take(ime_in.p[at], ime_in.p + at + INPUT_HEAD, n);
        at += INPUT_HEAD + n;
    }
    if (ime_fd < 0) return 0;
    if (at) bytes_drop(&ime_in, at);
    return 1;
}
