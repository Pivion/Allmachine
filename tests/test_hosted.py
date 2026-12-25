"""How the dashboard's listeners are set up."""

import asyncio
import types
import unittest
from unittest.mock import AsyncMock, patch

from allmachine import hosted


class Listeners(unittest.TestCase):
    def test_what_is_packed_already_is_not_compressed_again(self):
        given = {}

        class Enough(Exception):
            pass

        def config(app, **options):
            given.update(options)
            raise Enough()

        app = types.SimpleNamespace(state=types.SimpleNamespace(queue=None, tunnels=None))
        with (
            patch.object(hosted.tools, "start"),
            patch.object(hosted.agent, "listen", AsyncMock()),
            patch.object(hosted.tunnels, "listen", AsyncMock()),
            patch.object(hosted.uvicorn, "Config", config),
            self.assertRaises(Enough),
        ):
            asyncio.run(hosted.serve(app, None))
        self.assertIs(given["ws_per_message_deflate"], False)


if __name__ == "__main__":
    unittest.main()
