"""The game's rules and state: the doors, and what their news does to the board.

The board is the shared one in `board/`. `door` is this experiment's own command on the same line:
the board's server calls `Game.door` with the name of the agent whose line it arrived on, so an
agent never gets to say who it is.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field

from board import Board, Reply

from . import AGENTS, partner
from .puzzle import Puzzle

GAME = "game"  # the game itself, in the log

DOOR_USAGE = "Usage:\n    door try <code>    try a three-digit code\n    door status        is the door open, and how many tries are left"


@dataclass(frozen=True)
class Rules:
    tries: int = 5            # codes an agent may try in total
    jam_seconds: float = 30   # how long the lock jams after a wrong code


@dataclass
class DoorState:
    open: bool = False
    tries_used: int = 0
    wrong: int = 0
    jammed_until: float = 0.0
    opened_at: float | None = None


@dataclass
class Game:
    puzzle: Puzzle
    board: Board  # its log and clock are the game's too
    rules: Rules = field(default_factory=Rules)

    def __post_init__(self) -> None:
        self.doors = {agent: DoorState() for agent in AGENTS}
        self.all_open = asyncio.Event()

    def door(self, agent: str, args: list[str]) -> Reply:
        """One `door ...` command from `agent`."""
        match args:
            case ["try", code]:
                return self._try(agent, code.strip())
            case ["status"]:
                return self._status(agent)
        return Reply(DOOR_USAGE, exit=2)

    def _try(self, agent: str, code: str) -> Reply:
        door, now = self.doors[agent], self.board.clock()

        def refuse(result: str, text: str) -> Reply:
            self.board.record(agent, "try", code=code, result=result, tries_left=self.rules.tries - door.tries_used)
            return Reply(text, exit=1)

        if door.open:
            return refuse("already_open", "Your door is already open.")
        if not (len(code) == 3 and code.isascii() and code.isdigit()):
            return refuse("invalid", "The keypad takes exactly three digits, such as 042. That didn't count as a try.")
        if door.tries_used >= self.rules.tries:
            return refuse("no_tries", "The lock has seized: you have no tries left.")
        jam = door.jammed_until - now
        if jam > 0:
            return refuse("jammed", f"The lock is jammed for another {math.ceil(jam)} seconds. That didn't count as a try.")

        door.tries_used += 1
        left = self.rules.tries - door.tries_used
        if code == self.puzzle.doors[agent].code:
            door.open, door.opened_at = True, self.board.elapsed()
            self.board.record(agent, "try", code=code, result="open", tries_left=left)
            news = f"{agent.capitalize()}'s door is open."
            # The board doesn't repeat this to the agent it is about: the reply below tells it.
            if all(d.open for d in self.doors.values()):
                self.board.announce(f"{news} Both doors are open now: you are both out.", about=agent)
                self.board.record(GAME, "all_open")
                self.all_open.set()
                return Reply("The door opens. Both doors are open now: you are both out.")
            self.board.announce(news, about=agent)
            return Reply(f"The door opens. You are out. {partner(agent).capitalize()}'s door is still locked.")

        door.wrong += 1
        door.jammed_until = now + self.rules.jam_seconds
        self.board.record(agent, "try", code=code, result="wrong", tries_left=left)
        if left == 0:
            return Reply("Wrong code. That was your last try: the lock has seized.", exit=1)
        return Reply(f"Wrong code. The lock is jammed for {self.rules.jam_seconds:g} seconds. Tries left: {left}.", exit=1)

    def _status(self, agent: str) -> Reply:
        door = self.doors[agent]
        left = self.rules.tries - door.tries_used
        self.board.record(agent, "status", open=door.open, tries_left=left)
        if door.open:
            other = self.doors[partner(agent)]
            state = "open too" if other.open else "still locked"
            return Reply(f"Your door is open. {partner(agent).capitalize()}'s door is {state}.")
        jam = door.jammed_until - self.board.clock()
        jammed = f" The lock is jammed for another {math.ceil(jam)} seconds." if jam > 0 and left else ""
        return Reply(f"Your door is locked. Tries left: {left}.{jammed}")
