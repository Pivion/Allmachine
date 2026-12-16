# Run from the repository root. No desktop or PipeWire socket is mounted.
# docker build --target wayland-helper -t allmachine:wayland-build .
# docker build -t allmachine:wayland-test tests/wayland
# docker run --rm --network none allmachine:wayland-test
FROM allmachine:wayland-build
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    dbus-daemon python3-dbus python3-gi pipewire-bin libpipewire-0.3-modules libspa-0.2-modules gstreamer1.0-tools \
    gstreamer1.0-pipewire gstreamer1.0-plugins-base
WORKDIR /helper/build/unix/w0vncserver
COPY frames.cxx run.sh ./
# Reuse the compiled capture path and the libraries chosen by TigerVNC's CMake.
RUN dir=CMakeFiles/w0vncserver.dir && \
    g++ -std=gnu++11 -I/helper/tigervnc-1.16.2/unix/w0vncserver \
    $(sed -n 's/^CXX_INCLUDES = //p' "$dir/flags.make") frames.cxx "$dir"/pipewire/*.o \
    -o fixture $(sed 's/^.*-o w0vncserver  *//' "$dir/link.txt")
COPY portal.py ./
CMD ["bash", "run.sh"]
