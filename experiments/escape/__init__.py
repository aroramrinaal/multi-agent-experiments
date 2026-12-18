"""The Escape: two sealed agents, one message board, one door each."""

AGENTS = ("rune", "echo")


def partner(agent: str) -> str:
    """The other agent."""
    return AGENTS[1 - AGENTS.index(agent)]
