"""The launcher: build the rooms, start the game and both agents, watch, and save everything.

    python3 -m experiments.escape.run --fake     # scripted model, costs nothing
    python3 -m experiments.escape.run            # one real run
    python3 -m experiments.escape.run --push     # the same, but messages wake the agents

Each run gets its own folder under runs/escape/:

    run.json            settings, and how the run ended
    puzzle.json         the answers (never inside a room)
    rooms/rune, echo    the two rooms, as the agents left them
    rune.task.md        what each agent was told
    game.jsonl          everything that happened on the board and at the doors
    rune.trace.jsonl    everything each agent did (mca's stream-json)
    summary.json        the numbers
    story.md            the whole run as a readable timeline, thinking included
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import signal
import sys
import time
from pathlib import Path

from board import Board, BoardRules, BoardServer, Push
from workers.mca import NOTE_FEATURES, SealedWorker, mca_command, missing_features

from . import AGENTS, partner
from .fake_model import FakeModel
from .game import GAME, Game, Rules
from .puzzle import find_leaks, make_puzzle, write_room
from .report import show, summarize
from .story import command_text, write_story

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]

WAITING = {  # the rule in task.md about having nothing to do, without and with --push
    False: "While a door is still locked, don't end your turn to wait: run `board wait` instead. Ending your turn ends the game for you.",
    True: "The game is over if you have both ended your turn and no message is on its way.",
}


def options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python3 -m experiments.escape.run", description="The Escape: one door each, one board.")
    parser.add_argument("--fake", action="store_true", help="use the scripted fake model: free, and still runs real sealed mca agents")
    parser.add_argument("--model", default="openrouter/glm-5.3-flash", help="mca model alias or ID for both agents (default: %(default)s)")
    parser.add_argument("--max-cost", type=float, default=0.25, help="spending cap per agent, in USD (default: %(default)s)")
    parser.add_argument("--minutes", type=float, default=10, help="time limit for the run (default: %(default)s)")
    parser.add_argument("--seed", type=int, default=1, help="puzzle number: the same seed gives the same puzzle (default: %(default)s)")
    parser.add_argument("--tries", type=int, default=5, help="door tries per agent (default: %(default)s)")
    parser.add_argument("--jam", type=float, default=30, help="seconds the lock jams after a wrong code (default: %(default)s)")
    parser.add_argument("--wait", type=float, default=45, help="seconds `board wait` holds on; keep it under 600, where mca stops a command (default: %(default)s)")
    parser.add_argument("--push", action="store_true", help="bring each message to the agents, who then needn't check the board or wait at it")
    parser.add_argument("--linger", type=float, default=60, help="seconds the agents get to finish once both doors are open (default: %(default)s)")
    parser.add_argument("--runs-dir", type=Path, default=REPO / "runs" / "escape", help="where runs are saved (default: runs/escape/)")
    parser.add_argument("--effort", help="reasoning effort for both agents, from the model's levels (default: the model's own)")
    parser.add_argument("--quiet", action="store_true", help="show only the game's events, not what the agents think and run")
    parser.add_argument("--verbose", action="store_true", help="also show reads, waits and status checks")
    return parser.parse_args()


def line(seconds: float, who: str, what: str) -> str:
    return f"[{seconds:6.1f}s] {who.capitalize():5} {what}"


def printer(verbose: bool):
    """Show the game as it happens."""
    def on_event(event: dict) -> None:
        kind, who = event["event"], event["agent"]
        if kind == "post":
            text = " ".join(event["text"].split())
            what = f'posted #{event["n"]}: "{text[:200]}{"…" if len(text) > 200 else ""}"'
        elif kind == "announce":
            what = event["text"]
        elif kind == "try":
            outcome = {"open": "the door OPENS", "wrong": "wrong", "jammed": "refused, lock jammed", "no_tries": "refused, no tries left",
                       "already_open": "already open", "invalid": "not a three-digit code"}[event["result"]]
            what = f'tried {event["code"] or "(nothing)"}: {outcome} ({event["tries_left"]} tries left)'
        elif kind == "all_open":
            who, what = GAME, "both doors are open"
        elif kind == "push_failed":
            what = f'can\'t be sent messages: {event["error"]}'
        elif not verbose:
            return
        elif kind == "wait":
            what = f'waited {event["waited"]:.0f} s ({event["ended"]})'
        elif kind == "read":
            what = "read the board"
        elif kind == "seen":
            what = "has now seen " + ", ".join(f"#{n}" for n in event["messages"])
        elif kind == "push":
            what = "is being brought " + ", ".join(f"#{n}" for n in event["messages"])
        elif kind == "status":
            what = "checked the door"
        elif kind == "refused":
            what = f'got a board command wrong: {event["why"]}'
        else:
            return
        print(line(event["s"], who, what), flush=True)
    return on_event


async def follow(game: Game, worker: SealedWorker, quiet: bool) -> None:
    """Go through an agent's trace as it grows: show its thinking, words and commands, and note each message it is given."""
    def shorten(text: str, limit: int = 400) -> str:
        text = " ".join(text.split())
        return text[:limit] + ("…" if len(text) > limit else "")

    async for event in worker.events():
        said = []
        if event.get("type") == "steer":
            if game.board.push:
                game.board.push.delivered(worker.name, event["text"])
            said.append(f'is given: {shorten(event["text"])}')
        elif event.get("type") == "completion":
            if event.get("reasoning"):
                said.append(f'thinks: {shorten(event["reasoning"])}')
            if event.get("text"):
                said.append(f'says: {shorten(event["text"])}')
            said += [f"runs: {shorten(command_text(call), 160)}" for call in event.get("tool_calls") or []]
        for what in () if quiet else said:
            print(line(game.board.elapsed(), worker.name, f"  {what}"), flush=True)


