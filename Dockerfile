ARG DESKTOP_PROFILE=clean
FROM ghcr.io/selkies-project/selkies/desktop@sha256:71fc0a6836c60675ddb6d326e865de866178b5dd4964efc9229e59ab26278c41 AS base
USER root
FROM base AS bundled
RUN set -eu; \
    curl -fsSL --retry 3 https://downloads.claude.ai/claude-desktop/key.asc -o /usr/share/keyrings/claude-desktop-archive-keyring.asc; \
    gpg --batch --show-keys --with-colons /usr/share/keyrings/claude-desktop-archive-keyring.asc | grep -q '^fpr:::::::::31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE:'; \
    printf '%s\n' 'deb [signed-by=/usr/share/keyrings/claude-desktop-archive-keyring.asc] https://downloads.claude.ai/claude-desktop/apt/stable stable main' > /etc/apt/sources.list.d/claude-desktop.list; \
    mkdir /tmp/app-sources; cp /etc/apt/sources.list.d/ubuntu.sources /etc/apt/sources.list.d/claude-desktop.list /tmp/app-sources/; \
    apt-get -o Dir::Etc::sourceparts=/tmp/app-sources -o Acquire::Retries=3 update; \
    DEBIAN_FRONTEND=noninteractive apt-get -o Dir::Etc::sourceparts=/tmp/app-sources install --no-install-recommends -y claude-desktop build-essential pkg-config libsecret-1-0; \
    apt-get clean
RUN set -eu; \
    curl --proto '=https' -fLsS --retry 3 https://persistent.oaistatic.com/codex-app-prod/linux/deb/latest/chatgpt_amd64.deb -o /tmp/chatgpt_amd64.deb; \
    test "$(dpkg-deb -f /tmp/chatgpt_amd64.deb Package)" = chatgpt; \
    DEBIAN_FRONTEND=noninteractive apt-get -o Dir::Etc::sourceparts=/tmp/app-sources install --no-install-recommends -y /tmp/chatgpt_amd64.deb; \
    dpkg-query -W chatgpt claude-desktop; \
    apt-get clean; rm -f /tmp/chatgpt_amd64.deb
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
FROM ${DESKTOP_PROFILE} AS runtime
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
COPY requirements.txt .
RUN /opt/allmachine/venv/bin/pip install --no-cache-dir -r requirements.txt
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
ARG DESKTOP_PROFILE
ARG APT_PACKAGES=""
ENV DESKTOP_PROFILE=$DESKTOP_PROFILE APT_PACKAGES=$APT_PACKAGES
RUN set -eu; \
    if [ -n "$APT_PACKAGES" ]; then \
    python3 -c 'import os,re; names=os.environ["APT_PACKAGES"].split(); assert names and all(re.fullmatch("[a-z0-9][a-z0-9+.-]*",n) and not n.endswith("-") for n in names)' && \
    mkdir /tmp/ubuntu-only && cp /etc/apt/sources.list.d/ubuntu.sources /tmp/ubuntu-only/ && \
    apt-get -o Dir::Etc::sourceparts=/tmp/ubuntu-only -o Acquire::Retries=3 update && \
    DEBIAN_FRONTEND=noninteractive apt-get -o Dir::Etc::sourceparts=/tmp/ubuntu-only install -y --no-install-recommends $APT_PACKAGES && apt-get clean; \
    fi
COPY --from=wayland-helper /helper/wayland-helper.zip ./wayland-helper.zip
COPY allmachine ./allmachine
COPY deploy/container ./container
COPY deploy/chromium-seccomp.json ./chromium-seccomp.json
COPY AGENTS.md LICENSE THIRD-PARTY.md ./
# A published release carries its own service definition for the updater.
COPY compose.yaml ./compose.yaml
RUN chmod -R a+rX allmachine container && install -m755 container/agent.py /usr/local/bin/allmachine && \
    install -m755 container/launcher.py /usr/local/bin/allmachine-launcher && \
    install -m755 container/software.py /usr/local/bin/allmachine-software && \
    install -m755 container/admin.py /usr/local/bin/allmachine-admin && \
    install -m644 container/allmachine.desktop /usr/share/applications/allmachine.desktop && \
    install -m644 container/allmachine-software.desktop /usr/share/applications/allmachine-software.desktop
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8790
HEALTHCHECK --interval=20s --timeout=6s --start-period=45s --retries=4 CMD ["python3","/opt/allmachine/container/health.py"]
ENTRYPOINT ["/usr/bin/python3","-m","container.start"]
