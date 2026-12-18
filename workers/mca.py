"""One sealed `mca run`: a headless agent that can touch only its own folder.

This is the only file that knows mca's flags. mca is the installed command (or $MCA_BIN); none of
its code is in this repo. The flags are explained in mca's docs/features/HEADLESS.md.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


def mca_command() -> str:
    return os.environ.get("MCA_BIN", "mca")


def new_session_id() -> str:
    """A fresh session ID in mca's own form, so the launcher knows it before the run starts."""
    done = subprocess.run([mca_command(), "sessions", "new-id"], capture_output=True, text=True, check=True)
    return done.stdout.strip()


@dataclass
class SealedWorker:
    name: str
    room: Path                    # the agent's folder: the only place it can read and write
    task: str                     # what the agent is told
    trace: Path                   # mca's stream-json events, one per line
    stderr_log: Path
    max_cost: float               # USD; mca checks before each request, so one request can overshoot
    max_duration_s: int
    sockets: list[Path] = field(default_factory=list)    # the only Unix sockets its shell can reach
    read_only: list[Path] = field(default_factory=list)  # extra folders its shell can read and run
    path_dirs: list[Path] = field(default_factory=list)  # put first on its shell's PATH
    env: dict[str, str] = field(default_factory=dict)
    model: str | None = None      # an mca model alias or ID; None uses mca's default
    effort: str | None = None     # reasoning effort, from the model's levels; None uses its default
    endpoint: str | None = None   # a stand-in Chat Completions URL (the fake model)
    tags: dict[str, str] = field(default_factory=dict)
    session_id: str = ""
    process: asyncio.subprocess.Process | None = None

    def command(self) -> list[str]:
        args = [
            mca_command(), "run",
            # The seal: the shell reads only the room and installed programs, has no network, and
            # sees no secrets; no project files, skills or web tools are picked up.
            "--sandbox-strict", "--scrub-env", "--bare", "--no-web",
            # Runs on its own until a limit stops it.
            "--preset", "worker",
            "--max-cost", f"{self.max_cost:g}",
            "--max-duration", f"{self.max_duration_s}s",
            # Everything it does, as events on stdout, the model's thinking included.
            "--output-format", "stream-json", "--thinking", "show",
            "--session-id", self.session_id,
            "--title", " ".join(self.tags.values()) or self.name,
            "--cwd", str(self.room),
        ]
        for path in self.sockets:
            args += ["--allow-socket", str(path)]
        for path in self.read_only:
            args += ["--allow-read", str(path)]
        for key, value in self.tags.items():
            args += ["--tag", f"{key}={value}"]
        if self.model:
            args += ["--model", self.model]
        if self.effort:
            args += ["--effort", self.effort]
        if self.endpoint:
            args += ["--provider", "openrouter", "--endpoint", self.endpoint]
        return [*args, "-"]  # the task comes on stdin

    async def start(self) -> None:
        self.session_id = self.session_id or new_session_id()
        env = {**os.environ, **self.env}
        if self.path_dirs:
            env["PATH"] = os.pathsep.join([*map(str, self.path_dirs), env.get("PATH", "")])
        with self.trace.open("wb") as out, self.stderr_log.open("wb") as err:
            self.process = await asyncio.create_subprocess_exec(
                *self.command(), stdin=asyncio.subprocess.PIPE, stdout=out, stderr=err, env=env,
                start_new_session=True,  # Ctrl+C reaches the launcher only, which then stops workers cleanly
            )
        assert self.process.stdin
        try:
            self.process.stdin.write(self.task.encode())
            await self.process.stdin.drain()
            self.process.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass  # mca refused to start; its trace and stderr log say why

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.returncode is None

    async def stop(self, grace_s: float = 20) -> None:
        """SIGTERM is mca's clean stop: it writes the session and its result first."""
        if not self.running:
            return
        assert self.process
        self.process.send_signal(signal.SIGTERM)
        try:
            await asyncio.wait_for(self.process.wait(), grace_s)
        except TimeoutError:
            self.process.kill()
            await self.process.wait()


def read_trace(path: Path) -> dict:
    """What a worker's trace says about its run. Works on a trace that was cut short too."""
    events = []
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    start = next((e for e in events if e.get("type") == "start"), {})
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    completions = [e for e in events if e.get("type") == "completion"]
    cost = (result.get("cost") or {}).get("run")
    if cost is None:
        cost = sum(e.get("cost") or 0 for e in completions)
    return {
        "session_id": start.get("session_id") or result.get("session_id"),
        "model": result.get("model") or start.get("model"),
        "cwd": start.get("cwd"),
        "sandbox_strict": start.get("sandbox_strict"),
        "stop_reason": result.get("stop_reason"),
        "exit_code": result.get("exit_code"),
        "error": result.get("error"),
        "answer": result.get("answer"),
        "cost": cost,
        "cost_complete": (result.get("cost") or {}).get("complete"),
        "turns": result.get("turns", len(completions)),
        "tool_calls": result.get("tool_calls", sum(1 for e in events if e.get("type") == "tool_call")),
    }
