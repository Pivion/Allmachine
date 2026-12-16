#!/bin/sh
# Allmachine's modified TigerVNC 1.16.2 (2026-12-17), see cosmic.patch.
# Run in Ubuntu 24.04 with the dependencies in the wayland-helper stage
# of the Allmachine Dockerfile. To rebuild offline, unpack the zip in a
# new directory with those dependencies installed, then run sh build.sh.
set -eu
archive=tigervnc-1.16.2-source.tar.gz
if [ ! -e "$archive" ]; then
    curl -fsSL --retry 3 https://codeload.github.com/TigerVNC/tigervnc/tar.gz/refs/tags/v1.16.2 -o "$archive"
fi
echo "b107c0c8b8a962594281690366c24186e95c2ea4a169acbc0076aa62ed01f467  $archive" | sha256sum -c -
tar xzf "$archive"
src=tigervnc-1.16.2
patch -d "$src" -p1 < cosmic.patch
cmake -S "$src" -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_VIEWER=OFF -DBUILD_JAVA=OFF \
    -DENABLE_WAYLAND=ON -DENABLE_NLS=OFF -DENABLE_H264=OFF
cmake --build build --target w0vncserver -j3
strip -o w0vncserver build/unix/w0vncserver/w0vncserver
./w0vncserver --version
cp "$src/LICENCE.TXT" .
python3 -m zipfile -c wayland-helper.zip w0vncserver LICENCE.TXT "$archive" build.sh cosmic.patch