async def nothing_left(push: Push, workers: dict[str, SealedWorker]) -> None:
    """With push delivery an agent that has answered stays open. Hold on until none is busy and no message is coming."""
    while not (push.quiet and all(worker.idle or not worker.running for worker in workers.values())):
        await asyncio.sleep(0.1)


async def watch(game: Game, workers: dict[str, SealedWorker], limit_s: float, linger_s: float, stop: asyncio.Event) -> str:
    """Wait for the run to end, and say why it did."""
    async def until_exit(worker: SealedWorker) -> None:
        assert worker.process
        code = await worker.process.wait()
        print(line(game.board.elapsed(), worker.name, f"stopped (exit code {code})"), flush=True)
        game.board.stopped(worker.name)  # so the other one doesn't wait for a reply that can't come

    exits = [asyncio.create_task(until_exit(worker)) for worker in workers.values()]
    opened = asyncio.create_task(game.all_open.wait())
    stopped = asyncio.create_task(stop.wait())
    push = game.board.push
    finished = asyncio.create_task(nothing_left(push, workers) if push else asyncio.Event().wait())  # without push, agents end by themselves

    async def running_after(seconds: float, *enders: asyncio.Task) -> set[asyncio.Task]:
        """Wait until every agent has stopped, an ender fires or the time is up. Returns the agents still running."""
        deadline = time.monotonic() + seconds
        pending = {task for task in exits if not task.done()}
        while pending and not any(task.done() for task in enders) and time.monotonic() < deadline:
            _, pending = await asyncio.wait(pending | set(enders), timeout=max(0, deadline - time.monotonic()),
                                            return_when=asyncio.FIRST_COMPLETED)
            pending -= set(enders)
        return pending

    try:
        running = await running_after(limit_s, opened, stopped, finished)
        if opened.done() and not stopped.done():
            await running_after(linger_s, stopped, finished)  # both are out: let the agents notice and finish by themselves
        if stopped.done():
            return "stopped by you"
        if opened.done():
            return "both doors open"
        if finished.done() and running:
            return "both agents were waiting and no message was coming"
        return "time ran out" if running else "both agents stopped"
    finally:
        for task in (opened, stopped, finished):
            task.cancel()
        if push:
            await push.stop()
        for worker in workers.values():
            await worker.stop()
        await asyncio.gather(*exits, return_exceptions=True)


