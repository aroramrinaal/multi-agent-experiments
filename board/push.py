"""Push delivery: the board wakes an agent with each new message, so it needn't check or wait.

The board doesn't know how to reach an agent. The launcher gives it `send`, and calls `delivered` when
the agent has really been given a note. Only then do the messages in it count as seen.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Awaitable, Callable

from .reply import new_messages

if TYPE_CHECKING:
    from .core import Board

# (member, text) -> whether the agent will get it. False means not now, so it is tried again; an
# exception means it never will, and that member has to check the board for itself.
Send = Callable[[str, str], Awaitable[bool]]


class Push:
    """`Push(board, send)` turns push delivery on for that board. Do it before asking for `board.instructions`."""

    def __init__(self, board: Board, send: Send, retry_seconds: float = 1) -> None:
        self.board = board
        self.send = send
        self.retry_seconds = retry_seconds
        self.unreachable: set[str] = set()
        self._notes: dict[str, dict[str, tuple[int, ...]]] = {member: {} for member in board.members}  # every note tried -> its messages
        self._sent: dict[str, set[str]] = {member: set() for member in board.members}  # the notes still on their way
        self._tasks: dict[str, asyncio.Task] = {}
        self._stopped = False
        board.push = self

    def on_the_way(self, member: str) -> set[int]:
        """Messages sent to the member as a note that it hasn't been given yet."""
        return {n for note in self._sent[member] for n in self._notes[member][note]}

    @property
    def quiet(self) -> bool:
        """Whether nobody has a note on its way or due. If every agent is idle too, nothing more will happen."""
        return not any(self._sent[member] or self._due(member) for member in self.board.members if self._reachable(member))

    def check(self, member: str) -> None:
        """Send the member whatever it should be woken for. The board calls this whenever that may have changed."""
        task = self._tasks.get(member)
        if self._due(member) and not (task and not task.done()):
            self._tasks[member] = asyncio.create_task(self._send_all(member))

    def delivered(self, member: str, text: str) -> None:
        """The launcher saw this note reach the agent."""
        self._sent[member].discard(text)
        self.board.confirm(member, self._notes[member].get(text, ()))

    async def stop(self) -> None:
        """Send nothing more. Call it before stopping the agents, or the news that one has stopped wakes the next."""
        self._stopped = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _reachable(self, member: str) -> bool:
        return not self._stopped and member not in self.unreachable and member not in self.board.gone

    def _due(self, member: str) -> bool:
        # A member in the middle of a `board` command gets its messages from that.
        return (self._reachable(member) and not self.board.at_board[member]
                and any(message.wakes(member) for message in self.board.unread(member)))

    async def _send_all(self, member: str) -> None:
        """One note at a time, so they arrive in order. Messages that come meanwhile share the next one."""
        while self._due(member):
            note = new_messages(self.board.unread(member), self.board.rules.reply_bytes, "New on the board:")
            self._notes[member][note.text] = note.shown
            self._sent[member].add(note.text)  # before sending: it can be delivered before `send` returns
            try:
                taken = await self.send(member, note.text)
            except Exception as error:
                self.unreachable.add(member)
                self._sent[member].discard(note.text)
                self.board.record(member, "push_failed", messages=list(note.shown), error=str(error))
                return
            if taken:
                self.board.record(member, "push", messages=list(note.shown))
            else:
                self._sent[member].discard(note.text)
                await asyncio.sleep(self.retry_seconds)
