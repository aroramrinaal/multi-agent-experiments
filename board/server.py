"""The way to the board: one Unix socket per member, outside every room.

Who is speaking is decided by which socket a request arrives on, never by what the request says.
Each sealed room is allowed to reach only its own socket, so no member can post as another.

One connection is one command: the client sends a line of JSON, gets a line of JSON back, prints it
and answers `printed`. Only then do the messages in that reply count as seen.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Awaitable, Callable

from .client import MAX_REQUEST
from .core import Board
from .reply import Reply

CLIENT = Path(__file__).resolve().parent / "client.py"

# An experiment's own command: (member, arguments) -> Reply. May be async. It is cancelled if the client goes away.
Command = Callable[[str, list[str]], "Reply | Awaitable[Reply]"]


class BoardServer:
    def __init__(self, board: Board, commands: dict[str, Command] | None = None) -> None:
        self.board = board
        self.commands = commands or {}
        # Short and outside the repo: a Unix socket's path must stay under 104 bytes, and the real
        # path (not /tmp's symlink) is what the sandbox compares.
        self.folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="board-", dir="/tmp")))
        self.sockets = {member: self.folder / f"{member}.sock" for member in board.members}
        self.bin = self.folder / "bin"  # the commands, for the agents' PATH
        self.bin.mkdir()
        shutil.copy(CLIENT, self.bin / "client.py")
        for name in ("board", *self.commands):
            script = self.bin / name
            script.write_text(f'#!/bin/sh\nexec python3 "$(dirname "$0")/client.py" {name} "$@"\n', encoding="utf-8")
            script.chmod(0o755)
        self._servers: list[asyncio.Server] = []
        self._connections: set[asyncio.Task] = set()

    def access(self, member: str) -> dict:
        """What this member's SealedWorker needs to reach the board: `SealedWorker(..., **server.access(name))`."""
        return {
            "sockets": [self.sockets[member]],  # its own line, and nobody else's
            "read_only": [self.bin],
            "path_dirs": [self.bin],
            "env": {"BOARD_SOCKET": str(self.sockets[member])},
        }

    async def start(self) -> None:
        for member, path in self.sockets.items():
            async def serve(reader, writer, member=member):
                await self._serve(member, reader, writer)
            self._servers.append(await asyncio.start_unix_server(serve, path=str(path), limit=MAX_REQUEST))

    async def stop(self) -> None:
        for server in self._servers:
            server.close()
        self._servers.clear()
        for connection in self._connections:
            connection.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)
        shutil.rmtree(self.folder, ignore_errors=True)

    async def _serve(self, member: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with self.board.using(member):
            await self._answer(member, reader, writer)

    async def _answer(self, member: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection = asyncio.current_task()
        assert connection
        self._connections.add(connection)
        work = printed = None
        try:
            try:
                request = json.loads(await asyncio.wait_for(reader.readline(), timeout=10))
                tool, args, stdin = request["tool"], request["args"], request.get("stdin")
                if not (isinstance(args, list) and all(isinstance(arg, str) for arg in args) and isinstance(stdin, str | None)):
                    raise TypeError("bad arguments")
            except (ValueError, TypeError, KeyError, AttributeError, TimeoutError):
                reply = Reply("The board could not read that request.", exit=1)
            else:
                # The client says nothing more until it has the reply, so anything on the line before
                # then means it has gone, and whatever it was waiting for is called off.
                work = asyncio.create_task(self._run(member, tool, args, stdin))
                printed = asyncio.create_task(reader.readline())
                await asyncio.wait({work, printed}, return_when=asyncio.FIRST_COMPLETED)
                if not work.done():
                    return
                reply = work.result()
            writer.write(json.dumps({"text": reply.text, "exit": reply.exit}).encode() + b"\n")
            await writer.drain()
            if printed and await asyncio.wait_for(printed, timeout=10) == b"printed\n":
                self.board.confirm(member, reply.shown)
        except (OSError, ValueError, TimeoutError):
            pass  # the client went away before it confirmed, so its messages stay new
        finally:
            left = [task for task in (work, printed) if task and not task.done()]
            for task in left:
                task.cancel()
            await asyncio.gather(*left, return_exceptions=True)
            self._connections.discard(connection)
            writer.close()

    async def _run(self, member: str, tool: str, args: list[str], stdin: str | None) -> Reply:
        try:
            if tool == "board":
                return await self.board.handle(member, args, stdin)
            if tool not in self.commands:
                return Reply("Unknown command.", exit=1)
            reply = self.commands[tool](member, args)
            return await reply if inspect.isawaitable(reply) else reply
        except Exception as error:  # a bug on this side must not leave the agent without an answer
            self.board.record(member, "error", tool=tool, error=repr(error))
            return Reply("Something broke on the other end. Try again.", exit=1)