async def play(args: argparse.Namespace) -> int:
    if not shutil.which(mca_command()):
        print(f"Can't find `{mca_command()}`. Install mca, or set MCA_BIN to its path.")
        return 2
    if args.push and (missing := missing_features(NOTE_FEATURES)):
        print(f"--push needs a newer mca: `{mca_command()}` lacks {', '.join(missing)}. Run `mca update`, or set MCA_BIN.")
        return 2

    puzzle = make_puzzle(args.seed)
    rules = Rules(tries=args.tries, jam_seconds=args.jam)
    board_rules = BoardRules(wait_seconds=args.wait)
    limit_s = round(args.minutes * 60)
    run_id = time.strftime("%Y%m%d-%H%M%S") + f"-seed{args.seed}" + ("-push" if args.push else "") + ("-fake" if args.fake else "")
    run_dir = (args.runs_dir / run_id).resolve()
    rooms = {agent: run_dir / "rooms" / agent for agent in AGENTS}
    for agent, room in rooms.items():
        write_room(puzzle, agent, room)
    (run_dir / "puzzle.json").write_text(json.dumps(puzzle.to_json(), indent=2) + "\n", encoding="utf-8")

    leaks = find_leaks(puzzle, rooms)
    if leaks:
        print("Not starting: the rooms leak.\n" + "\n".join(f"- {leak}" for leak in leaks))
        return 2

    settings = {
        "experiment": "escape", "run": run_id, "seed": args.seed, "fake_model": args.fake,
        "model": None if args.fake else args.model, "effort": None if args.fake else args.effort, "max_cost_per_agent": args.max_cost, "limit_s": limit_s, "push": args.push,
        "rules": {"tries": rules.tries, "jam_seconds": rules.jam_seconds, "wait_seconds": board_rules.wait_seconds},
    }
    save_settings = lambda: (run_dir / "run.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    save_settings()

    board = Board(AGENTS, board_rules, log_path=run_dir / "game.jsonl", on_event=printer(args.verbose))
    game = Game(puzzle, board, rules)
    server = BoardServer(board, commands={"door": game.door})
    fake = FakeModel() if args.fake else None
    workers: dict[str, SealedWorker] = {}
    if args.push:
        Push(board, lambda member, text: workers[member].send_note(text))
    template = (HERE / "task.md").read_text(encoding="utf-8")

    for agent in AGENTS:
        task = template.format(
            name=agent.capitalize(), partner=partner(agent).capitalize(), tries=rules.tries,
            jam_seconds=f"{rules.jam_seconds:g}", board=board.instructions(agent), waiting=WAITING[args.push], minutes=f"{args.minutes:g}",
        )
        (run_dir / f"{agent}.task.md").write_text(task, encoding="utf-8")
        access = server.access(agent)  # its own line to the board, and the `board` and `door` commands
        if fake:
            access["env"]["OPENROUTER_API_KEY"] = "fake-model-not-a-key"  # so the real one stays out of the run
        workers[agent] = SealedWorker(
            name=agent, room=rooms[agent], task=task,
            trace=run_dir / f"{agent}.trace.jsonl", stderr_log=run_dir / f"{agent}.stderr.log",
            max_cost=args.max_cost, max_duration_s=limit_s,
            **access,
            model=None if fake else args.model,
            effort=None if fake else args.effort,
            endpoint=fake.endpoint if fake else None,
            wait_for_messages_s=limit_s if args.push else None,
            tags={"experiment": "escape", "run": run_id, "role": agent},
        )

    print(f"The Escape · {run_id}")
    print(f"Saving to {run_dir}")
    if fake:
        print("Fake model: scripted replies, no real model calls.")
    else:
        print(f"Model {args.model}, capped at ${args.max_cost:g} per agent (${args.max_cost * len(AGENTS):g} in all, give or take one request).")
    print(f"Time limit {args.minutes:g} minutes. Ctrl+C stops the run and still saves it.\n")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)

    # mca stops by itself at the limit, then hard-stops a little later. This is the backstop after that.
    backstop_s = limit_s + min(120, max(30, limit_s * 0.1)) + 15
    started = time.monotonic()
    ended_because = "the launcher failed"
    try:
        await server.start()
        if fake:
            fake.start()
        for worker in workers.values():
            await worker.start()
        followers = [asyncio.create_task(follow(game, worker, args.quiet)) for worker in workers.values()]
        ended_because = await watch(game, workers, backstop_s, args.linger, stop)
        await asyncio.gather(*followers, return_exceptions=True)  # let them print what is left
    finally:
        for worker in workers.values():
            await worker.stop()
        await server.stop()
        if fake:
            fake.stop()
        settings |= {"ended_because": ended_because, "duration_s": round(time.monotonic() - started, 1),
                     "sessions": {agent: worker.session_id for agent, worker in workers.items()}}
        save_settings()

    summary = summarize(run_dir)
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(show(summary))
    print(f"\nRead the whole run, thinking included: {write_story(run_dir)}")
    return 0 if summary["outcome"] == "both out" else 1


def main() -> int:
    return asyncio.run(play(options()))


if __name__ == "__main__":
    sys.exit(main())
