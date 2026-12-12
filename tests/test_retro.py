"""Replaying a selection must reread the same runs without invoking the launcher."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/agent-retro.py"


class RetroTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tasks").mkdir()
        (self.root / "runs").mkdir()

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def retro(self, *args, ok=True):
        proc = subprocess.run([sys.executable, SCRIPT, "--state-root", self.root, *args],
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode == 0, ok, proc.stderr)
        if ok:
            self.assertNotIn("private message", proc.stdout)
            return json.loads(proc.stdout)
        self.assertFalse(proc.stdout)

    def test_selection_replays_ids_not_old_status(self):
        self.write("tasks/t.json", {"id": "t", "status": "review", "runs": ["b", "a", "missing"]})
        run = dict(task="t", status="blocked", created_at="2026-01-02T00:00:00Z",
                   startup_error=json.dumps({"error": {"code": "retry", "message": "private message"}}))
        self.write("runs/a/state.json", dict(run, id="a"))
        self.write("runs/b/state.json", dict(run, id="b", created_at="2026-01-02T01:00:00+02:00",
                                             status="launch_failed", worker_start_confirmed=True))
        self.write("runs/b/agent-review.json", {"attempts": [{
            "status": "failed", "feedback_started": True, "conclusion": "Снимок устарел до запуска",
        }]})
        path = self.root / "selection.json"
        initial = self.retro("--limit", "1", "--save-selection", path)
        self.assertEqual(initial["missing_run_records"], [{"task": "t", "run": "missing"}])
        self.assertEqual(initial["startup_error_kinds"], {"historical": 2})
        self.assertEqual(initial["stale_review_failures"], 1)
        self.assertEqual(initial["review_returns"], {"auto": 1})
        expected = [{"id": "t", "runs": [{"id": "b"}, {"id": "a"}]}]
        self.assertEqual(json.loads(path.read_text()), expected)
        self.write("runs/a/state.json", dict(run, id="a", status="done"))
        self.write("tasks/t.json", {"id": "t", "status": "done", "runs": ["a", "b", "c"]})
        self.write("runs/c/state.json", dict(run, id="c"))
        for selection in (expected, initial["tasks"], initial):
            self.write("replay.json", selection)
            task, = self.retro("--selection", self.root / "replay.json")["tasks"]
            self.assertEqual([(r["id"], r["status"]) for r in task["runs"]],
                             [("b", "launch_failed"), ("a", "done")])
        self.retro("--save-selection", path, ok=False)
        self.assertEqual(json.loads(path.read_text()), expected)

    def test_refuses_missing_mismatched_and_unsafe_ids(self):
        path = self.root / "selection.json"
        self.write("tasks/t.json", {"id": "t", "status": "done", "runs": ["a"]})
        for name in ("../t", "a"):
            self.write("selection.json", [{"id": "t", "runs": [{"id": name}]}])
            self.retro("--selection", path, ok=False)
        self.write("runs/a/state.json", dict(id="a", task="other", status="done", created_at="2026-01-01"))
        self.retro("--selection", path, ok=False)
        self.retro(ok=False)
