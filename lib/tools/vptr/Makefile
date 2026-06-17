# vptr — persistent wlroots virtual pointer (see ../../CLAUDE.md, control.sh).
# Generates client glue from the embedded wlr-virtual-pointer protocol and links
# against libwayland-client. Build deps: wayland-scanner, libwayland-dev,
# pkg-config (installed by ../../bootstrap.sh).
PROTO := wlr-virtual-pointer-unstable-v1
CFLAGS += $(shell pkg-config --cflags wayland-client)
LDLIBS += $(shell pkg-config --libs wayland-client)

vptr: vptr.c $(PROTO)-protocol.c $(PROTO)-client-protocol.h
	$(CC) $(CFLAGS) -o $@ vptr.c $(PROTO)-protocol.c $(LDLIBS)

$(PROTO)-client-protocol.h: $(PROTO).xml
	wayland-scanner client-header $< $@

$(PROTO)-protocol.c: $(PROTO).xml
	wayland-scanner private-code $< $@

clean:
	rm -f vptr $(PROTO)-protocol.c $(PROTO)-client-protocol.h

.PHONY: clean
