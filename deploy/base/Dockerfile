# The base of every Allmachine image: the Selkies desktop without the programs
# that may not be passed on. Google Chrome is proprietary, and RAR's licence
# forbids including it in other software.
#
# Removing them in a later layer would still publish them in the layers below,
# so what is left is copied into an image of its own. That is one large layer.
# It is built by hand and rarely (.github/workflows/base-image.yml), so an
# update of Allmachine does not download it again. See "The base image" in
# docs/development.md.
FROM ghcr.io/selkies-project/selkies/desktop@sha256:71fc0a6836c60675ddb6d326e865de866178b5dd4964efc9229e59ab26278c41 AS upstream
FROM upstream AS trimmed
USER root
COPY trim.sh /tmp/trim.sh
RUN sh /tmp/trim.sh && rm /tmp/trim.sh
FROM scratch
COPY --from=trimmed / /
# A copy has the files only. These are the settings of the image above;
# check.py compares them, so a new version cannot change one unnoticed. Its
# health check is left out: Allmachine's own Dockerfile has another.
ENV PATH=/usr/local/nvidia/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PASSWD=mypasswd \
    LANG=en_US.UTF-8 \
    LANGUAGE=en_US:en \
    LC_ALL=en_US.UTF-8 \
    LD_LIBRARY_PATH=/usr/local/nvidia/lib:/usr/local/nvidia/lib64 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=all \
    __GL_SYNC_TO_VBLANK=0 \
    PIPEWIRE_LATENCY=256/48000 \
    XDG_RUNTIME_DIR=/tmp/runtime-ubuntu \
    PIPEWIRE_RUNTIME_DIR=/tmp/runtime-ubuntu \
    PULSE_RUNTIME_PATH=/tmp/runtime-ubuntu/pulse \
    PULSE_SERVER=unix:/tmp/runtime-ubuntu/pulse/native \
    DBUS_SYSTEM_BUS_ADDRESS=unix:path=/tmp/runtime-ubuntu/dbus-system-bus \
    SELKIES_WAYLAND_COMPOSITOR= \
    SELKIES_WAYLAND_X11_FALLBACK=true \
    SELKIES_PORT=8080 \
    SELKIES_ENABLE_HTTPS=true \
    SELKIES_QUARANTINE_XDG=off \
    APPIMAGE_EXTRACT_AND_RUN=1 \
    DONT_PROMPT_WSL_INSTALL=1 \
    SHELL=/bin/bash \
    USER=ubuntu \
    HOME=/home/ubuntu \
    SELKIES_COMMAND_ENABLED=true \
    QT_QPA_PLATFORMTHEME=gtk3 \
    SELKIES_DESKTOP=true
USER 1000
WORKDIR /home/ubuntu
EXPOSE 8080/tcp
ENTRYPOINT ["/etc/container-entrypoint.sh"]
LABEL org.opencontainers.image.source="https://github.com/Pivion/Allmachine" \
      org.opencontainers.image.title="Base of Allmachine" \
      org.opencontainers.image.description="The Selkies desktop image without Google Chrome and RAR"
