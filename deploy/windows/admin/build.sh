#!/bin/sh
# Builds setup.exe, which holds helper.exe, with MinGW-w64. Usage: build.sh FOLDER
# Set MINGW to extra options where the compiler is not installed in its usual place.
set -eu
out=$(mkdir -p "$1" && cd "$1" && pwd)
cd "$(dirname "$0")"
cross=${CROSS:-x86_64-w64-mingw32-}
# The same source gives the same bytes: no time stamps.
flags="-std=c11 -O2 -Wall -Wextra -Werror -Wno-cast-function-type -municode -mwindows -static -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
  -Wl,-e,hardened_start,--dynamicbase,--nxcompat,--high-entropy-va,--no-insert-timestamp -s ${MINGW:-}"
"${cross}gcc" $flags -o "$out/helper.exe" helper.c -ladvapi32 -luser32 -lgdi32 -lole32 -lshell32 -luuid
"${cross}windres" ${WINDRES:-} -DHELPER_FILE="\\\"$out/helper.exe\\\"" -o "$out/setup.o" setup.rc
"${cross}gcc" $flags -o "$out/setup.exe" setup.c "$out/setup.o" -ladvapi32 -luser32 -lole32 -loleaut32 -lshell32 -luuid
rm "$out/setup.o"
