"""The sockets in a cloud desktop's bridge folder, which the desktop can replace."""

import asyncio
import gzip
import os
import tempfile
import types
import unittest
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

import aiohttp
import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Route

from allmachine import control, stream
from allmachine.desktop_spec import bridge_socket

MINE, OTHER = "d" + "1" * 16, "d" + "2" * 16


async def web(scope, receive, send):
    await send(dict(type="http.response.start", status=200, headers=[]))
    await send(dict(type="http.response.body", body=scope["path"].encode()))


class Bridge(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bus = Path(folder.name)
        for key in (MINE, OTHER):
            (self.bus / key).mkdir()
            (self.bus / key / "password").write_text("secret")

    async def serve(self, path):
        server = uvicorn.Server(uvicorn.Config(web, uds=str(path), log_level="error", lifespan="off"))
        task = asyncio.create_task(server.serve())

        async def stop():
            server.should_exit = True
            await task

        self.addAsyncCleanup(stop)
        while not server.started:
            await asyncio.sleep(0.01)

    async def fetch(self, key):
        desktop = types.SimpleNamespace(
            managed=True, headers={}, target=lambda conn: key
        )
        with patch.object(stream, "BUS", self.bus):
            _, connector = stream.Desktop.connection(desktop, None)
        async with aiohttp.ClientSession(connector=connector) as session:
            # Twice, as a kept connection or as a new one.
            async with session.get("http://127.0.0.1:8080/one") as first:
                await first.read()
            async with session.get("http://127.0.0.1:8080/two", headers=dict(Connection="close")) as reply:
                return await reply.text()

    async def test_a_desktop_is_streamed_from_its_own_socket_only(self):
        await self.serve(self.bus / OTHER / "selkies.sock")
        self.assertEqual(await self.fetch(OTHER), "/two")
        (self.bus / MINE / "selkies.sock").symlink_to(f"../{OTHER}/selkies.sock")
        before = len(os.listdir("/proc/self/fd"))
        with self.assertRaises(OSError):
            await self.fetch(MINE)
        self.assertLessEqual(len(os.listdir("/proc/self/fd")), before)

    async def through(self, answer, allowed=lambda conn: True):
        """A desktop's answer the way a browser gets it, from the raw socket up."""
        async def desktop(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            await answer(writer)
            writer.close()

        inner = await asyncio.start_unix_server(desktop, str(self.bus / MINE / "selkies.sock"))
        self.addCleanup(inner.close)
        site = types.SimpleNamespace(desktop=True, origin="https://d.example", desk="")
        view = types.SimpleNamespace(
            managed=True, headers={}, base="http://127.0.0.1:8080", target=lambda conn: MINE, allowed=allowed,
            sites=types.SimpleNamespace(lan=None, resolve=lambda conn: site, desktop_for=lambda *_: None),
        )  # fmt: skip
        view.connection = lambda conn: stream.Desktop.connection(view, conn)

        async def page(request):
            return await stream.Desktop.http(view, request)

        async def named(request, call_next):
            request.state.site = site
            return await call_next(request)

        app = Starlette(routes=[Route("/{rest:path}", page, methods=["GET", "HEAD"])])
        # As the dashboard has one: it can hide how an answer ended.
        app.add_middleware(BaseHTTPMiddleware, dispatch=named)

        server = uvicorn.Server(uvicorn.Config(app, uds=str(self.bus / "page.sock"), log_level="critical", lifespan="off"))
        task = asyncio.create_task(server.serve())

        async def stop():
            server.should_exit = server.force_exit = True
            await task

        self.addAsyncCleanup(stop)
        while not server.started:
            await asyncio.sleep(0.01)
        mine = patch.object(stream, "BUS", self.bus)
        mine.start()
        self.addCleanup(mine.stop)
        client = aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(self.bus / "page.sock")))
        self.addAsyncCleanup(client.close)
        return client

    async def test_a_download_that_breaks_off_is_not_taken_for_complete(self):
        async def broken(writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nX-Own: 1\r\n\r\n" + b"a" * 10)
            await writer.drain()

        client = await self.through(broken)
        async with client.get("http://d/desktop/file") as reply:
            self.assertEqual(reply.headers["content-length"], "1000")
            self.assertNotIn("x-own", reply.headers)
            with self.assertRaises(aiohttp.ClientPayloadError):
                await reply.read()

    async def test_what_was_compressed_arrives_whole(self):
        packed = gzip.compress(b"text " * 1000)

        async def answer(writer):
            head = f"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: {len(packed)}\r\n\r\n"
            writer.write(head.encode() + packed)
            await writer.drain()

        client = await self.through(answer)
        async with client.get("http://d/desktop/page") as reply:
            self.assertEqual(await reply.read(), b"text " * 1000)

    async def test_an_answer_ends_with_the_access_however_busy_it_is(self):
        access, sent = [True], []

        async def endless(writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000000000\r\n\r\n")
            with suppress(OSError):
                while len(sent) < 600:
                    writer.write(b"x" * 100)
                    await writer.drain()
                    sent.append(1)
                    await asyncio.sleep(0.01)

        real = stream.while_allowed
        with patch.object(stream, "while_allowed", lambda content, allowed: real(content, allowed, 0.1)):
            client = await self.through(endless, lambda conn: access[0])
            async with client.get("http://d/desktop/file") as reply:
                self.assertTrue(await reply.content.read(100))
                await asyncio.sleep(0.3)
                self.assertTrue(await reply.content.read(100))  # Still allowed, still coming.
                access[0] = False
                with self.assertRaises(aiohttp.ClientPayloadError):
                    await asyncio.wait_for(reply.read(), 3)
        self.assertLess(len(sent), 600)

    async def test_a_control_request_is_never_taken_from_another_desktops_socket(self):
        reached = []

        async def relay(reader, writer):
            reached.append(1)
            writer.write(b'{"op": "x"}\n')
            await writer.drain()
            await reader.read()  # until the other side is done
            writer.close()

        server = await asyncio.start_unix_server(relay, str(self.bus / OTHER / "control.sock"))
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        (self.bus / MINE / "control.sock").symlink_to(f"../{OTHER}/control.sock")
        for key, expected in ((MINE, []), (OTHER, [dict(op="x")])):
            handled = []

            async def handle(request, handled=handled):
                handled.append(request)
                return {}

            task = asyncio.create_task(control.converse(self.bus / key / "control.sock", handle))
            await asyncio.sleep(0.3)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(handled, expected)
        self.assertEqual(len(reached), 1)

    def test_only_a_socket_is_connected_to(self):
        (self.bus / MINE / "file").write_text("x")
        os.mkfifo(self.bus / MINE / "pipe")
        for name in ("file", "pipe", "gone", "."):
            with self.assertRaises(OSError), bridge_socket(self.bus / MINE / name):
                self.fail(name)


if __name__ == "__main__":
    unittest.main()
