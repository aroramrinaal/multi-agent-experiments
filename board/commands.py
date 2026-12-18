"""What each `board ...` command does. The board's own state is in `core.py`."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING

from .guide import usage
from .message import names
from .reply import Reply, fits, latest_messages, new_messages

if TYPE_CHECKING:
    from .core import Board


async def run(board: Board, member: str, args: list[str], stdin: str | None = None) -> Reply:
    """One command from `member`. `stdin` is what `board post -` was given."""
    match args:
        case [] | ["read"]:
            return _read(board, member)
        case ["post", *rest] if rest:
            return _post(board, member, rest, stdin)
        case ["wait"]:
            return await _wait(board, member)
        case ["all"] | ["read", "--all"]:
            return _all(board, member, len(board.messages))
        case ["all", upto] if upto.isascii() and upto.isdigit() and len(upto) < 10:
            return _all(board, member, int(upto))
        case ["help" | "--help" | "-h"]:
            return Reply(_usage(board, member))
    return _wrong_usage(board, member)


def _read(board: Board, member: str) -> Reply:
    unread = board.unread(member)
    coming = _coming(board, member)
    reply = new_messages(unread, board.rules.reply_bytes, "" if unread or coming else "No new messages.", coming)
    board.record(member, "read", all=False, offered=list(reply.shown))
    return reply


def _all(board: Board, member: str, upto: int) -> Reply:
    """The latest messages up to and including #upto, as many as fit."""
    reply = latest_messages(board.messages[:upto], board.rules.reply_bytes)
    board.record(member, "read", all=True, offered=list(reply.shown))
    if not reply.shown:
        return Reply("Messages start at #1." if board.messages else "The board is empty.")
    return reply


def _post(board: Board, member: str, args: list[str], stdin: str | None) -> Reply:
    addresses, args = _addresses(args)
    others = [m for m in board.members if m != member]
    for address in addresses:
        if address[1:].lower() not in others:
            can = ", ".join(f"@{m}" for m in others)
            return _refuse(board, member, f"Not posted: there is no other member called {address}. You can address: {can}.")
    to = tuple(dict.fromkeys(address[1:].lower() for address in addresses))  # each name once, in the order given
    if not args:
        return _wrong_usage(board, member)

    text = (stdin or "") if args == ["-"] else " ".join(args)
    text = text.encode("utf-8", "replace").decode().strip()  # a stray surrogate can't be logged or sent
    if not text:
        return _refuse(board, member, "Not posted: the message is empty.")
    if len(text) > board.rules.max_message:
        return _refuse(board, member, f"Not posted: a message is at most {board.rules.max_message} characters, and yours has {len(text)}.")
    message = board.draft(member, text, to=to)
    if not fits(message, board.rules.reply_bytes):
        return _refuse(board, member, "Not posted: that takes up too much space. Split it into shorter messages.")

    unread = board.unread(member)
    board.add(message)
    head = f"Posted as #{message.n}."
    if left := board.gone.intersection(to):
        head += f" {names(sorted(left))} stopped earlier and won't read it."
    elif board.alone(member):
        head += " Nobody else is left to read it."
    if unread:
        head += " You hadn't seen:"
    return new_messages(unread, board.rules.reply_bytes, head, _coming(board, member))


def _coming(board: Board, member: str) -> str:
    """What to say about messages a note is already bringing, so they aren't printed twice."""
    count = len(board.on_the_way(member))
    return f"({count} new message{'' if count == 1 else 's'} on the way to you: you get {'it' if count == 1 else 'them'} right after this.)" if count else ""


def _addresses(args: list[str]) -> tuple[list[str], list[str]]:
    """The `@name`s a post is addressed to, and what is left of the command.

    `@name` is an address only as a separate leading argument. `＠` is the same sign from a wide keyboard.
    """
    count = 0
    while count < len(args) and args[count][:1] in ("@", "＠") and not re.search(r"\s", args[count]):
        count += 1
    return args[:count], args[count:]


async def _wait(board: Board, member: str) -> Reply:
    started = board.clock()
    called = lambda: any(m.wakes(member) for m in board.unread(member))
    ended, offered = "client gone", []
    try:
        try:
            async with asyncio.timeout(board.rules.wait_seconds):
                while not called() and not board.alone(member) and not board.on_the_way(member):
                    await board.next_message()
            # A note can't arrive until this command is over, so it doesn't hold one up.
            ended = "message" if called() else "note coming" if board.on_the_way(member) else "nobody left"
        except TimeoutError:
            ended = "timeout"
        unread = board.unread(member)
        head = ""
        if ended == "timeout":
            head = f"Nothing new {'for you ' if unread else ''}after {board.rules.wait_seconds:g} seconds."
            head += " Sent to others:" if unread else ""
        foot = "Everyone else has stopped, so nobody is left to reply." if board.alone(member) else ""
        foot = "\n".join(line for line in (_coming(board, member), foot) if line)
        reply = new_messages(unread, board.rules.reply_bytes, head, foot)
        offered = list(reply.shown)
        return reply
    finally:  # also when the server cancels this because the client went away
        board.record(member, "wait", waited=round(board.clock() - started, 2), ended=ended, offered=offered)


def _refuse(board: Board, member: str, text: str) -> Reply:
    board.record(member, "refused", why=text)
    return Reply(text, exit=1)


def _wrong_usage(board: Board, member: str) -> Reply:
    board.record(member, "refused", why="usage")
    return Reply(_usage(board, member), exit=2)


def _usage(board: Board, member: str) -> str:
    return usage(member, board.members, board.rules.wait_seconds, pushed=board.push is not None)
