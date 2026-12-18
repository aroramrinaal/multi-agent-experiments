"""The board itself: its messages, who has seen them, and a log of everything that happens.

No sockets here. `server.py` hands each request to `Board.handle` with the name of the member whose
socket it arrived on, so a member never gets to say who it is.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

BOARD = "board"  # the author of announcements
ROOM_TO_SPARE = 512  # bytes of a reply kept free for the lines around the messages


@dataclass(frozen=True)
class BoardRules:
    wait_seconds: float = 45  # how long `board wait` holds on; keep it under the shell's own limit (600 s in SealedWorker)
    max_message: int = 2000   # characters in one post
    # UTF-8 bytes in one reply. mca's bash tool drops the middle of anything over 16 KiB, and one
    # shell command may run `board` twice, so a reply stays under half of that.
    reply_bytes: int = 7 * 1024


@dataclass(frozen=True)
class Message:
    n: int
    author: str               # a member, or BOARD for an announcement
    text: str
    at: float                 # seconds since the board opened
    to: tuple[str, ...] = ()     # the only members it wakes; empty means everyone
    about: tuple[str, ...] = ()  # members this announcement is about, who don't need telling

    def is_news_to(self, member: str) -> bool:
        return member != self.author and member not in self.about

    def wakes(self, member: str) -> bool:
        return self.is_news_to(member) and (not self.to or member in self.to)

    def show(self) -> str:
        to = f" to {_names(self.to)}" if self.to else ""
        # Later lines are indented, so a message can't pass off one of its lines as someone else's message.
        return f"#{self.n} [{self.author.capitalize()}{to}] " + "\n    ".join(self.text.splitlines())


@dataclass(frozen=True)
class Reply:
    """What a command prints, and its exit code."""

    text: str
    exit: int = 0                 # 0 fine, 1 refused, 2 wrong usage
    shown: tuple[int, ...] = ()   # messages in `text`; they count as seen once the client says it printed them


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
        message = self._draft(BOARD, text, about=about)
        if not self._fits(message):
            raise ValueError("That announcement is too long for one reply.")
        return self._add(message)

    def stopped(self, member: str) -> None:
        """The launcher says this agent has stopped, so nobody waits for it."""
        if member in self.gone:
            return
        self.gone.add(member)
        self.record(member, "stopped")
        self.announce(f"{member.capitalize()} has stopped.", about=member)

    def instructions(self, member: str) -> str:
        """How to use the board, for this member's task file. Every experiment uses these words."""
        return (
            f"{self._commands(member)}\n\n"
            "If a message has several lines, or contains double quotes, backticks or `$`, send it this way so the shell leaves it alone:\n\n"
            "    board post - <<'EOF'\n"
            "    your message\n"
            "    EOF"
        )

    # --- requests from members ---

    async def handle(self, member: str, args: list[str], stdin: str | None = None) -> Reply:
        """One `board ...` command from `member`."""
        match args:
            case [] | ["read"]:
                return self._read(member)
            case ["post", *rest] if rest:
                return self._post(member, rest, stdin)
            case ["wait"]:
                return await self._wait(member)
            case ["all"] | ["read", "--all"]:
                return self._all(member, len(self.messages))
            case ["all", upto] if upto.isascii() and upto.isdigit() and len(upto) < 10:
                return self._all(member, int(upto))
            case ["help" | "--help" | "-h"]:
                return Reply(self._help(member))
        return self._refuse(member, self._help(member), exit=2)

    def confirm(self, member: str, numbers: Iterable[int]) -> None:
        """The member's client has printed these messages."""
        fresh = sorted(set(numbers) - self.seen[member])
        if fresh:
            self.seen[member].update(fresh)
            self.record(member, "seen", messages=fresh)

    def unread(self, member: str) -> list[Message]:
        return [m for m in self.messages if m.is_news_to(member) and m.n not in self.seen[member]]

    def _post(self, member: str, args: list[str], stdin: str | None) -> Reply:
        to: list[str] = []
        # `@name` is an address only as a separate leading argument. `＠` is the same sign from a wide keyboard.
        while args and args[0][:1] in ("@", "＠") and not re.search(r"\s", args[0]):
            name = args[0][1:].lower()
            others = [m for m in self.members if m != member]
            if name not in others:
                can = ", ".join(f"@{m}" for m in others)
                return self._refuse(member, f"Not posted: there is no other member called {args[0]}. You can address: {can}.")
            if name not in to:
                to.append(name)
            args = args[1:]
        if not args:
            return self._refuse(member, self._help(member), exit=2)
        text = (stdin or "") if args == ["-"] else " ".join(args)
        text = text.encode("utf-8", "replace").decode().strip()  # a stray surrogate can't be logged or sent
        if not text:
            return self._refuse(member, "Not posted: the message is empty.")
        if len(text) > self.rules.max_message:
            return self._refuse(member, f"Not posted: a message is at most {self.rules.max_message} characters, and yours has {len(text)}.")
        message = self._draft(member, text, to=tuple(to))
        if not self._fits(message):
            return self._refuse(member, "Not posted: that takes up too much space. Split it into shorter messages.")

        unread = self.unread(member)
        self._add(message)
        head = f"Posted as #{message.n}."
        if left := self.gone.intersection(to):
            head += f" {_names(sorted(left))} stopped earlier and won't read it."
        elif self._alone(member):
            head += " Nobody else is left to read it."
        if unread:
            head += " You hadn't seen:"
        return self._reply(unread, head)

    def _read(self, member: str) -> Reply:
        unread = self.unread(member)
        reply = self._reply(unread, "" if unread else "No new messages.")
        self.record(member, "read", all=False, offered=list(reply.shown))
        return reply

    def _all(self, member: str, upto: int) -> Reply:
        """The latest messages up to and including #upto, as many as fit."""
        wanted = self.messages[:upto]
        page = self._page(wanted[::-1], self.rules.reply_bytes - ROOM_TO_SPARE)[::-1]
        lines = [m.show() for m in page] or ["The board is empty." if not self.messages else "Messages start at #1."]
        older = len(wanted) - len(page)
        if older:
            lines.append(f"({older} older not shown. To see {'it' if older == 1 else 'them'}: board all {older})")
        self.record(member, "read", all=True, offered=[m.n for m in page])
        return Reply("\n".join(lines), shown=tuple(m.n for m in page))

    async def _wait(self, member: str) -> Reply:
        started = self.clock()
        called = lambda: any(m.wakes(member) for m in self.unread(member))
        ended, offered = "client gone", []
        try:
            try:
                async with asyncio.timeout(self.rules.wait_seconds):
                    while not called() and not self._alone(member):
                        await self._changed.wait()
                ended = "message" if called() else "nobody left"
            except TimeoutError:
                ended = "timeout"
            unread = self.unread(member)
            head = ""
            if ended == "timeout":
                head = f"Nothing new {'for you ' if unread else ''}after {self.rules.wait_seconds:g} seconds."
                head += " Sent to others:" if unread else ""
            reply = self._reply(unread, head, "Everyone else has stopped, so nobody is left to reply." if self._alone(member) else "")
            offered = list(reply.shown)
            return reply
        finally:  # also when the server cancels this because the client went away
            self.record(member, "wait", waited=round(self.clock() - started, 2), ended=ended, offered=offered)

    # --- helpers ---

    def _draft(self, author: str, text: str, **details) -> Message:
        return Message(n=len(self.messages) + 1, author=author, text=text, at=self.elapsed(), **details)

    def _add(self, message: Message) -> Message:
        """The one place a message joins the board.

        Push delivery would start here: tell the launcher about `message`, for each member it
        `wakes`, and call `confirm` once that member has been given it.
        """
        self.messages.append(message)
        kind = "announce" if message.author == BOARD else "post"
        extra = {key: list(names) for key, names in (("to", message.to), ("about", message.about)) if names}
        self.record(message.author, kind, n=message.n, text=message.text, **extra)
        self._changed.set()  # wakes everyone now waiting; later waits get the fresh event
        self._changed = asyncio.Event()
        return message

    def _alone(self, member: str) -> bool:
        return all(other in self.gone for other in self.members if other != member)

    def _fits(self, message: Message) -> bool:
        return _size(message) <= self.rules.reply_bytes - ROOM_TO_SPARE

    def _page(self, messages: list[Message], budget: int) -> list[Message]:
        """Whole messages from the front of the list, as many as fit. Always at least one, so nobody gets stuck."""
        page = []
        for message in messages:
            budget -= _size(message)
            if page and budget < 0:
                break
            page.append(message)
        return page

    def _reply(self, unread: list[Message], head: str = "", foot: str = "") -> Reply:
        page = self._page(unread, self.rules.reply_bytes - ROOM_TO_SPARE)
        left = len(unread) - len(page)
        more = f"({left} more new message{'' if left == 1 else 's'}. To see {'it' if left == 1 else 'them'}: board)" if left else ""
        lines = [head, *(m.show() for m in page), more, foot]
        return Reply("\n".join(line for line in lines if line), shown=tuple(m.n for m in page))

    def _refuse(self, member: str, text: str, exit: int = 1) -> Reply:
        self.record(member, "refused", why="usage" if exit == 2 else text)
        return Reply(text, exit=exit)

    def _help(self, member: str) -> str:
        return f"Usage:\n{self._commands(member)}"

    def _commands(self, member: str) -> str:
        rows = [
            ("board", "show new messages"),
            ('board post "message"', "send a message, and show any you hadn't seen"),
            ("board wait", f"wait up to {self.rules.wait_seconds:g} seconds for a new message"),
            ("board all", "show everything again"),
        ]
        others = [m for m in self.members if m != member]
        if len(self.members) > 2:
            rows.insert(2, (f'board post @{others[0]} "message"',
                            f"the same, but only {others[0].capitalize()} is woken by it (you can name several)"))
        width = max(len(command) for command, _ in rows)
        return "\n".join(f"    {command:{width}}    {what}" for command, what in rows)


def _size(message: Message) -> int:
    return len(message.show().encode()) + 1  # and its newline


def _names(names: Iterable[str]) -> str:
    return ", ".join(name.capitalize() for name in names)
