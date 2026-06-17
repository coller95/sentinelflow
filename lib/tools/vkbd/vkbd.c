// Persistent virtual keyboard for headless wlroots (sway). Companion to vptr:
// holds one zwp_virtual_keyboard_v1 alive for the whole session and uploads a
// default (us) xkb keymap once, so the seat keeps a keyboard and the focused
// surface keeps keyboard focus. Reads commands on stdin:
//   key C       press + release the key for ASCII char C  (e.g. "key l")
//   kc N        press + release evdev keycode N
//   q           quit
// Wayland key() takes the Linux evdev keycode (the compositor adds 8 for xkb).
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/mman.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>
#include "virtual-keyboard-unstable-v1-client-protocol.h"

static struct wl_seat *seat;
static struct zwp_virtual_keyboard_manager_v1 *mgr;

static void reg_global(void *d, struct wl_registry *r, uint32_t name,
                       const char *iface, uint32_t ver) {
    if (!strcmp(iface, wl_seat_interface.name))
        seat = wl_registry_bind(r, name, &wl_seat_interface, 1);
    else if (!strcmp(iface, zwp_virtual_keyboard_manager_v1_interface.name))
        mgr = wl_registry_bind(r, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
}
static void reg_remove(void *d, struct wl_registry *r, uint32_t name) {}
static const struct wl_registry_listener reg_l = { reg_global, reg_remove };

// ASCII -> Linux evdev keycode (us layout). 0 = unmapped.
static int evdev_for(char c) {
    static const char *row = "1234567890";          // KEY_1=2 .. KEY_0=11
    static const struct { char c; int kc; } letters[] = {
        {'a',30},{'b',48},{'c',46},{'d',32},{'e',18},{'f',33},{'g',34},{'h',35},
        {'i',23},{'j',36},{'k',37},{'l',38},{'m',50},{'n',49},{'o',24},{'p',25},
        {'q',16},{'r',19},{'s',31},{'t',20},{'u',22},{'v',47},{'w',17},{'x',45},
        {'y',21},{'z',44},
    };
    if (c >= 'A' && c <= 'Z') c += 32;
    for (size_t i = 0; i < sizeof letters / sizeof *letters; i++)
        if (letters[i].c == c) return letters[i].kc;
    const char *p = strchr(row, c);
    if (p) return 2 + (int)(p - row);
    switch (c) {
        case '\n': case '\r': return 28;  // KEY_ENTER
        case ' ':             return 57;  // KEY_SPACE
        case 27:              return 1;   // KEY_ESC
        default:              return 0;
    }
}

// Build the default xkb keymap, hand it to the compositor over a memfd.
static int upload_keymap(struct zwp_virtual_keyboard_v1 *kb) {
    struct xkb_context *ctx = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    struct xkb_keymap *km = xkb_keymap_new_from_names(ctx, NULL, XKB_KEYMAP_COMPILE_NO_FLAGS);
    if (!km) { fprintf(stderr, "xkb keymap failed\n"); return -1; }
    char *str = xkb_keymap_get_as_string(km, XKB_KEYMAP_FORMAT_TEXT_V1);
    size_t size = strlen(str) + 1;
    int fd = memfd_create("keymap", MFD_CLOEXEC);
    if (fd < 0 || write(fd, str, size) != (ssize_t)size) { perror("memfd"); return -1; }
    zwp_virtual_keyboard_v1_keymap(kb, XKB_KEYMAP_FORMAT_TEXT_V1, fd, size);
    close(fd); free(str);
    xkb_keymap_unref(km); xkb_context_unref(ctx);
    return 0;
}

int main(void) {
    struct wl_display *dpy = wl_display_connect(NULL);
    if (!dpy) { fprintf(stderr, "no wayland display\n"); return 1; }
    struct wl_registry *reg = wl_display_get_registry(dpy);
    wl_registry_add_listener(reg, &reg_l, NULL);
    wl_display_roundtrip(dpy);
    if (!mgr || !seat) { fprintf(stderr, "no virtual_keyboard_manager / seat\n"); return 2; }
    struct zwp_virtual_keyboard_v1 *kb =
        zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(mgr, seat);
    if (upload_keymap(kb) < 0) return 3;
    wl_display_roundtrip(dpy);
    fprintf(stderr, "vkbd ready\n");

    uint32_t t = 1;
    char line[128];
    while (fgets(line, sizeof line, stdin)) {
        int kc = 0; char c;
        if (sscanf(line, "kc %d", &kc) == 1) {
            /* kc set */
        } else if (sscanf(line, "key %c", &c) == 1) {
            kc = evdev_for(c);
        } else if (line[0] == 'q') {
            break;
        }
        if (kc > 0) {
            zwp_virtual_keyboard_v1_key(kb, t++, kc, 1);
            zwp_virtual_keyboard_v1_key(kb, t++, kc, 0);
        }
        wl_display_flush(dpy);
        wl_display_roundtrip(dpy);
    }
    zwp_virtual_keyboard_v1_destroy(kb);
    wl_display_disconnect(dpy);
    return 0;
}
