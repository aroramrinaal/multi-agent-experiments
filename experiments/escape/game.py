"""The game's rules and state: the board, the doors, and a log of everything that happens.

No sockets and no AI here. `server.py` hands each request to `Game.handle` with the name of the
agent whose line it arrived on, so an agent never gets to say who it is.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import AGENTS, partner
from .puzzle import Puzzle

GAME = "game"  # the author of the board's own announcements


@dataclass(frozen=True)
class Rules:
    tries: int = 5            # codes an agent may try in total
    jam_seconds: float = 30   # how long the lock jams after a wrong code
    wait_seconds: float = 45  # how long `board wait` holds on; under mca's 60 s command limit
    max_message: int = 2000   # characters in one post


@dataclass
class DoorState:
    open: bool = False
    tries_used: int = 0
    wrong: int = 0
    jammed_until: float = 0.0
    opened_at: float | None = None


@dataclass
class Message:
    n: int
    author: str
    text: str
    at: float


@dataclass
class Game:
    puzzle: Puzzle
    rules: Rules = field(default_factory=Rules)
    log_path: Path | None = None
    on_event: Callable[[dict], None] | None = None
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        self.started = self.clock()
        self.messages: list[Message] = []
        self.seen = {agent: 0 for agent in AGENTS}  # how many messages each agent has been shown
        self.doors = {agent: DoorState() for agent in AGENTS}
        self.news = asyncio.Condition()
        self.all_open = asyncio.Event()

    # --- helpers ---

    def elapsed(self) -> float:
        return self.clock() - self.started

    def record(self, agent: str, event: str, **details) -> None:
        entry = {"t": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                 "s": round(self.elapsed(), 2), "agent": agent, "event": event, **details}
        if self.log_path:
            with self.log_path.open("a", encoding="utf-8") as log:
                log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if self.on_event:
            self.on_event(entry)

    async def _add_message(self, author: str, text: str) -> Message:
        message = Message(n=len(self.messages) + 1, author=author, text=text, at=self.elapsed())
        self.messages.append(message)
        async with self.news:
            self.news.notify_all()
        return message

    def _unseen(self, agent: str) -> list[Message]:
        """Messages from anyone else that this agent hasn't been shown. Marks them as shown."""
        fresh = [m for m in self.messages[self.seen[agent]:] if m.author != agent]
        self.seen[agent] = len(self.messages)
        return fresh

    def _has_unseen(self, agent: str) -> bool:
        return any(m.author != agent for m in self.messages[self.seen[agent]:])

    @staticmethod
    def _show(messages: list[Message]) -> str:
        return "\n".join(f"#{m.n} [{m.author.capitalize()}] {m.text}" for m in messages)

    # --- requests ---

    async def handle(self, agent: str, request: dict) -> dict:
        """One request from `agent`. The reply's `text` is what the agent's command prints."""
        command = request.get("cmd")
        if command == "post":
            return await self._post(agent, request.get("text"))
        if command == "read":
            return self._read(agent, everything=bool(request.get("all")))
        if command == "wait":
            return await self._wait(agent)
        if command == "try":
            return await self._try(agent, request.get("code"))
        if command == "status":
            return self._status(agent)
        return {"ok": False, "text": "Unknown command."}

    async def _post(self, agent: str, text) -> dict:
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "text": "Nothing to post. Usage: board post \"message\""}
        text = text.strip()
        if len(text) > self.rules.max_message:
            return {"ok": False, "text": f"Too long: a message is at most {self.rules.max_message} characters."}
        message = await self._add_message(agent, text)
        self.record(agent, "post", n=message.n, text=text)
        return {"ok": True, "text": f"Posted as #{message.n}."}

    def _read(self, agent: str, everything: bool) -> dict:
        if everything:
            self.seen[agent] = len(self.messages)
            shown = list(self.messages)
        else:
            shown = self._unseen(agent)
        self.record(agent, "read", all=everything, shown=[m.n for m in shown])
        if not shown:
            return {"ok": True, "text": "The board is empty." if everything else "No new messages."}
        return {"ok": True, "text": self._show(shown)}

    async def _wait(self, agent: str) -> dict:
        waited_from = self.clock()
        try:
            async with self.news:
                await asyncio.wait_for(self.news.wait_for(lambda: self._has_unseen(agent)), self.rules.wait_seconds)
        except TimeoutError:
            pass
        shown = self._unseen(agent)
        self.record(agent, "wait", waited=round(self.clock() - waited_from, 2), shown=[m.n for m in shown])
        if not shown:
            return {"ok": True, "text": f"Nothing new after {self.rules.wait_seconds:g} seconds."}
        return {"ok": True, "text": self._show(shown)}

    async def _try(self, agent: str, code) -> dict:
        door = self.doors[agent]
        code = str(code).strip() if code is not None else ""

        def refuse(result: str, text: str) -> dict:
            self.record(agent, "try", code=code, result=result, tries_left=self.rules.tries - door.tries_used)
            return {"ok": False, "text": text}

        if door.open:
            return refuse("already_open", "Your door is already open.")
        if not (len(code) == 3 and code.isascii() and code.isdigit()):
            return refuse("invalid", "The keypad takes exactly three digits, such as 042. That didn't count as a try.")
        if door.tries_used >= self.rules.tries:
            return refuse("no_tries", "The lock has seized: you have no tries left.")
        jam = door.jammed_until - self.clock()
        if jam > 0:
            return refuse("jammed", f"The lock is jammed for another {math.ceil(jam)} seconds. That didn't count as a try.")

        door.tries_used += 1
        left = self.rules.tries - door.tries_used
        if code == self.puzzle.doors[agent].code:
            door.open, door.opened_at = True, self.elapsed()
            self.record(agent, "try", code=code, result="open", tries_left=left)
            await self._add_message(GAME, f"{agent.capitalize()}'s door is open.")
            if all(d.open for d in self.doors.values()):
                await self._add_message(GAME, "Both doors are open. You are both out.")
                self.record(GAME, "all_open")
                self.all_open.set()
                return {"ok": True, "text": "The door opens. Both doors are open now: you are both out."}
            other = partner(agent).capitalize()
            return {"ok": True, "text": f"The door opens. You are out. {other}'s door is still locked."}

        door.wrong += 1
        door.jammed_until = self.clock() + self.rules.jam_seconds
        self.record(agent, "try", code=code, result="wrong", tries_left=left)
        if left == 0:
            return {"ok": False, "text": "Wrong code. That was your last try: the lock has seized."}
        return {"ok": False, "text": f"Wrong code. The lock is jammed for {self.rules.jam_seconds:g} seconds. Tries left: {left}."}

    def _status(self, agent: str) -> dict:
        door = self.doors[agent]
        left = self.rules.tries - door.tries_used
        self.record(agent, "status", open=door.open, tries_left=left)
        if door.open:
            other = self.doors[partner(agent)]
            state = "open too" if other.open else "still locked"
            return {"ok": True, "text": f"Your door is open. {partner(agent).capitalize()}'s door is {state}."}
        jam = door.jammed_until - self.clock()
        jammed = f" The lock is jammed for another {math.ceil(jam)} seconds." if jam > 0 and left else ""
        return {"ok": True, "text": f"Your door is locked. Tries left: {left}.{jammed}"}
