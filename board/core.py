"""The board itself: its messages, who has seen them, and a log of everything that happens.

No sockets here. `server.py` hands each request to `Board.handle` with the name of the member whose
socket it arrived on, so a member never gets to say who it is. What each command does is in `commands.py`.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Iterator

from . import commands, guide
from .message import BOARD, Message
from .reply import Reply, fits

if TYPE_CHECKING:
    from .push import Push


@dataclass(frozen=True)
class BoardRules:
    wait_seconds: float = 45  # how long `board wait` holds on; keep it under the shell's own limit (600 s in SealedWorker)
    max_message: int = 2000   # characters in one post
    # UTF-8 bytes in one reply. mca's bash tool drops the middle of anything over 16 KiB, and one
    # shell command may run `board` twice, so a reply stays under half of that.
    reply_bytes: int = 7 * 1024


@dataclass
class Board:
    members: tuple[str, ...]
    rules: BoardRules = field(default_factory=BoardRules)
    log_path: Path | None = None
    on_event: Callable[[dict], None] | None = None
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        self.members = tuple(self.members)
        for name in self.members:
            # Names become socket files and `@name`, so they are short and plain.
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", name) or name == BOARD:
                raise ValueError(f"Not a usable member name: {name!r}")
        if len(set(self.members)) != len(self.members):
            raise ValueError("Two members have the same name.")
        self.opened = self.clock()
        self.messages: list[Message] = []
        self.seen: dict[str, set[int]] = {member: set() for member in self.members}
        self.gone: set[str] = set()  # members that have stopped
        self.at_board = {member: 0 for member in self.members}  # `board` commands each member has running
        self.push: Push | None = None  # push delivery, if the launcher set it up
        self._changed = asyncio.Event()
        self.record(BOARD, "start", members=list(self.members), wait_seconds=self.rules.wait_seconds)

    # --- for the experiment ---

    def elapsed(self) -> float:
        return self.clock() - self.opened

    def record(self, agent: str, event: str, **details) -> None:
        """Add a line to the log. An experiment's own events can go here too, so there is one log and one clock."""
        entry = {"t": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                 "s": round(self.elapsed(), 2), "agent": agent, "event": event, **details}
        if self.log_path:
            with self.log_path.open("a", encoding="utf-8") as log:
                log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if self.on_event:
            self.on_event(entry)

    def announce(self, text: str, about: str | Iterable[str] = ()) -> Message:
        """Post as the board. Members it is `about` are neither woken by it nor shown it as new."""
        about = (about,) if isinstance(about, str) else tuple(about)
        if strangers := set(about) - set(self.members):
            raise ValueError(f"Not members: {', '.join(sorted(strangers))}")
        message = self.draft(BOARD, text, about=about)
        if not fits(message, self.rules.reply_bytes):
            raise ValueError("That announcement is too long for one reply.")
        return self.add(message)

    def stopped(self, member: str) -> None:
        """The launcher says this agent has stopped, so nobody waits for it."""
        if member in self.gone:
            return
        self.gone.add(member)
        self.record(member, "stopped")
        self.announce(f"{member.capitalize()} has stopped.", about=member)

    def instructions(self, member: str) -> str:
        """How to use the board, for this member's task file. Every experiment uses these words."""
        return guide.instructions(member, self.members, self.rules.wait_seconds, pushed=self.push is not None)

    # --- for the members, through the server ---

    @contextmanager
    def using(self, member: str) -> Iterator[None]:
        """Around a whole `board` command, until its client has confirmed or gone. Nothing is pushed to the member meanwhile."""
        self.at_board[member] += 1
        try:
            yield
        finally:
            self.at_board[member] -= 1
            if self.push:
                self.push.check(member)

    async def handle(self, member: str, args: list[str], stdin: str | None = None) -> Reply:
        """One `board ...` command from `member`."""
        return await commands.run(self, member, args, stdin)

    def confirm(self, member: str, numbers: Iterable[int]) -> None:
        """The member has been given these messages: its client printed them, or a note brought them."""
        fresh = sorted(set(numbers) - self.seen[member])
        if fresh:
            self.seen[member].update(fresh)
            self.record(member, "seen", messages=fresh)

    # --- for the commands ---

    def unread(self, member: str) -> list[Message]:
        """News the member hasn't seen, less what a note is already bringing."""
        known = self.seen[member] | self.on_the_way(member)
        return [m for m in self.messages if m.is_news_to(member) and m.n not in known]

    def on_the_way(self, member: str) -> set[int]:
        return self.push.on_the_way(member) if self.push else set()

    def alone(self, member: str) -> bool:
        """Whether everyone else has stopped."""
        return all(other in self.gone for other in self.members if other != member)

    def draft(self, author: str, text: str, **details) -> Message:
        """The next message, not on the board yet."""
        return Message(n=len(self.messages) + 1, author=author, text=text, at=self.elapsed(), **details)

    def add(self, message: Message) -> Message:
        """The one place a message joins the board."""
        self.messages.append(message)
        kind = "announce" if message.author == BOARD else "post"
        extra = {key: list(members) for key, members in (("to", message.to), ("about", message.about)) if members}
        self.record(message.author, kind, n=message.n, text=message.text, **extra)
        self._changed.set()  # wakes everyone now waiting; later waits get the fresh event
        self._changed = asyncio.Event()
        if self.push:
            for member in self.members:
                self.push.check(member)
        return message

    async def next_message(self) -> None:
        """Hold on until another message joins the board."""
        await self._changed.wait()
