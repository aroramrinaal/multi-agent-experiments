"""The agent's side of the game: `board` and `door`. Standard library only, since it runs sealed.

It sends one request down the room's own line (the socket named in ESCAPE_LINE) and prints the reply.
All the rules live on the other end; changing this file changes nothing about the game.
"""

import json
import os
import socket
import sys

USAGE = {
    "board": 'Usage:\n  board post "message"   send a message\n  board read             show messages you have not seen yet\n'
             "  board read --all       show every message so far\n  board wait             wait for a new message",
    "door": "Usage:\n  door try <code>        try a three-digit code\n  door status            is the door open, and how many tries are left",
}


def request_for(tool: str, args: list[str]) -> dict | None:
    if tool == "board" and args[:1] == ["post"] and len(args) > 1:
        return {"cmd": "post", "text": " ".join(args[1:])}
    if tool == "board" and args in (["read"], ["read", "--all"]):
        return {"cmd": "read", "all": len(args) == 2}
    if tool == "board" and args == ["wait"]:
        return {"cmd": "wait"}
    if tool == "door" and args[:1] == ["try"] and len(args) == 2:
        return {"cmd": "try", "code": args[1]}
    if tool == "door" and args == ["status"]:
        return {"cmd": "status"}
    return None


def main() -> int:
    tool, args = sys.argv[1], sys.argv[2:]
    request = request_for(tool, args)
    if request is None:
        print(USAGE[tool])
        return 2
    line = os.environ.get("ESCAPE_LINE")
    if not line:
        print("No line to the game: ESCAPE_LINE is not set.")
        return 1
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(120)
            sock.connect(line)
            sock.sendall(json.dumps(request).encode() + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        reply = json.loads(data)
    except (OSError, ValueError) as error:
        print(f"The game did not answer ({error}). Try again in a moment.")
        return 1
    print(reply.get("text", ""))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
