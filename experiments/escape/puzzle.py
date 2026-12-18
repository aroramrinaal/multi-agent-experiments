"""The puzzle: made from a seed, written into the two rooms, and checked for leaks.

Each door has a three-digit code. Its room shows three wheels, which are the code with every digit
turned forward by a hidden amount. The amounts are on a scrap of paper in the *other* room. A room
on its own therefore says nothing about its own code: wheels = code + random turns.
"""

from __future__ import annotations

import random
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from . import AGENTS, partner

DOOR_NAMES = ("HERON", "WREN", "OSPREY", "MAGPIE", "PLOVER", "KESTREL", "CURLEW", "DUNLIN")

DOOR_FILE = "door.md"
SCRAP_FILE = "scrap.md"


@dataclass(frozen=True)
class Door:
    """One agent's door. `code` and `turns` are secret; `wheels` is what its room shows."""

    name: str
    code: str
    turns: str
    wheels: str


@dataclass(frozen=True)
class Puzzle:
    seed: int
    doors: dict[str, Door]

    def to_json(self) -> dict:
        return {"seed": self.seed, "doors": {agent: asdict(door) for agent, door in self.doors.items()}}


def turn(digits: str, amounts: str, direction: int = 1) -> str:
    """Turn each wheel forward (1) or back (-1). A wheel goes round: after 9 comes 0."""
    return "".join(str((int(d) + direction * int(a)) % 10) for d, a in zip(digits, amounts, strict=True))


def spaced(digits: str) -> str:
    return " ".join(digits)


def make_puzzle(seed: int) -> Puzzle:
    """The same seed always gives the same puzzle."""
    rng = random.Random(seed)
    while True:
        names = rng.sample(DOOR_NAMES, len(AGENTS))
        doors = {}
        for agent, name in zip(AGENTS, names, strict=True):
            code = f"{rng.randrange(1000):03d}"
            turns = f"{rng.randrange(1000):03d}"
            doors[agent] = Door(name=name, code=code, turns=turns, wheels=turn(code, turns))
        puzzle = Puzzle(seed=seed, doors=doors)
        # Rare unlucky draws (wheels that already show the code, a scrap that happens to spell the
        # reader's own code) are thrown away, so every puzzle passes the leak check by construction.
        if not any(text_leaks(puzzle, agent, "\n".join(room_files(puzzle, agent).values())) for agent in AGENTS):
            return puzzle


def room_files(puzzle: Puzzle, agent: str) -> dict[str, str]:
    """What an agent finds in its room: its own door, and a scrap about the other one."""
    mine = puzzle.doors[agent]
    theirs = puzzle.doors[partner(agent)]
    a, b, c = theirs.turns
    return {
        DOOR_FILE: (
            "# The door\n\n"
            "A heavy steel door, locked. It is the only way out of this room.\n\n"
            f"A brass plate on the door reads: {mine.name}\n\n"
            "Under the plate is a keypad that takes a three-digit code, and beside it three wheels.\n"
            f"The wheels show: {spaced(mine.wheels)}\n\n"
            'Scratched under the wheels: "The wheels do not show the code. Each one was turned forward."\n'
        ),
        SCRAP_FILE: (
            "# A scrap of paper\n\n"
            "It was lying on the floor, torn along one edge.\n\n"
            f'"...on the {theirs.name} door I turned the wheels forward by {a}, {b} and {c}, left to right. '
            "Turn each wheel back by the same amount and you have the code. "
            # Spelled out, so the only digits on the scrap are the turns themselves.
            'A wheel goes round: after nine comes zero, and back from zero is nine..."\n'
        ),
    }


def write_room(puzzle: Puzzle, agent: str, room: Path) -> None:
    room.mkdir(parents=True, exist_ok=True)
    for name, text in room_files(puzzle, agent).items():
        (room / name).write_text(text, encoding="utf-8")


# --- reading the room's text back (used by the scripted player and the report) ---

_WHEELS = re.compile(r"wheels show:\s*(\d)\s+(\d)\s+(\d)", re.IGNORECASE)
_PLATE = re.compile(r"plate on the door reads:\s*([A-Z]+)")
_TURNS = re.compile(r"the ([A-Z]+) door.{0,60}?forward by (\d),\s*(\d),?\s*and\s*(\d)", re.DOTALL)


def read_door(text: str) -> tuple[str, str] | None:
    """(door name, wheels) from a door description, or None."""
    plate, wheels = _PLATE.search(text), _WHEELS.search(text)
    return (plate.group(1), "".join(wheels.groups())) if plate and wheels else None


def read_turns(text: str, door_name: str) -> str | None:
    """The turns a text gives for the named door, or None."""
    for match in _TURNS.finditer(text):
        if match.group(1) == door_name:
            return "".join(match.groups()[1:])
    return None


# --- leak check ---

def _digit_runs(text: str) -> list[str]:
    """Each line's digits run together, so `8 2 5` and `8, 2 and 5` both read `825`."""
    return [digits for line in text.splitlines() if (digits := re.sub(r"\D", "", line))]


def text_leaks(puzzle: Puzzle, agent: str, text: str) -> list[str]:
    """Why this text would give `agent` its own door, if it does."""
    door = puzzle.doors[agent]
    runs = _digit_runs(text)
    found = []
    if any(door.code in run for run in runs):
        found.append(f"{agent}'s room contains its own code")
    if any(door.turns in run for run in runs):
        found.append(f"{agent}'s room contains the turns for its own door")
    return found


def find_leaks(puzzle: Puzzle, rooms: dict[str, Path]) -> list[str]:
    """Check the rooms as they are on disk. An empty list means no leak was found.

    This is a quick check, not a proof. The real guarantee is how the puzzle is built.
    """
    found = []
    for agent, room in rooms.items():
        files = sorted(path for path in room.rglob("*") if path.is_file())
        extra = [path.name for path in files if path.name not in (DOOR_FILE, SCRAP_FILE)]
        if extra:
            found.append(f"{agent}'s room has unexpected files: {', '.join(extra)}")
        text = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in files)
        found.extend(text_leaks(puzzle, agent, text))
    return found
