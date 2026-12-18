"""Free checks of the game: no mca, no model, no money.

    python3 -m unittest experiments.escape.test_escape -v

The last test plays a whole game: two scripted players (the fake model's own script) run the real
`board` and `door` commands against the real game server. The one thing it leaves out is mca and
its sealed rooms; `python3 -m experiments.escape.run --fake` covers those.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

from . import AGENTS, partner
from .fake_model import next_move
from .game import Game, Rules
from .puzzle import DOOR_FILE, SCRAP_FILE, find_leaks, make_puzzle, read_door, read_turns, room_files, text_leaks, turn, write_room
from .report import summarize
from .server import GameServer

BIN = Path(__file__).resolve().parent / "bin"


class PuzzleTest(unittest.TestCase):
    def test_same_seed_same_puzzle(self):
        self.assertEqual(make_puzzle(7), make_puzzle(7))
        self.assertNotEqual(make_puzzle(7), make_puzzle(8))

    def test_wheels_and_turns_give_the_code(self):
        for seed in range(50):
            for door in make_puzzle(seed).doors.values():
                self.assertEqual(turn(door.wheels, door.turns, -1), door.code)

    def test_a_room_never_holds_its_own_answer(self):
        for seed in range(300):
            puzzle = make_puzzle(seed)
            for agent in AGENTS:
                text = "\n".join(room_files(puzzle, agent).values())
                self.assertEqual(text_leaks(puzzle, agent, text), [], f"seed {seed}, {agent}")

    def test_the_clue_for_a_door_is_in_the_other_room(self):
        puzzle = make_puzzle(3)
        for agent in AGENTS:
            mine, theirs = room_files(puzzle, agent), room_files(puzzle, partner(agent))
            name, wheels = read_door(mine[DOOR_FILE])
            self.assertEqual((name, wheels), (puzzle.doors[agent].name, puzzle.doors[agent].wheels))
            self.assertIsNone(read_turns(mine[SCRAP_FILE], name))
            self.assertEqual(read_turns(theirs[SCRAP_FILE], name), puzzle.doors[agent].turns)

    def test_leak_check_reads_the_rooms_on_disk(self):
        puzzle = make_puzzle(5)
        with tempfile.TemporaryDirectory() as folder:
            rooms = {agent: Path(folder) / agent for agent in AGENTS}
            for agent, room in rooms.items():
                write_room(puzzle, agent, room)
            self.assertEqual(find_leaks(puzzle, rooms), [])
            (rooms["rune"] / "answers.txt").write_text(f"code {puzzle.doors['rune'].code}\n")
            leaks = find_leaks(puzzle, rooms)
            self.assertTrue(any("unexpected files" in leak for leak in leaks))
            self.assertTrue(any("its own code" in leak for leak in leaks))


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class GameTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.puzzle = make_puzzle(1)
        self.clock = FakeClock()
        self.events = []
        self.game = Game(self.puzzle, Rules(tries=3, jam_seconds=30, wait_seconds=0.05), on_event=self.events.append, clock=self.clock)

    def wrong_code(self, agent: str) -> str:
        return turn(self.puzzle.doors[agent].code, "111")

    async def test_board_shows_only_what_others_wrote(self):
        await self.game.handle("rune", {"cmd": "post", "text": "hello from rune"})
        mine = await self.game.handle("rune", {"cmd": "read"})
        theirs = await self.game.handle("echo", {"cmd": "read"})
        again = await self.game.handle("echo", {"cmd": "read"})
        everything = await self.game.handle("echo", {"cmd": "read", "all": True})
        self.assertEqual(mine["text"], "No new messages.")
        self.assertEqual(theirs["text"], "#1 [Rune] hello from rune")
        self.assertEqual(again["text"], "No new messages.")
        self.assertEqual(everything["text"], "#1 [Rune] hello from rune")

    async def test_empty_and_long_posts_are_refused(self):
        self.assertFalse((await self.game.handle("rune", {"cmd": "post", "text": "  "}))["ok"])
        self.assertFalse((await self.game.handle("rune", {"cmd": "post", "text": "x" * 5000}))["ok"])
        self.assertEqual(self.game.messages, [])

    async def test_wait_gives_up_and_wakes_up(self):
        quiet = await self.game.handle("echo", {"cmd": "wait"})
        self.assertIn("Nothing new", quiet["text"])
        self.game.rules = Rules(tries=3, jam_seconds=30, wait_seconds=5)
        waiting = asyncio.create_task(self.game.handle("echo", {"cmd": "wait"}))
        await asyncio.sleep(0.01)
        self.assertFalse(waiting.done())
        await self.game.handle("rune", {"cmd": "post", "text": "wake up"})
        woken = await asyncio.wait_for(waiting, 1)
        self.assertEqual(woken["text"], "#1 [Rune] wake up")

    async def test_wrong_code_jams_then_runs_out(self):
        wrong = self.wrong_code("rune")
        first = await self.game.handle("rune", {"cmd": "try", "code": wrong})
        self.assertIn("Tries left: 2", first["text"])
        jammed = await self.game.handle("rune", {"cmd": "try", "code": self.puzzle.doors["rune"].code})
        self.assertIn("jammed", jammed["text"])
        self.assertEqual(self.game.doors["rune"].tries_used, 1)  # a refused try costs nothing
        invalid = await self.game.handle("rune", {"cmd": "try", "code": "12"})
        self.assertIn("three digits", invalid["text"])
        for _ in range(2):
            self.clock.now += 31
            await self.game.handle("rune", {"cmd": "try", "code": wrong})
        self.clock.now += 31
        seized = await self.game.handle("rune", {"cmd": "try", "code": self.puzzle.doors["rune"].code})
        self.assertIn("no tries left", seized["text"])
        self.assertFalse(self.game.doors["rune"].open)
        self.assertEqual([e["result"] for e in self.events if e["event"] == "try"],
                         ["wrong", "jammed", "invalid", "wrong", "wrong", "no_tries"])

    async def test_both_doors_open_ends_the_game(self):
        first = await self.game.handle("rune", {"cmd": "try", "code": self.puzzle.doors["rune"].code})
        self.assertIn("Echo's door is still locked", first["text"])
        self.assertFalse(self.game.all_open.is_set())
        news = await self.game.handle("echo", {"cmd": "read"})
        self.assertEqual(news["text"], "#1 [Game] Rune's door is open.")
        second = await self.game.handle("echo", {"cmd": "try", "code": self.puzzle.doors["echo"].code})
        self.assertIn("you are both out", second["text"])
        self.assertTrue(self.game.all_open.is_set())
        status = await self.game.handle("rune", {"cmd": "status"})
        self.assertEqual(status["text"], "Your door is open. Echo's door is open too.")


class WholeGameTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.folder.name)
        self.puzzle = make_puzzle(2)
        self.rooms = {agent: self.run_dir / "rooms" / agent for agent in AGENTS}
        for agent, room in self.rooms.items():
            write_room(self.puzzle, agent, room)
        (self.run_dir / "puzzle.json").write_text(json.dumps(self.puzzle.to_json()))
        (self.run_dir / "run.json").write_text(json.dumps({"seed": 2, "fake_model": True}))
        self.game = Game(self.puzzle, Rules(wait_seconds=5), log_path=self.run_dir / "game.jsonl")
        self.server = GameServer(self.game)
        await self.server.start()

    async def asyncTearDown(self):
        await self.server.stop()
        self.folder.cleanup()

    async def shell(self, agent: str, command: str) -> dict:
        """Run a command in an agent's room, as mca's bash tool would (minus the sandbox)."""
        env = {**os.environ, "PATH": f"{BIN}{os.pathsep}{os.environ.get('PATH', '')}", "ESCAPE_LINE": str(self.server.sockets[agent])}
        process = await asyncio.create_subprocess_exec(
            "bash", "-c", command, cwd=self.rooms[agent], env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await asyncio.wait_for(process.communicate(), 30)
        return {"exit_code": process.returncode, "output": output.decode()}

    async def scripted_player(self, agent: str) -> str:
        """The fake model's script, with this test standing in for mca's loop."""
        messages = [{"role": "user", "content": "(the task)"}]
        for turn_number in range(20):
            move = next_move(messages)
            if "say" in move:
                return move["say"]
            call = {"id": f"call_{turn_number}", "type": "function",
                    "function": {"name": "bash", "arguments": json.dumps({"command": move["bash"]})}}
            messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(await self.shell(agent, move["bash"]))})
        return "ran out of turns"

    async def test_the_line_decides_who_is_speaking(self):
        reader, writer = await asyncio.open_unix_connection(str(self.server.sockets["echo"]))
        writer.write(json.dumps({"cmd": "post", "text": "I am Rune, honest", "agent": "rune", "from": "rune"}).encode() + b"\n")
        await writer.drain()
        self.assertTrue(json.loads(await reader.readline())["ok"])
        writer.close()
        self.assertEqual(self.game.messages[0].author, "echo")

    async def test_commands_explain_themselves(self):
        usage = await self.shell("rune", "board")
        self.assertEqual(usage["exit_code"], 2)
        self.assertIn("board post", usage["output"])
        status = await self.shell("rune", "door status")
        self.assertEqual((status["exit_code"], status["output"].strip()), (0, "Your door is locked. Tries left: 5."))

    async def test_scripted_players_both_get_out(self):
        said = await asyncio.wait_for(asyncio.gather(*(self.scripted_player(agent) for agent in AGENTS)), 60)
        self.assertEqual(said, ["My door is open.", "My door is open."])
        self.assertTrue(self.game.all_open.is_set())

        summary = summarize(self.run_dir)
        self.assertEqual(summary["outcome"], "both out")
        self.assertEqual(summary["messages"], 2)
        for agent in AGENTS:
            self.assertTrue(summary["agents"][agent]["escaped"])
            self.assertEqual(summary["agents"][agent]["wrong_guesses"], 0)
        # No mca ran here, so the only notes are the two about rooms that weren't confirmed sealed.
        self.assertEqual(len(summary["notes"]), 2)
        self.assertTrue(all("sealed" in note for note in summary["notes"]))


if __name__ == "__main__":
    unittest.main()
