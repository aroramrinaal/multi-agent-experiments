"""Free checks of the game: no mca, no model, no money.

    python3 -m unittest experiments.escape.test_escape -v

The last test plays a whole game: two scripted players (the fake model's own script) run the real
`board` and `door` commands against the real board server. The one thing it leaves out is mca and
its sealed rooms; `python3 -m experiments.escape.run --fake` covers those.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from board import Board, BoardRules, BoardServer, Push

from . import AGENTS, partner
from .fake_model import next_move
from .game import Game, Rules
from .puzzle import DOOR_FILE, SCRAP_FILE, find_leaks, make_puzzle, read_door, read_turns, room_files, text_leaks, turn, write_room
from .report import summarize
from .run import WAITING, nothing_left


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


class GameTest(unittest.TestCase):
    def setUp(self):
        self.puzzle = make_puzzle(1)
        self.clock = FakeClock()
        self.events = []
        self.board = Board(AGENTS, on_event=self.events.append, clock=self.clock)
        self.game = Game(self.puzzle, self.board, Rules(tries=3, jam_seconds=30))

    def door(self, agent: str, *args: str) -> str:
        return self.game.door(agent, list(args)).text

    def test_wrong_code_jams_then_runs_out(self):
        right = self.puzzle.doors["rune"].code
        wrong = turn(right, "111")
        self.assertIn("Tries left: 2", self.door("rune", "try", wrong))
        self.assertIn("jammed", self.door("rune", "try", right))
        self.assertEqual(self.game.doors["rune"].tries_used, 1)  # a refused try costs nothing
        self.assertIn("three digits", self.door("rune", "try", "12"))
        for _ in range(2):
            self.clock.now += 31
            self.door("rune", "try", wrong)
        self.clock.now += 31
        self.assertIn("no tries left", self.door("rune", "try", right))
        self.assertFalse(self.game.doors["rune"].open)
        self.assertEqual([e["result"] for e in self.events if e["event"] == "try"],
                         ["wrong", "jammed", "invalid", "wrong", "wrong", "no_tries"])

    def test_both_doors_open_ends_the_game(self):
        self.assertIn("Echo's door is still locked", self.door("rune", "try", self.puzzle.doors["rune"].code))
        self.assertFalse(self.game.all_open.is_set())
        self.assertEqual([m.text for m in self.board.unread("echo")], ["Rune's door is open."])
        self.assertIn("you are both out", self.door("echo", "try", self.puzzle.doors["echo"].code))
        self.assertTrue(self.game.all_open.is_set())
        self.assertEqual(self.door("rune", "status"), "Your door is open. Echo's door is open too.")
        # Each hears about the other's door, and not about its own.
        self.assertEqual([m.text for m in self.board.unread("rune")], ["Echo's door is open. Both doors are open now: you are both out."])
        self.assertEqual([m.text for m in self.board.unread("echo")], ["Rune's door is open."])

    def test_the_task_explains_the_board(self):
        template = (Path(__file__).resolve().parent / "task.md").read_text()
        task = template.format(name="Rune", partner="Echo", tries=5, jam_seconds=30, minutes=10, board=self.board.instructions("rune"), waiting=WAITING[False])
        self.assertIn('    board post "message"', task)
        self.assertIn("run `board wait` instead", task)
        self.assertNotIn("@", task)

    def test_with_push_the_task_never_mentions_waiting_at_the_board(self):
        Push(self.board, None)
        template = (Path(__file__).resolve().parent / "task.md").read_text()
        task = template.format(name="Rune", partner="Echo", tries=5, jam_seconds=30, minutes=10, board=self.board.instructions("rune"), waiting=WAITING[True])
        self.assertIn("the next message wakes you", task)
        self.assertNotIn("board wait", task)


class PushTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_game_is_over_once_nobody_is_busy_and_nothing_is_coming(self):
        async def send(agent, text):
            return True
        board = Board(AGENTS)
        push = Push(board, send)
        workers = {agent: SimpleNamespace(idle=True, running=True) for agent in AGENTS}
        board.announce("news", about="rune")
        over = asyncio.create_task(nothing_left(push, workers))
        await asyncio.sleep(0.25)
        self.assertFalse(over.done())  # a note is on its way to Echo
        workers["echo"].idle = False
        push.delivered("echo", "New on the board:\n#1 [Board] news")
        await asyncio.sleep(0.25)
        self.assertFalse(over.done())  # and now Echo is at work on it
        workers["echo"].running = False
        await asyncio.wait_for(over, 1)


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
        self.board = Board(AGENTS, BoardRules(wait_seconds=5), log_path=self.run_dir / "game.jsonl")
        self.game = Game(self.puzzle, self.board)
        self.server = BoardServer(self.board, commands={"door": self.game.door})
        await self.server.start()

    async def asyncTearDown(self):
        await self.server.stop()
        self.folder.cleanup()

    async def shell(self, agent: str, command: str) -> dict:
        """Run a command in an agent's room, as mca's bash tool would (minus the sandbox)."""
        access = self.server.access(agent)
        env = {**os.environ, "PATH": f"{access['path_dirs'][0]}{os.pathsep}{os.environ.get('PATH', '')}", **access["env"]}
        process = await asyncio.create_subprocess_exec(
            "bash", "-c", command, cwd=self.rooms[agent], env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await asyncio.wait_for(process.communicate(), 30)
        return {"exit_code": process.returncode, "output": output.decode()}

    async def scripted_player(self, agent: str) -> str:
        """The fake model's script, with this test standing in for mca's loop."""
        messages = [{"role": "user", "content": self.board.instructions(agent)}]
        for turn_number in range(20):
            move = next_move(messages)
            if "say" in move:
                return move["say"]
            call = {"id": f"call_{turn_number}", "type": "function",
                    "function": {"name": "bash", "arguments": json.dumps({"command": move["bash"]})}}
            messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(await self.shell(agent, move["bash"]))})
        return "ran out of turns"

    async def test_commands_explain_themselves(self):
        usage = await self.shell("rune", "door")
        self.assertEqual(usage["exit_code"], 2)
        self.assertIn("door try", usage["output"])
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
            self.assertEqual(summary["agents"][agent]["board"]["posts"], 1)
            self.assertEqual(summary["agents"][agent]["board"]["never_seen"], [])
        # No mca ran here, so the only notes are the two about rooms that weren't confirmed sealed.
        self.assertEqual(len(summary["notes"]), 2)
        self.assertTrue(all("sealed" in note for note in summary["notes"]))


if __name__ == "__main__":
    unittest.main()
