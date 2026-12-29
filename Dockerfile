# The Selkies desktop without what may not be passed on: deploy/base/.
FROM ghcr.io/pivion/allmachine@sha256:499c4bbb2d74779e12fd4a5c3c199209825c24787e48acbe9c7a15e35a3b9b33 AS base
USER root
FROM base AS clean
RUN mkdir /tmp/app-sources && cp /etc/apt/sources.list.d/ubuntu.sources /tmp/app-sources/ && \
    apt-get -o Dir::Etc::sourceparts=/tmp/app-sources -o Acquire::Retries=3 update
FROM ubuntu:24.04@sha256:b70dd3c4c01054b2d52f59986b17a9b070612a0a8eee1bc8a8dde885bd120e18 AS wayland-helper
WORKDIR /helper
RUN apt-get -o Acquire::Retries=3 update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    build-essential cmake pkg-config ca-certificates curl patch python3 libx11-dev libxext-dev libxfixes-dev \
    libxrandr-dev libxdamage-dev libxtst-dev libxrender-dev libjpeg-turbo8-dev libpam0g-dev zlib1g-dev \
    libpixman-1-dev libglib2.0-dev libpipewire-0.3-dev uuid-dev libwayland-dev libxkbcommon-dev \
    libgnutls28-dev nettle-dev libgmp-dev
COPY deploy/container/wayland/ ./
RUN sh build.sh
# The published parts of the Windows installer, by their SHA-256.
FROM wayland-helper AS windows-files
COPY allmachine/windows.json deploy/container/windows_files.py /build/
RUN python3 -I /build/windows_files.py /build/windows.json /build/windows
# The helper for administrator windows on Windows computers, with its setup.
FROM ubuntu:24.04@sha256:b70dd3c4c01054b2d52f59986b17a9b070612a0a8eee1bc8a8dde885bd120e18 AS admin-input
RUN apt-get -o Acquire::Retries=3 update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends gcc-mingw-w64-x86-64-win32
COPY deploy/windows/admin/ /build/
RUN CROSS=x86_64-w64-mingw32- sh /build/build.sh /out
FROM clean AS runtime
RUN set -eu; \
    DEBIAN_FRONTEND=noninteractive apt-get -o Dir::Etc::sourceparts=/tmp/app-sources install --no-install-recommends -y python3-venv python3-gi gir1.2-gtk-3.0 pcmanfm-qt sshfs; \
    apt-get clean; \
    python3 -m venv /opt/allmachine/venv; \
    mkdir -p /storage/local /storage/nas /var/lib/allmachine; \
    chown 1000:1000 /storage/local; chmod 2770 /storage/local; \
    ln -s /opt/allmachine/workspace/projects /mnt/projects; \
    groupadd --gid 19001 allmachine; useradd --uid 19001 -g allmachine -d /var/lib/allmachine -M allmachine
WORKDIR /opt/allmachine
RUN sed -i "s/ --public --port=/ --port=/" /etc/selkies-entrypoint.sh && ! grep -q " --public " /etc/selkies-entrypoint.sh
COPY requirements.lock .
RUN /opt/allmachine/venv/bin/pip install --no-cache-dir --require-hashes -r requirements.lock
RUN curl -fsSL --retry 3 https://registry.npmjs.org/@novnc/novnc/-/novnc-1.7.0.tgz -o /tmp/novnc.tgz && \
    echo '32689f18d6abe96bc6530828a6bd0b9ae33bda07c083a6575ed255b5a8f2e903  /tmp/novnc.tgz' | sha256sum -c - && \
    mkdir -p /opt/allmachine/novnc && tar -xzf /tmp/novnc.tgz --strip-components=1 -C /opt/allmachine/novnc && \
    chmod -R a+rX /opt/allmachine/novnc && rm /tmp/novnc.tgz
RUN set -eu; \
    curl -fsSL --retry 3 https://registry.npmjs.org/@xterm/xterm/-/xterm-6.0.0.tgz -o /tmp/xterm.tgz; \
    curl -fsSL --retry 3 https://registry.npmjs.org/@xterm/addon-fit/-/addon-fit-0.11.0.tgz -o /tmp/fit.tgz; \
    echo '908e66e04af6c8dc6b00dd3b54de088e2e81e5ed866284fd6c2fb3c2d1c7a3f6  /tmp/xterm.tgz' | sha256sum -c -; \
    echo '26003b4517a132b64e4ff228fd88a5fda3fff5e606c76093f6dcff772e9ecec0  /tmp/fit.tgz' | sha256sum -c -; \
    mkdir xterm; \
    tar xOf /tmp/xterm.tgz package/lib/xterm.js > xterm/xterm.js; \
    tar xOf /tmp/xterm.tgz package/css/xterm.css > xterm/xterm.css; \
    tar xOf /tmp/xterm.tgz package/LICENSE > xterm/xterm.LICENSE; \
    tar xOf /tmp/fit.tgz package/lib/addon-fit.js > xterm/addon-fit.js; \
    tar xOf /tmp/fit.tgz package/LICENSE > xterm/addon-fit.LICENSE; \
    chmod -R a+rX xterm; rm /tmp/xterm.tgz /tmp/fit.tgz
COPY --from=wayland-helper /helper/wayland-helper.zip ./wayland-helper.zip
COPY --from=windows-files /build/windows ./windows
COPY --from=admin-input /out/setup.exe ./admin-input/setup.exe
COPY allmachine ./allmachine
COPY deploy/container ./container
COPY deploy/chromium-seccomp.json ./chromium-seccomp.json
COPY AGENTS.md LICENSE THIRD-PARTY.md ./
# The older two-service layout takes its service definition from the image
# when it installs a published release.
COPY deploy/compose.two-service.yaml ./compose.yaml
# The commands start the server's current version where there is one, see command.py.
RUN chmod -R a+rX allmachine container && \
    for name in "" -admin -app -home -nas -notes -notify -tunnel -vm; do \
        install -m755 container/command.py "/usr/local/bin/allmachine$name" || exit 1; \
    done && \
    install -m755 container/launcher.py /usr/local/bin/allmachine-launcher && \
    install -m755 container/software.py /usr/local/bin/allmachine-software && \
    install -Dm644 container/allmachine.png /usr/share/pixmaps/allmachine.png && \
    install -m644 container/allmachine.desktop /usr/share/applications/allmachine.desktop && \
    install -m644 container/allmachine-software.desktop /usr/share/applications/allmachine-software.desktop
LABEL org.opencontainers.image.title="Allmachine" \
      org.opencontainers.image.description="Browser access to Linux desktops, shared project folders and registered computers" \
      org.opencontainers.image.source="https://github.com/Pivion/Allmachine" \
      org.opencontainers.image.licenses="AGPL-3.0-only"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8790
HEALTHCHECK --interval=20s --timeout=6s --start-period=45s --retries=4 CMD ["python3","/opt/allmachine/container/health.py"]
ENTRYPOINT ["/usr/bin/python3","-m","container.entry"]
