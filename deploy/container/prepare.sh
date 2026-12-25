#!/bin/bash
set -eu
cd "$HOME"
export PATH="$HOME/.local/bin:$PATH"
mkdir -p .local/share/applications .cache/allmachine Desktop .local/share/allmachine
# What the removed agent chat kept in this home.
(cd .local/state/allmachine 2>/dev/null && rm -rf chat-images chat-*.json sessions-*.json sessions-*.json.new responder-*.log) || true
if [ "$SHARED_WORKSPACE" = 1 ]; then
    if [ ! -e Projects ] && [ ! -L Projects ]; then ln -s /mnt/projects Projects; fi
    if [ "${MACHINE_FOLDERS:-}" = 1 ] && [ ! -e "Machine folders" ] && [ ! -L "Machine folders" ]; then ln -s /opt/allmachine/machine-folders "Machine folders"; fi
    if [ ! -e Storage ] && [ ! -L Storage ]; then ln -s /opt/allmachine/workspace/locations Storage; fi
fi
# Keep user-managed shortcuts and configuration intact across recreations.
selected() {
    case "$1" in
      codex) test -x /usr/bin/chatgpt ;;
      claude) test -x /usr/bin/claude-desktop ;;
      hermes) test "${ENABLE_HERMES:-0}" = 1 ;;
    esac
}
# The guide goes with the command: the server's current one where there is one.
guide=/opt/allmachine/workspace/tools/current/deploy/container/allmachine/SKILL.md
[ -f "$guide" ] || guide=/opt/allmachine/container/allmachine/SKILL.md
roots=(.agents)
if selected claude; then roots+=(.claude); fi
if selected hermes; then roots+=(.hermes); fi
for root in "${roots[@]}"; do
    folder="$HOME/$root/skills/allmachine"
    mkdir -p "$folder"
    if [ ! -e "$folder/SKILL.md" ] || [ -e "$folder/.allmachine-managed" ]; then
        install -m644 "$guide" "$folder/SKILL.md"
        touch "$folder/.allmachine-managed"
    fi
done
for app in codex claude hermes; do
    case "$app" in
      codex) label="Codex · ChatGPT"; cmd="/usr/bin/chatgpt"; icon=chatgpt ;;
      claude) label="Claude Code"; cmd='/usr/bin/claude-desktop "claude://code/new?source=desktop_action"'; icon=claude-desktop ;;
      hermes) label="Hermes Desktop"; cmd="/home/ubuntu/.local/bin/hermes desktop --skip-build"; icon=hermes ;;
    esac
    file=".local/share/applications/allmachine-$app.desktop"
    shortcut="Desktop/allmachine-$app.desktop"
    if selected "$app"; then
        printf '%s\n' '[Desktop Entry]' 'Type=Application' "Name=$label" "Exec=$cmd" "Icon=$icon" 'Terminal=false' 'Categories=Development;' > "$file"
        install -m755 "$file" "$shortcut"
    else
        for path in "$file" "$shortcut"; do
            if [ -f "$path" ] && grep -Fxq "Exec=$cmd" "$path"; then unlink "$path"; fi
        done
    fi
done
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
if ! selected hermes; then wait; exit 0; fi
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
