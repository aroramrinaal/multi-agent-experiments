"""Turn a saved run into a story you can read: what each agent thought, said, ran and got back.

    python3 -m experiments.escape.story runs/escape/<run-id>

Writes story.md into the run's folder. Both agents' steps are merged into one timeline by clock time.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

from . import AGENTS, partner

MAX_THOUGHT = 1500
MAX_OUTPUT = 700


def _lines(path: Path) -> list[dict]:
    events = []
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
    return events


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _saved_thoughts(session_file: str | None) -> list[str]:
    """Thinking kept in mca's own session file, one entry per model reply. For runs traced without it."""
    thoughts = []
    for line in _lines(Path(session_file)) if session_file else []:
        message = line.get("message")
        if isinstance(message, dict) and message.get("role") == "assistant":
            thoughts.append(message.get("reasoning") or "")
    return thoughts


def command_text(call: dict) -> str:
    """A tool call as the command a person would type."""
    try:
        args = json.loads(call.get("arguments") or "{}")
    except (TypeError, ValueError):
        args = {}
    if not isinstance(args, dict):
        args = {}
    if call.get("name") == "bash":
        return args.get("command", "")
    return f'{call.get("name")} {" ".join(str(value) for value in args.values())}'.strip()


def output_text(content) -> str:
    """What a tool printed, out of mca's JSON result."""
    try:
        result = json.loads(content) if isinstance(content, str) else content
    except ValueError:
        return str(content)
    if not isinstance(result, dict):
        return str(content)
    parts = [result.get(key) for key in ("stdout", "stderr", "text", "error")]
    return "\n".join(part.strip() for part in parts if isinstance(part, str) and part.strip())


def steps(trace: Path) -> list[dict]:
    """One step per model reply: when, the thinking, the words, and each command with its output. And one per note it was given."""
    events = _lines(trace)
    start = next((e for e in events if e.get("type") == "start"), {})
    saved = None
    found, by_call, replies = [], {}, 0
    for event in events:
        if event.get("type") == "steer":
            found.append({"t": event.get("t", ""), "note": event.get("text", "")})
        elif event.get("type") == "completion":
            thought = event.get("reasoning")
            if thought is None:
                saved = _saved_thoughts(start.get("session_file")) if saved is None else saved
                thought = saved[replies] if replies < len(saved) else ""
            replies += 1
            step = {"t": event.get("t", ""), "turn": event.get("turn"), "thought": thought.strip(),
                    "thinking_tokens": (event.get("usage") or {}).get("reasoning_tokens", 0),
                    "said": (event.get("text") or "").strip(), "commands": []}
            for call in event.get("tool_calls") or []:
                command = {"ran": command_text(call), "got": ""}
                by_call[call.get("id")] = command
                step["commands"].append(command)
            found.append(step)
        elif event.get("type") == "tool_result" and event.get("id") in by_call:
            by_call[event["id"]]["got"] = output_text(event.get("content"))
    return found


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + f" … ({len(text) - limit} more characters)"


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in text.splitlines())


def write_story(run_dir: Path) -> Path:
    run, summary = _load(run_dir / "run.json"), _load(run_dir / "summary.json")
    doors = _load(run_dir / "puzzle.json").get("doors", {})
    timeline = sorted(
        ({**step, "agent": agent} for agent in AGENTS for step in steps(run_dir / f"{agent}.trace.jsonl")),
        key=lambda step: step["t"],
    )
    # Counted from when the first agent started, which is within a moment of the game's own clock.
    starts = [e["t"] for agent in AGENTS for e in _lines(run_dir / f"{agent}.trace.jsonl")[:1] if e.get("t")]
    began = datetime.fromisoformat(min(starts).replace("Z", "+00:00")) if starts else None

    out = [f"# The Escape · {run_dir.name}", ""]
    if summary:
        out += [f"**Result:** {summary.get('outcome')}. Ended because: {summary.get('ended_because')}, "
                f"after {summary.get('duration_s')} s. Cost ${summary.get('cost', 0):.4f}.", ""]
    out += [f"Model: {run.get('model') or 'the scripted fake model'}. Each step below is one reply from the model: "
            "what it thought, what it said, the commands it ran, and what they printed.", "", "## The puzzle (the agents never see this table)", "",
            "| | Door | Wheels shown in the room | Turns (on the scrap in the other room) | Code |", "|---|---|---|---|---|"]
    for agent in AGENTS:
        door = doors.get(agent, {})
        out.append(f"| {agent.capitalize()} | {door.get('name')} | {door.get('wheels')} | {door.get('turns')}, held by {partner(agent).capitalize()} | {door.get('code')} |")
    out += ["", "## What happened", ""]

    for step in timeline:
        at = (datetime.fromisoformat(step["t"].replace("Z", "+00:00")) - began).total_seconds() if began else 0
        if "note" in step:
            out += [f"### {at:5.1f} s · {step['agent'].capitalize()} · given a note", "", "```", step["note"], "```", ""]
            continue
        out += [f"### {at:5.1f} s · {step['agent'].capitalize()} · reply {step['turn']}", ""]
        if step["thought"]:
            out += ["**Thought:**", "", _quote(_clip(step["thought"], MAX_THOUGHT)), ""]
        elif step["thinking_tokens"]:
            out += [f"*Thought for {step['thinking_tokens']} tokens, but the text wasn't recorded.*", ""]
        if step["said"]:
            out += ["**Said:**", "", _quote(step["said"]), ""]
        for command in step["commands"]:
            out += [f"**Ran:** `{' '.join(command['ran'].split())}`", "", "```", _clip(command["got"], MAX_OUTPUT) or "(no output)", "```", ""]

    path = run_dir / "story.md"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python3 -m experiments.escape.story runs/escape/<run-id>")
        return 2
    print(f"Wrote {write_story(Path(sys.argv[1]))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
