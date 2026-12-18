"""How the talking went, worked out from a board's log."""

from __future__ import annotations

from typing import Iterable


def board_stats(events: list[dict], members: Iterable[str]) -> dict[str, dict]:
    """Per member: posts, posts sent while something was unread, time spent waiting, and messages never seen.

    `notes` counts the notes push delivery sent it. Announcements never seen are listed apart (`never_seen_news`): many only arrive as the run ends.
    Logs from before the shared board work too. They counted a message as seen once it was sent, and
    didn't log announcements, so there `never_seen_news` is None and announcements are ignored.
    """
    logs_news = any(e["event"] == "start" for e in events)
    stats = {}
    for member in members:
        unread: dict[int, str] = {}  # message number -> what kind it is
        posts = while_unread = waits = 0
        waited = 0.0
        for e in events:
            mine, kind = e["agent"] == member, e["event"]
            if kind in ("post", "announce"):
                if mine:
                    posts += 1
                    while_unread += bool(unread)
                elif member not in e.get("about", ()):
                    unread[e["n"]] = kind
            elif mine:
                if kind == "wait":
                    waits += 1
                    waited += e["waited"]
                for n in e.get("messages", ()) if kind == "seen" else e.get("shown", ()):
                    unread.pop(n, None)
        stats[member] = {
            "posts": posts,
            "posts_while_unread": while_unread,
            "waits": waits,
            "waited_s": round(waited, 2),
            "notes": sum(e["event"] == "push" and e["agent"] == member for e in events),
            "never_seen": [n for n, kind in unread.items() if kind == "post"],
            "never_seen_news": [n for n, kind in unread.items() if kind == "announce"] if logs_news else None,
        }
    return stats
