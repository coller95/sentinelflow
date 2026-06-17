# vkbd — persistent wlroots virtual keyboard (see ../../CLAUDE.md, control.sh).
# Companion to ../vptr. Build deps: wayland-scanner, libwayland-dev,
# libxkbcommon-dev, pkg-config (installed by ../../bootstrap.sh).
PROTO := virtual-keyboard-unstable-v1
CFLAGS += $(shell pkg-config --cflags wayland-client xkbcommon)
LDLIBS += $(shell pkg-config --libs wayland-client xkbcommon)

vkbd: vkbd.c $(PROTO)-protocol.c $(PROTO)-client-protocol.h
	$(CC) $(CFLAGS) -o $@ vkbd.c $(PROTO)-protocol.c $(LDLIBS)

$(PROTO)-client-protocol.h: $(PROTO).xml
	wayland-scanner client-header $< $@

$(PROTO)-protocol.c: $(PROTO).xml
	wayland-scanner private-code $< $@

clean:
	rm -f vkbd $(PROTO)-protocol.c $(PROTO)-client-protocol.h

.PHONY: clean
