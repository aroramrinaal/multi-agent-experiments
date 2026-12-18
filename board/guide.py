"""The words that explain the board to an agent, in its task file and when it gets a command wrong."""

from __future__ import annotations


PUSHED = (
    "You don't have to check for messages or wait for them. Each new one is brought to you as a relayed note, between your "
    "commands. If you have nothing to do until someone writes, just end your turn: the next message wakes you, and only a message does."
)


def usage(member: str, members: tuple[str, ...], wait_seconds: float, pushed: bool = False) -> str:
    return f"Usage:\n{_commands(member, members, wait_seconds, pushed)}"


def instructions(member: str, members: tuple[str, ...], wait_seconds: float, pushed: bool = False) -> str:
    return (
        f"{_commands(member, members, wait_seconds, pushed)}\n\n"
        + (f"{PUSHED}\n\n" if pushed else "") +
        "If a message has several lines, or contains double quotes, backticks or `$`, send it this way so the shell leaves it alone:\n\n"
        "    board post - <<'EOF'\n"
        "    your message\n"
        "    EOF"
    )


def _commands(member: str, members: tuple[str, ...], wait_seconds: float, pushed: bool) -> str:
    rows = [
        ("board", "show new messages"),
        ('board post "message"', "send a message, and show any you hadn't seen"),
        ("board wait", f"wait up to {wait_seconds:g} seconds for a new message"),
        ("board all", "show everything again"),
    ]
    if pushed:  # `board wait` still works, but nobody needs it
        rows = [row for row in rows if row[0] != "board wait"]
    if len(members) > 2:
        other = next(m for m in members if m != member)
        rows.insert(2, (f'board post @{other} "message"',
                        f"the same, but only {other.capitalize()} is woken by it (you can name several)"))
    width = max(len(command) for command, _ in rows)
    return "\n".join(f"    {command:{width}}    {what}" for command, what in rows)
