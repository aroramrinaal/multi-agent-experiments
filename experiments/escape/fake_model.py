"""A fake model: a local Chat Completions endpoint that plays the game from a script, for free.

`mca run --endpoint` points at it, so everything else is real: the sealed rooms, the board, the
doors and the traces. Only the thinking is scripted. The player below is honest: it works from
what its own commands printed, exactly as a real model would have to. It keeps no memory of its
own: each reply is worked out from the conversation mca sends, so one endpoint serves both agents.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .puzzle import DOOR_FILE, SCRAP_FILE, read_door, read_turns, turn

MAX_WAITS = 6
COST_PER_REPLY = 0.00001  # a made-up price, so the cost columns have something to add up


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _told(messages: list[dict]) -> list[str]:
    """What the agent was told: its task, then each note it was given."""
    return ["\n".join(_strings(message.get("content"))) for message in messages if message.get("role") == "user"]


def _printed(messages: list[dict]) -> str:
    """Everything this agent's commands have printed so far, and every note it was given."""
    parts = _told(messages)[1:]
    for message in messages:
        if message.get("role") != "tool":
            continue
        content = message.get("content")
        try:
            parts += _strings(json.loads(content)) if isinstance(content, str) else _strings(content)
        except ValueError:
            parts.append(str(content))
    return "\n".join(parts)


def _commands(messages: list[dict]) -> list[str]:
    """The shell commands this agent has asked for so far."""
    ran = []
    for message in messages:
        for call in (message.get("tool_calls") or []) if message.get("role") == "assistant" else []:
            try:
                ran.append(json.loads(call["function"]["arguments"]).get("command", ""))
            except (KeyError, TypeError, ValueError):
                continue
    return ran


def next_move(messages: list[dict]) -> dict:
    """The scripted player: `{"bash": command}` to run something, or `{"say": text}` to finish."""
    printed, ran = _printed(messages), _commands(messages)
    door = read_door(printed)
    if door is None:
        if ran:
            return {"say": "I can't make sense of my door."}
        return {"bash": f"cat {DOOR_FILE} {SCRAP_FILE}"}
    name, wheels = door
    if "The door opens" in printed:
        return {"say": "My door is open."}
    if "Wrong code" in printed:
        return {"say": "The code I worked out was wrong. I'm stuck."}
    if not any(command.startswith("board post") for command in ran):
        # The scrap names a door that isn't mine, so someone else may need it.
        return {"bash": f"board post - < {SCRAP_FILE}"}
    turns = read_turns(printed, name)
    if turns:
        return {"bash": f"door try {turn(wheels, turns, -1)}"}
    if "board wait" not in _told(messages)[0]:
        return {"say": "I'll be here when a message comes."}  # its task never mentions waiting, so messages are brought to it
    if sum(command == "board wait" for command in ran) >= MAX_WAITS:
        return {"say": "Nobody sent anything about my door. I'm stuck."}
    return {"bash": "board wait"}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep the terminal for the game
        pass

    def _json(self, body: dict, status: int = 200) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path.endswith("/models"):
            self._json({"data": []})
        elif path.endswith("/credits"):
            self._json({"data": {"total_credits": 0, "total_usage": 0}})
        else:
            self._json({"error": {"code": 404, "message": "Not found (fake model)"}}, 404)

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        try:
            request = json.loads(self.rfile.read(length))
        except ValueError:
            self._json({"error": {"code": 400, "message": "Bad request (fake model)"}}, 400)
            return
        messages = request.get("messages") or []
        # Only a request that offers tools is a turn of the game.
        move = next_move(messages) if request.get("tools") else {"say": "ok"}
        turn_number = sum(1 for m in messages if m.get("role") == "assistant") + 1
        reply_id = f"gen-fake-{self.server.count()}"
        text = move.get("say", "")
        calls = []
        if "bash" in move:
            calls = [{"index": 0, "id": f"call_{turn_number}", "type": "function",
                      "function": {"name": "bash", "arguments": json.dumps({"command": move["bash"]})}}]
        finish = "tool_calls" if calls else "stop"
        prompt_tokens = len(json.dumps(messages)) // 4
        completion_tokens = len(json.dumps(move)) // 4 + 1
        usage = {
            "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "prompt_tokens_details": {"cached_tokens": 0},
            "completion_tokens_details": {"reasoning_tokens": 0},
            "cost": COST_PER_REPLY,
        }
        model = request.get("model", "fake")

        if not request.get("stream"):
            message = {"role": "assistant", "content": text or None}
            if calls:
                message["tool_calls"] = [{k: v for k, v in call.items() if k != "index"} for call in calls]
            self._json({"id": reply_id, "provider": "FakeModel", "model": model, "usage": usage,
                        "choices": [{"index": 0, "finish_reason": finish, "message": message}]})
            return

        def chunk(delta: dict, finish_reason: str | None = None, **extra) -> bytes:
            choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
            if finish_reason:
                choice["native_finish_reason"] = finish_reason
            body = {"id": reply_id, "object": "chat.completion.chunk", "provider": "FakeModel", "model": model,
                    "choices": [choice], **extra}
            return f"data: {json.dumps(body)}\n\n".encode()

        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("x-generation-id", reply_id)
        self.end_headers()
        self.wfile.write(b": OPENROUTER PROCESSING\n\n")
        self.wfile.write(chunk({"role": "assistant", "content": text}))
        for call in calls:
            opening = {**call, "function": {"name": call["function"]["name"], "arguments": ""}}
            self.wfile.write(chunk({"tool_calls": [opening]}))
            self.wfile.write(chunk({"tool_calls": [{"index": call["index"], "function": {"arguments": call["function"]["arguments"]}}]}))
        self.wfile.write(chunk({"content": ""}, finish))
        self.wfile.write(chunk({"content": ""}, finish, usage=usage))
        self.wfile.write(b"data: [DONE]\n\n")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self._count = 0
        self._lock = threading.Lock()

    def count(self) -> int:
        with self._lock:
            self._count += 1
            return self._count


class FakeModel:
    """Start it, point mca at `endpoint`, stop it."""

    def __init__(self) -> None:
        self._server = _Server()
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1/chat/completions"
