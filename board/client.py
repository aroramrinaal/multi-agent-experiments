"""The agent's side of the board, and of any command an experiment adds. Standard library only, since it runs sealed.

It sends one command down the member's own socket (named in BOARD_SOCKET), prints the reply, and only
then tells the board it was printed. All the rules live on the other end; changing this file
changes nothing about them.
"""

import json
import os
import socket
import sys

MAX_REQUEST = 64 * 1024


def say(text: str) -> bool:
    """Print straight to the file descriptor, as UTF-8 whatever the locale. False if nobody could read it."""
    data = (text + "\n").encode("utf-8", "replace")
    try:
        while data:
            data = data[os.write(1, data):]
    except OSError:
        return False
    return True


def main() -> int:
    tool, args = sys.argv[1], [os.fsencode(arg).decode("utf-8", "replace") for arg in sys.argv[2:]]
    request = {"tool": tool, "args": args}
    posting = tool == "board" and args[:1] == ["post"]
    if posting and args[-1] == "-" and all(arg[:1] in ("@", "＠") for arg in args[1:-1]):
        request["stdin"] = sys.stdin.buffer.read(MAX_REQUEST).decode("utf-8", "replace")
    line = json.dumps(request).encode() + b"\n"
    if len(line) > MAX_REQUEST:
        say("Not sent: that is far too long.")
        return 1
    path = os.environ.get("BOARD_SOCKET")
    if not path:
        say("No line to the board: BOARD_SOCKET is not set.")
        return 1

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        try:
            sock.connect(path)
            sock.sendall(line)
            data = b""
            while not data.endswith(b"\n"):  # no time limit: `board wait` may hold on for minutes
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
            reply = json.loads(data)
        except (OSError, ValueError) as error:
            hint = " Your message may have arrived, so check `board all` before sending it again." if posting else ""
            say(f"No answer ({error}).{hint}")
            return 1
        if not say(reply["text"]):
            return 1  # not printed, so not confirmed: the messages stay new
        try:
            sock.settimeout(5)
            sock.sendall(b"printed\n")
            sock.recv(1)  # the board hangs up once it has noted that, so the next command sees the result
        except OSError:
            pass
    return reply["exit"]


if __name__ == "__main__":
    sys.exit(main())
