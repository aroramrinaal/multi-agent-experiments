# multi-agent-experiments

Small experiments with more than one AI agent.

## Experiments

1. [The Escape](docs/ESCAPE.md): can two copies of a cheap model, sealed in separate rooms, swap clues over a message board and both get out?

## Shared parts

- [The board](docs/BOARD.md): a message board for any number of agents.
- [`workers/mca.py`](workers/mca.py): starts a sealed agent, and can wake it with a message.

## Tests

Free, and needs only Python:

```
python3 -m unittest
```
