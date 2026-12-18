#!/bin/bash
set -eu
cd "$HOME"
export PATH="$HOME/.local/bin:$PATH"
mkdir -p .local/share/applications .cache/allmachine Desktop .local/share/allmachine
if [ "$SHARED_WORKSPACE" = 1 ]; then
    if [ ! -e Projects ] && [ ! -L Projects ]; then ln -s /mnt/projects Projects; fi
    if [ "${MACHINE_FOLDERS:-}" = 1 ] && [ ! -e "Machine folders" ] && [ ! -L "Machine folders" ]; then ln -s /opt/allmachine/machine-folders "Machine folders"; fi
    if [ ! -e Storage ] && [ ! -L Storage ]; then ln -s /opt/allmachine/workspace/locations Storage; fi
fi
# All three apps discover user skills in their own persistent home directories.
roots=(.agents)
if [ "$DESKTOP_PROFILE" = bundled ]; then roots+=(.claude .hermes); fi
for root in "${roots[@]}"; do
    folder="$HOME/$root/skills/allmachine"
    mkdir -p "$folder"
    if [ ! -e "$folder/SKILL.md" ] || [ -e "$folder/.allmachine-managed" ]; then
        install -m644 /opt/allmachine/container/allmachine/SKILL.md "$folder/SKILL.md"
        touch "$folder/.allmachine-managed"
    fi
done
if [ "$DESKTOP_PROFILE" = bundled ]; then
for app in codex claude hermes; do
    if [ "$app" = hermes ] && [ "${ENABLE_HERMES:-0}" != 1 ]; then continue; fi
    case "$app" in
      codex) label="Codex · ChatGPT"; cmd="/usr/bin/chatgpt"; icon=chatgpt ;;
      claude) label="Claude Code"; cmd='/usr/bin/claude-desktop "claude://code/new?source=desktop_action"'; icon=claude-desktop ;;
      hermes) label="Hermes Desktop"; cmd="/home/ubuntu/.local/bin/hermes desktop --skip-build"; icon=hermes ;;
    esac
    file=".local/share/applications/allmachine-$app.desktop"
    printf '%s\n' '[Desktop Entry]' 'Type=Application' "Name=$label" "Exec=$cmd" "Icon=$icon" 'Terminal=false' 'Categories=Development;' > "$file"
    install -m755 "$file" "Desktop/allmachine-$app.desktop"
done
fi
install -m755 /usr/share/applications/allmachine.desktop Desktop/allmachine.desktop
update-desktop-database .local/share/applications || true
(
    for i in $(seq 1 90); do
        if [ -S /tmp/.X11-unix/X20 ] && DISPLAY=:20 xdpyinfo >/dev/null 2>&1 && pgrep -x selkies-desktop >/dev/null; then
            sleep 2
            DISPLAY=:20 dbus-run-session -- /usr/local/bin/allmachine-launcher > .cache/allmachine/launcher.log 2>&1
            exit
        fi
        sleep 1
    done
) &
if [ "$DESKTOP_PROFILE" != bundled ] || [ "${ENABLE_HERMES:-0}" != 1 ]; then wait; exit 0; fi
if [ ! -x "$HOME/.local/bin/hermes" ]; then
    echo "Preparing Hermes Desktop in the persistent agent home."
    curl -fsSL --retry 3 https://hermesagent.com/install.sh -o .cache/allmachine/install-hermes.sh
    bash .cache/allmachine/install-hermes.sh --non-interactive --no-gateway-service --skip-browser --skip-computer-use > .cache/allmachine/hermes-install.log 2>&1 || { echo "Hermes setup failed. See ~/.cache/allmachine/hermes-install.log"; exit 1; }
fi
if [ ! -x "$HOME/.hermes/hermes-agent/apps/desktop/release/linux-unpacked/Hermes" ]; then
    MAKEFLAGS=-j2 hermes desktop --build-only >.cache/allmachine/hermes-desktop-build.log 2>&1 || { echo "Hermes build failed. See ~/.cache/allmachine/hermes-desktop-build.log"; exit 1; }
fi
echo "Desktop applications ready."
wait
