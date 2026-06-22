# syntax=docker/dockerfile:1
# SentinelFlow — headless WC3 fleet in a container. ONE image, two roles
# (SF_ROLE=instance|daemon, see docker/entrypoint.sh).
#
# GPU is Intel (iGPU Iris Xe OR discrete Arc A770) — the SAME Mesa ANV/Vulkan
# path, so this image is GPU-portable: it renders on whatever /dev/dri the host
# passes in. NOT nvidia — no nvidia-container-toolkit; GPU "enable" = a
# `--device /dev/dri` mount (see docker/README.md + docker-compose.yml).
#
# WC3 is NEVER baked in (copyright + ~3G): the golden WINEPREFIX is bind-mounted
# at /golden and copied per-instance at runtime by lib/scripts/prefix.sh.
#
# Wine is built from source by default (portable: works on a bare A770 box).
# For fast LOCAL iteration, tar an existing /opt/wine into the context and build
# with --build-arg WINE_STAGE=wine-prebuilt:
#     tar -C /opt -I 'zstd -10' -cf wine-opt.tar.zst wine
#     docker build --build-arg WINE_STAGE=wine-prebuilt -t sentinelflow .

# An ARG used in a FROM must be declared before the first FROM (a global ARG).
ARG WINE_STAGE=wine-source

# ---- wine from source (default; mirrors lib/scripts/bootstrap.sh) ------------
FROM ubuntu:24.04 AS wine-source
ARG WINE_VERSION=11.11
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential gcc-mingw-w64 flex bison wget xz-utils ca-certificates \
      libfreetype-dev libx11-dev libxext-dev libxrandr-dev libxi-dev \
      libxcursor-dev libxrender-dev libgl-dev libglu1-mesa-dev \
      libasound2-dev libpulse-dev libgnutls28-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
# WoW64 build: one x86_64 host build whose PE side covers 32- AND 64-bit Windows
# apps (via mingw) — 32-bit WC3 runs with NO i386 host libs.
RUN series="${WINE_VERSION%%.*}.x" \
 && wget -q -O wine.tar.xz "https://dl.winehq.org/wine/source/${series}/wine-${WINE_VERSION}.tar.xz" \
 && tar xf wine.tar.xz && mv "wine-${WINE_VERSION}" src \
 && mkdir bld && cd bld \
 && ../src/configure --enable-archs=i386,x86_64 --prefix=/opt/wine \
 && make -j"$(nproc)" && make install \
 && rm -rf /build

# ---- wine prebuilt (fast LOCAL path; needs wine-opt.tar.zst in context) ------
FROM ubuntu:24.04 AS wine-prebuilt
RUN apt-get update && apt-get install -y --no-install-recommends zstd \
 && rm -rf /var/lib/apt/lists/*
COPY wine-opt.tar.zst /tmp/wine-opt.tar.zst
RUN mkdir -p /opt && tar -I zstd -xf /tmp/wine-opt.tar.zst -C /opt && rm /tmp/wine-opt.tar.zst

# ---- DXVK (D3D8/9 -> Vulkan) — the "higher wrapper": routes WC3 through Vulkan
# on the Intel ANV instead of wined3d (D3D->OpenGL), and unlocks DXVK_FRAME_RATE
# to cap the otherwise-uncapped old engine (which spins a CPU core headless).
# WC3 1.26 is 32-bit -> the x32 dlls go in the prefix's syswow64.
FROM ubuntu:24.04 AS dxvk
ARG DXVK_VERSION=2.4.1
RUN apt-get update && apt-get install -y --no-install-recommends wget ca-certificates tar \
 && rm -rf /var/lib/apt/lists/*
RUN wget -q -O /tmp/dxvk.tar.gz \
      "https://github.com/doitsujin/dxvk/releases/download/v${DXVK_VERSION}/dxvk-${DXVK_VERSION}.tar.gz" \
 && mkdir -p /opt/dxvk && tar xf /tmp/dxvk.tar.gz -C /opt/dxvk --strip-components=1 \
 && ls /opt/dxvk/x32/d3d8.dll /opt/dxvk/x32/d3d9.dll /opt/dxvk/x32/dxgi.dll

# ---- select which wine stage feeds the runtime (WINE_STAGE, global ARG above) -
FROM ${WINE_STAGE} AS wine

# ---- runtime ----------------------------------------------------------------
FROM ubuntu:24.04 AS runtime
ENV DEBIAN_FRONTEND=noninteractive
# Headless GPU stack (sway/wlroots + nested Xwayland + grim capture), the wine
# runtime libs, Mesa Vulkan (Intel ANV: DXVK target), iproute2 (the LAN
# limited-broadcast route), and python for the control plane.
RUN apt-get update && apt-get install -y --no-install-recommends \
      sway grim xwayland xdotool x11-utils iproute2 tini ca-certificates \
      mesa-vulkan-drivers libvulkan1 vulkan-tools \
      libgbm1 libegl1 libgles2 libgl1 libglu1-mesa \
      libfreetype6 libx11-6 libxext6 libxrandr2 libxi6 libxcursor1 libxrender1 \
      libasound2t64 libpulse0 libgnutls30 libxkbcommon0 \
      python3 python3-venv python3-pip \
 && rm -rf /var/lib/apt/lists/*

COPY --from=wine /opt/wine /opt/wine
# DXVK x32 dlls staged here; the entrypoint copies them into each prefix's
# syswow64 when SF_DXVK!=0 (the prefix already overrides d3d8/d3d9/dxgi=native).
COPY --from=dxvk /opt/dxvk/x32 /opt/dxvk/x32

# No audio device in a container -> WC3 pops a blocking "sound is disabled" dialog
# at boot (which stalls the recon boot gate waiting on main_menu). A null ALSA
# default lets wine "init" sound to nowhere, so the game boots straight to the
# menu exactly like a bare-metal host with audio.
RUN printf 'pcm.!default { type null }\nctl.!default { type null }\n' > /etc/asound.conf

# Control-plane venv (mirrors bootstrap.sh: cv2/numpy detection, i3ipc sway,
# python-xlib XTEST input). Lives at /opt/venv; symlinked to /app/.venv so the
# sf/sfd/launch.sh `$ROOT/.venv` lookups resolve unchanged.
RUN python3 -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
 && /opt/venv/bin/pip install --no-cache-dir numpy opencv-python-headless i3ipc python-xlib

WORKDIR /app
COPY lib /app/lib
COPY sf sfd /app/
COPY docker/entrypoint.sh /usr/local/bin/sf-entrypoint
RUN ln -s /opt/venv /app/.venv \
 && chmod +x /usr/local/bin/sf-entrypoint /app/sf /app/sfd

ENV WINE=/opt/wine/bin/wine \
    MODE=gpu \
    DRM_NODE=/dev/dri/renderD128 \
    GOLDEN=/golden \
    SF_PREFIX_DIR=/prefixes \
    SF_STATE_DIR=/state \
    SF_URL_DIR=/run/sf \
    XDG_RUNTIME_DIR=/run/xdg \
    HOME=/root

# tini reaps the wine/sway/Xwayland tree on stop (PID 1 zombie reaping).
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/sf-entrypoint"]
