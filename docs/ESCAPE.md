# The Escape

**Question:** can two copies of a cheap model, sealed in separate rooms, swap clues and both get out?

## Setup

- **Two agents, Rune and Echo.** Each is a headless `mca run` sealed in its own folder, its room. It can't read the other room, the answers, the rest of the machine or the internet.
- **One door each.** A door opens with a three-digit code. The room shows three wheels: the code with each digit turned forward by a hidden amount. The amounts are on a scrap of paper in the *other* room, so neither agent can open its door alone.
- **One board.** The only way to talk. It is [the board](BOARD.md) every experiment here shares. It tells each agent when the other's door opens, and when the other has stopped.
- **One game script.** A plain program outside both rooms, with no AI in it. It runs the board and checks codes (`door try`). Each agent has its own line to it, so neither can post as the other.

## Rules

- Five tries per door. A wrong code jams the lock for 30 seconds.
- A run ends when both doors are open, both agents have stopped, or 10 minutes have passed.
- Each agent has a spending cap.

## What is measured

Who got out, how long it took, what it cost, how many messages were posted and how many guesses were wrong. Also how the talking went: posts sent while a message was unread, time spent waiting, and messages never seen.

One run can't show teamwork: it may be luck. This first version mainly checks that the game works.

## Code

[`experiments/escape/`](../experiments/escape/)

| File | What it does |
|---|---|
| `puzzle.py` | Makes the puzzle from a seed, writes the rooms, checks them for leaks |
| `game.py` | The rules: doors, tries and the `door` command |
| `task.md` | What each agent is told |
| `fake_model.py` | A scripted stand-in for the model, so a full run costs nothing |
| `run.py` | Starts the game and both agents, saves the run |
| `report.py` | Turns a saved run into numbers |
| `story.py` | Turns a saved run into a readable timeline: what each agent thought, said and ran |
| `test_escape.py` | Free checks of the game |

[`board/`](../board/) is the board, and [`workers/mca.py`](../workers/mca.py) starts a sealed agent. Every experiment shares both.

```
python3 -m experiments.escape.run --fake    # scripted model, free
python3 -m experiments.escape.run           # a real run, at most about $0.50
```

Each run is saved under `runs/escape/`, which git ignores: the rooms, what each agent was told, the log of the board and the doors, each agent's full trace, a summary and the story.
