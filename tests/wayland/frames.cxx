// Exercise the actual TigerVNC pixel buffer without connecting a desktop.
#include <glib.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#include <algorithm>
#include <cassert>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <set>
#include <vector>
#include <rfb/SDesktop.h>
#include <rfb/VNCServerST.h>
#include "pipewire/PipeWirePixelBuffer.h"

void fatal_error(const char* fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  vfprintf(stderr, fmt, ap);
  va_end(ap);
  exit(2);
}

class Desktop : public rfb::SDesktop {
public:
  void init(rfb::VNCServer*) override {}
  void queryConnection(network::Socket*, const char*) override {}
  void terminate() override {}
};

class Screen : public PipeWirePixelBuffer {
public:
  using PipeWirePixelBuffer::PipeWirePixelBuffer;
  using PipeWirePixelBuffer::processFrame;
};

int main(int argc, char** argv) {
  assert(argc == 4);
  Desktop desktop;
  rfb::VNCServerST server("fixture", &desktop);
  int fd = socket(AF_UNIX, SOCK_STREAM, 0);
  sockaddr_un addr = {};
  addr.sun_family = AF_UNIX;
  strcpy(addr.sun_path, "/tmp/session/pipewire-0");
  assert(connect(fd, (struct sockaddr*)&addr, sizeof addr) == 0);
  Screen view(fd, atoi(argv[1]), &server);
  const int width = atoi(argv[2]), height = atoi(argv[3]);

  // A negotiated link must actually produce changing pixels.
  std::set<unsigned> seen;
  for (int n = 0; n < 5000 && seen.size() < 4; n++) {
    g_main_context_iteration(nullptr, false);
    if (server.getPixelBuffer()) {
      assert(view.width() == width && view.height() == height);
      int stride;
      auto p = (const uint32_t*)view.getBuffer(view.getRect(), &stride);
      unsigned hash = 0;
      for (int y = 0; y < height; y += 37)
        for (int x = 0; x < width; x += 31)
          hash = hash * 1009 + p[y * stride + x];
      seen.insert(hash);
    }
    usleep(1000);
  }
  printf("%dx%d %zu unique frames through PipeWire\n", width, height, seen.size());
  assert(seen.size() >= 4);

  // Replay full frames without damage metadata, with and without a header.
  std::vector<uint32_t> data(width * height);
  spa_buffer buffer = {};
  spa_data memory = {};
  spa_chunk chunk = {};
  buffer.n_datas = 1;
  buffer.datas = &memory;
  memory.data = data.data();
  memory.chunk = &chunk;
  chunk.stride = width * 4;
  memory.maxsize = chunk.size = data.size() * 4;
  spa_meta_header header = {};
  spa_meta meta = {};
  meta.type = SPA_META_Header;
  meta.size = sizeof(header);
  meta.data = &header;
  buffer.metas = &meta;
  for (unsigned i = 1; i <= 5; i++) {
    buffer.n_metas = i <= 2 ? 0 : 1;
    header.seq = i;
    std::fill(data.begin(), data.end(), 0xff000011 + i);
    view.processFrame(&buffer);
    int stride;
    auto p = (const uint32_t*)view.getBuffer(view.getRect(), &stride);
    assert(p[0] == data.front() && p[stride * (height-1) + width-1] == data.back());
  }
  server.setPixelBuffer(nullptr);
}
