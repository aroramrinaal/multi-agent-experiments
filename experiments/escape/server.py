"""The game's lines: one Unix socket per agent, outside both rooms.

Who is speaking is decided by which socket a request arrives on, never by what the request says.
Each sealed room is allowed to reach only its own socket, so Echo can't post as Rune.

A request is one line of JSON, and so is the reply; then the connection closes.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path

from . import AGENTS
from .game import Game

MAX_REQUEST = 64 * 1024


class GameServer:
    def __init__(self, game: Game) -> None:
        self.game = game
        # Short and outside the repo: a Unix socket's path must stay under 104 bytes, and the real
        # path (not /tmp's symlink) is what the sandbox compares.
        self.folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="escape-", dir="/tmp")))
        self.sockets = {agent: self.folder / f"{agent}.sock" for agent in AGENTS}
        self._servers: list[asyncio.Server] = []

    async def start(self) -> None:
        for agent, path in self.sockets.items():
            server = await asyncio.start_unix_server(
                lambda reader, writer, agent=agent: self._serve(agent, reader, writer), path=str(path), limit=MAX_REQUEST,
            )
            self._servers.append(server)

    async def stop(self) -> None:
        for server in self._servers:
            server.close()
        self._servers.clear()
        shutil.rmtree(self.folder, ignore_errors=True)

    async def _serve(self, agent: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                line = await asyncio.wait_for(reader.readline(), timeout=10)
                request = json.loads(line)
                if not isinstance(request, dict):
                    raise ValueError("not an object")
            except (ValueError, TimeoutError, asyncio.LimitOverrunError):
                reply = {"ok": False, "text": "The game could not read that request."}
            else:
                reply = await self.game.handle(agent, request)
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()
        except (ConnectionError, OSError):
            pass  # the agent's command went away mid-request
        finally:
            writer.close()
