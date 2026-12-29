"""Saved plans, task context and delivery boundaries across real CLI/MCP calls."""
import hashlib
import json
from pathlib import Path
import unittest

from mcp_client import Client
import test_control as fixture


class TaskHandoffTests(unittest.TestCase):
    setUp = fixture.ControlTests.setUp
    cli = fixture.ControlTests.cli
    create = fixture.ControlTests.create
    wait_run = fixture.ControlTests.wait_run
    start = fixture.ControlTests.start

    def test_context_roundtrips_between_cli_mcp_assignment_and_template(self):
        context = dict(request="https://example.org/issue/34", assumptions="Без сети", expected_result="Макет")
        created = self.create("task1", "--request", context["request"], "--assumptions", context["assumptions"],
                              "--expected-result", context["expected_result"])
        self.assertEqual({key: created[key] for key in context}, context)
        template = self.cli("schedule-create", "weekly", "--template", "task1", "--days", "mon",
                            "--time", "09:00", "--timezone", "UTC")["template"]
        self.assertEqual({key: template[key] for key in context}, context)
        client = Client(fixture.BINARY, env=self.env)
        self.addCleanup(client.close)
        other, failed = client.call("task-create", dict(id="other", title="Task", goal="Check",
                                                        acceptance="Pass", project="lab", **context))
        self.assertFalse(failed, other)
        self.assertEqual({key: other[key] for key in context}, context)
        changed, failed = client.call("task-set", dict(id="task1", request="Создай макет\nбез запуска"))
        self.assertFalse(failed, changed)
        self.assertEqual(changed["assumptions"], context["assumptions"])
        self.assertNotIn("assumptions", self.cli("task-set", "other", "--assumptions", ""))
        run = self.start()
        self.assertNotIn("initial_plan", run)
        assignment = (self.root / "runs" / run["id"] / "assignment.md").read_text()
        for value in ("> Создай макет\n> без запуска", "> Без сети", "> Макет", "При отсутствии плана"):
            self.assertIn(value, assignment)

    def test_new_run_uses_working_copy_then_recovers_verified_snapshot(self):
        self.create()
        plan = self.root / "tasks/task1/plan.md"
        plan.parent.mkdir()
        plan.write_bytes("План до запуска\r\n".encode())
        first = self.cli("open", "task1")[0]
        run = self.wait_run(first["run"])
        initial = run["initial_plan"]
        self.assertEqual(first["initial_plan"], initial)
        self.assertEqual(initial["source"], str(plan))
        self.assertEqual(initial["sha256"], hashlib.sha256(plan.read_bytes()).hexdigest())
        directory = self.root / "runs" / run["id"]
        self.assertIn("только изменения", (directory / "assignment.md").read_text())
        working = Path(first["plan"])
        self.assertEqual(working.read_bytes(), plan.read_bytes())
        working.write_text("Продолжение")
        self.assertEqual(Path(initial["path"]).read_bytes(), plan.read_bytes())
        self.cli("interrupt", "task1", "--reason", "Restart")
        second = self.start()
        snapshot = Path(second["initial_plan"]["path"])
        self.assertEqual(snapshot.read_text(), "Продолжение")
        self.assertEqual(second["initial_plan"]["source"], str(working))
        self.cli("interrupt", "task1", "--reason", "Lost working copy")
        (snapshot.parent / "plan.md").unlink()
        snapshot.write_text("Повреждение")
        self.assertIn("Повреждён исходный план", self.cli("start", "task1", ok=False)["error"])
        self.assertEqual(self.cli("show", "tasks", "task1")["active_run"], second["id"])
        snapshot.write_text("Продолжение")
        third = self.start()
        self.assertEqual(third["initial_plan"]["source"], str(snapshot))
        self.assertEqual((self.root / "runs" / third["id"] / "plan.md").read_text(), "Продолжение")

    def test_reported_stages_do_not_grant_acceptance_or_publication(self):
        task = self.create("task1", "--agent-review-policy", "manual")
        self.assertNotIn("request", task)
        run = self.start()
        stages = "- Реализация — план\n- Staging — не проверено\n- Production — отложено"
        report = self.root / "submission.md"
        report.write_text("## Состояние результата\n\n" + stages + "\n\n## Подробности\nПриложение")
        self.cli("finish", "--run", run["id"], "--report", str(report))
        summary = self.cli("run", run["id"])["result_summary"]
        self.assertEqual(summary["reported_at_submission"], stages)
        self.assertFalse(summary["reported_at_submission_truncated"])
        self.assertIsNone(summary["git_publication"])
        self.assertIsNone(summary["acceptance"])
        compact = self.cli("run", run["id"], "--compact")["result_summary"]
        self.assertEqual(compact["installation"]["status"], "unknown")
        self.assertEqual(compact["acceptance"]["status"], "not_accepted")

    def test_review_freezes_context_and_original_plan_but_not_working_copy(self):
        self.create("task1", "--request", "Make a plan", "--expected-result", "Plan only")
        plan = self.root / "tasks/task1/plan.md"
        plan.parent.mkdir()
        plan.write_text("Original")
        run = self.start()
        directory = self.root / "runs" / run["id"]
        report = self.root / "submission.md"
        report.write_text("## Состояние результата\nPlan ready")
        self.cli("finish", "--run", run["id"], "--report", str(report))
        self.assertEqual(self.cli("run", run["id"])["result_summary"]["reported_at_submission"], "Plan ready")
        entry = self.cli("review-read", "--run", run["id"])
        self.assertEqual(entry["task"]["expected_result"], "Plan only")
        self.assertIn(str(directory / "plan.initial.md"), entry["files"])
        (directory / "plan.md").write_text("Updated")
        self.assertFalse(self.cli("review-show", "--run", run["id"])["attempts"][-1]["stale"])
        self.cli("task-set", "task1", "--expected-result", "Implementation")
        self.assertTrue(self.cli("review-show", "--run", run["id"])["attempts"][-1]["stale"])

    def test_foreign_active_run_cannot_supply_history_or_receive_open(self):
        self.create()
        run = self.start()
        self.cli('project-create', 'other', '--name', 'Second')
        self.cli('task-create', 'second', '--project', 'other', '--title', 'Task',
                 '--goal', 'Check', '--acceptance', 'OK')
        path = self.root / 'tasks/second.json'
        task = json.loads(path.read_text())
        task['active_run'] = run['id']
        path.write_text(json.dumps(task))
        state = self.root / 'runs' / run['id'] / 'state.json'
        before = state.read_bytes()
        for cmd in ['open', 'start']:
            error = self.cli(cmd, 'second', ok=False)
            self.assertNotIn(run['id'], json.dumps(error))
            if cmd == 'open':
                self.assertNotIn('cwd', error[0])
            self.assertEqual(state.read_bytes(), before)
            self.assertEqual(json.loads(path.read_text()), task)
        client = Client(fixture.BINARY, env=self.env)
        self.addCleanup(client.close)
        response, failed = client.call('open', dict(ids=['second']))
        self.assertTrue(failed)
        self.assertNotIn(run['id'], json.dumps(response))
        self.assertNotIn('cwd', response[0])
