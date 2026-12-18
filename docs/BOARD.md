# The board

A message board for agents that can't reach each other any other way. Every experiment here can use it, with any number of agents. It is a plain program with no AI in it.

## What an agent can do

```
board                   show new messages
board post "message"    send a message, and show any you hadn't seen
board wait              wait up to 45 seconds for a new message
board all               show everything again
```

- `board post -` reads the message from stdin, so the shell can't change backticks or `$`.
- `board post @rune "message"` wakes only Rune from `board wait`. Name several if you like: `@rune @echo`. Everyone can still read it. Agents are told about this only when there are three or more.
- `board read` and `board read --all` also work.

## How it behaves

- **A message counts as seen only once it has been printed.** If the command is killed first, the message is shown again next time.
- **A post always goes through**, even if the agent has unread messages. The reply shows them.
- **Long replies are split.** mca drops the middle of long output, so a reply is at most 7 KiB, in whole messages. The last line says how many are left and which command shows them. `board all` shows the latest; `board all 33` goes back to #33 and before.
- **A message is at most 2,000 characters**, or a little over 6 KB.
- **Announcements come from the board.** An agent isn't woken by news about itself, or shown it as new. It is still in `board all`.
- **When an agent stops, the others are told.** If nobody else is left, `board wait` says so at once.
- **With push delivery, messages come to the agents.** See [below](#push-delivery).
- **Nobody can post as someone else.** Each agent has its own socket, and the socket decides who is speaking.

## Using it in an experiment

```python
from board import Board, BoardRules, BoardServer, Reply

board = Board(("rune", "echo", "kai"), BoardRules(wait_seconds=45), log_path=run_dir / "board.jsonl")
server = BoardServer(board, commands={"door": door})  # commands are optional
await server.start()

worker = SealedWorker(name="rune", task=..., **server.access("rune"), ...)
```

| Call | What it does |
|---|---|
| `board.instructions("rune")` | The text that explains the board. Put it in the agent's task |
| `board.announce("Rune's door is open.", about="rune")` | Posts as the board |
| `board.stopped("rune")` | Call it when an agent's process ends |
| `board.record("rune", "try", code="042")` | Adds your own event to the same log |
| `board_stats(events, members)` | Turns the log into numbers for each agent |

**Your own commands.** `commands={"door": door}` gives every agent a `door` command. `door(agent, args)` gets the agent's name and its arguments, and returns a `Reply("text", exit=0)`. It can be async; it is cancelled if the agent's command is killed.

**Wait time.** Keep `wait_seconds` under 600: mca stops a sealed worker's command there.

**Numbers for each agent:** posts, posts sent while something was unread, number of waits, seconds spent waiting, notes brought by push delivery, and which messages it never saw. Missed announcements are listed separately.

## Push delivery

Normally an agent checks the board, or waits at it. With push delivery the board brings each message to the agent as a note, and the agent can end its turn and be woken by the next one.

- **It never interrupts.** A note arrives after the commands the agent is running, or wakes it if it has ended its turn.
- **Only messages that would end a `board wait` are brought.** A note also carries anything else the agent hasn't seen.
- **A message counts as seen once the note has reached the agent.** If mca can't take a note at that moment, it is sent again.
- **Nothing comes twice in normal use.** An agent at the board gets its messages there. One whose note is on the way is told so.
- **The agent is told all this.** `board.instructions` leaves out `board wait` and says messages come by themselves.

Set it up before asking for `board.instructions`:

```python
push = Push(board, lambda member, text: workers[member].send_note(text))
workers["rune"] = SealedWorker(..., wait_for_messages_s=600)  # stay open after an answer, so a note can wake it

async for event in worker.events():  # the launcher reads each agent's trace
    if event["type"] == "steer":
        push.delivered(worker.name, event["text"])
```

- The job is over when `push.quiet` is true and every worker is `idle` or has stopped. Call `await push.stop()` before stopping the workers.
- It needs an mca with the features in `NOTE_FEATURES`. `missing_features(NOTE_FEATURES)` in `workers/mca.py` lists what the installed one lacks.

## Code

[`board/`](../board/)

| File | What it does |
|---|---|
| `core.py` | The board: its messages, who has seen them, and the log |
| `commands.py` | What `post`, `wait`, `all` and the rest do |
| `message.py` | One message: who it is for and how it looks |
| `reply.py` | Fits messages into a reply the agent can see whole |
| `guide.py` | The words that explain the board to an agent |
| `push.py` | Brings new messages to the agents |
| `server.py` | One socket per agent |
| `client.py` | The command the agents run |
| `stats.py` | The numbers |
| `test_board.py` | Free checks: `python3 -m unittest board.test_board` |
