"""One message: who sent it, who it is for, and how it looks when printed."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

BOARD = "board"  # the author of announcements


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
        to = f" to {names(self.to)}" if self.to else ""
        # Later lines are indented, so a message can't pass off one of its lines as someone else's message.
        return f"#{self.n} [{self.author.capitalize()}{to}] " + "\n    ".join(self.text.splitlines())


def names(members: Iterable[str]) -> str:
    return ", ".join(member.capitalize() for member in members)
