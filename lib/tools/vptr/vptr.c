// Persistent virtual pointer for headless wlroots (sway). Holds one
// zwlr_virtual_pointer_v1 alive for the whole session so the seat keeps the
// pointer capability and the focused surface keeps stable pointer focus.
// Reads commands on stdin:
//   abs X Y     absolute motion to X,Y (within EXTENT, default 1024x768)
//   rel DX DY   relative motion by DX,DY (what a physical mouse sends — WC3's
//               in-game UI overlays only register a click after a recent
//               RELATIVE motion; absolute alone doesn't "wake" the seat pointer)
//   btn         left press + release (a full click)
//   down / up   left press / release separately
//   q           quit
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wayland-client.h>
#include "wlr-virtual-pointer-unstable-v1-client-protocol.h"

#define BTN_LEFT 0x110
static struct wl_seat *seat;
static struct zwlr_virtual_pointer_manager_v1 *mgr;
static int EW = 1024, EH = 768;

static void reg_global(void *d, struct wl_registry *r, uint32_t name,
                       const char *iface, uint32_t ver) {
    if (!strcmp(iface, wl_seat_interface.name))
        seat = wl_registry_bind(r, name, &wl_seat_interface, 1);
    else if (!strcmp(iface, zwlr_virtual_pointer_manager_v1_interface.name))
        mgr = wl_registry_bind(r, name, &zwlr_virtual_pointer_manager_v1_interface, 1);
}
static void reg_remove(void *d, struct wl_registry *r, uint32_t name) {}
static const struct wl_registry_listener reg_l = { reg_global, reg_remove };

int main(int argc, char **argv) {
    if (argc >= 3) { EW = atoi(argv[1]); EH = atoi(argv[2]); }
    struct wl_display *dpy = wl_display_connect(NULL);
    if (!dpy) { fprintf(stderr, "no wayland display\n"); return 1; }
    struct wl_registry *reg = wl_display_get_registry(dpy);
    wl_registry_add_listener(reg, &reg_l, NULL);
    wl_display_roundtrip(dpy);
    if (!mgr) { fprintf(stderr, "no zwlr_virtual_pointer_manager_v1\n"); return 2; }
    // NOTE: tried create_virtual_pointer_with_output (as wayvnc does) hoping the
    // output binding would make clicks reach the in-game UI overlays — but it
    // BROKE menu/world clicks (absolute-motion routing changed; LAN button stopped
    // responding). Output-less works for menus + the in-game world; the overlay
    // gap is not the output binding. Kept output-less.
    struct zwlr_virtual_pointer_v1 *p =
        zwlr_virtual_pointer_manager_v1_create_virtual_pointer(mgr, seat);
    wl_display_roundtrip(dpy);
    fprintf(stderr, "vptr ready (extent %dx%d)\n", EW, EH);

    uint32_t t = 1;
    char line[128];
    while (fgets(line, sizeof line, stdin)) {
        int x, y;
        if (sscanf(line, "abs %d %d", &x, &y) == 2) {
            zwlr_virtual_pointer_v1_motion_absolute(p, t++, x, y, EW, EH);
            zwlr_virtual_pointer_v1_frame(p);
        } else if (sscanf(line, "rel %d %d", &x, &y) == 2) {
            zwlr_virtual_pointer_v1_motion(p, t++, wl_fixed_from_int(x), wl_fixed_from_int(y));
            zwlr_virtual_pointer_v1_frame(p);
        } else if (!strncmp(line, "btn", 3)) {
            zwlr_virtual_pointer_v1_button(p, t++, BTN_LEFT, 1);
            zwlr_virtual_pointer_v1_frame(p);
            zwlr_virtual_pointer_v1_button(p, t++, BTN_LEFT, 0);
            zwlr_virtual_pointer_v1_frame(p);
        } else if (!strncmp(line, "down", 4)) {
            zwlr_virtual_pointer_v1_button(p, t++, BTN_LEFT, 1);
            zwlr_virtual_pointer_v1_frame(p);
        } else if (!strncmp(line, "up", 2)) {
            zwlr_virtual_pointer_v1_button(p, t++, BTN_LEFT, 0);
            zwlr_virtual_pointer_v1_frame(p);
        } else if (line[0] == 'q') {
            break;
        }
        wl_display_flush(dpy);
        wl_display_roundtrip(dpy);
    }
    zwlr_virtual_pointer_v1_destroy(p);
    wl_display_disconnect(dpy);
    return 0;
}
