"""Free checks of waking a worker, with a small script standing in for mca.

    python3 -m unittest workers.test_mca -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from .mca import NOTE_FEATURES, SealedWorker, missing_features, read_trace

# `steer` answers with $STATUS and keeps what it was given; `run` writes a short trace.
STAND_IN = """#!/bin/sh
case "$1" in
  info) echo '{"headless": {"features": ["steer", "steer-note"]}}' ;;
  steer) echo "$@" > "$KEEP"; cat >> "$KEEP"; [ -n "$STATUS" ] && echo "{\\"status\\": \\"$STATUS\\"}" || { echo "no such option" >&2; exit 1; } ;;
  run) cat > /dev/null
    echo '{"type": "start"}'; echo '{"type": "wait_start"}'; echo 'not json'
    echo '{"type": "wait_end"}'; echo '{"type": "result", "waits": {"waited_ms": 1500}}' ;;
esac
"""


class WakeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        stand_in = self.folder / "mca"
        stand_in.write_text(STAND_IN)
        stand_in.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"MCA_BIN": str(stand_in)})
        patch.start()
        self.addCleanup(patch.stop)

    def worker(self, status: str = "", **more) -> SealedWorker:
        return SealedWorker(name="rune", room=self.folder, task="go", trace=self.folder / "trace", stderr_log=self.folder / "err",
                            max_cost=1, max_duration_s=60, session_id="ses_1", env={"STATUS": status, "KEEP": str(self.folder / "kept")}, **more)

    def test_it_stays_open_only_if_asked(self):
        self.assertNotIn("--wait-for-messages", self.worker().command())
        command = self.worker(wait_for_messages_s=600).command()
        self.assertEqual(command[command.index("--wait-for-messages") + 1], "600s")

    def test_missing_features(self):
        self.assertEqual(missing_features(NOTE_FEATURES), ["steer-events", "wait-for-messages"])

    async def test_a_note_is_sent_as_it_is(self):
        self.assertTrue(await self.worker("buffered").send_note("#1 [Echo] `a` $5\n    é"))
        self.assertEqual((self.folder / "kept").read_text(encoding="utf-8"), "steer --note --json ses_1 -\n#1 [Echo] `a` $5\n    é")

    async def test_not_now_and_never_are_told_apart(self):
        for status in ("not_running", "nothing_to_steer", "refused", "unanswered"):
            self.assertFalse(await self.worker(status).send_note("hi"), status)
        with self.assertRaisesRegex(RuntimeError, "too old"):
            await self.worker("incompatible").send_note("hi")
        with self.assertRaisesRegex(RuntimeError, "no such option"):
            await self.worker().send_note("hi")

    async def test_the_trace_says_when_it_is_idle(self):
        worker = self.worker()
        await worker.start()
        seen = [(event["type"], worker.idle) async for event in worker.events()]
        self.assertEqual(seen, [("start", False), ("wait_start", True), ("wait_end", False), ("result", False)])
        self.assertEqual(read_trace(worker.trace)["idle_s"], 1.5)


if __name__ == "__main__":
    unittest.main()
