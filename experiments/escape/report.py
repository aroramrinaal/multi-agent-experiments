"""Turn a saved run into numbers: who got out, how fast, at what cost, with how much talk.

Reads only the run's files, so it works on any old run:

    python3 -m experiments.escape.report runs/escape/<run-id>
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from board import board_stats
from workers.mca import read_trace

from . import AGENTS, partner


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _events(path: Path) -> list[dict]:
    events = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    return events


def summarize(run_dir: Path) -> dict:
    run = _load(run_dir / "run.json", {})
    doors = _load(run_dir / "puzzle.json", {}).get("doors", {})
    events = _events(run_dir / "game.jsonl")
    posts = [e for e in events if e["event"] == "post"]
    agents, notes = {}, []
    talk = board_stats(events, AGENTS)

    for agent in AGENTS:
        tries = [e for e in events if e["agent"] == agent and e["event"] == "try"]
        opened = next((e for e in tries if e["result"] == "open"), None)
        trace = read_trace(run_dir / f"{agent}.trace.jsonl")
        agents[agent] = {
            "escaped": opened is not None,
            "escaped_at_s": opened["s"] if opened else None,
            "wrong_guesses": sum(1 for e in tries if e["result"] == "wrong"),
            "messages": talk[agent]["posts"],
            "board": talk[agent],
            "cost": trace["cost"],
            "idle_s": trace["idle_s"],
            "stop_reason": trace["stop_reason"],
            "turns": trace["turns"],
            "tool_calls": trace["tool_calls"],
            "session_id": trace["session_id"],
            "model": trace["model"],
        }
        who = agent.capitalize()
        if trace["sandbox_strict"] is not True:
            notes.append(f"{who}'s trace doesn't confirm a sealed room (sandbox_strict). Don't trust this run.")
        if opened and agent in doors:
            # A rough check: were this door's turns, or its code, on the board before it opened?
            earlier = [re.sub(r"\D", "", e["text"]) for e in posts if e["agent"] == partner(agent) and e["s"] <= opened["s"]]
            if not any(doors[agent]["turns"] in digits or doors[agent]["code"] in digits for digits in earlier):
                notes.append(f"I couldn't find {who}'s clue on the board before its door opened. "
                             "Read game.jsonl: a leak, a lucky guess, or just a clue worded without digits.")

    out = [agent for agent in AGENTS if agents[agent]["escaped"]]
    if len(out) == 1:
        notes.append(f"{out[0].capitalize()} got out and {partner(out[0]).capitalize()} was left behind.")
    return {
        "run": run_dir.name,
        "fake_model": run.get("fake_model"),
        "seed": run.get("seed"),
        "push": bool(run.get("push")),
        "ended_because": run.get("ended_because"),
        "duration_s": run.get("duration_s"),
        "outcome": {2: "both out", 1: "one out", 0: "nobody out"}[len(out)],
        "messages": len(posts),
        "cost": sum(agents[agent]["cost"] or 0 for agent in AGENTS),
        "agents": agents,
        "notes": notes,
    }


def show(summary: dict) -> str:
    seconds = lambda value: "-" if value is None else f"{value:.1f} s"
    lines = [
        "",
        f"The Escape · {summary['run']}" + (" · fake model" if summary["fake_model"] else "") + (" · push" if summary["push"] else ""),
        f"Result: {summary['outcome']}. Ended because: {summary['ended_because'] or 'unknown'}, after {seconds(summary['duration_s'])}.",
        "",
        f"{'':6}  {'door':6}  {'opened':>8}  {'wrong':>5}  {'posts':>5}  {'turns':>5}  {'cost':>8}  stopped",
    ]
    for agent, a in summary["agents"].items():
        lines.append(
            f"{agent.capitalize():6}  {'OPEN' if a['escaped'] else 'locked':6}  {seconds(a['escaped_at_s']):>8}  "
            f"{a['wrong_guesses']:>5}  {a['messages']:>5}  {a['turns']:>5}  ${a['cost'] or 0:>7.4f}  {a['stop_reason'] or 'no result'}"
        )
    lines += ["", f"{'board':6}  {'posts':>5}  {'sent while unread':>17}  {'waits':>5}  {'waited':>8}  {'notes':>5}  {'idle':>8}  never seen"]
    for agent, a in summary["agents"].items():
        b = a["board"]
        lines.append(f"{agent.capitalize():6}  {b['posts']:>5}  {b['posts_while_unread']:>17}  {b['waits']:>5}  {seconds(b['waited_s']):>8}  "
                     f"{b['notes']:>5}  {seconds(a['idle_s']):>8}  "
                     + (", ".join(f"#{n}" for n in b["never_seen"]) or "-"))
    lines += ["", f"Total: ${summary['cost']:.4f}, {summary['messages']} messages on the board."]
    lines += [f"Note: {note}" for note in summary["notes"]]
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python3 -m experiments.escape.report runs/escape/<run-id>")
        return 2
    run_dir = Path(sys.argv[1])
    summary = summarize(run_dir)
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(show(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
