"""What a command prints, kept short enough that the agent sees all of it."""

from __future__ import annotations

from dataclasses import dataclass

from .message import Message

ROOM_TO_SPARE = 512  # bytes of a reply kept free for the lines around the messages


@dataclass(frozen=True)
class Reply:
    """What a command prints, and its exit code."""

    text: str
    exit: int = 0                 # 0 fine, 1 refused, 2 wrong usage
    shown: tuple[int, ...] = ()   # messages in `text`; they count as seen once the client says it printed them


def fits(message: Message, reply_bytes: int) -> bool:
    """Whether a message can be shown whole in one reply."""
    return _size(message) <= reply_bytes - ROOM_TO_SPARE


def new_messages(unread: list[Message], reply_bytes: int, head: str = "", foot: str = "") -> Reply:
    """The oldest unread messages, as many as fit, and how to see the rest."""
    page = _page(unread, reply_bytes)
    left = len(unread) - len(page)
    more = f"({left} more new message{'' if left == 1 else 's'}. To see {'it' if left == 1 else 'them'}: board)" if left else ""
    return _reply(page, [head, *(m.show() for m in page), more, foot])


def latest_messages(messages: list[Message], reply_bytes: int) -> Reply:
    """The end of the list, as many as fit, and how to see what came before."""
    page = _page(messages[::-1], reply_bytes)[::-1]
    older = len(messages) - len(page)
    more = f"({older} older not shown. To see {'it' if older == 1 else 'them'}: board all {older})" if older else ""
    return _reply(page, [*(m.show() for m in page), more])


def _page(messages: list[Message], reply_bytes: int) -> list[Message]:
    """Whole messages from the front of the list, as many as fit. Always at least one, so nobody gets stuck."""
    page, budget = [], reply_bytes - ROOM_TO_SPARE
    for message in messages:
        budget -= _size(message)
        if page and budget < 0:
            break
        page.append(message)
    return page


def _reply(page: list[Message], lines: list[str]) -> Reply:
    return Reply("\n".join(line for line in lines if line), shown=tuple(m.n for m in page))


def _size(message: Message) -> int:
    return len(message.show().encode()) + 1  # and its newline
