#!/bin/bash
# Inject a moving test pattern into a private PipeWire instance.
set -eu
dbus-run-session -- python3 portal.py
export XDG_RUNTIME_DIR=/tmp/session
mkdir -m 700 "$XDG_RUNTIME_DIR"
pipewire > /tmp/pipewire.log 2>&1 &
trap 'tail -n 10 /tmp/*.log' ERR

wait_for_port() {
    for attempt in {1..100}; do
        if pw-link "$1" | grep -q "^$2$"; then return 0; fi
        sleep 0.05
    done
    return 1
}

for attempt in {1..100}; do
    if [ -S "$XDG_RUNTIME_DIR/pipewire-0" ]; then break; fi
    sleep 0.05
done

for video in "1920 1080 RGBA" "2560 1600 RGBA" "640 480 BGRA" "640 480 RGBx" "640 480 BGRx"; do
    set -- $video
    echo "$video"
    gst-launch-1.0 -q videotestsrc is-live=true pattern=ball ! \
        "video/x-raw,format=$3,width=$1,height=$2,framerate=60/1" ! pipewiresink mode=provide \
        stream-properties="props,node.name=source,media.class=Video/Source" >/tmp/gst.log 2>&1 &
    pid=$!
    wait_for_port -o source:capture_1
    id=$(pw-dump | python3 -c 'import json,sys
# pw-dump can append change events after the initial snapshot.
nodes, _ = json.JSONDecoder().raw_decode(sys.stdin.read().lstrip())
print(next(o["id"] for o in nodes if o["type"]=="PipeWire:Interface:Node"
           and o["info"]["props"].get("node.name")=="source"))')
    timeout 10 ./fixture "$id" "$1" "$2" &
    client=$!
    wait_for_port -i fixture:input_1
    pw-link source:capture_1 fixture:input_1
    wait "$client"
    kill "$pid"
    wait "$pid" || true
done
